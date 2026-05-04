"""GET /health round-trip checks."""
from __future__ import annotations


def test_health_returns_config_summary(client):
    resp = client.get("/health")
    assert resp.status_code == 200

    body = resp.json()
    assert body["status"] == "ok"
    assert body["deployment_label"] == "test"
    assert body["default_chat_model"] == "nova-micro"
    assert body["nova_micro_model_id"].startswith("amazon.nova-micro")
    assert body["claude_sonnet_model_id"].startswith("anthropic.claude-sonnet-4-5")
    assert body["nova_sonic_model_id"].startswith("amazon.nova-sonic")
