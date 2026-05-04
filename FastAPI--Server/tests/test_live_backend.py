"""Live tests against a real FastAPI deployment.

Run with:

    pytest tests/test_live_backend.py --live-base-url http://127.0.0.1:8000
    pytest tests/test_live_backend.py --live-base-url https://vr-agents.example.com

These tests are skipped when ``--live-base-url`` is not set, so the rest
of the suite can run offline in CI.
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.live


@pytest.fixture
def live_client(live_base_url):
    if not live_base_url:
        pytest.skip("--live-base-url not provided")
    import httpx

    with httpx.Client(base_url=live_base_url, timeout=60.0) as client:
        yield client


def test_live_health(live_client):
    resp = live_client.get("/health")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok"
    assert body["deployment_label"] in {"local", "ecs"}


@pytest.mark.parametrize("model", ["nova-micro", "claude-sonnet-4.5"])
def test_live_chat_round_trip(live_client, model):
    resp = live_client.post(
        "/api/v1/chat",
        json={
            "messages": [{"role": "user", "content": "Reply with the single word OK."}],
            "model": model,
            "max_tokens": 16,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["model_alias"] == model
    assert body["reply"].strip(), "reply must not be empty"
    assert "X-Latency-Total-Ms" in resp.headers
