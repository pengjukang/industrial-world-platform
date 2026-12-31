# One image for the hub, the simulation, the agent and the Studio; compose.yaml starts each of them.
FROM node:22-bookworm-slim

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_PYTHON=3.13 UV_PYTHON_INSTALL_DIR=/opt/python UV_LINK_MODE=copy \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first, so that changing the code does not install them again
COPY services/sim-bridge/pyproject.toml services/sim-bridge/uv.lock services/sim-bridge/
COPY mcp-servers/sim-mcp/pyproject.toml mcp-servers/sim-mcp/uv.lock mcp-servers/sim-mcp/
COPY mcp-servers/viewer-mcp/pyproject.toml mcp-servers/viewer-mcp/uv.lock mcp-servers/viewer-mcp/
RUN for part in services/sim-bridge mcp-servers/sim-mcp mcp-servers/viewer-mcp; do \
      uv --directory $part sync --frozen --no-dev --compile-bytecode --no-cache || exit 1; \
    done

COPY package.json package-lock.json ./
COPY packages/world-schema/package.json packages/world-schema/
COPY packages/world-mcp/package.json packages/world-mcp/
COPY apps/studio/package.json apps/studio/
COPY services/hsm-twin/package.json services/hsm-twin/
COPY services/agent/package.json services/agent/
COPY services/gateway/package.json services/gateway/
RUN npm ci --ignore-scripts --no-audit --no-fund && npm cache clean --force

COPY . .
RUN npm run build
