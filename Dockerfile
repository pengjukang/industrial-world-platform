# One image for the hub, the simulation and the Studio; compose.yaml starts each of them.
FROM node:22-bookworm-slim

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_PYTHON=3.13 UV_PYTHON_INSTALL_DIR=/opt/python UV_LINK_MODE=copy \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first, so that changing the code does not install them again
COPY services/sim-bridge/pyproject.toml services/sim-bridge/uv.lock services/sim-bridge/
RUN uv --directory services/sim-bridge sync --frozen --no-dev --compile-bytecode --no-cache

COPY package.json package-lock.json ./
COPY packages/world-schema/package.json packages/world-schema/
COPY packages/world-mcp/package.json packages/world-mcp/
COPY apps/studio/package.json apps/studio/
COPY services/hsm-twin/package.json services/hsm-twin/
RUN npm ci --ignore-scripts --no-audit --no-fund && npm cache clean --force

COPY . .
RUN npm run build
