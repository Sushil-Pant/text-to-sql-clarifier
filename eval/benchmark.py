"""
Benchmark the clarification engine against eval/test_cases.json.

Usage (from the project root, with Postgres running and .env filled in):
    python eval/benchmark.py
    python eval/benchmark.py --delay 5       # pause between cases for free-tier rate limits
    python eval/benchmark.py --only clear    # run only the unambiguous cases

Metrics:
    SQL Execution Accuracy       unambiguous cases whose result matches the reference SQL
    Ambiguity Detection Accuracy first-turn classification on scored cases
                                 (ambiguous -> asked to clarify; unambiguous -> not asked)
    Average Response Time        mean first-turn engine.step() latency, scored cases only
    Overall Query Success Rate   correct unambiguous answers + correctly flagged ambiguous
                                 questions, over scored cases
    API failures                 cases the LLM provider rejected after all retries. These are
                                 excluded from the metrics above and reported separately.

Reference results come from running each case's reference_sql through the same
read-only executor at benchmark time, so no expected numbers are hardcoded.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.engine import ClarificationEngine, Outcome  # noqa: E402
from src.executor import run_readonly_query  # noqa: E402
from src.llm import LLMError  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parent
TEST_CASES_PATH = EVAL_DIR / "test_cases.json"
RESULTS_JSON = EVAL_DIR / "results.json"
RESULTS_MD = EVAL_DIR / "results.md"
NUMERIC_DECIMALS = 2


@dataclass
class CaseResult:
    id: str
    type: str
    question: str
    first_turn_kind: str
    detection_correct: bool
    execution_correct: bool | None
    success: bool
    response_ms: float
    sql_attempts: int
    predicted_sql: str | None
    error: str | None = None
    api_error: bool = False


# ----- loading and reference results ----------------------------------------

def load_cases(only: str | None) -> list[dict[str, Any]]:
    data = json.loads(TEST_CASES_PATH.read_text(encoding="utf-8"))
    cases = data["cases"]
    if only:
        cases = [c for c in cases if c["type"] == only]
    return cases


def build_references(cases: list[dict[str, Any]]) -> dict[str, list[tuple]]:
    references: dict[str, list[tuple]] = {}
    for case in cases:
        if case["type"] != "clear":
            continue
        try:
            references[case["id"]] = run_readonly_query(
                case["reference_sql"]).rows
        except Exception as exc:
            raise SystemExit(f"Reference SQL failed for {case['id']}: {exc}")
    return references


# ----- comparison -------------------------------------------------------------

def normalize_value(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        return round(float(value), NUMERIC_DECIMALS)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value).strip()


def normalize_rows(rows: list[tuple]) -> list[tuple]:
    normalized = [tuple(normalize_value(v) for v in row) for row in rows]
    # Order-insensitive comparison: a correct query may return the same rows in another order.
    return sorted(normalized, key=lambda r: tuple(repr(v) for v in r))


def results_match(expected_rows: list[tuple], actual_rows: list[tuple]) -> bool:
    return normalize_rows(expected_rows) == normalize_rows(actual_rows)


# ----- running cases ----------------------------------------------------------

def run_case(engine: ClarificationEngine, case: dict[str, Any],
             expected_rows: list[tuple] | None) -> CaseResult:
    is_ambiguous = case["type"] == "ambiguous"

    try:
        outcome: Outcome = engine.step(engine.start(case["question"]))
    except Exception as exc:
        return CaseResult(
            id=case["id"], type=case["type"], question=case["question"],
            first_turn_kind="error", detection_correct=False,
            execution_correct=None if is_ambiguous else False,
            success=False, response_ms=0.0, sql_attempts=0, predicted_sql=None,
            error=f"{type(exc).__name__}: {exc}",
            api_error=isinstance(exc, LLMError),
        )

    if is_ambiguous:
        detection_correct = outcome.kind == "clarify"
        execution_correct = None
        success = detection_correct
    else:
        detection_correct = outcome.kind != "clarify"
        execution_correct = (
            outcome.kind == "result"
            and expected_rows is not None
            and results_match(expected_rows, outcome.rows)
        )
        success = bool(execution_correct)

    error = outcome.message if outcome.kind in (
        "error", "out_of_scope") else None
    return CaseResult(
        id=case["id"], type=case["type"], question=case["question"],
        first_turn_kind=outcome.kind,
        detection_correct=detection_correct,
        execution_correct=execution_correct,
        success=success,
        response_ms=outcome.total_ms,
        sql_attempts=outcome.sql_attempts,
        predicted_sql=outcome.sql,
        error=error,
    )


# ----- summaries --------------------------------------------------------------

def summarize(results: list[CaseResult]) -> dict[str, Any]:
    api_failed = [r for r in results if r.api_error]
    scored = [r for r in results if not r.api_error]
    unamb = [r for r in scored if r.type == "clear"]
    ambig = [r for r in scored if r.type == "ambiguous"]
    times = [r.response_ms for r in scored]
    exec_correct = sum(bool(r.execution_correct) for r in unamb)
    detect_correct = sum(r.detection_correct for r in scored)
    success_correct = sum(r.success for r in scored)
    return {
        "test_cases_run": len(results),
        "api_failures": len(api_failed),
        "scored_cases": len(scored),
        "unambiguous_cases": len(unamb),
        "ambiguous_cases": len(ambig),
        "exec_correct": exec_correct,
        "detect_correct": detect_correct,
        "success_correct": success_correct,
        "sql_execution_accuracy_pct": _pct(exec_correct, len(unamb)),
        "ambiguity_detection_accuracy_pct": _pct(detect_correct, len(scored)),
        "avg_response_ms": statistics.fmean(times) if times else 0.0,
        "median_response_ms": statistics.median(times) if times else 0.0,
        "overall_success_rate_pct": _pct(success_correct, len(scored)),
    }


def _pct(num: int, den: int) -> float | None:
    return 100.0 * num / den if den else None


def _fmt_pct(value: float | None, num: int, den: int) -> str:
    if value is None:
        return "n/a"
    return f"{value:.1f}% ({num}/{den})"


def render_summary_table(s: dict[str, Any]) -> str:
    return "\n".join([
        "| Metric | Result | How it is measured |",
        "|---|---|---|",
        f"| SQL Execution Accuracy | {_fmt_pct(s['sql_execution_accuracy_pct'], s['exec_correct'], s['unambiguous_cases'])} "
        f"| Unambiguous scored cases whose result matches the reference SQL |",
        f"| Ambiguity Detection Accuracy | {_fmt_pct(s['ambiguity_detection_accuracy_pct'], s['detect_correct'], s['scored_cases'])} "
        f"| First-turn classification on scored cases: ambiguous flagged, unambiguous not flagged |",
        f"| Average Response Time | {s['avg_response_ms']:.0f} ms (median {s['median_response_ms']:.0f} ms) "
        f"| Mean first-turn `engine.step()` latency, LLM calls included, scored cases only |",
        f"| Overall Query Success Rate | {_fmt_pct(s['overall_success_rate_pct'], s['success_correct'], s['scored_cases'])} "
        f"| Correct unambiguous answers plus correctly flagged ambiguous questions, scored cases only |",
        f"| API failures (excluded above) | {s['api_failures']} | Requests the provider rejected after all retries |",
        f"| Test Cases Run | {s['test_cases_run']} "
        f"({s['unambiguous_cases']} unambiguous, {s['ambiguous_cases']} ambiguous scored) | Entries in `eval/test_cases.json` |",
    ])


def render_case_table(results: list[CaseResult]) -> str:
    lines = [
        "| ID | Type | First turn | Detected | Executed correctly | Time (ms) | SQL attempts | API error | Question |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        executed = "n/a" if r.execution_correct is None else (
            "yes" if r.execution_correct else "no")
        question = r.question.replace("|", "\\|")
        lines.append(
            f"| {r.id} | {r.type} | {r.first_turn_kind} | {'yes' if r.detection_correct else 'no'} "
            f"| {executed} | {r.response_ms:.0f} | {r.sql_attempts} "
            f"| {'yes' if r.api_error else 'no'} | {question} |"
        )
    return "\n".join(lines)


def render_markdown(summary: dict[str, Any], results: list[CaseResult], run_at: str) -> str:
    parts = [
        "# Benchmark Results",
        "",
        f"Run at {run_at} by `eval/benchmark.py`.",
        "",
        render_summary_table(summary),
        "",
        "## Per-case results",
        "",
        render_case_table(results),
        "",
    ]
    errors = [r for r in results if r.error]
    if errors:
        parts += ["## Errors", ""]
        parts += [f"- **{r.id}**: {r.error}" for r in errors]
        parts.append("")
    return "\n".join(parts)


# ----- entry point ------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Benchmark the clarification engine.")
    parser.add_argument("--delay", type=float, default=0.0,
                        help="seconds to wait between cases (free-tier rate limits)")
    parser.add_argument("--only", choices=["clear", "ambiguous"], default=None,
                        help="run only one category of cases")
    args = parser.parse_args()

    cases = load_cases(args.only)
    print(
        f"Loaded {len(cases)} test case(s) from {TEST_CASES_PATH.name}", flush=True)
    references = build_references(cases)
    engine = ClarificationEngine()

    results: list[CaseResult] = []
    for i, case in enumerate(cases, start=1):
        print(
            f"[{i}/{len(cases)}] {case['id']} ({case['type']}): {case['question']}", flush=True)
        result = run_case(engine, case, references.get(case["id"]))
        results.append(result)
        if result.api_error:
            status = "API-ERR"
        else:
            status = "PASS" if result.success else "FAIL"
        print(f"    {status}  first_turn={result.first_turn_kind}  {result.response_ms:.0f} ms",
              flush=True)
        if args.delay and i < len(cases):
            time.sleep(args.delay)

    summary = summarize(results)
    run_at = datetime.now().isoformat(timespec="seconds")

    RESULTS_JSON.write_text(
        json.dumps({"run_at": run_at, "summary": summary,
                    "cases": [asdict(r) for r in results]}, indent=2),
        encoding="utf-8",
    )
    RESULTS_MD.write_text(render_markdown(
        summary, results, run_at), encoding="utf-8")

    print()
    print(render_summary_table(summary))
    print(
        f"\nWrote {RESULTS_MD.relative_to(ROOT)} and {RESULTS_JSON.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
