"""Pass or fail an evaluation run against the floors in evals/baseline.json. This is what makes the eval a guard, not just a report.

    python -m evals.gate evals/results/run.json                 # prints a table, exits 1 if a floor is missed
    python -m evals.gate run.json --baseline evals/baseline.json

On GitHub the table is also written to the job summary, so it shows on the pull request's checks page.
"""
import argparse
import json
import os
import sys
from pathlib import Path

DEFAULT_BASELINE = Path(__file__).parent / "baseline.json"


def check(data: dict, baseline: dict) -> list[dict]:
    """One row per rule: {"rule", "value", "floor", "ok"}. Kind floors only count when the run has enough questions of that kind to mean something."""
    summary, results = data["summary"], data["results"]
    rows = []

    def add(rule, value, floor, ok=None):
        rows.append({"rule": rule, "value": value, "floor": floor, "ok": (value is not None and value >= floor) if ok is None else ok})

    if summary["questions"] == 0:
        return [{"rule": "questions run", "value": 0, "floor": 1, "ok": False}]
    error_rate = round(100 * summary["errors"] / summary["questions"], 1)
    rows.append({"rule": "crashed questions (%)", "value": error_rate, "floor": f"<= {baseline['max_error_percent']}", "ok": error_rate <= baseline["max_error_percent"]})
    add("pass rate (%)", summary["pass_rate"], baseline["pass_rate"])
    add("groundedness (%)", summary["groundedness"], baseline["groundedness"])
    for kind, floor in sorted(baseline["by_kind"].items()):
        n = sum(r["kind"] == kind for r in results)
        if n >= baseline["min_kind_questions"]:
            add(f"{kind} (%)", summary["pass_rate_by_kind"].get(kind), floor)
    return rows


def markdown(data: dict, rows: list[dict]) -> str:
    s = data["summary"]
    out = [f"### Assistant eval: {'PASS' if all(r['ok'] for r in rows) else 'FAIL'}",
           f"{s['questions']} questions, median {s['latency_s_median']}s, about {s['tokens_in_avg']} input tokens each.", "",
           "| Rule | This run | Floor | |", "|---|---|---|---|"]
    out += [f"| {r['rule']} | {r['value']} | {r['floor']} | {'ok' if r['ok'] else 'MISSED'} |" for r in rows]
    failed = [r for r in data["results"] if not r["passed"]]
    if failed:
        out += ["", f"{len(failed)} question(s) failed:", ""]
        out += [f"- `{r['id']}` {r['question'][:70]} (checks: {', '.join(k for k, v in r['checks'].items() if not v) or r.get('error', 'crashed')})" for r in failed]
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("results")
    ap.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    args = ap.parse_args()
    data = json.loads(Path(args.results).read_text(encoding="utf-8"))
    rows = check(data, json.loads(Path(args.baseline).read_text(encoding="utf-8")))
    text = markdown(data, rows)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text + "\n")
    sys.exit(0 if all(r["ok"] for r in rows) else 1)


if __name__ == "__main__":
    main()
