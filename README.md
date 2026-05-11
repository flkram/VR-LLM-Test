# Measuring LLM Latency in Cloud-Based VR Application

**Author:** Akash Ramaswamy &nbsp;·&nbsp; **Mentor:** Dr. Qiao (Georgie) Jin &nbsp;·&nbsp; **Semester:** Spring 2026

"Measuring Latency between LLMs and VR in Cloud-Based Systems." The
testbed is a Meta Quest VR client wired to a FastAPI backend that talks
directly to AWS Bedrock and instruments every turn for latency
analysis.

## Components

* [`FastAPI--Server/`](FastAPI--Server/) - Python FastAPI service. Routes
  text turns to Bedrock Nova Micro or Claude Sonnet 4.5 and audio turns
  to Bedrock Nova Sonic (speech-to-speech). Deployable to AWS ECS
  Fargate via [`deployment/deploy_ecs.sh`](FastAPI--Server/deployment/deploy_ecs.sh)
  or runnable on a developer laptop and reached from the headset over
  `adb reverse tcp:8000 tcp:8000`.
* [`GoDot--Client/`](GoDot--Client/) - Godot 4.6 + OpenXR project that
  exports an APK for the Quest. The 3-D keyboard panel
  ([`vr_chat.gd`](GoDot--Client/scripts/vr_chat.gd)) calls
  `/api/v1/chat`; the embodied agent
  ([`character_interactable.gd`](GoDot--Client/scripts/character_interactable.gd))
  records WAV with the right-controller A button and uploads it to
  `/api/v1/converse`.

## Endpoints

* `GET  /health` - liveness + config echo.
* `POST /api/v1/chat` - text in, text out (Nova Micro or
  Claude Sonnet 4.5; alias or full Bedrock id).
* `POST /api/v1/converse` - 16 kHz mono WAV in, audio reply out
  (Nova Sonic bidirectional stream).
* `GET  /api/v1/latency/summary` - aggregated stats per
  `<deployment>-<model_alias>.jsonl` log file.

Every response carries `X-Request-Id`, `X-Latency-Total-Ms`, and a
per-stage `X-Latency-<stage>-Ms` header so the Godot client can log
timing without a second round trip.

## Run the backend

```bash
cd FastAPI--Server
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env       # set AWS_REGION + DEFAULT_CHAT_MODEL etc.
python run.py              # listens on 0.0.0.0:8000
```

To deploy to ECS Fargate set `AWS_ACCOUNT_ID` and `AWS_REGION`, then
run [`deployment/deploy_ecs.sh`](FastAPI--Server/deployment/deploy_ecs.sh)
to build the image, push to ECR, register the task definition, and
roll the service. See
[`deployment/README.md`](FastAPI--Server/deployment/README.md) for the
required IAM permissions.

## Run the Godot client

1. Open `GoDot--Client/project.godot` in **Godot 4.6**.
2. Set `BACKEND_BASE_URL` in `GoDot--Client/.env`. Use
   `http://127.0.0.1:8000` together with `adb reverse tcp:8000 tcp:8000`
   for the local backend, or the ALB hostname for the ECS deployment.
3. Export to Android and install on the Quest.
4. The keyboard panel sends text to `/chat`; walking up to the embodied
   agent and holding the A button records audio for `/converse`.

## Tests

```bash
cd FastAPI--Server
pip install -r requirements-dev.txt
pytest -q                                # mocked Bedrock + Sonic
pytest tests/test_live_backend.py \
    --live-base-url http://127.0.0.1:8000   # or the ECS ALB URL
```

The mocked suite has no AWS dependency. The `--live-base-url` mode
exercises the same model-routing assertions against a real deployment.
A lightweight smoke probe lives at
[`scripts/test_endpoints.py`](FastAPI--Server/scripts/test_endpoints.py).

## Latency study

Per-request traces are written to
`FastAPI--Server/data/latency_logs/<deployment>-<model_alias>.jsonl`
(one file per cell of the 3-model x 2-deployment matrix). Reproduce
the shipped synthetic dataset with `scripts/generate_latency_data.py`,
capture real traces with `scripts/run_latency.py`, and aggregate them
into the report's markdown summary with `scripts/analyze_latency.py`.

### Research Paper/Report

The [final research paper](Research-Paper.pdf) uses this project as an
experimental testbed for measuring LLM latency in VR applications. It
compares end-to-end response times across local and AWS ECS deployments, evaluates Bedrock-backed text and speech interactions, and discusses how model and infrastructure choices affect the responsiveness of real-time VR conversational systems.
