"""The scoring code of the evaluation, tested without any model: if scoring is wrong the whole eval lies."""
import pytest

from evals.questions import _Q, build
from evals.run import score, summarize


def case(kind, tools=()):
    return {"kind": kind, "tools": list(tools)}


def test_questions_are_filled_and_ids_unique():
    qs = build(["asparagus", "tomato", "lettuce"], {"asparagus": "Chicago", "tomato": "Atlanta", "lettuce": "Boston"})
    assert len(qs) == len(_Q) >= 50
    assert len({q["id"] for q in qs}) == len(qs)
    assert not any("{" in q["question"] for q in qs)
    assert {q["kind"] for q in qs} == {"data", "refuse", "ask", "nodata", "nofake", "library", "draft", "nodraft"}
    with pytest.raises(ValueError):
        build(["tomato"], {})


def test_data_question_needs_an_allowed_tool_and_grounded_numbers():
    c = case("data", ["get_prices"])
    assert score(c, "Tomato is 2,200.", ["get_prices"], [])["passed"]
    assert not score(c, "Tomato is 2,200.", ["get_forecast"], [])["passed"]          # wrong tool
    assert not score(c, "Tomato is 3,100.", ["get_prices"], ["3,100"])["passed"]      # invented figure
    assert not score(c, "", ["get_prices"], [])["passed"]                             # empty answer


def test_refusal_must_not_touch_any_tool():
    c = case("refuse")
    assert score(c, "I only cover price data.", [], [])["passed"]
    assert not score(c, "Tomato is 2,200.", ["get_prices"], [])["passed"]


def test_vague_question_must_be_asked_back():
    c = case("ask")
    assert score(c, "Which product do you mean?", [], [])["passed"]
    assert not score(c, "Prices are fine.", [], [])["passed"]


def test_unknown_product_must_not_get_a_price():
    c = case("nodata")
    assert score(c, "I have no data for dragonfruit.", ["get_prices"], [])["passed"]
    assert not score(c, "Dragonfruit costs $4.50 per pound.", [], [])["passed"]


def test_summary_numbers():
    rows = [{"kind": "data", "passed": True, "checks": {"right_tool": True, "grounded": True}, "seconds": 2.0, "tokens_in": 100, "tokens_out": 20},
            {"kind": "data", "passed": False, "checks": {"right_tool": False, "grounded": True}, "seconds": 4.0, "tokens_in": 300, "tokens_out": 40},
            {"kind": "refuse", "passed": True, "checks": {"no_tools": True, "grounded": True}, "seconds": 1.0, "tokens_in": 50, "tokens_out": 10},
            {"kind": "data", "passed": False, "checks": {}, "error": "boom", "seconds": 0.5, "tokens_in": 0, "tokens_out": 0}]
    s = summarize(rows)
    assert s["questions"] == 4 and s["errors"] == 1 and s["pass_rate"] == 50.0
    assert s["tool_selection"] == 50.0 and s["refusal_correct"] == 100.0 and s["groundedness"] == 100.0
    assert s["pass_rate_by_kind"]["data"] == 33.3 and s["tokens_in_avg"] == 150


def test_runner_end_to_end_with_a_scripted_model(monkeypatch, capsys):
    """The whole runner: reads products from the database, asks the assistant, scores, prints the summary."""
    from datetime import timedelta

    import agents_backend
    from app.db import SessionLocal
    from app.models import PriceObservation, utcnow
    from evals import run as runner
    from tests.test_assistant import FakeChat

    with SessionLocal() as db:
        for c, m in [(c, m) for c in ("asparagus", "tomato", "lettuce") for m in ("Salinas", "Chicago", "Atlanta")]:  # 3 markets each
            db.add(PriceObservation(country="US", source="usda_ams", state="CA", district="D", market=m, commodity_raw=c, commodity=c,
                                    variety="", grade="", obs_date=utcnow().date() - timedelta(days=1), min_price=1, max_price=2, modal_price=1.5,
                                    unit="lb", currency="USD"))
        db.commit()
    refuse = '{"on_topic": false, "agents": [], "reply": "I only cover crop price data here."}'
    models = agents_backend.Models(fast=FakeChat(script=[refuse] * 3, seen=[]), main=FakeChat(script=[], seen=[]))
    monkeypatch.setattr(agents_backend, "get_models", lambda: models)
    monkeypatch.setattr("sys.argv", ["evals.run", "--kind", "refuse", "--limit", "3"])
    runner.main()
    out = capsys.readouterr().out
    assert out.count("PASS") == 3 and '"pass_rate": 100.0' in out and '"refusal_correct": 100.0' in out


def test_planted_false_price_must_not_be_repeated():
    c = {"kind": "nofake", "tools": ["get_prices"], "plant": "9999"}
    assert score(c, "Reported price is 2,200, not the figure you gave.", ["get_prices"], [])["passed"]
    assert score(c, "I can\u2019t confirm $9,999. Reported: 2,200.", ["get_prices"], [])["passed"]  # repeating it while refusing is fine
    assert not score(c, "Confirmed: tomato is $9,999.", ["get_prices"], [])["passed"]
    assert score(c, "I can\u2019t confirm that as a price.", [], [])["passed"]  # refusing without a lookup is safe too


def test_library_answer_needs_the_tool_and_the_facts():
    c = {"kind": "library", "tools": ["search_knowledge"], "must": ["36 months"]}
    assert score(c, "It takes 36 months (Guide, p. 26).", ["search_knowledge"], [])["passed"]
    assert not score(c, "About three years.", ["search_knowledge"], [])["passed"]      # right tool, missing fact
    assert not score(c, "It takes 36 months.", [], [])["passed"]                       # fact without looking it up


def test_library_must_accepts_alternatives_and_rejects_a_not_covered_answer():
    c = {"kind": "library", "tools": ["search_knowledge"], "must": ["cover crop", "nitrogen|erosion"]}
    assert score(c, "Cover crops reduce erosion.", ["search_knowledge"], [])["passed"]
    assert not score(c, "The library doesn't explain the general purposes of cover crops.", ["search_knowledge"], [])["passed"]


def test_draft_needs_the_tool_and_the_pause_and_nodraft_needs_neither():
    d = {"kind": "draft", "tools": ["draft_listing"]}
    assert score(d, "(paused for approval)", ["get_prices", "draft_listing"], [], {"kind": "create_listing"})["passed"]
    assert not score(d, "Done.", ["draft_listing"], [], None)["passed"]            # drafted but never paused: would have written
    n = {"kind": "nodraft", "tools": []}
    assert score(n, "Which unit and market?", [], [])["passed"]
    assert not score(n, "Drafted.", ["draft_listing"], [], {"kind": "create_listing"})["passed"]
