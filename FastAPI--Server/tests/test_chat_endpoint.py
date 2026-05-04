"""POST /api/v1/chat - routing, response shape, and error paths."""
from __future__ import annotations

import pytest

from app.config import SETTINGS


def _msgs(text: str = "Say OK."):
    return [{"role": "user", "content": text}]


def test_chat_default_model_uses_nova_micro(client, fake_bedrock):
    resp = client.post("/api/v1/chat", json={"messages": _msgs(), "max_tokens": 16})
    assert resp.status_code == 200, resp.text

    body = resp.json()
    assert body["model_alias"] == "nova-micro"
    assert body["model"] == SETTINGS.nova_micro_model_id
    assert body["reply"] == "OK from fake bedrock."
    assert body["usage"]["total_tokens"] == 19

    assert len(fake_bedrock.calls) == 1
    call = fake_bedrock.calls[0]
    assert call["modelId"] == SETTINGS.nova_micro_model_id
    assert call["inferenceConfig"]["maxTokens"] == 16
    # The system prompt is auto-prepended for the agent persona.
    assert call.get("system"), "system block should be auto-injected"


def test_chat_routes_to_claude_when_alias_set(client, fake_bedrock):
    resp = client.post(
        "/api/v1/chat",
        json={"messages": _msgs(), "model": "claude-sonnet-4.5", "max_tokens": 32},
    )
    assert resp.status_code == 200, resp.text

    body = resp.json()
    assert body["model_alias"] == "claude-sonnet-4.5"
    assert body["model"] == SETTINGS.claude_sonnet_model_id
    assert fake_bedrock.calls[-1]["modelId"] == SETTINGS.claude_sonnet_model_id


@pytest.mark.parametrize(
    "literal_id",
    [
        "anthropic.claude-3-5-haiku-20241022-v1:0",
        "anthropic.claude-opus-4-5-20251101-v1:0",
    ],
)
def test_chat_passes_literal_bedrock_ids_through(client, fake_bedrock, literal_id):
    """The Godot frontend may send a literal Bedrock id (Haiku, Opus, etc.)
    rather than a friendly alias. Those should be forwarded verbatim so the
    user can pick any Bedrock chat model the account has access to."""
    resp = client.post(
        "/api/v1/chat",
        json={"messages": _msgs(), "model": literal_id, "max_tokens": 16},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["model"] == literal_id
    assert body["model_alias"] == literal_id
    assert fake_bedrock.calls[-1]["modelId"] == literal_id


@pytest.mark.parametrize("model", ["nova-sonic", "amazon.nova-sonic-v1:0"])
def test_chat_rejects_any_nova_sonic_request_with_400(client, fake_bedrock, model):
    resp = client.post("/api/v1/chat", json={"messages": _msgs(), "model": model})
    assert resp.status_code == 400
    assert "/api/v1/converse" in resp.json()["detail"]
    assert fake_bedrock.calls == []


def test_chat_rejects_unknown_alias_with_400(client, fake_bedrock):
    resp = client.post("/api/v1/chat", json={"messages": _msgs(), "model": "gpt-4"})
    assert resp.status_code == 400
    assert "unknown chat model" in resp.json()["detail"]
    assert fake_bedrock.calls == []


def test_chat_rejects_empty_messages(client, fake_bedrock):
    resp = client.post("/api/v1/chat", json={"messages": []})
    assert resp.status_code == 400
    assert fake_bedrock.calls == []


def test_chat_returns_latency_headers(client):
    resp = client.post("/api/v1/chat", json={"messages": _msgs()})
    assert resp.status_code == 200
    assert "X-Request-Id" in resp.headers
    assert "X-Latency-Total-Ms" in resp.headers
    assert "X-Latency-Bedrock-Ms" in resp.headers
    assert resp.headers["X-Latency-Deployment"] == "test"
    assert resp.headers["X-Reply-Model-Alias"] == "nova-micro"


def test_chat_writes_per_alias_latency_log(client, _temp_latency_dir):
    client.post("/api/v1/chat", json={"messages": _msgs(), "model": "nova-micro"})
    client.post("/api/v1/chat", json={"messages": _msgs(), "model": "claude-sonnet-4.5"})

    files = sorted(p.name for p in _temp_latency_dir.glob("*.jsonl"))
    assert files == ["test-claude-sonnet-4.5.jsonl", "test-nova-micro.jsonl"]


def test_chat_surfaces_bedrock_error_as_502(monkeypatch, client):
    """A BedrockError raised by the service must surface as HTTP 502 with
    the upstream message, not a generic 500."""
    from app import main as main_mod
    from app.services.bedrock import BedrockError

    def _boom(**_kwargs):
        raise BedrockError("upstream throttled")

    monkeypatch.setattr(main_mod, "bedrock_converse", _boom)

    resp = client.post("/api/v1/chat", json={"messages": _msgs()})
    assert resp.status_code == 502
    assert "upstream throttled" in resp.json()["detail"]
