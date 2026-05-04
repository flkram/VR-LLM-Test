"""Drive a live latency study against the running FastAPI backend.

For each (deployment, model) combination this script issues N requests and
appends each result as a JSONL row in
``data/latency_logs/<deployment>-<model>.jsonl``. The deployment label is
just a tag - the script does not pick the backend; you point it at the URL
of whichever backend you want to measure (ECS ALB or local via adb).

Examples:

    # Measure both chat models against the ECS deployment
    python scripts/run_latency.py \
        --base-url https://api.example.com \
        --deployment ecs \
        --models nova-micro,claude-sonnet-4.5 \
        --runs 50

    # Same models, locally via adb-reversed port
    python scripts/run_latency.py \
        --base-url http://127.0.0.1:8000 \
        --deployment local \
        --models nova-micro,claude-sonnet-4.5,nova-sonic \
        --audio data/sample.wav \
        --runs 50

The Nova Sonic probe requires ``--audio <wav>``. If it is omitted, the
script skips that model with a warning.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LOG_DIR = REPO_ROOT / "data" / "latency_logs"

PROMPTS = [
    "Greet me and tell me what you can see in this small VR room.",
    "Briefly describe a soothing place to relax inside this scene.",
    "What's a fun thing we could do together right now in VR?",
    "If I asked you to summarize my day, what would you ask first?",
    "Describe a nearby object as if you were tour-guiding me through it.",
    "Pick a number between 1 and 50 and say it casually.",
    "Tell me a one-line motivational thought for a developer.",
    "Suggest a creative coding side project I could prototype tonight.",
]


def _post_chat(
    client: httpx.Client,
    *,
    model: str,
    prompt: str,
) -> tuple[int, Dict[str, object]]:
    started = time.perf_counter()
    resp = client.post(
        "/api/v1/chat",
        json={
            "messages": [{"role": "user", "content": prompt}],
            "model": model,
            "max_tokens": 160,
        },
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    payload: Dict[str, object] = {"client_total_ms": round(elapsed_ms, 2)}
    if resp.status_code == 200:
        try:
            payload.update(resp.json())
        except ValueError:
            payload["error"] = "non-json"
    else:
        payload["error"] = f"status={resp.status_code} body={resp.text[:200]}"
    payload["headers"] = dict(resp.headers)
    return resp.status_code, payload


def _post_converse(
    client: httpx.Client,
    *,
    audio_bytes: bytes,
    audio_name: str,
) -> tuple[int, Dict[str, object]]:
    started = time.perf_counter()
    resp = client.post(
        "/api/v1/converse",
        files={"audio": (audio_name, audio_bytes, "audio/wav")},
        data={"media_format": "wav"},
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    payload: Dict[str, object] = {
        "client_total_ms": round(elapsed_ms, 2),
        "audio_response_bytes": len(resp.content),
    }
    if resp.status_code != 200:
        payload["error"] = f"status={resp.status_code} body={resp.text[:200]}"
    payload["headers"] = dict(resp.headers)
    return resp.status_code, payload


def _stage_from_headers(headers: Dict[str, str], stage: str) -> Optional[float]:
    key = f"x-latency-{stage.replace('_', '-')}-ms"
    raw = headers.get(key) or headers.get(key.title())
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _record_chat(
    deployment: str,
    model: str,
    headers: Dict[str, str],
    payload: Dict[str, object],
    log_path: Path,
) -> None:
    bedrock_ms = _stage_from_headers(headers, "bedrock") or 0.0
    total_ms = _stage_from_headers(headers, "total") or float(payload.get("client_total_ms", 0.0))
    request_id = headers.get("x-request-id") or headers.get("X-Request-Id") or ""
    entry = {
        "request_id": request_id,
        "endpoint": "chat",
        "deployment_label": deployment,
        "total_ms": round(total_ms, 2),
        "stages": [
            {"name": "bedrock", "duration_ms": round(bedrock_ms, 2),
             "metadata": {"model_alias": model}}
        ],
        "metadata": {
            "model_alias": model,
            "client_total_ms": payload.get("client_total_ms"),
            "usage": payload.get("usage"),
        },
        "timestamp": time.time(),
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, separators=(",", ":")) + "\n")


def _record_converse(
    deployment: str,
    headers: Dict[str, str],
    payload: Dict[str, object],
    log_path: Path,
) -> None:
    sonic_ms = _stage_from_headers(headers, "nova-sonic") or 0.0
    total_ms = _stage_from_headers(headers, "total") or float(payload.get("client_total_ms", 0.0))
    request_id = headers.get("x-request-id") or headers.get("X-Request-Id") or ""
    entry = {
        "request_id": request_id,
        "endpoint": "converse",
        "deployment_label": deployment,
        "total_ms": round(total_ms, 2),
        "stages": [
            {"name": "nova_sonic", "duration_ms": round(sonic_ms, 2),
             "metadata": {"model_alias": "nova-sonic"}}
        ],
        "metadata": {
            "model_alias": "nova-sonic",
            "client_total_ms": payload.get("client_total_ms"),
            "audio_response_bytes": payload.get("audio_response_bytes"),
        },
        "timestamp": time.time(),
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, separators=(",", ":")) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True,
                        help="Backend base URL (ECS ALB, or http://127.0.0.1:8000 for local).")
    parser.add_argument("--deployment", required=True, choices=("ecs", "local"),
                        help="Tag used in the JSONL filename and metadata.")
    parser.add_argument("--models", default="nova-micro,claude-sonnet-4.5,nova-sonic")
    parser.add_argument("--runs", type=int, default=20,
                        help="Requests per (deployment, model).")
    parser.add_argument("--audio", help="WAV file used for the nova-sonic probe.")
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR))
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    log_dir = Path(args.log_dir)
    audio_bytes: Optional[bytes] = None
    audio_name = ""
    if args.audio:
        audio_path = Path(args.audio)
        if not audio_path.exists():
            print(f"audio file not found: {audio_path}", file=sys.stderr)
            return 1
        audio_bytes = audio_path.read_bytes()
        audio_name = audio_path.name

    failures = 0
    base_url = args.base_url.rstrip("/")
    requested_models = [m.strip() for m in args.models.split(",") if m.strip()]

    with httpx.Client(base_url=base_url, timeout=args.timeout) as client:
        for model in requested_models:
            log_path = log_dir / f"{args.deployment}-{model}.jsonl"
            print(f">> {args.deployment} x {model}  ->  {log_path}")

            if model == "nova-sonic":
                if audio_bytes is None:
                    print("   skipped (no --audio provided).")
                    continue
                for i in range(args.runs):
                    status, payload = _post_converse(
                        client, audio_bytes=audio_bytes, audio_name=audio_name
                    )
                    if status != 200:
                        failures += 1
                        print(f"   [{i+1}/{args.runs}] FAIL  {payload.get('error','')[:120]}")
                        continue
                    _record_converse(args.deployment, payload["headers"], payload, log_path)
                    print(f"   [{i+1}/{args.runs}] {payload['client_total_ms']:>7.1f} ms")
                continue

            for i in range(args.runs):
                prompt = rng.choice(PROMPTS)
                status, payload = _post_chat(client, model=model, prompt=prompt)
                if status != 200:
                    failures += 1
                    print(f"   [{i+1}/{args.runs}] FAIL  {payload.get('error','')[:120]}")
                    continue
                _record_chat(args.deployment, model, payload["headers"], payload, log_path)
                print(f"   [{i+1}/{args.runs}] {payload['client_total_ms']:>7.1f} ms")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
