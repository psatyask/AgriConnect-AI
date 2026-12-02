"""The assistant with a scripted fake model: tools read the real tables, made-up figures are caught, chats stay private."""
import json
from datetime import timedelta

import pytest

from app.assistant import grounding
from app.assistant.llm import Reply, get_llm
from app.db import SessionLocal
from app.main import app
from app.models import PriceObservation, utcnow

PW = "correct horse battery"


class FakeLLM:
    """Plays a list of replies in order and records what it was sent."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def complete(self, system, messages, tools, max_tokens=1200):
        self.calls.append({"system": system, "messages": json.loads(json.dumps(messages, default=str)), "tools": tools})
        return self.replies.pop(0)


def call(name, **inp):
    return Reply("", [{"id": "t1", "name": name, "input": inp}], [{"type": "tool_use", "id": "t1", "name": name, "input": inp}], 10, 5)


def say(text):
    return Reply(text, [], [{"type": "text", "text": text}], 20, 8)


@pytest.fixture
def use_llm():
    def _use(*replies):
        fake = FakeLLM(*replies)
        app.dependency_overrides[get_llm] = lambda: fake
        return fake
    yield _use
    app.dependency_overrides.pop(get_llm, None)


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
    fake = use_llm(call("compare_markets", commodity="tomato"),
                   say("Guntur is cheapest at 2,200 INR per quintal; Kurnool is 2,450. The spread is 250."))
    r = chat(client)
    ev = events(r)
    names = [e for e, _ in ev]
    assert names[0] == "session" and names[-1] == "done" and "tool" in names
    answer = next(d for e, d in ev if e == "answer")
    assert answer["unverified"] == [] and answer["sources"] == [{"source": "Agmarknet (Government of India)"}]
    assert "tomato" in fake.calls[0]["system"]  # the model is told which product ids exist
    sid = next(d["id"] for e, d in ev if e == "session")
    saved = client.get(f"/api/assistant/sessions/{sid}").json()
    assert [m["role"] for m in saved["messages"]] == ["user", "assistant"]
    assert saved["messages"][1]["tools"][0]["name"] == "compare_markets"


def test_invented_number_is_sent_back_for_a_rewrite_then_flagged_if_it_persists(client, use_llm, prices):
    login(client)
    use_llm(call("get_prices", commodity="tomato"), say("Tomato will hit 3,100 next week."), say("Tomato will hit 3,100 for sure."), say("Tomato is 3,100."))
    answer = next(d for e, d in events(chat(client)) if e == "answer")
    assert answer["unverified"] == ["3,100"]  # two rewrite tries, then shown with a warning, never silently accepted


def test_rewrite_that_drops_the_invented_number_passes(client, use_llm, prices):
    login(client)
    fake = use_llm(call("get_prices", commodity="tomato"), say("Tomato will hit 3,100."), say("Guntur reported 2,200 per quintal."))
    answer = next(d for e, d in events(chat(client)) if e == "answer")
    assert answer["unverified"] == [] and "2,200" in answer["text"]
    assert "not in any tool result" in json.dumps(fake.calls[2]["messages"])


def test_unknown_product_returns_a_tool_error_the_model_can_read(client, use_llm, prices):
    login(client)
    fake = use_llm(call("get_prices", commodity="unobtainium"), say("I have no price data for that product."))
    answer = next(d for e, d in events(chat(client)) if e == "answer")
    assert "no price data" in answer["text"]
    assert "no price data for 'unobtainium'" in json.dumps(fake.calls[1]["messages"])


def test_chats_are_private(client, use_llm, prices):
    login(client, "a@example.com")
    use_llm(say("Hello."))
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
    use_llm(say("a."), say("b."), say("c."))
    assert chat(client).status_code == 200 and chat(client).status_code == 200
    assert chat(client).status_code == 429


def test_model_failure_is_reported_not_raised(client, use_llm):
    login(client)

    class Boom:
        def complete(self, *a, **k):
            raise RuntimeError("network down")

    app.dependency_overrides[get_llm] = lambda: Boom()
    ev = events(chat(client))
    assert [e for e, _ in ev][-2:] == ["error", "done"]


def test_history_is_sent_back_on_the_next_message(client, use_llm, prices):
    login(client)
    use_llm(say("First reply."), say("Second reply."))
    sid = next(d["id"] for e, d in events(chat(client, "first question")) if e == "session")
    fake = app.dependency_overrides[get_llm]()
    events(chat(client, "second question", session_id=sid))
    sent = json.dumps(fake.calls[-1]["messages"])
    assert "first question" in sent and "First reply." in sent
