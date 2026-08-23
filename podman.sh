#!/usr/bin/env bash
# build & run con podman
set -euo pipefail

IMAGE_NAME="${IMAGE_NAME:-finanzas-reporte}"
CONTAINER_NAME="${CONTAINER_NAME:-finanzas-reporte}"
PORT="${PORT:-8000}"

cmd="${1:-up}"

case "$cmd" in
  build)
    podman build -t "$IMAGE_NAME" -f Dockerfile .
    ;;
  up)
    podman rm -f "$CONTAINER_NAME" 2>/dev/null || true
    podman build -t "$IMAGE_NAME" -f Dockerfile .
    podman run -d \
      --name "$CONTAINER_NAME" \
      --restart=unless-stopped \
      --network=host \
      --env-file .env \
      -e PORT="$PORT" \
      "$IMAGE_NAME"
    echo "OK -> http://localhost:${PORT}/reporte  |  docs: http://localhost:${PORT}/docs"
    ;;
  down)
    podman rm -f "$CONTAINER_NAME" 2>/dev/null || true
    podman rmi -f "$IMAGE_NAME" 2>/dev/null || true
    echo "stopped & removed"
    ;;
  logs)
    podman logs -f "$CONTAINER_NAME"
    ;;
  shell)
    podman exec -it "$CONTAINER_NAME" /bin/sh
    ;;
  *)
    echo "uso: $0 {build|up|down|logs|shell}"
    exit 1
    ;;
esac