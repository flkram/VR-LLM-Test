"""Pytest fixtures for the VR Agents backend test suite.

The suite runs in two modes:

* **mocked (default)**: Bedrock and Nova Sonic clients are replaced with
  fakes so tests run without AWS credentials and without network access.
  This is what CI and pre-deploy gates run.
* **live**: pass ``--live-base-url <url>`` on the pytest command line to
  hit a real backend (local FastAPI or an ECS deployment). Tests marked
  ``@pytest.mark.live`` use the live URL; the rest skip themselves under
  this mode so the same file stays useful in both contexts.

Latency logs are redirected to a per-test temp dir so the production
``data/latency_logs/`` directory is never touched by tests.
"""
from __future__ import annotations

import io
import os
import struct
import wave
from pathlib import Path
from typing import Iterable, Optional

import pytest

# Force a deterministic environment before app modules import settings.
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("DEFAULT_CHAT_MODEL", "nova-micro")
os.environ.setdefault("BEDROCK_NOVA_MICRO_MODEL_ID", "amazon.nova-micro-v1:0")
os.environ.setdefault(
    "BEDROCK_CLAUDE_SONNET_MODEL_ID",
    "anthropic.claude-sonnet-4-5-20250929-v1:0",
)
os.environ.setdefault("BEDROCK_NOVA_SONIC_MODEL_ID", "amazon.nova-sonic-v1:0")
os.environ.setdefault("DEPLOYMENT_LABEL", "test")
os.environ.setdefault("LATENCY_LOG_ENABLED", "false")


def pytest_addoption(parser):
    parser.addoption(
        "--live-base-url",
        action="store",
        default=None,
        help="If set, run @pytest.mark.live tests against this backend URL.",
    )


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "live: requires --live-base-url; hits a real FastAPI deployment.",
    )


@pytest.fixture(scope="session")
def live_base_url(request):
    return request.config.getoption("--live-base-url")


@pytest.fixture(autouse=True)
def _temp_latency_dir(tmp_path):
    """Make sure no test ever appends to the real latency log dir.

    ``Settings`` is a frozen dataclass, so we have to bypass ``__setattr__``
    to override fields. The originals are restored on teardown.
    """
    from app import config as app_config

    new_dir = tmp_path / "latency_logs"
    new_dir.mkdir(parents=True, exist_ok=True)

    settings = app_config.SETTINGS
    saved = (settings.latency_log_dir, settings.latency_log_enabled)
    object.__setattr__(settings, "latency_log_dir", new_dir)
    object.__setattr__(settings, "latency_log_enabled", True)
    try:
        yield new_dir
    finally:
        object.__setattr__(settings, "latency_log_dir", saved[0])
        object.__setattr__(settings, "latency_log_enabled", saved[1])


# ---------------------------------------------------------------------------
# Fake Bedrock clients
# ---------------------------------------------------------------------------


class FakeBedrockChatClient:
    """Stand-in for boto3 bedrock-runtime that records every Converse call."""

    def __init__(self, reply_text: str = "Hello there.", *, fail: Optional[Exception] = None):
        self.reply_text = reply_text
        self.fail = fail
        self.calls: list[dict] = []

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail is not None:
            raise self.fail
        return {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [{"text": self.reply_text}],
                }
            },
            "usage": {
                "inputTokens": 12,
                "outputTokens": 7,
                "totalTokens": 19,
            },
            "stopReason": "end_turn",
        }


class FakeBidirectionalStream:
    """Stand-in for the bidirectional Nova Sonic stream."""

    def __init__(
        self,
        *,
        reply_pcm: bytes,
        transcript: str,
        user_transcript: str,
    ):
        self.reply_pcm = reply_pcm
        self.transcript = transcript
        self.user_transcript = user_transcript
        self.requests_seen: list[dict] = []

    def __call__(self, *, modelId: str, body: Iterable[dict]):
        # Drain the request iterator so the test can assert on the events.
        for event in body:
            self.requests_seen.append(event)
        return {"body": list(self._response_events())}

    def _response_events(self):
        import base64
        import json

        if self.user_transcript:
            yield {
                "chunk": {
                    "bytes": json.dumps(
                        {
                            "event": {
                                "textOutput": {
                                    "role": "USER",
                                    "content": self.user_transcript,
                                }
                            }
                        }
                    ).encode("utf-8")
                }
            }
        if self.transcript:
            yield {
                "chunk": {
                    "bytes": json.dumps(
                        {
                            "event": {
                                "textOutput": {
                                    "role": "ASSISTANT",
                                    "content": self.transcript,
                                }
                            }
                        }
                    ).encode("utf-8")
                }
            }
        # Stream the reply PCM in two chunks to exercise the concatenation path.
        midpoint = len(self.reply_pcm) // 2
        for chunk in (self.reply_pcm[:midpoint], self.reply_pcm[midpoint:]):
            if not chunk:
                continue
            yield {
                "chunk": {
                    "bytes": json.dumps(
                        {
                            "event": {
                                "audioOutput": {
                                    "content": base64.b64encode(chunk).decode("ascii"),
                                }
                            }
                        }
                    ).encode("utf-8")
                }
            }


class FakeSonicClient:
    """Wraps a FakeBidirectionalStream into a boto3-shaped client."""

    def __init__(self, stream: FakeBidirectionalStream):
        self._stream = stream

    def invoke_model_with_bidirectional_stream(self, *, modelId: str, body):
        return self._stream(modelId=modelId, body=body)


# ---------------------------------------------------------------------------
# Test client + service patching
# ---------------------------------------------------------------------------


def _make_wav(*, sample_rate: int = 16000, duration_s: float = 0.5) -> bytes:
    n_samples = int(sample_rate * duration_s)
    pcm = struct.pack("<%dh" % n_samples, *([0] * n_samples))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm)
    return buf.getvalue()


@pytest.fixture
def sample_wav() -> bytes:
    return _make_wav()


@pytest.fixture
def fake_bedrock(monkeypatch):
    """Patch the chat-bedrock client with a recording fake."""
    from app.services import bedrock as bedrock_mod

    fake = FakeBedrockChatClient(reply_text="OK from fake bedrock.")
    monkeypatch.setattr(bedrock_mod, "_CLIENT", fake, raising=False)
    monkeypatch.setattr(bedrock_mod, "_client", lambda: fake)
    return fake


@pytest.fixture
def fake_sonic(monkeypatch):
    from app.services import nova_sonic as sonic_mod

    reply_pcm = b"\x00\x01" * 800   # 1.6 KB of fake PCM
    stream = FakeBidirectionalStream(
        reply_pcm=reply_pcm,
        transcript="Hi from Sonic.",
        user_transcript="Hello agent.",
    )
    fake = FakeSonicClient(stream)
    monkeypatch.setattr(sonic_mod, "_CLIENT", fake, raising=False)
    monkeypatch.setattr(sonic_mod, "_client", lambda: fake)
    return stream


@pytest.fixture
def client(fake_bedrock, fake_sonic):
    """FastAPI TestClient with both Bedrock paths mocked."""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client
