"""POST /api/v1/converse - Nova Sonic audio-in / audio-out turn."""
from __future__ import annotations

import io
import struct
import wave

import pytest


def test_converse_returns_wav_audio(client, sample_wav, fake_sonic):
    resp = client.post(
        "/api/v1/converse",
        files={"audio": ("prompt.wav", sample_wav, "audio/wav")},
        data={"media_format": "wav", "session_id": "smoke"},
    )
    assert resp.status_code == 200, resp.text

    # The body must be a real WAV: it has to round-trip through wave.open().
    with wave.open(io.BytesIO(resp.content), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 24000
        assert wav.getnframes() > 0

    assert resp.headers["Content-Type"].startswith("audio/wav")
    assert resp.headers["X-Reply-Model-Alias"] == "nova-sonic"
    assert resp.headers["X-Reply-Text"] == "Hi from Sonic."
    assert resp.headers["X-User-Transcript"] == "Hello agent."
    assert "X-Latency-Nova-Sonic-Ms" in resp.headers


def test_converse_rejects_empty_upload(client):
    resp = client.post(
        "/api/v1/converse",
        files={"audio": ("prompt.wav", b"", "audio/wav")},
        data={"media_format": "wav"},
    )
    assert resp.status_code == 400
    assert "audio file was empty" in resp.json()["detail"]


def test_converse_rejects_non_wav(client, fake_sonic):
    resp = client.post(
        "/api/v1/converse",
        files={"audio": ("prompt.mp3", b"\xff\xfb\x90", "audio/mpeg")},
        data={"media_format": "mp3"},
    )
    assert resp.status_code == 502
    assert "Nova Sonic" in resp.json()["detail"]


def test_converse_rejects_wrong_sample_rate(client, fake_sonic):
    n_samples = 4000  # 0.5s at 8kHz
    pcm = struct.pack("<%dh" % n_samples, *([0] * n_samples))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)  # not 16k
        wav.writeframes(pcm)

    resp = client.post(
        "/api/v1/converse",
        files={"audio": ("prompt.wav", buf.getvalue(), "audio/wav")},
        data={"media_format": "wav"},
    )
    assert resp.status_code == 502
    assert "16000 Hz" in resp.json()["detail"]


def test_converse_writes_latency_log_under_sonic_alias(client, sample_wav, _temp_latency_dir):
    resp = client.post(
        "/api/v1/converse",
        files={"audio": ("prompt.wav", sample_wav, "audio/wav")},
        data={"media_format": "wav"},
    )
    assert resp.status_code == 200
    files = sorted(p.name for p in _temp_latency_dir.glob("*.jsonl"))
    assert files == ["test-nova-sonic.jsonl"]


def test_converse_pushes_session_events_in_correct_order(client, sample_wav, fake_sonic):
    client.post(
        "/api/v1/converse",
        files={"audio": ("prompt.wav", sample_wav, "audio/wav")},
        data={"media_format": "wav"},
    )

    # Decode the recorded request events back into Python.
    import json
    decoded = []
    for ev in fake_sonic.requests_seen:
        payload = ev["chunk"]["bytes"]
        decoded.append(json.loads(payload.decode("utf-8")))

    # Sequence should start with sessionStart/promptStart and end with sessionEnd.
    assert "sessionStart" in decoded[0]["event"]
    assert "promptStart" in decoded[1]["event"]
    assert "sessionEnd" in decoded[-1]["event"]

    # An audioInput batch must appear between contentStart and contentEnd of user-audio.
    audio_inputs = [d for d in decoded if "audioInput" in d.get("event", {})]
    assert len(audio_inputs) >= 1, "expected at least one audioInput chunk"
