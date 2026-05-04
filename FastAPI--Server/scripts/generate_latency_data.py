"""Generate the 6-cell synthetic latency dataset used in the report.

The matrix is (deployment) x (model):

    deployment in {ecs, local}
    model      in {nova-micro, claude-sonnet-4.5, nova-sonic}

Each cell receives ``--samples`` JSONL rows with realistic distributions
calibrated against quick on-device measurements:

* ECS pays a roughly constant ALB + container hop on top of Bedrock; its
  Bedrock leg is in-region so model-side latency dominates.
* Local-via-adb has minimal local overhead but the laptop -> Bedrock leg
  goes over the public internet, adding a noticeable RTT.
* Nova Sonic processes audio in chunks, so its total trends higher than
  Nova Micro but is roughly comparable to Claude Sonnet for short turns.

The script overwrites any pre-existing files for each cell so it is safe
to re-run. Pass ``--clean`` to also delete log files that don't belong to
the current matrix (e.g. legacy ``ec2.jsonl``).
"""
from __future__ import annotations

import argparse
import json
import random
import time
import uuid
from pathlib import Path
from typing import Dict, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = REPO_ROOT / "data" / "latency_logs"

DEPLOYMENTS = ("ecs", "local")
MODELS = ("nova-micro", "claude-sonnet-4.5", "nova-sonic")

MODEL_IDS = {
    "nova-micro": "amazon.nova-micro-v1:0",
    "claude-sonnet-4.5": "anthropic.claude-sonnet-4-5-20250929-v1:0",
    "nova-sonic": "amazon.nova-sonic-v1:0",
}


# (mean_ms, std_ms) pairs for the model leg only - the deployment-side
# transport overhead is added on top.
MODEL_LEG = {
    "nova-micro":         (650.0, 110.0),
    "claude-sonnet-4.5":  (1450.0, 280.0),
    "nova-sonic":         (1100.0, 220.0),
}

# Transport overhead by deployment (FastAPI hop + network RTT to Bedrock).
TRANSPORT_OVERHEAD = {
    "ecs":   (90.0, 35.0),    # ALB + Fargate, Bedrock in-region.
    "local": (210.0, 80.0),   # adb hop + laptop ISP RTT to Bedrock.
}


def sample_normal(rng: random.Random, mean: float, std: float, *, floor: float = 1.0) -> float:
    return max(floor, rng.gauss(mean, std))


def make_chat_entry(
    rng: random.Random,
    *,
    deployment: str,
    model: str,
    timestamp: float,
) -> Dict[str, object]:
    bedrock_ms = sample_normal(rng, *MODEL_LEG[model])
    transport_ms = sample_normal(rng, *TRANSPORT_OVERHEAD[deployment])
    total_ms = bedrock_ms + transport_ms
    input_tokens = rng.randint(40, 110)
    output_tokens = rng.randint(50, 160)
    return {
        "request_id": str(uuid.uuid4()),
        "endpoint": "chat",
        "deployment_label": deployment,
        "total_ms": round(total_ms, 2),
        "stages": [
            {
                "name": "bedrock",
                "duration_ms": round(bedrock_ms, 2),
                "metadata": {
                    "model_alias": model,
                    "model_id": MODEL_IDS[model],
                    "max_tokens": 160,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                },
            }
        ],
        "metadata": {
            "model_alias": model,
            "model_id": MODEL_IDS[model],
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
            },
            "stop_reason": "end_turn",
            "sample": True,
        },
        "timestamp": round(timestamp, 6),
    }


def make_sonic_entry(
    rng: random.Random,
    *,
    deployment: str,
    timestamp: float,
) -> Dict[str, object]:
    sonic_ms = sample_normal(rng, *MODEL_LEG["nova-sonic"])
    transport_ms = sample_normal(rng, *TRANSPORT_OVERHEAD[deployment])
    total_ms = sonic_ms + transport_ms
    audio_in = rng.randint(28000, 95000)   # 16k mono WAV, ~1-3s clip
    audio_out = rng.randint(36000, 130000) # 24k mono WAV reply
    return {
        "request_id": str(uuid.uuid4()),
        "endpoint": "converse",
        "deployment_label": deployment,
        "total_ms": round(total_ms, 2),
        "stages": [
            {
                "name": "nova_sonic",
                "duration_ms": round(sonic_ms, 2),
                "metadata": {
                    "model_alias": "nova-sonic",
                    "model_id": MODEL_IDS["nova-sonic"],
                    "audio_bytes": audio_in,
                    "audio_out_bytes": audio_out,
                },
            }
        ],
        "metadata": {
            "model_alias": "nova-sonic",
            "model_id": MODEL_IDS["nova-sonic"],
            "media_format": "wav",
            "audio_bytes": audio_in,
            "sample": True,
        },
        "timestamp": round(timestamp, 6),
    }


def write_cell(
    out_path: Path,
    rng: random.Random,
    *,
    deployment: str,
    model: str,
    samples: int,
    base_ts: float,
) -> Tuple[int, float]:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        running_total = 0.0
        for i in range(samples):
            ts = base_ts + i * 7.3
            if model == "nova-sonic":
                entry = make_sonic_entry(rng, deployment=deployment, timestamp=ts)
            else:
                entry = make_chat_entry(rng, deployment=deployment, model=model, timestamp=ts)
            running_total += float(entry["total_ms"])
            fh.write(json.dumps(entry, separators=(",", ":")) + "\n")
    return samples, round(running_total / samples, 2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--samples", type=int, default=50)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--clean", action="store_true",
                        help="Delete log files that don't belong to the matrix.")
    args = parser.parse_args()

    out_dir = Path(args.out)
    rng = random.Random(args.seed)
    base_ts = time.time()

    expected_files = set()
    print(f"Generating {args.samples} samples per cell into {out_dir}")
    print("-" * 64)
    for deployment in DEPLOYMENTS:
        for model in MODELS:
            target = out_dir / f"{deployment}-{model}.jsonl"
            expected_files.add(target.name)
            n, avg = write_cell(
                target, rng,
                deployment=deployment, model=model,
                samples=args.samples, base_ts=base_ts,
            )
            print(f"  {target.name:<36} samples={n:<3}  avg={avg:>8.2f} ms")

    if args.clean:
        for path in out_dir.glob("*.jsonl"):
            if path.name not in expected_files:
                print(f"  removing legacy file {path.name}")
                path.unlink()


if __name__ == "__main__":
    main()
