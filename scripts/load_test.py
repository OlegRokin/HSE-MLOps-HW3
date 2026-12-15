from __future__ import annotations

import concurrent.futures
import json
import math
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE_URL = "http://localhost:8000"
TOKEN = "dev-alice"
TIMEOUT = 90

PROMPTS = [
    "Каков максимальный размер одного файла на тарифе Team?",
    "Сколько дней хранятся удалённые файлы на Business?",
    "Сколько версий файла сохраняет Business?",
    "Что делать при HTTP 429 и Retry-After 12?",
    "Есть ли официальный настольный клиент NimbusDesk для Linux?",
    "Какой максимальный срок публичной ссылки на Team? Нужен ли пароль?",
    "Какие возможности SAML SSO доступны на тарифе Team?",
    "Сколько версий файлов доступно на тарифе Team?",
]


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(p * len(ordered)) - 1)
    return round(ordered[index], 1)


def request_chat(index: int, prompt: str, concurrency: int) -> dict:
    payload = json.dumps({"message": prompt}).encode("utf-8")
    request = urllib.request.Request(
        f"{BASE_URL}/v1/chat/stream",
        data=payload,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        method="POST",
    )

    started = time.perf_counter()
    first_token_ms = None
    completed = False
    error_event = None
    http_status = None
    config_version = None
    tool_names = []

    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            http_status = response.status
            current_event = None

            while True:
                line = response.readline()
                if not line:
                    break

                line = line.decode("utf-8", errors="replace").strip()

                if line.startswith("event:"):
                    current_event = line[6:].strip()

                elif line.startswith("data:"):
                    raw = line[5:].strip()
                    try:
                        data = json.loads(raw)
                    except json.JSONDecodeError:
                        continue

                    if current_event == "meta":
                        config_version = data.get("config_version")

                    elif current_event == "token" and first_token_ms is None:
                        first_token_ms = round(
                            (time.perf_counter() - started) * 1000, 1
                        )

                    elif current_event == "tool":
                        tool_names.append(data.get("name", "unknown"))

                    elif current_event == "completed":
                        completed = True

                    elif current_event == "error":
                        error_event = data.get("code", "unknown_error")

                if not line:
                    current_event = None

    except urllib.error.HTTPError as exc:
        http_status = exc.code
        error_event = f"http_{exc.code}"
    except Exception as exc:
        error_event = type(exc).__name__

    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)

    return {
        "concurrency": concurrency,
        "request": index,
        "http_status": http_status,
        "completed": completed,
        "error": error_event,
        "duration_ms": elapsed_ms,
        "first_token_ms": first_token_ms,
        "config_version": config_version,
        "tools": tool_names,
    }


def main():
    all_results = []

    print("NimbusDesk load test")
    print("API:", BASE_URL)
    print("Modes: concurrency 1, 4, 8")
    print("Total planned requests: 13")
    print()

    for concurrency in (1, 4, 8):
        prompts = PROMPTS[:concurrency]

        print(f"Starting concurrency={concurrency}")

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=concurrency
        ) as executor:
            futures = [
                executor.submit(request_chat, i + 1, prompt, concurrency)
                for i, prompt in enumerate(prompts)
            ]
            batch = [future.result() for future in futures]

        all_results.extend(batch)

        durations = [r["duration_ms"] for r in batch]
        successes = sum(
            r["http_status"] == 200 and r["completed"] and not r["error"]
            for r in batch
        )

        print(f"  Successful: {successes}/{len(batch)}")
        print(f"  p50: {percentile(durations, 0.50)} ms")
        print(f"  p95: {percentile(durations, 0.95)} ms")
        print(f"  Max: {max(durations):.1f} ms")
        print()

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir = Path("reports/load")
    output_dir.mkdir(parents=True, exist_ok=True)

    successful = sum(
        r["http_status"] == 200 and r["completed"] and not r["error"]
        for r in all_results
    )

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "base_url": BASE_URL,
        "total_requests": len(all_results),
        "successful": successful,
        "failed": len(all_results) - successful,
        "results": all_results,
    }

    json_path = output_dir / f"load-{timestamp}.json"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    lines = [
        "# NimbusDesk load test",
        "",
        f"- Generated UTC: {report['generated_at']}",
        f"- Requests: {len(all_results)}",
        f"- Successful: {successful}",
        f"- Failed: {len(all_results) - successful}",
        "",
        "| Concurrency | Requests | Successful | p50 (ms) | p95 (ms) |",
        "|---:|---:|---:|---:|---:|",
    ]

    for concurrency in (1, 4, 8):
        batch = [r for r in all_results if r["concurrency"] == concurrency]
        durations = [r["duration_ms"] for r in batch]
        ok = sum(
            r["http_status"] == 200 and r["completed"] and not r["error"]
            for r in batch
        )
        lines.append(
            f"| {concurrency} | {len(batch)} | {ok} "
            f"| {percentile(durations, 0.50)} "
            f"| {percentile(durations, 0.95)} |"
        )

    lines.extend(["", "## Individual requests", ""])
    for item in all_results:
        lines.append(
            f"- Concurrency {item['concurrency']}, request {item['request']}: "
            f"HTTP {item['http_status']}, completed={item['completed']}, "
            f"{item['duration_ms']} ms, error={item['error']}"
        )

    md_path = output_dir / f"load-{timestamp}.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("========== FINAL ==========")
    print(f"Successful: {successful}/{len(all_results)}")
    print("JSON:", json_path)
    print("Markdown:", md_path)


if __name__ == "__main__":
    main()
