"""Amazon Nova Sonic speech-to-speech client.

Nova Sonic is a real-time bidirectional model: the client streams 16-bit PCM
audio chunks in and the model streams 16-bit PCM audio (and incremental
transcripts) back. The VR backend exposes a synchronous endpoint, so this
module wraps the bidirectional stream as a single request/response: collect
all the input audio up-front, push it through the stream, and concatenate
the output audio chunks into a single response payload.

The streaming protocol is implemented against ``boto3``'s
``invoke_model_with_bidirectional_stream`` API. If the runtime SDK does not
expose that operation (older versions), the call falls back to a
``BedrockSonicError`` so the caller can surface a clear message instead of
silently breaking. The text path is kept off this module on purpose - if
the user picks Nova Sonic, the request must carry audio.
"""
from __future__ import annotations

import io
import json
import struct
import wave
from dataclasses import dataclass
from typing import Iterable, List, Optional

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from ..config import SETTINGS


class NovaSonicError(RuntimeError):
    """Raised for any Nova Sonic invocation failure."""


@dataclass
class SonicReply:
    audio: bytes  # 16-bit PCM mono in a WAV container (or raw PCM if requested)
    media_type: str
    sample_rate_hz: int
    transcript: str  # Best-effort transcript of the model's spoken reply.
    user_transcript: str  # Best-effort transcript of the user input audio.
    model_id: str
    model_alias: str


_CLIENT = None


def _client():
    global _CLIENT
    if _CLIENT is not None:
        return _CLIENT

    session_kwargs = {}
    if SETTINGS.aws_profile:
        session_kwargs["profile_name"] = SETTINGS.aws_profile
    session = boto3.Session(**session_kwargs) if session_kwargs else boto3.Session()

    boto_config = BotoConfig(
        region_name=SETTINGS.aws_region,
        retries={"max_attempts": 2, "mode": "standard"},
        read_timeout=SETTINGS.bedrock_timeout_seconds,
        connect_timeout=SETTINGS.bedrock_timeout_seconds,
    )
    kwargs = {"config": boto_config}
    if SETTINGS.bedrock_endpoint_url:
        kwargs["endpoint_url"] = SETTINGS.bedrock_endpoint_url
    _CLIENT = session.client("bedrock-runtime", **kwargs)
    return _CLIENT


def _decode_wav_to_pcm16(audio_bytes: bytes) -> tuple[bytes, int]:
    """Return (pcm16_mono_bytes, sample_rate). Accepts WAV input."""
    try:
        with wave.open(io.BytesIO(audio_bytes), "rb") as wav:
            channels = wav.getnchannels()
            sample_width = wav.getsampwidth()
            sample_rate = wav.getframerate()
            frames = wav.readframes(wav.getnframes())
    except wave.Error as exc:
        raise NovaSonicError(f"input audio is not a valid WAV file: {exc}") from exc

    if sample_width != 2:
        raise NovaSonicError("input WAV must be 16-bit PCM")
    if channels not in (1, 2):
        raise NovaSonicError("input WAV must be mono or stereo")

    if channels == 2:
        # Down-mix stereo -> mono by averaging interleaved samples.
        samples = struct.unpack("<%dh" % (len(frames) // 2), frames)
        mono = [
            int((samples[i] + samples[i + 1]) / 2)
            for i in range(0, len(samples), 2)
        ]
        frames = struct.pack("<%dh" % len(mono), *mono)
    return frames, sample_rate


def _wrap_pcm_in_wav(pcm: bytes, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm)
    return buf.getvalue()


def _chunk_pcm(pcm: bytes, chunk_ms: int, sample_rate: int) -> Iterable[bytes]:
    chunk_bytes = max(2, int(sample_rate * (chunk_ms / 1000.0)) * 2)
    chunk_bytes -= chunk_bytes % 2  # keep 16-bit boundaries
    for i in range(0, len(pcm), chunk_bytes):
        yield pcm[i : i + chunk_bytes]


def _build_session_events(
    pcm_chunks: Iterable[bytes],
    *,
    sample_rate_in: int,
    sample_rate_out: int,
    voice_id: str,
    system_prompt: str,
) -> Iterable[dict]:
    """Yield the bidirectional-stream event sequence Nova Sonic expects."""
    yield {
        "event": {
            "sessionStart": {
                "inferenceConfiguration": {
                    "maxTokens": SETTINGS.chat_max_tokens,
                    "temperature": SETTINGS.chat_temperature,
                    "topP": 0.9,
                }
            }
        }
    }
    yield {
        "event": {
            "promptStart": {
                "promptName": "vr-agent",
                "textOutputConfiguration": {"mediaType": "text/plain"},
                "audioOutputConfiguration": {
                    "mediaType": "audio/lpcm",
                    "sampleRateHertz": sample_rate_out,
                    "sampleSizeBits": 16,
                    "channelCount": 1,
                    "voiceId": voice_id,
                    "encoding": "base64",
                },
            }
        }
    }
    if system_prompt:
        yield {
            "event": {
                "contentStart": {
                    "promptName": "vr-agent",
                    "contentName": "system",
                    "type": "TEXT",
                    "role": "SYSTEM",
                    "interactive": False,
                }
            }
        }
        yield {
            "event": {
                "textInput": {
                    "promptName": "vr-agent",
                    "contentName": "system",
                    "content": system_prompt,
                }
            }
        }
        yield {
            "event": {
                "contentEnd": {"promptName": "vr-agent", "contentName": "system"}
            }
        }

    yield {
        "event": {
            "contentStart": {
                "promptName": "vr-agent",
                "contentName": "user-audio",
                "type": "AUDIO",
                "role": "USER",
                "interactive": True,
                "audioInputConfiguration": {
                    "mediaType": "audio/lpcm",
                    "sampleRateHertz": sample_rate_in,
                    "sampleSizeBits": 16,
                    "channelCount": 1,
                    "audioType": "SPEECH",
                    "encoding": "base64",
                },
            }
        }
    }
    import base64
    for chunk in pcm_chunks:
        if not chunk:
            continue
        yield {
            "event": {
                "audioInput": {
                    "promptName": "vr-agent",
                    "contentName": "user-audio",
                    "content": base64.b64encode(chunk).decode("ascii"),
                }
            }
        }
    yield {
        "event": {
            "contentEnd": {"promptName": "vr-agent", "contentName": "user-audio"}
        }
    }
    yield {"event": {"promptEnd": {"promptName": "vr-agent"}}}
    yield {"event": {"sessionEnd": {}}}


def converse_audio(
    audio_bytes: bytes,
    *,
    media_format: str = "wav",
    system_prompt: Optional[str] = None,
) -> SonicReply:
    """Run a one-shot audio-in / audio-out turn against Nova Sonic.

    The input must be a 16-bit PCM WAV. Returns the concatenated reply
    audio (WAV by default, raw PCM when ``SONIC_RESPONSE_FORMAT=pcm``)
    plus best-effort transcripts.
    """
    if media_format.lower() != "wav":
        raise NovaSonicError("Nova Sonic input must be 'wav'")
    if not audio_bytes:
        raise NovaSonicError("audio payload was empty")

    pcm, in_sample_rate = _decode_wav_to_pcm16(audio_bytes)
    expected_in = SETTINGS.sonic_input_sample_rate_hz
    if in_sample_rate != expected_in:
        raise NovaSonicError(
            f"input WAV must be {expected_in} Hz, got {in_sample_rate} Hz"
        )

    client = _client()
    if not hasattr(client, "invoke_model_with_bidirectional_stream"):
        raise NovaSonicError(
            "boto3 does not expose invoke_model_with_bidirectional_stream; "
            "upgrade boto3/botocore to a version that supports Nova Sonic."
        )

    out_sample_rate = SETTINGS.sonic_output_sample_rate_hz
    events = _build_session_events(
        _chunk_pcm(pcm, chunk_ms=200, sample_rate=in_sample_rate),
        sample_rate_in=in_sample_rate,
        sample_rate_out=out_sample_rate,
        voice_id=SETTINGS.sonic_voice_id,
        system_prompt=system_prompt or SETTINGS.system_prompt,
    )

    def _request_iter():
        for ev in events:
            yield {"chunk": {"bytes": json.dumps(ev).encode("utf-8")}}

    try:
        response = client.invoke_model_with_bidirectional_stream(
            modelId=SETTINGS.nova_sonic_model_id,
            body=_request_iter(),
        )
    except (ClientError, BotoCoreError) as exc:
        raise NovaSonicError(f"Nova Sonic stream failed: {exc}") from exc

    audio_chunks: List[bytes] = []
    transcript_parts: List[str] = []
    user_transcript_parts: List[str] = []

    import base64
    try:
        for event in response.get("body", []):
            chunk = event.get("chunk") if isinstance(event, dict) else None
            if not chunk:
                continue
            payload = json.loads(chunk["bytes"].decode("utf-8"))
            inner = payload.get("event", {}) if isinstance(payload, dict) else {}
            if "audioOutput" in inner:
                content = inner["audioOutput"].get("content") or ""
                if content:
                    audio_chunks.append(base64.b64decode(content))
            elif "textOutput" in inner:
                role = str(inner["textOutput"].get("role", "")).upper()
                content = inner["textOutput"].get("content") or ""
                if role == "ASSISTANT":
                    transcript_parts.append(content)
                elif role == "USER":
                    user_transcript_parts.append(content)
    except (BotoCoreError, ClientError, ValueError, KeyError) as exc:
        raise NovaSonicError(f"Nova Sonic stream parse error: {exc}") from exc

    pcm_out = b"".join(audio_chunks)
    if SETTINGS.sonic_response_format == "pcm":
        audio_payload = pcm_out
        media_type = "audio/L16"
    else:
        audio_payload = _wrap_pcm_in_wav(pcm_out, out_sample_rate)
        media_type = "audio/wav"

    return SonicReply(
        audio=audio_payload,
        media_type=media_type,
        sample_rate_hz=out_sample_rate,
        transcript="".join(transcript_parts).strip(),
        user_transcript="".join(user_transcript_parts).strip(),
        model_id=SETTINGS.nova_sonic_model_id,
        model_alias="nova-sonic",
    )
