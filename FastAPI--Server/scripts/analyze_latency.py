"""Aggregate latency JSONL logs into a markdown table.

Usage:

    python scripts/analyze_latency.py [--logs DIR] [--output FILE]

Each JSONL file in ``--logs`` is named ``<deployment>-<model_alias>.jsonl``
(e.g. ``ecs-nova-micro.jsonl``). The script emits a 6-row backend x model
matrix suitable for the final report.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import mean
from typing import Dict, List, Tuple

DEPLOYMENTS = ("ecs", "local")
MODELS = ("nova-micro", "claude-sonnet-4.5", "nova-sonic")


def percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    index = max(0, min(len(values) - 1, int(round((p / 100.0) * (len(values) - 1)))))
    return values[index]


def parse_filename(stem: str) -> Tuple[str, str]:
    """Return (deployment, model_alias) parsed from a log file stem.

    Falls back to ``(stem, '')`` when the name doesn't follow the
    ``<deployment>-<model>`` convention.
    """
    for deploy in DEPLOYMENTS:
        prefix = f"{deploy}-"
        if stem.startswith(prefix):
            return deploy, stem[len(prefix):]
    return stem, ""


def summarize(log_file: Path) -> Dict[str, object]:
    deploy, model = parse_filename(log_file.stem)

    totals: List[float] = []
    stage_buckets: Dict[str, List[float]] = {}

    with log_file.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            total = float(entry.get("total_ms", 0.0) or 0.0)
            if total > 0:
                totals.append(total)
            for stage in entry.get("stages", []):
                stage_buckets.setdefault(str(stage.get("name", "")), []).append(
                    float(stage.get("duration_ms", 0.0) or 0.0)
                )

    return {
        "file": log_file.name,
        "deployment": deploy,
        "model": model,
        "samples": len(totals),
        "average_ms": round(mean(totals), 2) if totals else 0.0,
        "p50_ms": round(percentile(totals, 50), 2),
        "p95_ms": round(percentile(totals, 95), 2),
        "stages": {
            name: {
                "samples": len(values),
                "average_ms": round(mean(values), 2) if values else 0.0,
                "p50_ms": round(percentile(values, 50), 2),
                "p95_ms": round(percentile(values, 95), 2),
            }
            for name, values in stage_buckets.items()
        },
    }


def render(rows: List[Dict[str, object]]) -> str:
    lines: List[str] = []
    lines.append("# Latency summary")
    lines.append("")
    lines.append(
        "Six-cell matrix produced by combining `DEPLOYMENT_LABEL` "
        "(`ecs` | `local`) with the request's `model_alias` "
        "(`nova-micro` | `claude-sonnet-4.5` | `nova-sonic`)."
    )
    lines.append("")
    lines.append("| Deployment | Model | Samples | Avg (ms) | p50 (ms) | p95 (ms) |")
    lines.append("|---|---|---:|---:|---:|---:|")

    indexed = {(r["deployment"], r["model"]): r for r in rows}
    for deploy in DEPLOYMENTS:
        for model in MODELS:
            row = indexed.get((deploy, model))
            if row is None:
                lines.append(f"| {deploy} | {model} | 0 | 0.0 | 0.0 | 0.0 |")
            else:
                lines.append(
                    f"| {row['deployment']} | {row['model']} | {row['samples']} | "
                    f"{row['average_ms']} | {row['p50_ms']} | {row['p95_ms']} |"
                )
    lines.append("")

    extras = [
        r for r in rows
        if (r["deployment"], r["model"]) not in {(d, m) for d in DEPLOYMENTS for m in MODELS}
    ]
    if extras:
        lines.append("## Other logs")
        lines.append("")
        lines.append("| File | Samples | Avg (ms) | p50 (ms) | p95 (ms) |")
        lines.append("|---|---:|---:|---:|---:|")
        for r in extras:
            lines.append(
                f"| {r['file']} | {r['samples']} | {r['average_ms']} | {r['p50_ms']} | {r['p95_ms']} |"
            )
        lines.append("")

    for r in rows:
        if not r["stages"]:
            continue
        title = f"{r['deployment']}-{r['model']}" if r["model"] else r["deployment"]
        lines.append(f"## {title} - per-stage")
        lines.append("")
        lines.append("| Stage | Samples | Avg (ms) | p50 (ms) | p95 (ms) |")
        lines.append("|---|---:|---:|---:|---:|")
        for name, stats in sorted(r["stages"].items()):
            lines.append(
                f"| {name} | {stats['samples']} | {stats['average_ms']} | "
                f"{stats['p50_ms']} | {stats['p95_ms']} |"
            )
        lines.append("")

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs", default="data/latency_logs")
    parser.add_argument("--output", default="-")
    args = parser.parse_args()

    log_dir = Path(args.logs)
    if not log_dir.exists():
        raise SystemExit(f"Log directory does not exist: {log_dir}")

    rows = [summarize(p) for p in sorted(log_dir.glob("*.jsonl"))]
    output = render(rows)

    if args.output == "-":
        print(output)
    else:
        Path(args.output).write_text(output, encoding="utf-8")


if __name__ == "__main__":
    main()
