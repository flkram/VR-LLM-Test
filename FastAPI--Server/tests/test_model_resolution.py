"""Unit tests for the alias -> Bedrock model id mapping."""
from __future__ import annotations

import pytest

from app.config import SETTINGS, UnsupportedModelError, resolve_chat_model_id


def test_default_alias_when_blank():
    alias, model_id = resolve_chat_model_id("")
    assert alias == SETTINGS.default_chat_model == "nova-micro"
    assert model_id == SETTINGS.nova_micro_model_id


def test_nova_micro_alias():
    alias, model_id = resolve_chat_model_id("nova-micro")
    assert alias == "nova-micro"
    assert model_id == SETTINGS.nova_micro_model_id


@pytest.mark.parametrize("alias_in", ["claude-sonnet-4.5", "claude-sonnet", "Claude-Sonnet"])
def test_claude_sonnet_alias_variants(alias_in):
    alias, model_id = resolve_chat_model_id(alias_in)
    assert alias == "claude-sonnet-4.5"
    assert model_id == SETTINGS.claude_sonnet_model_id


def test_nova_sonic_is_rejected_on_chat_path():
    with pytest.raises(UnsupportedModelError) as excinfo:
        resolve_chat_model_id("nova-sonic")
    assert "/api/v1/converse" in str(excinfo.value)


def test_unknown_alias_raises():
    with pytest.raises(UnsupportedModelError):
        resolve_chat_model_id("gpt-4")


@pytest.mark.parametrize(
    "raw",
    [
        "anthropic.claude-3-5-haiku-20241022-v1:0",
        "anthropic.claude-opus-4-5-20251101-v1:0",
        "us.anthropic.claude-sonnet-4-5-20250929-v1:0",  # cross-region inf profile
    ],
)
def test_literal_bedrock_id_passes_through(raw):
    alias, model_id = resolve_chat_model_id(raw)
    assert alias == raw
    assert model_id == raw


def test_literal_nova_sonic_id_is_still_rejected():
    with pytest.raises(UnsupportedModelError) as excinfo:
        resolve_chat_model_id("amazon.nova-sonic-v1:0")
    assert "/api/v1/converse" in str(excinfo.value)
