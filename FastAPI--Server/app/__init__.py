"""VR Agents FastAPI backend.

A small FastAPI service that bridges a Godot/Meta Quest VR client with AWS
Bedrock for both text chat (Nova Micro, Claude Sonnet 4.5) and speech-to-
speech (Nova Sonic). Per-stage latency is timed and logged so the
end-to-end response time of the cloud-LLM-in-VR loop can be measured
across two deployment targets:

* ``ecs``   - FastAPI on AWS ECS Fargate.
* ``local`` - FastAPI on a developer laptop, reached via ``adb reverse``.
"""
