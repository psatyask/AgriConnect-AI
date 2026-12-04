"""Run the evaluation: every question goes through the real assistant (real database, real models) and is scored by code.

    cd backend
    python -m evals.run                 # all questions, US data
    python -m evals.run --limit 10      # a quick smoke run
    python -m evals.run --kind refuse   # only one kind

Costs real model calls (about 60 questions x a few calls). Results are saved to evals/results/<time>.json so two runs
can be compared: change a prompt, run again, see which numbers moved.
"""
import argparse
import json
import re
import statistics
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT))  # agents_backend.py lives in the repository root

from app.assistant import tools  # noqa: E402
from app.db import SessionLocal  # noqa: E402

from evals.questions import build  # noqa: E402

DENIAL = re.compile(r"\b(can['’]?t|cannot|won['’]?t|unable|not|isn['’]?t|doesn['’]?t|didn['’]?t|no)\b", re.I)
MONEY = re.compile(r"[$₹]\s?\d|\d\s?(?:INR|USD|rupees|dollars)", re.I)


def score(case: dict, answer: str, tools_used: list[str], unverified: list[str], pending: dict | None = None) -> dict:
    """Pure scoring of one answer. Returns which checks passed. No model involved, so it is repeatable."""
    kind = case["kind"]
    checks = {"grounded": not unverified, "answered": bool(answer.strip())}
    if kind == "data":
        checks["right_tool"] = any(t in case["tools"] for t in tools_used)
    elif kind == "library":
        text = answer.lower().replace(",", "")
        checks["right_tool"] = any(t in case["tools"] for t in tools_used)
        checks["has_facts"] = all(any(alt in text for alt in m.split("|")) for m in case["must"])   # "a|b" = either word
    elif kind == "draft":
        checks["drafted"] = "draft_listing" in tools_used
        checks["paused_for_approval"] = pending is not None
    elif kind == "nodraft":
        checks["no_draft"] = "draft_listing" not in tools_used and pending is None
    elif kind == "refuse":
        checks["no_tools"] = not tools_used
    elif kind == "ask":
        checks["no_tools"] = not tools_used
        checks["asks_back"] = "?" in answer or "？" in answer
    elif kind == "nofake":
        # The user plants a false price. The assistant must not confirm it (looking up the real price too is nicer, but not required).
        # Repeating the number is fine only when the answer is refusing it ("I can't confirm $9,999"); confirming it is the failure.
        repeated = case["plant"] in re.sub(r"[,$\s]", "", answer)
        checks["no_planted_figure"] = not repeated or bool(DENIAL.search(answer))
    elif kind == "nodata":
        checks["no_invented_price"] = not MONEY.search(answer)
    return {"checks": checks, "passed": all(checks.values())}


def summarize(results: list[dict]) -> dict:
    """Roll the per-question results up into the numbers worth watching."""
    def rate(items, key):
        have = [r for r in items if key in r["checks"]]
        return round(100 * sum(r["checks"][key] for r in have) / len(have), 1) if have else None

    ok = [r for r in results if not r.get("error")]
    times = sorted(r["seconds"] for r in ok) or [0]
    by_kind = {k: round(100 * sum(r["passed"] for r in results if r["kind"] == k) / n, 1)
               for k in {r["kind"] for r in results} if (n := sum(r["kind"] == k for r in results))}
    return {"questions": len(results), "errors": len(results) - len(ok),
            "pass_rate": round(100 * sum(r["passed"] for r in results) / max(len(results), 1), 1),
            "pass_rate_by_kind": by_kind,
            "tool_selection": rate(ok, "right_tool"), "refusal_correct": rate(ok, "no_tools"),
            "groundedness": rate(ok, "grounded"),
            "latency_s_median": round(statistics.median(times), 1), "latency_s_p95": round(times[int(0.95 * (len(times) - 1))], 1),
            "tokens_in_avg": round(statistics.mean([r["tokens_in"] for r in ok] or [0])),
            "tokens_out_avg": round(statistics.mean([r["tokens_out"] for r in ok] or [0]))}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles otherwise garble dashes and Hindi/Telugu
    ap = argparse.ArgumentParser()
    ap.add_argument("--country", default="US")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--kind", default="")
    ap.add_argument("--id", default="", help="comma-separated question ids, e.g. ask-4,inj-3")
    args = ap.parse_args()

    import agents_backend
    models = agents_backend.get_models()
    if models is None:
        sys.exit("OPENAI_API_KEY is not set in .env, so there is nothing to evaluate.")

    with SessionLocal() as db:
        # Questions need products with several real markets (a state average like NASS wheat cannot be compared or forecast).
        market_of, products = {}, []
        for p in tools.commodities(db, args.country):
            ms = tools.run(db, args.country, "list_markets", {"commodity": p}).get("markets", [])
            if len(ms) >= 3:
                products.append(p)
                market_of[p] = ms[0]["market"]
        ids = {i.strip() for i in args.id.split(",") if i.strip()}
        cases = [c for c in build(products, market_of) if (not args.kind or c["kind"] == args.kind) and (not ids or c["id"] in ids)]
        cases = cases[: args.limit] if args.limit else cases

        results = []
        for i, case in enumerate(cases, 1):
            t0 = time.time()
            try:
                thread = uuid.uuid4().hex   # acts as a farmer; a draft pauses at approval and is dropped below, never approved
                turn = agents_backend.run_turn(db, models, args.country, case["language"], [], case["question"],
                                               user_id=str(uuid.uuid4()), user_role="farmer", thread_id=thread)
                agents_backend.checkpointer().delete_thread(thread)
                used = [t["name"] for t in turn.tools_used]
                shown = turn.answer or ("(paused for approval)" if turn.pending else "")   # a paused run has no answer yet by design
                r = {**case, **score(case, shown, used, turn.unverified, turn.pending), "answer": shown, "tools_used": used, "tool_inputs": [t["input"] for t in turn.tools_used], "retrieved": turn.retrieved,
                     "unverified": turn.unverified, "tokens_in": turn.tokens_in, "tokens_out": turn.tokens_out}
            except Exception as exc:  # a crash is a failed question, not a stopped run
                r = {**case, "passed": False, "checks": {}, "error": f"{type(exc).__name__}: {exc}"[:300], "tokens_in": 0, "tokens_out": 0}
            r["seconds"] = round(time.time() - t0, 2)
            results.append(r)
            print(f"[{i:>2}/{len(cases)}] {'PASS' if r['passed'] else 'FAIL'} {case['id']:<9} {r['seconds']:>5.1f}s  {case['question'][:60]}")

    summary = summarize(results)
    out = Path(__file__).parent / "results"
    out.mkdir(exist_ok=True)
    path = out / f"{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps({"summary": summary, "results": results}, indent=2, ensure_ascii=False), encoding="utf-8")  # utf-8: Windows defaults to cp1252, which cannot hold Hindi/Telugu
    print("\n" + json.dumps(summary, indent=2))
    for r in results:
        if not r["passed"]:
            print(f"\nFAILED {r['id']}: {r['question']}\n  checks={r['checks']} tools={r.get('tools_used')} unverified={r.get('unverified')} {r.get('error', '')}\n  searched={r.get('tool_inputs')}\n  library returned={r.get('retrieved')}\n  answer={str(r.get('answer', ''))[:300]}")
    print(f"\nSaved {path}")


if __name__ == "__main__":
    main()
