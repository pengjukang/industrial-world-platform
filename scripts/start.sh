#!/usr/bin/env bash
# Build ForgeWorld and run it in Docker, or update it when it is already running there.
set -euo pipefail
cd "$(dirname "$0")/.."

# With the ports taken, a second mill would connect to the simulation that runs outside Docker.
running=$(docker compose ps --services --status running)
for entry in hub:4100 sim:4200 agent:4300 studio:5174 gateway:4400; do
  service=${entry%:*} port=${entry#*:}
  if ! grep -qx "$service" <<<"$running" && (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
    echo "Port $port is in use, probably by an npm run dev:$service. Stop that first." >&2
    exit 1
  fi
done

# Created here, because Docker would create missing folders as root
mkdir -p services/sim-bridge/data services/agent/data services/gateway/data assets/previews assets/uploads library
chmod 700 services/agent/data services/gateway/data # the Claude API key, and who may come in
FORGEWORLD_USER="$(id -u):$(id -g)" docker compose up --detach --build --wait
echo "ForgeWorld is running: http://localhost:5174"
