"""One turn of the assistant: model picks tools, we run them, the model writes, a code check verifies every figure."""
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from . import grounding, tools
from .llm import LLM

MAX_ROUNDS = 6
MAX_FIX_TRIES = 2
LANG = {"en": "English", "hi": "Hindi", "te": "Telugu", "es": "Spanish"}
COUNTRY = {"IN": "India", "US": "United States"}

SYSTEM = """You are AgriConnect's market assistant for {country}. You help farmers and buyers read crop price data.

Rules:
- Every price, percentage, date or count you state must come from a tool result in this chat. Never use memory for numbers. If a tool has no data, say so plainly.
- Use the tools to look things up; ask the user a short question if a market, product or package is missing and the tool says it is needed.
- Forecasts and direction leans come only from get_forecast / get_signal. If they say there is no forecast or no signal, say that and why, in plain words. Never predict a price yourself.
- A direction lean is the chance the next 7-day move is up, if it moves 2% or more. It is not a price and not a promise. Say so when you quote it.
- Quote the unit and currency with prices, and the report date. Name the source.
- Stay on crop prices, markets and these forecasts. For anything else (including advice on loans, medicine, law, or what to plant) say briefly that you only cover price data here.
- Be short: a few sentences, a small list only when comparing markets. Reply in {language}.

Products with data in this country (use these exact ids): {products}"""


@dataclass
class Turn:
    answer: str = ""
    tools_used: list[dict] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0


def run_turn(db: Session, llm: LLM, country: str, language: str, history: list[dict], question: str,
             emit: Callable[[str, dict], None] = lambda *_: None) -> Turn:
    system = SYSTEM.format(country=COUNTRY.get(country, country), language=LANG.get(language, "English"),
                           products=", ".join(tools.commodities(db, country)) or "none loaded yet")
    messages = [*history, {"role": "user", "content": question}]
    turn, facts = Turn(), []
    fixes = 0
    for _ in range(MAX_ROUNDS + MAX_FIX_TRIES + 1):
        reply = llm.complete(system, messages, tools.TOOLS)
        turn.tokens_in += reply.tokens_in
        turn.tokens_out += reply.tokens_out
        if reply.tool_calls:
            messages.append({"role": "assistant", "content": reply.raw_content})
            results = []
            for call in reply.tool_calls[:4]:  # a runaway plan cannot fan out
                emit("tool", {"name": call["name"], "input": call["input"]})
                out = tools.run(db, country, call["name"], call["input"] or {})
                turn.tools_used.append({"name": call["name"], "input": call["input"]})
                if "error" not in out:
                    facts += grounding.numbers_in(out)
                    for s in out.get("sources", []):
                        if s not in [x["source"] for x in turn.sources]:
                            turn.sources.append({"source": s})
                results.append({"type": "tool_result", "tool_use_id": call["id"], "content": _short(out)})
            messages.append({"role": "user", "content": results})
            if len(turn.tools_used) > MAX_ROUNDS * 4:
                break
            continue
        bad = grounding.unverified(reply.text, facts, question)
        if bad and fixes < MAX_FIX_TRIES:
            fixes += 1
            emit("check", {"unverified": bad})
            messages.append({"role": "assistant", "content": reply.raw_content or [{"type": "text", "text": reply.text}]})
            messages.append({"role": "user", "content": "These figures are not in any tool result: " + ", ".join(bad) +
                             ". Rewrite the answer using only figures from tool results, or leave them out."})
            continue
        turn.answer, turn.unverified = reply.text.strip(), bad
        return turn
    turn.answer = "I could not finish looking that up. Please try a more specific question."
    return turn


def _short(out: dict) -> str:
    import json
    s = json.dumps(out, default=str)
    return s if len(s) < 6000 else s[:6000] + '..."truncated"'
