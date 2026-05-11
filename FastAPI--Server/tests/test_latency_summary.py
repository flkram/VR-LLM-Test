"""GET /api/v1/latency/summary - aggregation across the JSONL logs."""
from __future__ import annotations

import json


def _msgs(text: str = "Hi"):
    return [{"role": "user", "content": text}]


def test_latency_summary_returns_zero_when_no_log_exists(client):
    resp = client.get("/api/v1/latency/summary?deployment=test&model=nova-micro")
    assert resp.status_code == 200
    body = resp.json()
    assert body["samples"] == 0
    assert body["average_ms"] == 0.0
    assert body["stages"] == {}


def test_latency_summary_aggregates_after_chat_calls(client):
    for _ in range(3):
        resp = client.post("/api/v1/chat", json={"messages": _msgs(), "model": "nova-micro"})
        assert resp.status_code == 200

    resp = client.get("/api/v1/latency/summary?deployment=test&model=nova-micro")
    assert resp.status_code == 200

    body = resp.json()
    assert body["samples"] == 3
    assert body["average_ms"] > 0.0
    assert "bedrock" in body["stages"]
    assert body["stages"]["bedrock"]["samples"] == 3.0


def test_latency_summary_rejects_path_traversal(client):
    resp = client.get("/api/v1/latency/summary?deployment=../../etc&model=passwd")
    assert resp.status_code == 400
    resp = client.get("/api/v1/latency/summary?deployment=test&model=../etc")
    assert resp.status_code == 400


def test_latency_summary_isolates_models(client):
    client.post("/api/v1/chat", json={"messages": _msgs(), "model": "nova-micro"})
    client.post("/api/v1/chat", json={"messages": _msgs(), "model": "claude-sonnet-4.5"})

    micro = client.get("/api/v1/latency/summary?deployment=test&model=nova-micro").json()
    sonnet = client.get(
        "/api/v1/latency/summary?deployment=test&model=claude-sonnet-4.5"
    ).json()

    assert micro["samples"] == 1
    assert sonnet["samples"] == 1
    assert micro["deployment_label"] == "test-nova-micro"
    assert sonnet["deployment_label"] == "test-claude-sonnet-4.5"
