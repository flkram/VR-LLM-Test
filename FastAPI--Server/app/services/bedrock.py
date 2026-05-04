"""Bedrock chat client for text-only models (Nova Micro, Claude Sonnet 4.5).

Uses the model-agnostic Bedrock ``Converse`` API so the same code path works
for both Amazon Nova and Anthropic Claude. Authentication uses the standard
boto3 credential chain (env vars, shared credentials, or the IAM role
attached to the ECS task).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from ..config import SETTINGS, resolve_chat_model_id


class BedrockError(RuntimeError):
    """Raised for any Bedrock invocation failure."""


@dataclass
class ChatReply:
    text: str
    model_id: str
    model_alias: str
    input_tokens: int
    output_tokens: int
    stop_reason: str

    def usage(self) -> Dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.input_tokens + self.output_tokens,
        }


_CLIENT = None


def _client():
    global _CLIENT
    if _CLIENT is not None:
        return _CLIENT

    session_kwargs: Dict[str, str] = {}
    if SETTINGS.aws_profile:
        session_kwargs["profile_name"] = SETTINGS.aws_profile
    session = boto3.Session(**session_kwargs) if session_kwargs else boto3.Session()

    boto_config = BotoConfig(
        region_name=SETTINGS.aws_region,
        retries={"max_attempts": 3, "mode": "standard"},
        read_timeout=SETTINGS.bedrock_timeout_seconds,
        connect_timeout=SETTINGS.bedrock_timeout_seconds,
    )
    client_kwargs: Dict[str, str] = {"config": boto_config}
    if SETTINGS.bedrock_endpoint_url:
        client_kwargs["endpoint_url"] = SETTINGS.bedrock_endpoint_url

    _CLIENT = session.client("bedrock-runtime", **client_kwargs)
    return _CLIENT


def _split_messages(
    messages: List[Dict[str, str]],
) -> tuple[List[Dict[str, str]], List[Dict[str, object]]]:
    """Bedrock Converse expects ``system`` separately and the rest as messages."""
    system_blocks: List[Dict[str, str]] = []
    converse_messages: List[Dict[str, object]] = []
    for m in messages:
        role = m.get("role", "user")
        content = m.get("content", "")
        if role == "system":
            system_blocks.append({"text": content})
        else:
            mapped_role = "assistant" if role == "assistant" else "user"
            converse_messages.append(
                {"role": mapped_role, "content": [{"text": content}]}
            )
    return system_blocks, converse_messages


def converse(
    messages: List[Dict[str, str]],
    *,
    model: Optional[str] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
) -> ChatReply:
    """Send a chat request to Bedrock and return the reply.

    ``model`` accepts a friendly alias (``nova-micro`` /
    ``claude-sonnet-4.5``) or a literal Bedrock model id. ``None`` uses
    ``SETTINGS.default_chat_model``. ``resolve_chat_model_id`` raises
    ``UnsupportedModelError`` for unknown aliases - that propagates so
    the FastAPI layer can return a 400.
    """
    alias, model_id = resolve_chat_model_id(model)

    if not messages:
        raise BedrockError("messages must not be empty")

    system_blocks, converse_messages = _split_messages(messages)
    if not converse_messages:
        raise BedrockError("messages must contain at least one user/assistant turn")

    inference_config: Dict[str, object] = {
        "maxTokens": int(max_tokens or SETTINGS.chat_max_tokens),
        "temperature": float(
            temperature if temperature is not None else SETTINGS.chat_temperature
        ),
    }

    request: Dict[str, object] = {
        "modelId": model_id,
        "messages": converse_messages,
        "inferenceConfig": inference_config,
    }
    if system_blocks:
        request["system"] = system_blocks

    try:
        response = _client().converse(**request)
    except (ClientError, BotoCoreError) as exc:
        raise BedrockError(f"Bedrock Converse failed: {exc}") from exc

    output = response.get("output", {})
    message = output.get("message", {}) if isinstance(output, dict) else {}
    parts = message.get("content", []) if isinstance(message, dict) else []

    text_chunks: List[str] = []
    for part in parts:
        if isinstance(part, dict) and "text" in part:
            text_chunks.append(str(part["text"]))
    text = "".join(text_chunks).strip()

    usage = response.get("usage", {}) if isinstance(response, dict) else {}
    input_tokens = int(usage.get("inputTokens") or 0)
    output_tokens = int(usage.get("outputTokens") or 0)
    stop_reason = str(response.get("stopReason") or "")

    return ChatReply(
        text=text,
        model_id=model_id,
        model_alias=alias,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        stop_reason=stop_reason,
    )
