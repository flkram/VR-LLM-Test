"""Per-request latency tracking.

Each request opens a :class:`LatencyTrace` and records elapsed wall-clock
time for each pipeline stage (``bedrock`` for chat, ``nova_sonic`` for
speech-to-speech). The trace is exposed in HTTP response headers and
appended as one JSON line per request to
``data/latency_logs/<deployment_label>.jsonl`` so the latency study can
analyze it offline.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from .config import SETTINGS

_LOG_LOCK = threading.Lock()

_SAFE_TOKEN_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")


def _safe_path_token(value: str) -> str:
    return "".join(c for c in value if c in _SAFE_TOKEN_CHARS).lstrip(".")


@dataclass
class StageTiming:
    name: str
    duration_ms: float
    metadata: Dict[str, object] = field(default_factory=dict)


@dataclass
class LatencyTrace:
    request_id: str
    endpoint: str
    deployment_label: str
    started_at: float
    stages: List[StageTiming] = field(default_factory=list)
    total_ms: float = 0.0
    metadata: Dict[str, object] = field(default_factory=dict)

    @contextmanager
    def stage(self, name: str, **metadata: object) -> Iterator["StageTiming"]:
        timing = StageTiming(name=name, duration_ms=0.0, metadata=dict(metadata))
        start = time.perf_counter()
        try:
            yield timing
        finally:
            timing.duration_ms = (time.perf_counter() - start) * 1000.0
            self.stages.append(timing)

    def add_metadata(self, **values: object) -> None:
        self.metadata.update(values)

    def finalize(self) -> None:
        self.total_ms = (time.perf_counter() - self.started_at) * 1000.0

    def as_dict(self) -> Dict[str, object]:
        return {
            "request_id": self.request_id,
            "endpoint": self.endpoint,
            "deployment_label": self.deployment_label,
            "total_ms": round(self.total_ms, 2),
            "stages": [
                {
                    "name": s.name,
                    "duration_ms": round(s.duration_ms, 2),
                    "metadata": s.metadata,
                }
                for s in self.stages
            ],
            "metadata": self.metadata,
            "timestamp": time.time(),
        }

    def to_response_headers(self) -> Dict[str, str]:
        headers: Dict[str, str] = {
            "X-Request-Id": self.request_id,
            "X-Latency-Total-Ms": f"{self.total_ms:.2f}",
            "X-Latency-Deployment": self.deployment_label,
        }
        for stage in self.stages:
            header = f"X-Latency-{stage.name.replace('_', '-').title()}-Ms"
            headers[header] = f"{stage.duration_ms:.2f}"
        return headers


def new_trace(endpoint: str, *, deployment_label: Optional[str] = None) -> LatencyTrace:
    return LatencyTrace(
        request_id=str(uuid.uuid4()),
        endpoint=endpoint,
        deployment_label=deployment_label or SETTINGS.deployment_label,
        started_at=time.perf_counter(),
    )


def write_trace(trace: LatencyTrace) -> Optional[Path]:
    """Append a finalized trace to the JSONL log on disk if logging is enabled.

    The file name is derived from ``<deployment_label>-<model_alias>.jsonl``
    when ``trace.metadata['model_alias']`` is set, otherwise it falls back to
    ``<deployment_label>.jsonl``. This is what produces the 6-row
    backend x model matrix used in the final report.
    """
    if not SETTINGS.latency_log_enabled:
        return None

    log_dir = SETTINGS.latency_log_dir
    log_dir.mkdir(parents=True, exist_ok=True)

    alias = str(trace.metadata.get("model_alias") or "").strip()
    deployment = _safe_path_token(trace.deployment_label) or "unknown"
    if alias:
        sanitized = _safe_path_token(alias) or "unknown"
        log_name = f"{deployment}-{sanitized}.jsonl"
    else:
        log_name = f"{deployment}.jsonl"

    log_file = log_dir / log_name
    line = json.dumps(trace.as_dict(), separators=(",", ":"))
    with _LOG_LOCK:
        with log_file.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    return log_file
