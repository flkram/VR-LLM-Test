"""Smoke-test every endpoint exposed by the VR Agents backend.

Used in two ways:

1. **Manually**: ``python scripts/test_endpoints.py --base-url <url>`` to
   verify a freshly deployed ECS service or a local backend reached via
   ``adb reverse``.
2. **From CI / pre-deploy**: exits non-zero on the first failed check so it
   can gate a rollout.

The probes are deliberately lightweight - the chat probe only requests a
few tokens and the converse probe is opt-in (``--audio sample.wav``) since
Nova Sonic is metered. ``--skip-converse`` lets you smoke-test the chat
path without exercising audio.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

import httpx


@dataclass
class CheckResult:
    name: str
    ok: bool
    latency_ms: float
    detail: str


def _fmt(result: CheckResult) -> str:
    flag = "PASS" if result.ok else "FAIL"
    return f"[{flag}] {result.name:<28} {result.latency_ms:>7.1f} ms  {result.detail}"


def _check_health(client: httpx.Client) -> CheckResult:
    started = time.perf_counter()
    try:
        resp = client.get("/health")
    except httpx.HTTPError as exc:
        return CheckResult("GET /health", False, 0.0, f"{type(exc).__name__}: {exc}")
    duration = (time.perf_counter() - started) * 1000.0

    if resp.status_code != 200:
        return CheckResult("GET /health", False, duration, f"status={resp.status_code}")

    try:
        data = resp.json()
    except ValueError:
        return CheckResult("GET /health", False, duration, "non-json body")

    required = {"status", "deployment_label", "default_chat_model", "nova_sonic_model_id"}
    missing = required - set(data)
    if missing:
        return CheckResult("GET /health", False, duration, f"missing keys: {sorted(missing)}")

    return CheckResult(
        "GET /health",
        True,
        duration,
        f"deployment={data['deployment_label']} default={data['default_chat_model']}",
    )


def _check_chat(client: httpx.Client, model: Optional[str]) -> CheckResult:
    payload = {
        "messages": [{"role": "user", "content": "Reply with the single word OK."}],
        "max_tokens": 16,
    }
    if model:
        payload["model"] = model
    label = f"POST /api/v1/chat ({model or 'default'})"

    started = time.perf_counter()
    try:
        resp = client.post("/api/v1/chat", json=payload)
    except httpx.HTTPError as exc:
        return CheckResult(label, False, 0.0, f"{type(exc).__name__}: {exc}")
    duration = (time.perf_counter() - started) * 1000.0

    if resp.status_code != 200:
        body = resp.text[:200]
        return CheckResult(label, False, duration, f"status={resp.status_code} body={body}")

    try:
        data = resp.json()
    except ValueError:
        return CheckResult(label, False, duration, "non-json body")

    reply = (data.get("reply") or "").strip()
    if not reply:
        return CheckResult(label, False, duration, "empty reply")

    return CheckResult(
        label,
        True,
        duration,
        f"alias={data.get('model_alias')} reply={reply[:48]!r}",
    )


def _check_converse(client: httpx.Client, audio_path: Path) -> CheckResult:
    label = "POST /api/v1/converse (nova-sonic)"
    if not audio_path.exists():
        return CheckResult(label, False, 0.0, f"audio file not found: {audio_path}")

    audio_bytes = audio_path.read_bytes()
    files = {"audio": (audio_path.name, audio_bytes, "audio/wav")}
    data = {"media_format": "wav", "session_id": "smoke-test"}

    started = time.perf_counter()
    try:
        resp = client.post("/api/v1/converse", files=files, data=data)
    except httpx.HTTPError as exc:
        return CheckResult(label, False, 0.0, f"{type(exc).__name__}: {exc}")
    duration = (time.perf_counter() - started) * 1000.0

    if resp.status_code != 200:
        return CheckResult(label, False, duration, f"status={resp.status_code} body={resp.text[:160]}")

    if len(resp.content) < 64:
        return CheckResult(label, False, duration, f"audio response too small ({len(resp.content)} B)")

    return CheckResult(
        label,
        True,
        duration,
        f"audio_bytes={len(resp.content)} reply={resp.headers.get('X-Reply-Text','')[:48]!r}",
    )


def _check_latency_summary(client: httpx.Client) -> CheckResult:
    started = time.perf_counter()
    try:
        resp = client.get("/api/v1/latency/summary")
    except httpx.HTTPError as exc:
        return CheckResult("GET /latency/summary", False, 0.0, f"{type(exc).__name__}: {exc}")
    duration = (time.perf_counter() - started) * 1000.0

    if resp.status_code != 200:
        return CheckResult("GET /latency/summary", False, duration, f"status={resp.status_code}")

    try:
        data = resp.json()
    except ValueError:
        return CheckResult("GET /latency/summary", False, duration, "non-json body")

    return CheckResult(
        "GET /latency/summary",
        True,
        duration,
        f"samples={data.get('samples')} avg={data.get('average_ms')}ms",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000",
                        help="Base URL of the FastAPI service.")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--skip-chat", action="store_true",
                        help="Skip the /chat probes (default runs all chat models).")
    parser.add_argument("--chat-models", default="nova-micro,claude-sonnet-4.5",
                        help="Comma-separated chat aliases to probe.")
    parser.add_argument("--audio",
                        help="Path to a 16-bit PCM WAV (16 kHz mono) to use for /converse. "
                             "When omitted, the converse probe is skipped.")
    parser.add_argument("--json", action="store_true",
                        help="Emit results as JSON instead of human-readable lines.")
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")
    results: List[CheckResult] = []
    with httpx.Client(base_url=base_url, timeout=args.timeout) as client:
        results.append(_check_health(client))

        if not args.skip_chat:
            for alias in [m.strip() for m in args.chat_models.split(",") if m.strip()]:
                results.append(_check_chat(client, alias))

        if args.audio:
            results.append(_check_converse(client, Path(args.audio)))

        results.append(_check_latency_summary(client))

    failures = [r for r in results if not r.ok]

    if args.json:
        print(json.dumps(
            [{"name": r.name, "ok": r.ok, "latency_ms": r.latency_ms, "detail": r.detail} for r in results],
            indent=2,
        ))
    else:
        print(f"Backend: {base_url}")
        print("-" * 78)
        for r in results:
            print(_fmt(r))
        print("-" * 78)
        print(f"{len(results) - len(failures)}/{len(results)} checks passed")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
