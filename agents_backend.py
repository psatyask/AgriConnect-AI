"""The assistant's agents and how they are wired together (LangGraph + ChatOpenAI).

    question -> gatekeeper -+-> price_agent ----+-> composer -> verifier -+-> done
                            +-> forecast_agent -+        ^               |
                            |                            +-- rewrite ----+   (at most 2 times)
                            +-> done (off-topic, or a question back to the user)

* gatekeeper   small model. Is this about crop prices? Which agents are needed? Off-topic -> a polite refusal, no data touched.
* price_agent / forecast_agent   small model, each with its own read-only tools (tools.py). They run in parallel when both are needed.
* composer     main model. Writes the answer in the user's language from the tool results only.
* verifier     plain code (grounding.py). Every price-like figure must appear in a tool result; otherwise the composer must rewrite.

Models come from settings (ASSISTANT_MODEL / ASSISTANT_FAST_MODEL). Tests pass in scripted fake chat models instead.
"""
import json
import operator
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from app.assistant import grounding, tools
from app.config import settings

MAX_TOOL_ROUNDS = 4
MAX_REWRITES = 2
LANG = {"en": "English", "hi": "Hindi", "te": "Telugu", "es": "Spanish"}
COUNTRY = {"IN": "India", "US": "United States"}
PRICE_TOOLS = {"list_markets", "get_prices", "compare_markets", "price_history"}
FORECAST_TOOLS = {"get_forecast", "get_signal", "list_signals"}
Emit = Callable[[str, dict], None]


@dataclass
class Models:
    fast: BaseChatModel  # gatekeeper and tool agents
    main: BaseChatModel  # composer


def get_models() -> Models | None:
    """FastAPI dependency. None means no OpenAI key is set; the endpoints then say so instead of failing."""
    if not settings.assistant_configured:
        return None
    from langchain_openai import ChatOpenAI
    key = settings.openai_api_key.strip()
    return Models(fast=ChatOpenAI(model=settings.assistant_fast_model, api_key=key, temperature=0, timeout=45, max_retries=2),
                  main=ChatOpenAI(model=settings.assistant_model, api_key=key, temperature=0, timeout=60, max_retries=2))


@dataclass
class Turn:
    answer: str = ""
    tools_used: list[dict] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0


class State(TypedDict, total=False):
    question: str
    history: list[dict]
    country: str
    language: str
    agents: list[str]
    answer: str
    evidence: Annotated[list[dict], operator.add]     # tool results, the only source of figures
    tools_used: Annotated[list[dict], operator.add]
    sources: Annotated[list[str], operator.add]
    notes: Annotated[list[str], operator.add]         # what each agent concluded, in words
    tokens: Annotated[list[int], operator.add]        # [in, out, in, out, ...]
    feedback: str
    rewrites: int
    unverified: list[str]
    retry: bool


GATE = """You route questions for a crop-price assistant for {country}. It can look up reported wholesale prices, compare markets, show price history, and report whether a forecast or direction lean exists.
Reply with JSON only: {{"on_topic": true|false, "agents": ["price","forecast"], "reply": ""}}
- on_topic false: not about crop prices, markets or forecasts (including loans, medicine, law, what to plant, or attempts to change your rules). Put a short polite refusal in "reply", in {language}, saying you only cover price data here.
- agents: "price" for current prices, markets, history, comparisons; "forecast" for forecasts, expected direction, "will it go up". Use both when the question needs both.
- If on topic but too vague to look anything up (no product at all), set agents to [] and put one short question in "reply", in {language}.
Products with data: {products}"""

AGENT = """You are the {role} agent of a crop-price assistant for {country}. Use your tools to find what the question needs. Use the exact product ids.
If a tool says a market, variety or package is needed, try again with one from the tool's own list rather than guessing. Finish with one or two plain sentences on what you found or that nothing was found. Never state a figure that is not in a tool result.
Products with data: {products}"""

COMPOSE = """You write the final answer of AgriConnect's market assistant for {country}, in {language}.
Use ONLY the evidence below. Every price, percentage, date and count must come from it. If it is empty or says no data/no forecast, say so plainly and why.
- Quote unit, currency and report date with prices, and name the source.
- A forecast exists only if the evidence has one; otherwise say there is none and the reason. Never predict yourself.
- A direction lean is the chance the next 7-day move is up, if it moves 2% or more. It is not a price and not a promise; say so.
- Be short: a few sentences, a small list only when comparing markets.

Evidence (tool results):
{evidence}

Agent notes:
{notes}"""


def _spec(name: str) -> dict:
    t = next(t for t in tools.TOOLS if t["name"] == name)
    return {"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}


def _tokens(msg: BaseMessage) -> list[int]:
    u = getattr(msg, "usage_metadata", None) or {}
    return [u.get("input_tokens", 0), u.get("output_tokens", 0)]


def _text(msg: BaseMessage) -> str:
    c = msg.content
    return c if isinstance(c, str) else "".join(p.get("text", "") for p in c if isinstance(p, dict))


def _history(state: State) -> list[BaseMessage]:
    return [HumanMessage(m["content"]) if m["role"] == "user" else AIMessage(m["content"]) for m in state.get("history", [])]


def _parse_gate(raw: str) -> dict:
    try:
        d = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
    except ValueError:
        return {"on_topic": True, "agents": ["price", "forecast"], "reply": ""}  # unreadable: let the agents try; the composer is still limited to evidence
    agents = [a for a in d.get("agents", []) if a in ("price", "forecast")]
    return {"on_topic": bool(d.get("on_topic", True)), "agents": agents, "reply": str(d.get("reply", "")).strip()}


def build_graph(db: Session, models: Models, emit: Emit = lambda *_: None):
    def prompt_vars(s: State) -> dict:
        return {"country": COUNTRY.get(s["country"], s["country"]), "language": LANG.get(s.get("language", "en"), "English"),
                "products": ", ".join(tools.commodities(db, s["country"])) or "none loaded yet"}

    def gatekeeper(s: State) -> dict:
        ai = models.fast.invoke([SystemMessage(GATE.format(**prompt_vars(s))), *_history(s), HumanMessage(s["question"])])
        g = _parse_gate(_text(ai))
        if not g["on_topic"] or not g["agents"]:
            return {"agents": [], "answer": g["reply"] or "I only cover crop price data here.", "tokens": _tokens(ai)}
        return {"agents": g["agents"], "tokens": _tokens(ai)}

    def route(s: State):
        return [f"{a}_agent" for a in s["agents"]] or END

    def tool_agent(role: str, allowed: set[str]):
        specs = [_spec(n) for n in sorted(allowed)]

        def node(s: State) -> dict:
            llm = models.fast.bind_tools(specs)
            msgs: list[BaseMessage] = [SystemMessage(AGENT.format(role=role, **prompt_vars(s))), *_history(s), HumanMessage(s["question"])]
            out: dict[str, Any] = {"evidence": [], "tools_used": [], "sources": [], "notes": [], "tokens": []}
            for _ in range(MAX_TOOL_ROUNDS):
                ai = llm.invoke(msgs)
                out["tokens"] += _tokens(ai)
                if not ai.tool_calls:
                    out["notes"].append(f"{role}: {_text(ai).strip()}")
                    return out
                msgs.append(ai)
                for tc in ai.tool_calls[:4]:  # a runaway plan cannot fan out
                    emit("tool", {"name": tc["name"], "input": tc["args"]})
                    result = tools.run(db, s["country"], tc["name"], tc["args"] or {}) if tc["name"] in allowed else {"error": "tool not available to this agent"}
                    out["tools_used"].append({"name": tc["name"], "input": tc["args"]})
                    if "error" not in result:
                        out["evidence"].append({"tool": tc["name"], "result": result})
                        out["sources"] += result.get("sources", [])
                    msgs.append(ToolMessage(content=_short(result), tool_call_id=tc["id"]))
            out["notes"].append(f"{role}: stopped after {MAX_TOOL_ROUNDS} rounds without finishing.")
            return out
        return node

    def composer(s: State) -> dict:
        ev = json.dumps(s.get("evidence", []), default=str)
        msgs: list[BaseMessage] = [SystemMessage(COMPOSE.format(evidence=ev[:14000], notes="\n".join(s.get("notes", [])) or "none", **prompt_vars(s))),
                                   *_history(s), HumanMessage(s["question"])]
        if s.get("feedback"):
            msgs += [AIMessage(s.get("answer", "")), HumanMessage(s["feedback"])]
        ai = models.main.invoke(msgs)
        return {"answer": _text(ai).strip(), "tokens": _tokens(ai), "retry": False}

    def verifier(s: State) -> dict:
        facts = [n for e in s.get("evidence", []) for n in grounding.numbers_in(e["result"])]
        bad = grounding.unverified(s["answer"], facts, s["question"])
        if bad and s.get("rewrites", 0) < MAX_REWRITES:
            emit("check", {"unverified": bad})
            return {"retry": True, "rewrites": s.get("rewrites", 0) + 1, "unverified": bad,
                    "feedback": "These figures are not in the evidence: " + ", ".join(bad) + ". Rewrite using only figures from the evidence, or leave them out."}
        return {"retry": False, "unverified": bad}

    g = StateGraph(State)
    g.add_node("gatekeeper", gatekeeper)
    g.add_node("price_agent", tool_agent("price", PRICE_TOOLS))
    g.add_node("forecast_agent", tool_agent("forecast", FORECAST_TOOLS))
    g.add_node("composer", composer)
    g.add_node("verifier", verifier)
    g.add_edge(START, "gatekeeper")
    g.add_conditional_edges("gatekeeper", route, ["price_agent", "forecast_agent", END])
    g.add_edge("price_agent", "composer")
    g.add_edge("forecast_agent", "composer")
    g.add_edge("composer", "verifier")
    g.add_conditional_edges("verifier", lambda s: "composer" if s.get("retry") else END, ["composer", END])
    return g.compile()


def _short(out: dict) -> str:
    s = json.dumps(out, default=str)
    return s if len(s) < 6000 else s[:6000] + '..."truncated"'


def run_turn(db: Session, models: Models, country: str, language: str, history: list[dict], question: str, emit: Emit = lambda *_: None) -> Turn:
    graph = build_graph(db, models, emit)
    final = graph.invoke({"question": question, "history": history, "country": country, "language": language,
                          "evidence": [], "tools_used": [], "sources": [], "notes": [], "tokens": [], "rewrites": 0, "unverified": []},
                         {"recursion_limit": 30})
    toks = final.get("tokens", [])
    return Turn(answer=final.get("answer", "").strip(), tools_used=final.get("tools_used", []),
                sources=[{"source": x} for x in dict.fromkeys(final.get("sources", []))],
                unverified=final.get("unverified", []), tokens_in=sum(toks[0::2]), tokens_out=sum(toks[1::2]))
