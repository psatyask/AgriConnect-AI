"""The assistant with a scripted fake model: tools read the real tables, made-up figures are caught, chats stay private."""
import json
from datetime import timedelta

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.assistant import grounding
from agents_backend import Models, get_models
from app.db import SessionLocal
from app.main import app
from app.models import PriceObservation, utcnow

PW = "correct horse battery"


class FakeChat(BaseChatModel):
    """Plays scripted replies in order and records the messages it was sent. bind_tools is a no-op."""

    script: list = []
    seen: list = []

    @property
    def _llm_type(self) -> str:
        return "fake"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        self.seen.append("\n".join(str(m.content) for m in messages))
        m = self.script.pop(0)
        if isinstance(m, str):
            m = AIMessage(m, usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})
        return ChatResult(generations=[ChatGeneration(message=m)])


GATE_PRICE = '{"on_topic": true, "agents": ["price_agent"], "reply": ""}'
GATE_FORECAST = '{"on_topic": true, "agents": ["forecast_agent"], "reply": ""}'


def call(name, **inp):
    return AIMessage("", tool_calls=[{"id": "t1", "name": name, "args": inp}])


@pytest.fixture
def use_llm():
    def _use(fast: list, main: list):
        models = Models(fast=FakeChat(script=list(fast), seen=[]), main=FakeChat(script=list(main), seen=[]))
        app.dependency_overrides[get_models] = lambda: models
        return models
    yield _use
    app.dependency_overrides.pop(get_models, None)


@pytest.fixture
def prices():
    today = utcnow().date()
    with SessionLocal() as db:
        for i, (market, modal) in enumerate((("Guntur", 2200), ("Kurnool", 2450))):
            db.add(PriceObservation(country="IN", source="agmarknet", state="Andhra Pradesh", district="D", market=market, commodity_raw="Tomato",
                                    commodity="tomato", variety="", grade="", obs_date=today - timedelta(days=1), min_price=2000, max_price=2600,
                                    modal_price=modal, unit="quintal", currency="INR"))
        db.commit()


def login(client, email="a@example.com"):
    assert client.post("/api/auth/register", json={"email": email, "password": PW, "role": "farmer"}).status_code == 201


def events(resp):
    out, ev = [], None
    for line in resp.text.splitlines():
        if line.startswith("event: "):
            ev = line[7:]
        elif line.startswith("data: "):
            out.append((ev, json.loads(line[6:])))
    return out


def chat(client, text="price of tomato?", **kw):
    return client.post("/api/assistant/chat", json={"message": text, "country": "IN", **kw})


def test_grounding_accepts_reported_figures_and_catches_invented_ones():
    facts = grounding.numbers_in({"modal": 2200.0, "p_up": 0.62, "text": "Rs 2,450 on 2026-11-30"})
    assert grounding.unverified("Tomato is 2,200 per quintal, a 62% chance up, 2,450 elsewhere.", facts) == []
    assert grounding.unverified("It will reach 2,900 soon, 12.5% higher.", facts) == ["2,900", "12.5%"]
    assert grounding.unverified("Across 3 markets in 2026.", facts) == []  # small counts and years are not price claims
    assert grounding.unverified("You asked about 1500 so 1500 is fine", [], question="is 1500 fair?") == []


def test_needs_sign_in_and_a_configured_model(client, use_llm):
    assert chat(client).status_code == 401
    login(client)
    assert client.get("/api/assistant/status").json()["configured"] is False
    assert chat(client).status_code == 503  # no key, no fake: says so, never pretends


def test_answer_comes_from_tools_and_is_saved(client, use_llm, prices):
    login(client)
    m = use_llm([GATE_PRICE, call("compare_markets", commodity="tomato"), "Found two markets."],
                ["Guntur is cheapest at 2,200 INR per quintal; Kurnool is 2,450. The spread is 250."])
    ev = events(chat(client))
    names = [e for e, _ in ev]
    assert names[0] == "session" and names[-1] == "done" and "tool" in names
    answer = next(d for e, d in ev if e == "answer")
    assert answer["unverified"] == [] and answer["sources"] == [{"source": "Agmarknet (Government of India)"}]
    assert "tomato" in m.fast.seen[0]  # the gatekeeper is told which product ids exist
    assert "2200" in m.main.seen[0]    # the composer is handed the tool result as evidence
    sid = next(d["id"] for e, d in ev if e == "session")
    saved = client.get(f"/api/assistant/sessions/{sid}").json()
    assert [x["role"] for x in saved["messages"]] == ["user", "assistant"]
    assert saved["messages"][1]["tools"][0]["name"] == "compare_markets"


def test_off_topic_is_refused_before_any_data_or_composer_is_used(client, use_llm, prices):
    login(client)
    m = use_llm(['{"on_topic": false, "agents": [], "reply": "I only cover crop price data here."}'], [])
    ev = events(chat(client, "which loan should I take?"))
    answer = next(d for e, d in ev if e == "answer")
    assert answer["text"] == "I only cover crop price data here."
    assert not [e for e, _ in ev if e == "tool"] and m.main.seen == []


def test_forecast_questions_go_to_the_forecast_agent_with_its_own_tools(client, use_llm, prices):
    login(client)
    m = use_llm([GATE_FORECAST, call("get_forecast", commodity="tomato", market="Guntur"), "No forecast."],
                ["There is no forecast for tomato in Guntur yet: not enough history."])
    ev = events(chat(client, "will tomato go up in Guntur?"))
    assert next(d for e, d in ev if e == "tool")["name"] == "get_forecast"
    assert "forecast agent" in m.fast.seen[1]
    assert "not enough history" in next(d for e, d in ev if e == "answer")["text"]


def test_a_price_agent_cannot_use_forecast_tools(client, use_llm, prices):
    login(client)
    m = use_llm([GATE_PRICE, call("get_forecast", commodity="tomato", market="Guntur"), "Could not."], ["I could not check that."])
    ev = events(chat(client))
    assert next(d for e, d in ev if e == "answer")["sources"] == []
    assert "tool not available to this agent" in m.fast.seen[2]


def test_invented_number_is_sent_back_for_a_rewrite_then_flagged_if_it_persists(client, use_llm, prices):
    login(client)
    use_llm([GATE_PRICE, call("get_prices", commodity="tomato"), "ok"],
            ["Tomato will hit 3,100 next week.", "Tomato will hit 3,100 for sure.", "Tomato is 3,100."])
    answer = next(d for e, d in events(chat(client)) if e == "answer")
    assert answer["unverified"] == ["3,100"]  # two rewrite tries, then shown with a warning, never silently accepted


def test_rewrite_that_drops_the_invented_number_passes(client, use_llm, prices):
    login(client)
    m = use_llm([GATE_PRICE, call("get_prices", commodity="tomato"), "ok"], ["Tomato will hit 3,100.", "Guntur reported 2,200 per quintal."])
    answer = next(d for e, d in events(chat(client)) if e == "answer")
    assert answer["unverified"] == [] and "2,200" in answer["text"]
    assert "not in the evidence" in m.main.seen[1]


def test_unknown_product_returns_a_tool_error_the_model_can_read(client, use_llm, prices):
    login(client)
    m = use_llm([GATE_PRICE, call("get_prices", commodity="unobtainium"), "none"], ["I have no price data for that product."])
    answer = next(d for e, d in events(chat(client)) if e == "answer")
    assert "no price data" in answer["text"]
    assert "no price data for 'unobtainium'" in m.fast.seen[2]


def test_chats_are_private(client, use_llm, prices):
    login(client, "a@example.com")
    use_llm(['{"on_topic": false, "agents": [], "reply": "Hello."}'], [])
    sid = next(d["id"] for e, d in events(chat(client, "hi")) if e == "session")
    client.post("/api/auth/logout")
    login(client, "b@example.com")
    assert client.get(f"/api/assistant/sessions/{sid}").status_code == 404
    assert client.delete(f"/api/assistant/sessions/{sid}").status_code == 404
    assert chat(client, "hi", session_id=sid).status_code == 404
    assert client.get("/api/assistant/sessions").json() == []


def test_daily_limit(client, use_llm, prices, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "assistant_daily_limit", 2)
    login(client)
    refuse = '{"on_topic": false, "agents": [], "reply": "No."}'
    use_llm([refuse] * 3, [])
    assert chat(client).status_code == 200 and chat(client).status_code == 200
    assert chat(client).status_code == 429


def test_model_failure_is_reported_not_raised(client, use_llm):
    login(client)

    class Boom(FakeChat):
        def _generate(self, *a, **k):
            raise RuntimeError("network down")

    app.dependency_overrides[get_models] = lambda: Models(fast=Boom(script=[], seen=[]), main=Boom(script=[], seen=[]))
    ev = events(chat(client))
    assert [e for e, _ in ev][-2:] == ["error", "done"]


def test_history_is_sent_back_on_the_next_message(client, use_llm, prices):
    login(client)
    refuse = '{"on_topic": false, "agents": [], "reply": "First reply."}'
    m = use_llm([refuse, refuse], [])
    sid = next(d["id"] for e, d in events(chat(client, "first question")) if e == "session")
    events(chat(client, "second question", session_id=sid))
    assert "first question" in m.fast.seen[1] and "First reply." in m.fast.seen[1]


# ---- research agent (web search and weather through MCP) ----
GATE_RESEARCH = '{"on_topic": true, "agents": ["research_agent"], "reply": ""}'


def test_weather_question_uses_the_research_agent_and_is_labelled(client, use_llm, monkeypatch):
    import agents_backend
    monkeypatch.setattr(agents_backend, "_run_research", lambda name, args: {
        "data": [{"type": "text", "text": '{"place": "Guntur", "current": {"temperature_2m": 31.4}}'}], "sources": ["Weather (Open-Meteo)"]})
    login(client)
    m = use_llm([GATE_RESEARCH, call("weather_current", place="Guntur"), "Weather found."],
                ["Weather in Guntur is 31.4 C right now."])
    ev = events(chat(client, "weather in Guntur?"))
    answer = next(d for e, d in ev if e == "answer")
    assert answer["unverified"] == [] and answer["sources"] == [{"source": "Weather (Open-Meteo)"}]
    assert "31.4" in m.main.seen[0] and "Weather and web results" in m.main.seen[0]


def test_invented_weather_figure_is_still_caught(client, use_llm, monkeypatch):
    import agents_backend
    monkeypatch.setattr(agents_backend, "_run_research", lambda n, a: {"data": "31.4 C", "sources": ["Weather (Open-Meteo)"]})
    login(client)
    use_llm([GATE_RESEARCH, call("weather_current", place="Guntur"), "ok"], ["It is 45.2 C."] * 3)
    assert next(d for e, d in events(chat(client)) if e == "answer")["unverified"] == ["45.2"]


def test_research_failure_is_an_error_result_not_a_crash(client, use_llm, monkeypatch):
    import agents_backend
    monkeypatch.setattr(agents_backend, "_run_research", lambda n, a: {"error": "RuntimeError: TAVILY_API_KEY is missing"})
    login(client)
    m = use_llm([GATE_RESEARCH, call("web_search", query="tomato news"), "Search unavailable."], ["Web search is not available right now."])
    answer = next(d for e, d in events(chat(client)) if e == "answer")
    assert answer["sources"] == [] and "TAVILY_API_KEY" in m.fast.seen[2]


def test_research_agent_cannot_read_prices_and_price_agent_cannot_search(client, use_llm, prices):
    login(client)
    m = use_llm([GATE_RESEARCH, call("get_prices", commodity="tomato"), "no"], ["I could not check prices that way."])
    events(chat(client))
    assert "tool not available to this agent" in m.fast.seen[2]
    m = use_llm([GATE_PRICE, call("web_search", query="x"), "no"], ["Nothing."])
    events(chat(client))
    assert "tool not available to this agent" in m.fast.seen[2]


# ---- tracing is optional and can never break answering ----
def test_tracing_is_off_without_keys_and_never_raises(monkeypatch):
    import agents_backend
    from app.config import settings
    monkeypatch.setattr(settings, "langfuse_public_key", "")
    assert agents_backend.tracing_callbacks() == []
    monkeypatch.setattr(settings, "langfuse_public_key", "pk")
    monkeypatch.setattr(settings, "langfuse_secret_key", "sk")
    monkeypatch.setitem(__import__("sys").modules, "langfuse.langchain", None)  # simulate a broken or missing install
    assert agents_backend.tracing_callbacks() == []


def test_tracing_handler_is_passed_to_the_graph_when_keys_exist(client, use_llm, prices, monkeypatch):
    import agents_backend
    from langchain_core.callbacks import BaseCallbackHandler

    class Seen(BaseCallbackHandler):
        calls = 0

        def on_chain_start(self, *a, **k):
            Seen.calls += 1

    monkeypatch.setattr(agents_backend, "tracing_callbacks", lambda: [Seen()])
    login(client)
    use_llm(['{"on_topic": false, "agents": [], "reply": "No."}'], [])
    events(chat(client))
    assert Seen.calls > 0


def test_every_tool_call_gets_an_answer_even_when_the_model_asks_for_too_many(client, use_llm, prices):
    """OpenAI rejects the next request if any tool call is left unanswered (this crashed a real eval run)."""
    from langchain_core.messages import ToolMessage
    login(client)
    many = AIMessage("", tool_calls=[{"id": f"c{i}", "name": "get_prices", "args": {"commodity": "tomato"}} for i in range(7)])
    m = use_llm([GATE_PRICE, many, "done"], ["Guntur reported 2,200 per quintal."])
    checked = []
    original = m.fast._generate

    def spy(messages, *a, **k):
        asked = [c["id"] for x in messages if isinstance(x, AIMessage) for c in x.tool_calls]
        answered = [x.tool_call_id for x in messages if isinstance(x, ToolMessage)]
        if asked:
            checked.append(sorted(asked) == sorted(answered))
        return original(messages, *a, **k)

    object.__setattr__(m.fast, "_generate", spy)
    ev = events(chat(client))
    assert checked == [True] and next(d for e, d in ev if e == "answer")["text"]
    assert len([e for e, _ in ev if e == "tool"]) == 4  # only 4 actually ran


# ---- knowledge agent (document library) ----
GATE_KNOWLEDGE = '{"on_topic": true, "agents": ["knowledge_agent"], "reply": ""}'


@pytest.fixture
def library(monkeypatch):
    from app.assistant import knowledge
    from app.models import KnowledgeChunk, KnowledgeDoc
    with SessionLocal() as db:
        d = KnowledgeDoc(name="Transitioning to Organic Production", sha256="x" * 64, pages=32)
        db.add(d)
        db.flush()
        db.add(KnowledgeChunk(doc_id=d.id, page=26, text="Prohibited substances cannot be applied for 36 months before harvest of an organic crop."))
        db.commit()
    return knowledge


def test_farming_question_is_answered_from_the_library_with_a_page_citation(client, use_llm, library):
    login(client)
    m = use_llm([GATE_KNOWLEDGE, call("search_knowledge", query="months before harvest prohibited substances"), "Found a passage."],
                ["Prohibited substances must not be applied for 36 months before harvest (Transitioning to Organic Production, p. 26)."])
    ev = events(chat(client, "How many months before harvest must prohibited substances not be used?"))
    answer = next(d for e, d in ev if e == "answer")
    assert answer["sources"] == [{"source": "Transitioning to Organic Production, p. 26"}] and answer["unverified"] == []
    assert "36 months" in m.main.seen[0] and "Library results" in m.main.seen[0]


def test_library_figures_are_checked_too(client, use_llm, library):
    login(client)
    use_llm([GATE_KNOWLEDGE, call("search_knowledge", query="harvest"), "ok"], ["It is 18 months before harvest."] * 3)
    assert next(d for e, d in events(chat(client, "How many months before harvest?")) if e == "answer")["unverified"] == ["18"]


def test_nothing_in_the_library_falls_back_to_a_labelled_web_search(client, use_llm, library, monkeypatch):
    import agents_backend
    monkeypatch.setattr(agents_backend, "_run_research", lambda n, a: {"data": "Organic farming avoids synthetic pesticides.", "sources": ["Web search (Tavily), not a price source"]})
    login(client)
    m = use_llm([GATE_KNOWLEDGE, call("search_knowledge", query="quantum blockchain farming"), "none", call("web_search", query="what is organic farming"), "found"],
                ["The guides did not cover it. From web search: organic farming avoids synthetic pesticides."])
    answer = next(d for e, d in events(chat(client, "quantum blockchain farming?")) if e == "answer")
    assert answer["sources"] == [{"source": "Web search (Tavily), not a price source"}]
    assert "nothing relevant" in m.fast.seen[2] and "library had nothing" in m.fast.seen[3] and "avoids synthetic pesticides" in m.main.seen[0]


def test_when_the_library_and_the_web_both_come_up_empty_it_says_so(client, use_llm, library, monkeypatch):
    import agents_backend
    monkeypatch.setattr(agents_backend, "_run_research", lambda n, a: {"error": "RuntimeError: TAVILY_API_KEY is missing"})
    login(client)
    use_llm([GATE_KNOWLEDGE, call("search_knowledge", query="quantum blockchain farming"), "none", call("web_search", query="x"), "unavailable"], ["I could not find that."])
    answer = next(d for e, d in events(chat(client, "quantum blockchain farming?")) if e == "answer")
    assert answer["sources"] == [] and "could not find" in answer["text"]


def test_a_library_hit_does_not_trigger_a_web_search(client, use_llm, library, monkeypatch):
    import agents_backend
    monkeypatch.setattr(agents_backend, "_run_research", lambda n, a: pytest.fail("the web must not be searched when the library answered"))
    login(client)
    use_llm([GATE_KNOWLEDGE, call("search_knowledge", query="months before harvest"), "ok"], ["36 months (Transitioning to Organic Production, p. 26)."])
    assert next(d for e, d in events(chat(client, "months before harvest prohibited substances?")) if e == "answer")["sources"]


def test_knowledge_agent_cannot_read_prices_and_price_agent_cannot_search_the_library(client, use_llm, library, prices):
    login(client)
    m = use_llm([GATE_KNOWLEDGE, call("get_prices", commodity="tomato"), "no"], ["Sorry."])
    events(chat(client))
    assert "tool not available to this agent" in m.fast.seen[2]
    m = use_llm([GATE_PRICE, call("search_knowledge", query="x"), "no"], ["Sorry."])
    events(chat(client))
    assert "tool not available to this agent" in m.fast.seen[2]


def test_library_search_also_uses_the_users_own_words(client, use_llm, library):
    """The agent searches for a paraphrase that misses the passage; the user's question still finds it."""
    login(client)
    use_llm([GATE_KNOWLEDGE, call("search_knowledge", query="residue interval"), "ok"], ["It is 36 months (Transitioning to Organic Production, p. 26)."])
    ev = events(chat(client, "How many months before harvest must prohibited substances not be used?"))
    assert next(d for e, d in ev if e == "answer")["sources"] == [{"source": "Transitioning to Organic Production, p. 26"}]


# ---- listing drafts and human approval ----
GATE_LISTING = '{"on_topic": true, "agents": ["listing_agent"], "reply": ""}'
SELL = "List 500 quintal of tomato at Guntur for 2200 per quintal."


def listings_count():
    from app.models import Listing
    with SessionLocal() as db:
        return db.query(Listing).count()


def draft_call(**over):
    return call("draft_listing", **{"commodity": "tomato", "quantity": 500, "unit": "quintal", "price": 2200, "place": "Guntur", **over})


def answer_of(resp):
    return next(d for e, d in events(resp) if e == "answer")


def start_draft(client, use_llm, text=SELL):
    """Run the chat up to the approval pause and return the pending action."""
    m = use_llm([GATE_LISTING, draft_call(), "Drafted."], ["Your listing is created: 500 quintal of tomato at 2,200 per quintal."])
    action = answer_of(chat(client, text))["action"]
    return m, action


def test_a_draft_is_shown_but_nothing_is_written_until_approved(client, use_llm, prices):
    login(client)
    _, action = start_draft(client, use_llm)
    assert action["status"] == "pending" and action["draft"]["commodity"] == "tomato" and float(action["draft"]["price"]) == 2200
    assert listings_count() == 0                                            # paused, not written


def test_approving_creates_the_listing_and_the_assistant_confirms(client, use_llm, prices):
    login(client)
    _, action = start_draft(client, use_llm)
    r = client.post(f"/api/assistant/actions/{action['id']}/decide", json={"approved": True})
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["unverified"] == []
    assert "created" in r.json()["answer"] and listings_count() == 1
    assert client.get(f"/api/listings/{r.json()['listing_id']}").json()["quantity"] == 500
    sid = client.get("/api/assistant/sessions").json()[0]["id"]
    msgs = client.get(f"/api/assistant/sessions/{sid}").json()["messages"]
    assert msgs[1]["action"]["status"] == "approved" and msgs[-1]["content"] == r.json()["answer"]


def test_rejecting_writes_nothing(client, use_llm, prices):
    login(client)
    m, action = start_draft(client, use_llm)
    m.main.script[:] = ["Okay, nothing was saved."]
    r = client.post(f"/api/assistant/actions/{action['id']}/decide", json={"approved": False})
    assert r.json()["status"] == "rejected" and listings_count() == 0 and "rejected by the user" in m.main.seen[0]


def test_a_draft_can_only_be_decided_once(client, use_llm, prices):
    login(client)
    _, action = start_draft(client, use_llm)
    url = f"/api/assistant/actions/{action['id']}/decide"
    assert client.post(url, json={"approved": True}).status_code == 200
    assert client.post(url, json={"approved": True}).status_code == 409     # a second click cannot write a second listing
    assert listings_count() == 1


def test_someone_elses_draft_is_not_found(client, use_llm, prices):
    login(client)
    _, action = start_draft(client, use_llm)
    client.cookies.clear()
    login(client, "b@example.com")
    assert client.post(f"/api/assistant/actions/{action['id']}/decide", json={"approved": True}).status_code == 404
    assert listings_count() == 0


def test_a_draft_survives_a_server_restart_and_can_still_be_approved(client, use_llm, prices):
    import agents_backend
    login(client)
    _, action = start_draft(client, use_llm)
    agents_backend.reset_checkpointer()                       # what a restart does: the in-memory saver is gone, the database copy stays
    assert agents_backend.is_paused(action["id"].replace("-", ""))
    r = client.post(f"/api/assistant/actions/{action['id']}/decide", json={"approved": True})
    assert r.status_code == 200 and listings_count() == 1


def test_a_draft_whose_saved_state_is_gone_expires_and_nothing_is_written(client, use_llm, prices):
    import agents_backend
    login(client)
    _, action = start_draft(client, use_llm)
    agents_backend.checkpointer().delete_thread(action["id"].replace("-", ""))   # e.g. cleaned up, or a memory saver after a restart
    r = client.post(f"/api/assistant/actions/{action['id']}/decide", json={"approved": True})
    assert r.status_code == 410 and listings_count() == 0


def test_buyers_cannot_draft_listings(client, use_llm, prices):
    assert client.post("/api/auth/register", json={"email": "buyer@example.com", "password": PW, "role": "buyer"}).status_code == 201
    m = use_llm([GATE_LISTING], ["Only farmer accounts can create listings."])
    a = answer_of(chat(client, SELL))
    assert a["action"] is None and "only farmer accounts" in m.main.seen[0] and listings_count() == 0


def test_a_price_nobody_looked_up_or_stated_is_refused(client, use_llm, prices):
    login(client)
    m = use_llm([GATE_LISTING, draft_call(price=9999), "I need a real price."], ["I need a price first."])
    a = answer_of(chat(client, "List 500 quintal of tomato at Guntur."))      # the user gave no price, the model invented one
    assert a["action"] is None and "must be a figure from a price lookup" in m.fast.seen[2] and listings_count() == 0


def test_the_model_cannot_vouch_for_its_own_price(client, use_llm, prices):
    login(client)
    use_llm([GATE_LISTING, draft_call(price=9999, known_numbers=[9999]), "No."], ["No."])
    assert answer_of(chat(client, "List 500 quintal of tomato at Guntur."))["action"] is None   # code adds known_numbers, the model's copy is replaced


def test_the_price_may_come_from_this_turns_lookup(client, use_llm, prices):
    login(client)
    gate = '{"on_topic": true, "agents": ["price_agent", "listing_agent"], "reply": ""}'
    use_llm([gate, call("get_prices", commodity="tomato"), "Found.", draft_call(price=2450, place="Kurnool"), "Drafted."], ["Draft ready."])
    a = answer_of(chat(client, "Sell 500 quintal of tomato at Kurnool at the going price."))
    assert a["action"]["status"] == "pending" and float(a["action"]["draft"]["price"]) == 2450


def test_an_invalid_draft_is_refused_with_the_reason(client, use_llm, prices):
    login(client)
    m = use_llm([GATE_LISTING, draft_call(quantity=-5), "Fixing."], ["Please give a positive quantity."])
    assert answer_of(chat(client, SELL))["action"] is None and "invalid listing" in m.fast.seen[2]


def test_the_turn_records_what_the_library_returned(use_llm, library):
    import agents_backend
    models = use_llm([GATE_KNOWLEDGE, call("search_knowledge", query="36 months harvest"), "ok"], ["It is 36 months (Transitioning to Organic Production, p. 26)."])
    with SessionLocal() as db:
        turn = agents_backend.run_turn(db, models, "IN", "en", [], "How many months before harvest?")
    assert turn.retrieved == ["passage: Transitioning to Organic Production, p. 26"]


# ---------------------------------------------------------------- buyer offers (a drafted message to a farmer)
GATE_OFFER = '{"on_topic": true, "agents": ["offer_agent"], "reply": ""}'
OFFER = "Message the tomato farmer at Guntur: I will offer 2100 per quintal for the full lot."


@pytest.fixture
def farmer_listing(client):
    """A farmer posts a tomato listing, then a buyer logs in on the same client."""
    assert client.post("/api/auth/register", json={"email": "farmer@example.com", "password": PW, "role": "farmer"}).status_code == 201
    r = client.post("/api/listings", json={"region_code": "IN", "commodity": "tomato", "unit": "quintal", "quantity": 500, "price": 2200, "place": "Guntur", "currency": "INR"})
    assert r.status_code == 201, r.text
    client.post("/api/auth/logout")
    assert client.post("/api/auth/register", json={"email": "buyer@example.com", "password": PW, "role": "buyer", "name": "Bo"}).status_code == 201
    return r.json()["id"]


def inquiries():
    from app.models import Inquiry
    with SessionLocal() as db:
        return [i.message for i in db.query(Inquiry).all()]


def offer_script(lid, **over):
    args = {"listing_id": lid, "message": "Hello, I am interested in your tomatoes.", "offer_price": 2100, **over}
    return [GATE_OFFER, call("find_listings", commodity="tomato", place="Guntur"), call("draft_inquiry", **args), "Drafted."]


def test_an_offer_draft_is_shown_and_nothing_is_sent_until_approved(client, use_llm, prices, farmer_listing):
    use_llm(offer_script(farmer_listing), ["Your message is ready to approve."])
    a = answer_of(chat(client, OFFER))["action"]
    assert a["kind"] == "send_inquiry" and a["status"] == "pending" and a["draft"]["offer_price"] == 2100
    assert a["draft"]["listing"]["place"] == "Guntur" and inquiries() == []


def test_approving_an_offer_sends_one_message_with_the_offer_line_added_by_code(client, use_llm, prices, farmer_listing):
    use_llm(offer_script(farmer_listing), ["Sent."])
    a = answer_of(chat(client, OFFER))["action"]
    r = client.post(f"/api/assistant/actions/{a['id']}/decide", json={"approved": True})
    assert r.status_code == 200 and r.json()["inquiry_id"] and r.json()["listing_id"] is None
    sent = inquiries()
    assert len(sent) == 1 and sent[0].startswith("Hello, I am interested") and "Offered price: 2,100.00 INR per quintal." in sent[0]
    assert client.post(f"/api/assistant/actions/{a['id']}/decide", json={"approved": True}).status_code == 409   # never twice


def test_rejecting_an_offer_sends_nothing(client, use_llm, prices, farmer_listing):
    use_llm(offer_script(farmer_listing), ["Nothing was sent."])
    a = answer_of(chat(client, OFFER))["action"]
    assert client.post(f"/api/assistant/actions/{a['id']}/decide", json={"approved": False}).json()["status"] == "rejected"
    assert inquiries() == []


def test_an_offer_price_the_user_never_typed_is_refused(client, use_llm, prices, farmer_listing):
    m = use_llm(offer_script(farmer_listing, offer_price=1500), ["I need your price."])
    a = answer_of(chat(client, "Message the tomato farmer at Guntur that I am interested."))
    assert a["action"] is None and "must be a number the user stated" in m.fast.seen[3] and inquiries() == []


def test_figures_in_the_message_must_come_from_the_user_or_the_listing(client, use_llm, prices, farmer_listing):
    m = use_llm(offer_script(farmer_listing, message="I will pay 1800 per quintal today.", offer_price=None), ["No."])
    a = answer_of(chat(client, "Message the tomato farmer at Guntur that I am interested."))
    assert a["action"] is None and "figures nobody gave" in m.fast.seen[3] and inquiries() == []


def test_farmers_cannot_draft_offers(client, use_llm, prices):
    login(client)   # a farmer account
    m = use_llm([GATE_OFFER], ["Only buyer accounts can message farmers."])
    a = answer_of(chat(client, OFFER))
    assert a["action"] is None and "only buyer accounts" in m.main.seen[0] and inquiries() == []


def test_the_place_is_matched_by_its_words_not_the_exact_text(client, use_llm, prices, farmer_listing):
    from app.assistant import tools
    with SessionLocal() as db:
        for q in ("Guntur", "guntur , andhra", "Andhra/Guntur"):
            assert len(tools.run(db, "IN", "find_listings", {"commodity": "tomato", "place": q})["listings"]) == 1
        miss = tools.run(db, "IN", "find_listings", {"commodity": "tomato", "place": "Kurnool"})
        assert miss["listings"] == [] and miss["other_places"] == ["Guntur"]


def test_an_offer_in_another_unit_than_the_listing_is_refused(client, use_llm, prices, farmer_listing):
    m = use_llm(offer_script(farmer_listing, offer_unit="kg"), ["Please restate per quintal."])
    a = answer_of(chat(client, "Message the tomato farmer at Guntur, I offer 2100 per kg"))
    assert a["action"] is None and "per kg but this listing is priced per quintal" in m.fast.seen[3] and inquiries() == []


# ---------------------------------------------------------------- streaming
def test_the_answer_streams_only_up_to_its_first_figure_and_the_checked_answer_replaces_it(client, use_llm, prices):
    login(client)
    use_llm([GATE_PRICE, call("get_prices", commodity="tomato"), "ok"], ["Guntur reported 2,200 per quintal, Kurnool 2,450."])
    ev = events(chat(client))
    streamed = "".join(d["text"] for e, d in ev if e == "token")
    final = next(d for e, d in ev if e == "answer")["text"]
    assert streamed == "Guntur reported " and not any(c.isdigit() for c in streamed)   # nothing after the first figure leaves early
    assert final == "Guntur reported 2,200 per quintal, Kurnool 2,450."
    assert [e for e, _ in ev].index("token") < [e for e, _ in ev].index("answer")


def test_a_redone_answer_tells_the_page_to_drop_the_first_draft(client, use_llm, prices):
    login(client)
    use_llm([GATE_PRICE, call("get_prices", commodity="tomato"), "ok"], ["Tomato will hit 3,100.", "Guntur reported 2,200 per quintal."])
    names = [e for e, _ in events(chat(client))]
    assert "reset" in names and names.index("reset") < names.index("answer")


def test_token_counts_still_come_from_a_streamed_answer(client, use_llm, prices):
    login(client)
    use_llm([GATE_PRICE, call("get_prices", commodity="tomato"), "ok"], ["Guntur reported 2,200 per quintal."])
    chat(client)
    from app.models import AssistantMessage
    with SessionLocal() as db:
        m = db.query(AssistantMessage).filter_by(role="assistant").one()
        assert m.tokens_in > 0 and m.tokens_out > 0


def test_passages_that_do_not_answer_the_question_also_fall_back_to_the_web(client, use_llm, library, monkeypatch):
    import agents_backend
    monkeypatch.setattr(agents_backend, "_run_research", lambda n, a: {"data": "Starting organic farming usually means a 3-year transition.", "sources": ["Web search (Tavily), not a price source"]})
    login(client)
    # the library returns a passage (it mentions organic), but the agent judges that it does not answer "what is it / how to start"
    m = use_llm([GATE_KNOWLEDGE, call("search_knowledge", query="organic harvest prohibited substances"), "Only rules, not an introduction.\ncovers: no",
                 call("web_search", query="what is organic farming"), "found"], ["From web search: usually a 3-year transition."])
    answer = next(d for e, d in events(chat(client, "organic prohibited substances harvest what is it and how do I start?")) if e == "answer")
    assert {"source": "Web search (Tavily), not a price source"} in answer["sources"] and "library had nothing" in m.fast.seen[3]


def test_passages_that_do_answer_keep_the_web_out(client, use_llm, library, monkeypatch):
    import agents_backend
    monkeypatch.setattr(agents_backend, "_run_research", lambda n, a: pytest.fail("no web search when the guides answered"))
    login(client)
    use_llm([GATE_KNOWLEDGE, call("search_knowledge", query="months before harvest"), "A passage answers it.\ncovers: yes"], ["36 months (Transitioning to Organic Production, p. 26)."])
    assert next(d for e, d in events(chat(client, "months before harvest prohibited substances?")) if e == "answer")["sources"]


# ---------------------------------------------------------------- clickable web sources
def test_web_links_are_read_from_json_and_from_plain_text_and_unsafe_ones_dropped():
    import agents_backend
    as_json = '{"results": [{"title": "Organic guide", "url": "https://example.org/a"}, {"title": "Bad", "url": "javascript:alert(1)"}, {"title": "Dup", "url": "https://example.org/a"}]}'
    assert agents_backend._web_links(as_json) == [{"title": "Organic guide", "url": "https://example.org/a"}]
    text = "Detailed Results:\n\nTitle: Farm costs\nURL: https://example.org/costs\nContent: ...\n\nTitle: Soil\nURL: http://example.org/soil\nContent: ..."
    assert [l["url"] for l in agents_backend._web_links([{"type": "text", "text": text}])] == ["https://example.org/costs", "http://example.org/soil"]
    assert agents_backend._web_links("no links here") == []


def test_the_answer_carries_the_pages_the_web_search_found(client, use_llm, library, monkeypatch):
    import agents_backend
    monkeypatch.setattr(agents_backend, "_run_research", lambda n, a: {"data": "x", "sources": ["Web search (Tavily), not a price source"],
                                                                      "links": [{"title": "Organic guide", "url": "https://example.org/a"}]})
    login(client)
    use_llm([GATE_RESEARCH, call("web_search", query="organic farming"), "ok"], ["From the web: organic farming avoids synthetic inputs."])
    answer = next(d for e, d in events(chat(client, "news on organic farming")) if e == "answer")
    assert {"source": "Organic guide", "url": "https://example.org/a"} in answer["sources"]


def test_web_links_survive_escaped_newlines_tuples_and_unknown_formats():
    import agents_backend as a
    printed = "[{'type': 'text', 'text': 'Detailed Results:\\n\\nTitle: Farm costs\\nURL: https://example.org/costs\\nContent: x'}]"
    assert a._web_links(printed) == [{"title": "Farm costs", "url": "https://example.org/costs"}]
    pair = ([{"type": "text", "text": "Title: Soil\nURL: https://example.org/soil\nContent: y"}], None)
    assert a._web_links(pair) == [{"title": "Soil", "url": "https://example.org/soil"}]
    assert a._web_links("see https://www.example.org/page. and (https://other.org/x)") == [
        {"title": "example.org", "url": "https://www.example.org/page"},
        {"title": "other.org", "url": "https://other.org/x"}]


def test_tavilys_real_result_shape_gives_site_names_and_clean_links():
    import agents_backend as a
    body = ('{"query":"q","answer":null,"results":[{"url":"https://finmodelslab.com/blogs/startup-costs/organic-farm?srsltid=AfmBOop2","title":"https://finmodelslab.com/blogs/startup-costs/organic-farm?srsltid=AfmBOop2",'
            '"score":0.8,"content":"Image 17: Icon\\n### Startup Cost Insights\\n  Initial Investment"},{"url":"https://www.example.org/a?utm_source=x&id=7","title":"A real title","score":0.5,"content":"x"}]}')
    got = a._web_links([{"type": "text", "text": body}])      # the exact shape the MCP client returned: a list with one text block
    assert got == [{"title": "finmodelslab.com", "url": "https://finmodelslab.com/blogs/startup-costs/organic-farm"},
                   {"title": "A real title", "url": "https://www.example.org/a?id=7"}]


def test_the_model_cannot_dodge_the_unit_check_by_reporting_the_listings_unit(client, use_llm, prices, farmer_listing):
    # the user said "per kg"; the model claims offer_unit is the listing's own unit ("quintal"), but the code reads the user's words
    m = use_llm(offer_script(farmer_listing, offer_unit="quintal"), ["Please restate per quintal."])
    a = answer_of(chat(client, "Message the tomato farmer at Guntur, I offer 2100 per kg"))
    assert a["action"] is None and "per kg but this listing is priced per quintal" in m.fast.seen[3] and inquiries() == []
