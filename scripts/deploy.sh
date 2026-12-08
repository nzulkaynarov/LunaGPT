#!/usr/bin/env bash
# Deploy LunaGPT on this host from the committed main branch.
# Builds an image of the current commit, keeps the running one as lunagpt-core:previous, migrates,
# restarts Luna, and rolls back to the previous image if Luna does not come up.
#
# Builds in «🏗 Проекты» run inside Luna and the CAD worker, and a restart would cut them off, so the
# restart waits until none is under way: DEPLOY_WAIT_SECONDS (15 minutes by default), or not at all with
# --now. A build still under way when the time is up goes on by itself after the restart.
set -euo pipefail
cd "$(dirname "$0")/.."
wait_limit=${DEPLOY_WAIT_SECONDS:-900}
if [ "${1:-}" = "--now" ]; then
  wait_limit=0
fi

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "error: uncommitted changes; deploy only what is committed" >&2
  exit 1
fi
sha=$(git rev-parse --short HEAD)

if docker image inspect lunagpt-core:local >/dev/null 2>&1; then
  docker tag lunagpt-core:local lunagpt-core:previous
fi
docker compose build --quiet migrate
docker tag lunagpt-core:local "lunagpt-core:$sha"

# The CAD worker runs only where scripts/cad-runtime.sh has installed FreeCAD and Blender.
cad=false
if [ -d "${CAD_RUNTIME_DIR:-/data/luna-cad/runtime}/freecad" ]; then
  cad=true
  docker compose --profile cad build --quiet luna-cad
fi

wait_for_builds() {
  local projects busy waited=0
  [ "$(docker inspect -f '{{.State.Running}}' luna-assistant 2>/dev/null)" = "true" ] || return 0
  projects=$(docker inspect -f \
    '{{range .Mounts}}{{if eq .Destination "/data/cad-projects"}}{{.Source}}{{end}}{{end}}' luna-assistant)
  [ -n "$projects" ] || return 0
  while busy=$(python3 scripts/builds_under_way.py "$projects") && [ -n "$busy" ]; do
    if [ "$waited" -ge "$wait_limit" ]; then
      echo "warning: restarting with builds under way; they go on after the restart:" >&2
      echo "$busy" >&2
      return 0
    fi
    if [ $((waited % 60)) -eq 0 ]; then
      echo "waiting for builds to finish ($waited s):"
      echo "$busy"
    fi
    sleep 10
    waited=$((waited + 10))
  done
}
wait_for_builds

if [ "$cad" = true ]; then
  docker compose --profile cad up -d luna-cad
fi

healthy() {
  local since=$1 i
  for i in $(seq 1 30); do
    docker logs --since "$since" luna-assistant 2>&1 | grep -q "Luna AI Assistant started" && return 0
    sleep 2
  done
  return 1
}

since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
docker compose up -d migrate luna-assistant
if healthy "$since"; then
  echo "deployed $sha"
  exit 0
fi

echo "error: $sha did not start; rolling back to the previous image" >&2
docker logs --since "$since" luna-assistant 2>&1 | tail -20 >&2
if docker image inspect lunagpt-core:previous >/dev/null 2>&1; then
  docker tag lunagpt-core:previous lunagpt-core:local
  docker compose up -d --no-deps luna-assistant
fi
exit 1
