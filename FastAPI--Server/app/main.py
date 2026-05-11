"""FastAPI application entry-point.

Exposes the endpoints used by the Godot/Meta Quest client. The backend now
talks only to AWS Bedrock - all Polly/Transcribe glue has been retired and
the previously-multi-stage ``/converse`` route now uses Nova Sonic
speech-to-speech directly.

* ``GET  /health``                  - liveness probe + config echo.
* ``POST /api/v1/chat``              - text-in / text-out via Bedrock
                                       (Nova Micro or Claude Sonnet 4.5).
* ``POST /api/v1/converse``          - audio-in / audio-out via Nova Sonic.
* ``GET  /api/v1/latency/summary``   - aggregated per-deployment latency.
"""
from __future__ import annotations

import asyncio
import json
from typing import Dict, List

from fastapi import FastAPI, File, Form, HTTPException, Response, UploadFile

MAX_CONVERSE_AUDIO_BYTES = 5 * 1024 * 1024  # 5 MB — well above a 12s 16 kHz mono PCM upload.

from .config import (
    ALLOWED_DEPLOYMENT_LABELS,
    ALLOWED_LATENCY_MODEL_ALIASES,
    SETTINGS,
    UnsupportedModelError,
    resolve_chat_model_id,
)
from .latency import LatencyTrace, new_trace, write_trace
from .schemas import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    LatencySummary,
)
from .services.bedrock import BedrockError, converse as bedrock_converse
from .services.nova_sonic import NovaSonicError, converse_audio

app = FastAPI(
    title="VR Agents Backend",
    version="2.0.0",
    description=(
        "Bridge between a Godot/Meta Quest VR client and AWS Bedrock "
        "(Nova Micro, Claude Sonnet 4.5, Nova Sonic S2S). Deployable to "
        "ECS Fargate or run locally and reached via adb reverse."
    ),
)


def _system_message() -> Dict[str, str]:
    return {"role": "system", "content": SETTINGS.system_prompt}


def _trace_to_latency_dict(trace: LatencyTrace) -> Dict[str, float]:
    out: Dict[str, float] = {"total_ms": round(trace.total_ms, 2)}
    for stage in trace.stages:
        out[f"{stage.name}_ms"] = round(stage.duration_ms, 2)
    return out


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        deployment_label=SETTINGS.deployment_label,
        aws_region=SETTINGS.aws_region,
        default_chat_model=SETTINGS.default_chat_model,
        nova_micro_model_id=SETTINGS.nova_micro_model_id,
        claude_sonnet_model_id=SETTINGS.claude_sonnet_model_id,
        nova_sonic_model_id=SETTINGS.nova_sonic_model_id,
    )


@app.post("/api/v1/chat", response_model=ChatResponse)
def chat(payload: ChatRequest, response: Response) -> ChatResponse:
    if not payload.messages:
        raise HTTPException(status_code=400, detail="messages must not be empty")

    try:
        alias, model_id = resolve_chat_model_id(payload.model)
    except UnsupportedModelError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    trace = new_trace("chat")
    messages = [m.model_dump() for m in payload.messages]
    if not any(m["role"] == "system" for m in messages):
        messages.insert(0, _system_message())

    try:
        with trace.stage(
            "bedrock",
            model_alias=alias,
            model_id=model_id,
            max_tokens=payload.max_tokens or SETTINGS.chat_max_tokens,
        ):
            reply = bedrock_converse(
                messages=messages,
                model=payload.model,
                temperature=payload.temperature,
                max_tokens=payload.max_tokens,
            )
    except BedrockError as exc:
        trace.add_metadata(error=str(exc), model_alias=alias)
        trace.finalize()
        write_trace(trace)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    trace.add_metadata(
        model_alias=reply.model_alias,
        model_id=reply.model_id,
        usage=reply.usage(),
        stop_reason=reply.stop_reason,
    )
    trace.finalize()
    write_trace(trace)

    for k, v in trace.to_response_headers().items():
        response.headers[k] = v
    response.headers["X-Reply-Model"] = reply.model_id
    response.headers["X-Reply-Model-Alias"] = reply.model_alias

    return ChatResponse(
        reply=reply.text,
        model=reply.model_id,
        model_alias=reply.model_alias,
        session_id=payload.session_id,
        usage=reply.usage(),
        request_id=trace.request_id,
        latency_ms=_trace_to_latency_dict(trace),
    )


@app.post("/api/v1/converse")
async def converse_voice(
    audio: UploadFile = File(..., description="16-bit PCM WAV from the VR client."),
    media_format: str = Form(default="wav"),
    session_id: str = Form(default=""),
) -> Response:
    """Audio-in / audio-out turn through Nova Sonic speech-to-speech.

    Unlike the previous implementation, no separate STT or TTS hop runs on
    the server - the client uploads the user's WAV, the request is forwarded
    to Bedrock Nova Sonic, and the synthesized audio reply streams back.
    """
    audio_bytes = await audio.read(MAX_CONVERSE_AUDIO_BYTES + 1)
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="audio file was empty.")
    if len(audio_bytes) > MAX_CONVERSE_AUDIO_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"audio upload exceeds {MAX_CONVERSE_AUDIO_BYTES} byte limit.",
        )

    trace = new_trace("converse")
    trace.add_metadata(
        media_format=media_format,
        audio_bytes=len(audio_bytes),
        session_id=session_id or None,
        model_alias="nova-sonic",
    )

    try:
        with trace.stage(
            "nova_sonic",
            model_alias="nova-sonic",
            model_id=SETTINGS.nova_sonic_model_id,
            audio_bytes=len(audio_bytes),
        ) as stage:
            reply = await asyncio.to_thread(
                converse_audio, audio_bytes, media_format=media_format
            )
            stage.metadata["audio_out_bytes"] = len(reply.audio)
            stage.metadata["transcript_chars"] = len(reply.transcript)
    except NovaSonicError as exc:
        trace.add_metadata(error=str(exc))
        trace.finalize()
        write_trace(trace)
        raise HTTPException(status_code=502, detail=f"Nova Sonic failed: {exc}") from exc

    trace.add_metadata(
        transcript=reply.transcript,
        user_transcript=reply.user_transcript,
        model_id=reply.model_id,
    )
    trace.finalize()
    write_trace(trace)

    headers = {
        "X-Reply-Text": reply.transcript[:512],
        "X-User-Transcript": reply.user_transcript[:512],
        "X-Reply-Model": reply.model_id,
        "X-Reply-Model-Alias": reply.model_alias,
        "X-Audio-Sample-Rate": str(reply.sample_rate_hz),
        **trace.to_response_headers(),
    }
    return Response(content=reply.audio, media_type=reply.media_type, headers=headers)


@app.get("/api/v1/latency/summary", response_model=LatencySummary)
def latency_summary(deployment: str = "", model: str = "") -> LatencySummary:
    """Summarize the latency log for a (deployment, model) pair.

    With no args, summarizes the current deployment's combined log. With
    ``deployment=ecs&model=nova-micro`` it reads ``ecs-nova-micro.jsonl``.
    """
    label = (deployment or SETTINGS.deployment_label).strip().lower()
    alias = (model or "").strip().lower()
    allowed_labels = ALLOWED_DEPLOYMENT_LABELS | {SETTINGS.deployment_label.lower()}
    if label not in allowed_labels:
        raise HTTPException(
            status_code=400,
            detail=f"unknown deployment {label!r}; expected one of: "
            + ", ".join(sorted(allowed_labels)),
        )
    if alias and alias not in ALLOWED_LATENCY_MODEL_ALIASES:
        raise HTTPException(
            status_code=400,
            detail=f"unknown model alias {alias!r}; expected one of: "
            + ", ".join(sorted(ALLOWED_LATENCY_MODEL_ALIASES)),
        )

    log_dir = SETTINGS.latency_log_dir
    log_name = f"{label}-{alias}.jsonl" if alias else f"{label}.jsonl"
    log_file = log_dir / log_name
    summary_label = f"{label}-{alias}" if alias else label

    if not log_file.exists():
        return LatencySummary(
            deployment_label=summary_label,
            samples=0,
            average_ms=0.0,
            p50_ms=0.0,
            p95_ms=0.0,
            stages={},
        )

    totals: List[float] = []
    stage_buckets: Dict[str, List[float]] = {}

    with log_file.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            total = float(entry.get("total_ms", 0.0) or 0.0)
            if total > 0:
                totals.append(total)
            for stage in entry.get("stages", []):
                name = str(stage.get("name", "")).strip()
                if not name:
                    continue
                stage_buckets.setdefault(name, []).append(
                    float(stage.get("duration_ms", 0.0) or 0.0)
                )

    if not totals:
        return LatencySummary(
            deployment_label=summary_label,
            samples=0,
            average_ms=0.0,
            p50_ms=0.0,
            p95_ms=0.0,
            stages={},
        )

    def percentile(values: List[float], p: float) -> float:
        if not values:
            return 0.0
        index = max(0, min(len(values) - 1, int(round((p / 100.0) * (len(values) - 1)))))
        return values[index]

    totals_sorted = sorted(totals)
    stages_summary: Dict[str, Dict[str, float]] = {}
    for name, values in stage_buckets.items():
        sorted_values = sorted(values)
        stages_summary[name] = {
            "samples": float(len(sorted_values)),
            "average_ms": round(sum(sorted_values) / len(sorted_values), 2),
            "p50_ms": round(percentile(sorted_values, 50), 2),
            "p95_ms": round(percentile(sorted_values, 95), 2),
        }

    return LatencySummary(
        deployment_label=summary_label,
        samples=len(totals_sorted),
        average_ms=round(sum(totals_sorted) / len(totals_sorted), 2),
        p50_ms=round(percentile(totals_sorted, 50), 2),
        p95_ms=round(percentile(totals_sorted, 95), 2),
        stages=stages_summary,
    )
