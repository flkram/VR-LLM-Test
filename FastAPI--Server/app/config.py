"""Centralized environment-driven configuration for the VR Agents backend.

The backend bridges the Godot/Meta Quest VR client and AWS Bedrock. All
non-Bedrock dependencies (Polly TTS, Transcribe STT, EC2-flavored deployment
labels) have been removed. The two latency targets are:

* ``ecs``   - FastAPI on AWS ECS Fargate.
* ``local`` - FastAPI on the developer laptop, reached from the Quest via
  ``adb reverse`` port-forwarding.

Three Bedrock models are supported, selected via the ``BEDROCK_*`` env vars:

* Amazon Nova Micro          - text-in / text-out (chat)
* Anthropic Claude Sonnet 4.5 - text-in / text-out (chat)
* Amazon Nova Sonic          - audio-in / audio-out (speech-to-speech)
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Tuple

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(dotenv_path=REPO_ROOT / ".env", override=False)


# Default Bedrock model IDs. These are overridable via env so the deployment
# environment can pin to a specific cross-region inference profile.
DEFAULT_NOVA_MICRO_ID = "amazon.nova-micro-v1:0"
DEFAULT_NOVA_SONIC_ID = "amazon.nova-sonic-v1:0"
DEFAULT_CLAUDE_SONNET_ID = "anthropic.claude-sonnet-4-5-20250929-v1:0"

CHAT_MODELS = ("nova-micro", "claude-sonnet-4.5")
S2S_MODELS = ("nova-sonic",)

ALLOWED_DEPLOYMENT_LABELS = frozenset({"local", "ecs"})
ALLOWED_LATENCY_MODEL_ALIASES = frozenset(CHAT_MODELS + S2S_MODELS)


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # AWS / Bedrock
    aws_region: str
    aws_profile: str
    bedrock_endpoint_url: str
    bedrock_timeout_seconds: float

    # Default chat model alias (one of CHAT_MODELS) and per-alias model ids.
    default_chat_model: str
    nova_micro_model_id: str
    claude_sonnet_model_id: str
    nova_sonic_model_id: str

    # Generation defaults applied when the request does not override them.
    chat_temperature: float
    chat_max_tokens: int

    # Nova Sonic audio I/O. The client streams 16-bit PCM in WAV containers.
    sonic_input_sample_rate_hz: int
    sonic_output_sample_rate_hz: int
    sonic_voice_id: str
    sonic_response_format: str  # 'wav' or 'pcm'

    # FastAPI server
    backend_host: str
    backend_port: int
    backend_reload: bool

    # Latency logging
    latency_log_dir: Path
    latency_log_enabled: bool
    deployment_label: str  # e.g. ecs, local

    # Agent persona
    system_prompt: str


def _resolve_chat_alias(raw: str) -> str:
    alias = (raw or "").strip().lower()
    if alias in CHAT_MODELS:
        return alias
    # Tolerate id-style values for convenience.
    if "claude" in alias and "sonnet" in alias:
        return "claude-sonnet-4.5"
    if "nova-micro" in alias or "nova_micro" in alias:
        return "nova-micro"
    return "nova-micro"


def load_settings() -> Settings:
    return Settings(
        aws_region=_env("AWS_REGION", "us-east-1"),
        aws_profile=_env("AWS_PROFILE"),
        bedrock_endpoint_url=_env("BEDROCK_ENDPOINT_URL"),
        bedrock_timeout_seconds=_env_float("BEDROCK_TIMEOUT_SECONDS", 20.0),
        default_chat_model=_resolve_chat_alias(_env("DEFAULT_CHAT_MODEL", "nova-micro")),
        nova_micro_model_id=_env("BEDROCK_NOVA_MICRO_MODEL_ID", DEFAULT_NOVA_MICRO_ID),
        claude_sonnet_model_id=_env("BEDROCK_CLAUDE_SONNET_MODEL_ID", DEFAULT_CLAUDE_SONNET_ID),
        nova_sonic_model_id=_env("BEDROCK_NOVA_SONIC_MODEL_ID", DEFAULT_NOVA_SONIC_ID),
        chat_temperature=_env_float("CHAT_TEMPERATURE", 0.7),
        chat_max_tokens=_env_int("CHAT_MAX_TOKENS", 160),
        sonic_input_sample_rate_hz=_env_int("SONIC_INPUT_SAMPLE_RATE_HZ", 16000),
        sonic_output_sample_rate_hz=_env_int("SONIC_OUTPUT_SAMPLE_RATE_HZ", 24000),
        sonic_voice_id=_env("SONIC_VOICE_ID", "matthew"),
        sonic_response_format=_env("SONIC_RESPONSE_FORMAT", "wav").lower(),
        backend_host=_env("BACKEND_HOST", "0.0.0.0"),
        backend_port=_env_int("BACKEND_PORT", 8000),
        backend_reload=_env_bool("BACKEND_RELOAD", False),
        latency_log_dir=Path(_env("LATENCY_LOG_DIR", str(REPO_ROOT / "data" / "latency_logs"))),
        latency_log_enabled=_env_bool("LATENCY_LOG_ENABLED", True),
        deployment_label=_env("DEPLOYMENT_LABEL", "local").lower(),
        system_prompt=_env(
            "AGENT_SYSTEM_PROMPT",
            (
                "You are an embodied AI agent inside a small VR room. Speak directly to the player "
                "in one or two short, natural sentences. Be helpful, spatially aware, and conversational."
            ),
        ),
    )


SETTINGS = load_settings()


class UnsupportedModelError(ValueError):
    """Raised when a request asks for a chat model the backend won't route."""


def resolve_chat_model_id(alias_or_id: str | None) -> Tuple[str, str]:
    """Resolve a user-facing chat model alias to (alias, bedrock_model_id).

    Falls back to ``SETTINGS.default_chat_model`` when the input is empty.
    Recognised chat aliases are ``nova-micro`` and ``claude-sonnet-4.5``
    (with ``claude-sonnet`` accepted as a shorthand). The audio-only
    ``nova-sonic`` alias is rejected here because ``/api/v1/chat`` is
    text-only; clients must use ``/api/v1/converse`` for Sonic. Unknown
    values that look like a Bedrock model id (contain a ``.``) are passed
    through verbatim so ad-hoc testing of new model ids stays possible.
    """
    raw = (alias_or_id or "").strip()
    alias = raw.lower() if raw else SETTINGS.default_chat_model

    if alias == "nova-micro":
        return alias, SETTINGS.nova_micro_model_id
    if alias in {"claude-sonnet-4.5", "claude-sonnet"}:
        return "claude-sonnet-4.5", SETTINGS.claude_sonnet_model_id
    if alias == "nova-sonic":
        raise UnsupportedModelError(
            "nova-sonic is audio-only; call POST /api/v1/converse with a WAV upload."
        )
    if "." in raw:
        # Looks like a fully-qualified Bedrock model id (e.g. an Anthropic
        # Haiku/Opus id sent by the Godot client, or a cross-region
        # inference profile). Guard against literal Sonic ids leaking
        # through, since the chat path uses Converse (not bidirectional).
        if "nova-sonic" in alias:
            raise UnsupportedModelError(
                "nova-sonic is audio-only; call POST /api/v1/converse with a WAV upload."
            )
        return raw, raw
    raise UnsupportedModelError(
        f"unknown chat model {raw!r}; expected one of: nova-micro, claude-sonnet-4.5, "
        "or a fully-qualified Bedrock model id."
    )
