#!/usr/bin/env bash
# Build, push, and deploy the VR Agents backend to AWS ECS Fargate.
#
# Required environment:
#   AWS_ACCOUNT_ID    e.g. 123456789012
#   AWS_REGION        e.g. us-east-1
#   ECS_CLUSTER       ECS cluster name (must already exist)
#   ECS_SERVICE       ECS service name (must already exist)
#   ECR_REPOSITORY    ECR repo name (defaults to vr-agents-backend)
#
# Usage:
#   ./deployment/deploy_ecs.sh             # build + push + update service
#   ./deployment/deploy_ecs.sh build       # build only
#   ./deployment/deploy_ecs.sh push        # build + push to ECR
#   ./deployment/deploy_ecs.sh register    # only register a new task def
#   ./deployment/deploy_ecs.sh deploy      # only update the running service
set -euo pipefail

ACTION="${1:-all}"

: "${AWS_ACCOUNT_ID:?AWS_ACCOUNT_ID is required}"
: "${AWS_REGION:?AWS_REGION is required}"
ECR_REPOSITORY="${ECR_REPOSITORY:-vr-agents-backend}"
ECS_CLUSTER="${ECS_CLUSTER:-vr-agents}"
ECS_SERVICE="${ECS_SERVICE:-vr-agents-backend}"
IMAGE_TAG="${IMAGE_TAG:-$(date -u +%Y%m%d%H%M%S)}"

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DEPLOY_DIR="${REPO_DIR}/deployment"
TASK_DEF_TEMPLATE="${DEPLOY_DIR}/task-definition.json"
TASK_DEF_RENDERED="${DEPLOY_DIR}/.task-definition.rendered.json"
ECR_URI="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com/${ECR_REPOSITORY}"
IMAGE_URI="${ECR_URI}:${IMAGE_TAG}"

ensure_repo() {
  aws ecr describe-repositories \
    --region "${AWS_REGION}" \
    --repository-names "${ECR_REPOSITORY}" \
    >/dev/null 2>&1 \
    || aws ecr create-repository \
        --region "${AWS_REGION}" \
        --repository-name "${ECR_REPOSITORY}" \
        --image-scanning-configuration scanOnPush=true \
        >/dev/null
}

build_image() {
  echo ">> Building image ${IMAGE_URI}"
  docker buildx build \
    --platform linux/arm64 \
    --file "${DEPLOY_DIR}/Dockerfile" \
    --tag "${IMAGE_URI}" \
    --tag "${ECR_URI}:latest" \
    "${REPO_DIR}"
}

push_image() {
  ensure_repo
  echo ">> Logging in to ECR"
  aws ecr get-login-password --region "${AWS_REGION}" \
    | docker login --username AWS --password-stdin "${ECR_URI%/*}"
  echo ">> Pushing ${IMAGE_URI}"
  docker push "${IMAGE_URI}"
  docker push "${ECR_URI}:latest"
}

register_task() {
  echo ">> Rendering task definition"
  python3 - "${TASK_DEF_TEMPLATE}" "${TASK_DEF_RENDERED}" <<PY
import json, os, sys
src, dst = sys.argv[1], sys.argv[2]
account = os.environ["AWS_ACCOUNT_ID"]
image = os.environ["IMAGE_URI"]
region = os.environ["AWS_REGION"]
data = json.load(open(src))
data["executionRoleArn"] = data["executionRoleArn"].replace("__ACCOUNT_ID__", account)
data["taskRoleArn"] = data["taskRoleArn"].replace("__ACCOUNT_ID__", account)
for c in data["containerDefinitions"]:
    c["image"] = image
    for env in c.get("environment", []):
        if env["name"] == "AWS_REGION":
            env["value"] = region
    log_opts = c.get("logConfiguration", {}).get("options", {})
    if "awslogs-region" in log_opts:
        log_opts["awslogs-region"] = region
json.dump(data, open(dst, "w"), indent=2)
print(dst)
PY

  IMAGE_URI="${IMAGE_URI}" \
  AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID}" \
  AWS_REGION="${AWS_REGION}" \
    aws ecs register-task-definition \
        --region "${AWS_REGION}" \
        --cli-input-json "file://${TASK_DEF_RENDERED}" \
        --query 'taskDefinition.taskDefinitionArn' \
        --output text
}

update_service() {
  local task_arn="$1"
  echo ">> Updating service ${ECS_SERVICE} -> ${task_arn}"
  aws ecs update-service \
    --region "${AWS_REGION}" \
    --cluster "${ECS_CLUSTER}" \
    --service "${ECS_SERVICE}" \
    --task-definition "${task_arn}" \
    --force-new-deployment \
    --query 'service.deployments[0].status' \
    --output text
}

case "${ACTION}" in
  build)
    build_image
    ;;
  push)
    build_image
    push_image
    ;;
  register)
    export IMAGE_URI
    register_task
    ;;
  deploy)
    export IMAGE_URI
    arn="$(register_task)"
    update_service "${arn}"
    ;;
  all|"")
    build_image
    push_image
    export IMAGE_URI
    arn="$(register_task)"
    update_service "${arn}"
    ;;
  *)
    echo "unknown action: ${ACTION}" >&2
    exit 1
    ;;
esac

echo ">> Done."
