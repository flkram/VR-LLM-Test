"""Pydantic request/response models for the VR Agents API."""
from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant", "developer"]
    content: str = Field(min_length=1)


class ChatRequest(BaseModel):
    """Request body for ``POST /api/v1/chat``.

    ``model`` accepts either a friendly alias (``nova-micro`` /
    ``claude-sonnet-4.5``) or a literal Bedrock model id.
    """

    messages: List[ChatMessage] = Field(default_factory=list)
    model: Optional[str] = None
    temperature: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    max_tokens: Optional[int] = Field(default=None, ge=1, le=4096)
    session_id: Optional[str] = None


class ChatResponse(BaseModel):
    reply: str
    model: str
    model_alias: str
    session_id: Optional[str] = None
    usage: Dict[str, int]
    request_id: str
    latency_ms: Dict[str, float]


class HealthResponse(BaseModel):
    status: str
    deployment_label: str
    aws_region: str
    default_chat_model: str
    nova_micro_model_id: str
    claude_sonnet_model_id: str
    nova_sonic_model_id: str


class LatencySummary(BaseModel):
    deployment_label: str
    samples: int
    average_ms: float
    p50_ms: float
    p95_ms: float
    stages: Dict[str, Dict[str, float]]
