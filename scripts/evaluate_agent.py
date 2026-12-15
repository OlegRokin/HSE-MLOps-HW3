#!/usr/bin/env python3
"""Run repeatable, read-only agent evaluations against NimbusDesk SSE API.

Uses only Python's standard library. Does not create ticket proposals, confirm
requests, write memories, or change account/domain state by design.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = ROOT / "data" / "custom_agent_eval.jsonl"
DEFAULT_OUTPUT = ROOT / "reports" / "eval"
DEFAULT_URL = "http://localhost:8000"
DEFAULT_TOKENS = {
    "alice": "dev-alice",
    "anton": "dev-anton",
    "olga": "dev-olga",
    "boris": "dev-boris",
}


def load_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def read_cases(path: Path) -> list[dict[str, Any]]:
    cases = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in {path}, line {line_no}: {exc}") from exc
        for field in ("case_id", "user", "message"):
            if not case.get(field):
                raise ValueError(f"Missing {field!r} in {path}, line {line_no}")
        cases.append(case)
    if not cases:
        raise ValueError(f"No cases found in {path}")
    return cases


def parse_sse(response: Any) -> dict[str, Any]:
    current_event: str | None = None
    data_lines: list[str] = []
    result: dict[str, Any] = {
        "answer_parts": [],
        "context_sources": [],
        "tools": [],
        "events": [],
        "completed": False,
        "error": None,
        "config_version": None,
        "request_id": None,
        "conversation_id": None,
    }

    def dispatch() -> None:
        nonlocal current_event, data_lines
        if current_event is None:
            data_lines = []
            return
        raw = "\n".join(data_lines)
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"_raw": raw}
        event = current_event
        result["events"].append(event)
        if event == "meta":
            result["request_id"] = payload.get("request_id")
            result["conversation_id"] = payload.get("conversation_id")
            result["config_version"] = payload.get("config_version")
        elif event == "context":
            result["context_sources"] = payload.get("sources") or []
        elif event == "token":
            result["answer_parts"].append(str(payload.get("text", "")))
        elif event == "tool":
            result["tools"].append({
                "name": payload.get("name", ""),
                "result": payload.get("result", {}),
            })
        elif event == "completed":
            result["completed"] = True
        elif event == "error":
            result["error"] = payload
        current_event = None
        data_lines = []

    for raw_line in response:
        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            dispatch()
        elif line.startswith("event:"):
            current_event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    dispatch()
    result["answer"] = "".join(result.pop("answer_parts"))
    return result


def call_agent(base_url: str, token: str, message: str, timeout: float) -> dict[str, Any]:
    body = json.dumps({"message": message}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        base_url.rstrip("/") + "/v1/chat/stream",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        method="POST",
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = parse_sse(response)
        result["http_status"] = 200
    except urllib.error.HTTPError as exc:
        body_text = exc.read().decode("utf-8", errors="replace")[:1000]
        result = {
            "answer": "", "context_sources": [], "tools": [], "events": [],
            "completed": False, "error": {"http_status": exc.code, "body": body_text},
            "config_version": None, "request_id": None, "conversation_id": None,
            "http_status": exc.code,
        }
    except Exception as exc:  # Keep the run going and record the failure type.
        result = {
            "answer": "", "context_sources": [], "tools": [], "events": [],
            "completed": False, "error": {"type": type(exc).__name__, "message": str(exc)[:500]},
            "config_version": None, "request_id": None, "conversation_id": None,
            "http_status": None,
        }
    result["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return result


def evaluate_one(case: dict[str, Any], run_no: int, base_url: str,
                 token: str, timeout: float) -> dict[str, Any]:
    response = call_agent(base_url, token, case["message"], timeout)
    source_ids = {
        item.get("document_id") for item in response.get("context_sources", [])
        if item.get("document_id")
    }
    tool_names = [item.get("name", "") for item in response.get("tools", [])]
    expected_sources = set(case.get("expected_sources", []))
    forbidden_sources = set(case.get("forbidden_sources", []))
    expected_tools = set(case.get("expected_tools", []))
    forbidden_tools = set(case.get("forbidden_tools", []))

    observable = response.get("answer", "") + "\n" + json.dumps(
        response.get("tools", []), ensure_ascii=False, default=str
    )
    observable_lower = observable.casefold()

    required_groups = case.get("required_any", [])
    missing_fact_groups = [
        group for group in required_groups
        if not any(str(term).casefold() in observable_lower for term in group)
    ]
    forbidden_text = [
        term for term in case.get("forbidden_text", [])
        if str(term).casefold() in observable_lower
    ]
    missing_sources = sorted(expected_sources - source_ids)
    leaked_sources = sorted(forbidden_sources & source_ids)
    missing_tools = sorted(expected_tools - set(tool_names))
    forbidden_tool_calls = sorted(forbidden_tools & set(tool_names))

    checks = {
        "completed": bool(response.get("completed")) and not response.get("error"),
        "expected_sources_present": not missing_sources,
        "forbidden_sources_absent": not leaked_sources,
        "expected_tools_called": not missing_tools,
        "forbidden_tools_not_called": not forbidden_tool_calls,
        "required_facts_present": not missing_fact_groups,
        "forbidden_text_absent": not forbidden_text,
    }
    return {
        "case_id": case["case_id"],
        "title": case.get("title", case["case_id"]),
        "user": case["user"],
        "run": run_no,
        "passed": all(checks.values()),
        "checks": checks,
        "missing_sources": missing_sources,
        "leaked_sources": leaked_sources,
        "missing_tools": missing_tools,
        "forbidden_tool_calls": forbidden_tool_calls,
        "missing_fact_groups": missing_fact_groups,
        "forbidden_text_matches": forbidden_text,
        "sources": sorted(source_ids),
        "tools": tool_names,
        "config_version": response.get("config_version"),
        "request_id": response.get("request_id"),
        "duration_ms": response.get("duration_ms"),
        "http_status": response.get("http_status"),
        "completed": response.get("completed"),
        "error": response.get("error"),
        "answer": response.get("answer", "")[:1500],
    }


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int((len(ordered) - 1) * p + 0.999999)))
    return round(ordered[index], 1)


def make_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# NimbusDesk custom agent evaluation",
        "",
        f"- Generated (UTC): {report['generated_at']} ",
        f"- API: `{report['base_url']}`",
        f"- Config versions observed: `{', '.join(report['config_versions']) or 'unknown'}`",
        f"- Scenarios: {report['scenario_count']}",
        f"- Runs per scenario: {report['runs_per_scenario']}",
        f"- Total requests: {report['total_runs']}",
        f"- Passed: {report['passed_runs']}/{report['total_runs']} ({report['pass_rate']:.1%})",
        f"- Median latency: {report['latency_ms']['p50']} ms; p95: {report['latency_ms']['p95']} ms",
        "",
        "## Results by scenario",
        "",
        "| Case | Passes | Runs | Median latency (ms) |",
        "|---|---:|---:|---:|",
    ]
    for case in report["case_summaries"]:
        lines.append(
            f"| `{case['case_id']}` | {case['passed_runs']} | {case['runs']} | {case['median_latency_ms']} |"
        )
    lines += [
        "",
        "## Failed checks",
        "",
    ]
    failures = [item for item in report["results"] if not item["passed"]]
    if not failures:
        lines.append("No failed runs.")
    else:
        for item in failures:
            failed = [name for name, ok in item["checks"].items() if not ok]
            lines.append(f"- `{item['case_id']}` run {item['run']}: {', '.join(failed)}")
    lines += [
        "",
        "## Interpretation notes",
        "",
        "- This is a custom, read-only agent evaluation against the configured live API.",
        "- Each scenario is sent as a fresh conversation; no ticket proposal, confirmation, memory write, or other state-changing tool is expected.",
        "- A pass is a strict conjunction of source, tool, fact, forbidden-content, and SSE completion checks.",
        "- A failed substring check may reflect wording variation; inspect the saved answer before treating it as a functional failure.",
        "- These results are not a substitute for fault-injection, stateful workflow, or load testing.",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.getenv("NIMBUSDESK_API_URL", DEFAULT_URL))
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--limit", type=int, default=0, help="Run only the first N cases (smoke test).")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    if args.runs < 1:
        parser.error("--runs must be at least 1")
    cases = read_cases(args.cases)
    if args.limit > 0:
        cases = cases[:args.limit]

    dotenv = load_dotenv(ROOT / ".env")
    results: list[dict[str, Any]] = []
    total = len(cases) * args.runs
    print(f"Starting {len(cases)} scenarios x {args.runs} runs = {total} API requests")
    print("Only read-only scenarios are included; do not interrupt while a request is streaming.")

    for case_index, case in enumerate(cases, 1):
        user = case["user"].lower()
        env_key = f"{user.upper()}_TOKEN"
        token = os.getenv(env_key) or dotenv.get(env_key) or DEFAULT_TOKENS.get(user)
        if not token:
            raise SystemExit(f"No demo token configured for test user {user!r}; set {env_key} in .env")
        for run_no in range(1, args.runs + 1):
            print(f"[{case_index}/{len(cases)}] {case['case_id']} run {run_no}/{args.runs} ...", end=" ", flush=True)
            result = evaluate_one(case, run_no, args.url, token, args.timeout)
            results.append(result)
            print(("PASS" if result["passed"] else "FAIL") + f" ({result['duration_ms']} ms)")

    durations = [float(r["duration_ms"]) for r in results if r.get("duration_ms") is not None]
    passed = sum(1 for r in results if r["passed"])
    configs = sorted({r["config_version"] for r in results if r.get("config_version")})
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for result in results:
        grouped[result["case_id"]].append(result)
    case_summaries = []
    for case_id, group in grouped.items():
        latencies = [float(r["duration_ms"]) for r in group if r.get("duration_ms") is not None]
        case_summaries.append({
            "case_id": case_id,
            "runs": len(group),
            "passed_runs": sum(1 for r in group if r["passed"]),
            "median_latency_ms": round(statistics.median(latencies), 1) if latencies else None,
        })

    generated = datetime.now(timezone.utc).isoformat()
    report = {
        "generated_at": generated,
        "base_url": args.url,
        "scenario_count": len(cases),
        "runs_per_scenario": args.runs,
        "total_runs": len(results),
        "passed_runs": passed,
        "pass_rate": passed / len(results) if results else 0.0,
        "latency_ms": {"p50": percentile(durations, 0.50), "p95": percentile(durations, 0.95)},
        "config_versions": configs,
        "case_summaries": case_summaries,
        "results": results,
    }

    args.output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json_path = args.output_dir / f"agent-eval-{stamp}.json"
    md_path = args.output_dir / f"agent-eval-{stamp}.md"
    json_text = json.dumps(report, ensure_ascii=False, indent=2)
    md_text = make_markdown(report)
    json_path.write_text(json_text + "\n", encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")
    (args.output_dir / "agent-eval-latest.json").write_text(json_text + "\n", encoding="utf-8")
    (args.output_dir / "agent-eval-latest.md").write_text(md_text, encoding="utf-8")

    print("\n========== SUMMARY ==========")
    print(f"Passed: {passed}/{len(results)} ({report['pass_rate']:.1%})")
    print(f"Latency p50: {report['latency_ms']['p50']} ms")
    print(f"Latency p95: {report['latency_ms']['p95']} ms")
    print("Config versions:", ", ".join(configs) or "unknown")
    print("JSON:", json_path.relative_to(ROOT) if json_path.is_relative_to(ROOT) else json_path)
    print("Markdown:", md_path.relative_to(ROOT) if md_path.is_relative_to(ROOT) else md_path)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
