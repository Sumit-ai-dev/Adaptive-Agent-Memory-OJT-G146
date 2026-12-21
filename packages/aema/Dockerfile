# ==============================================================================
# Multi-stage Production Dockerfile for AEMA MCP Server (Node.js)
# Pinned to reproducible multi-arch base with OpenSSF Scorecard compliance
# ==============================================================================

# --- Stage 1: Build Stage ---
FROM node:22-alpine@sha256:947e5454e08bfe0b8ddda604915ad76275276c774f47da90d0137252c793a778 AS builder

WORKDIR /app

# Copy workspace manifests for reproducible dependency caching
COPY package.json package-lock.json ./
COPY frontend/package.json ./frontend/package.json
COPY packages/aema/package.json packages/aema/tsconfig.json packages/aema/tsup.config.ts ./packages/aema/
RUN npm ci --workspace=@sumitaidev/aema

COPY packages/aema/src ./packages/aema/src
RUN npm --workspace=@sumitaidev/aema run build

# --- Stage 2: Production Hardened Runner ---
FROM node:22-alpine@sha256:947e5454e08bfe0b8ddda604915ad76275276c774f47da90d0137252c793a778 AS runner

WORKDIR /app
ENV NODE_ENV=production

COPY package.json package-lock.json ./
COPY frontend/package.json ./frontend/package.json
COPY packages/aema/package.json ./packages/aema/package.json
RUN npm ci --omit=dev --workspace=@sumitaidev/aema && npm cache clean --force

COPY --from=builder /app/packages/aema/dist ./packages/aema/dist
COPY packages/aema/README.md packages/aema/LICENSE ./packages/aema/

# Enforce least-privilege non-root execution
USER node

ENTRYPOINT ["node", "packages/aema/dist/mcp.js"]
