#!/usr/bin/env bash
# Install / update ULTRON on a Linux VPS with Docker.
# Run from the repository root as root:  sudo bash deploy/cloud/install.sh
set -euo pipefail

REPO_DIR="${ULTRON_DIR:-/opt/ultron}"
CLOUD_DIR="$REPO_DIR/deploy/cloud"
COMPOSE_FILE="$CLOUD_DIR/docker-compose.yml"

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run as root: sudo bash deploy/cloud/install.sh" >&2
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "==> Installing Docker (one-time)..."
  curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker >/dev/null 2>&1 || true

if [ ! -f "$CLOUD_DIR/.env" ]; then
  cp "$CLOUD_DIR/.env.example" "$CLOUD_DIR/.env"
  echo "Created $CLOUD_DIR/.env — fill in GROQ_API_KEY / GEMINI_API_KEY, then re-run." >&2
  exit 2
fi

mkdir -p "$CLOUD_DIR/state"
chown -R 10001:10001 "$CLOUD_DIR/state"

echo "==> Building and starting ULTRON (first build can take 5-15 minutes)..."
cd "$REPO_DIR"
docker compose -f "$COMPOSE_FILE" --env-file "$CLOUD_DIR/.env" up -d --build

echo "==> Waiting for ULTRON to become healthy..."
for _ in $(seq 1 60); do
  status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' ultron 2>/dev/null || echo starting)"
  if [ "$status" = "healthy" ]; then
    break
  fi
  sleep 3
done

if [ "$status" = "healthy" ]; then
  echo "ULTRON is healthy and running."
else
  echo "ULTRON has not reported healthy yet (status: $status). Recent logs:" >&2
  docker logs --tail 40 ultron >&2 || true
  exit 1
fi
