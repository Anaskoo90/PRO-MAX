# GuildDesk web app: build the static app, then serve it with an unprivileged nginx that also
# forwards /api/ to the platform API. Build from the repository root:
#   docker build -f apps/web/Dockerfile -t guilddesk-web .

FROM node:22-bookworm-slim AS build
ENV PNPM_HOME=/pnpm
ENV PATH="${PNPM_HOME}:${PATH}"
RUN corepack enable
WORKDIR /src

COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY apps/web/package.json ./apps/web/package.json
COPY packages/api-client/package.json ./packages/api-client/package.json
RUN pnpm install --frozen-lockfile --filter "@guilddesk/web..."

COPY packages/api-client ./packages/api-client
COPY apps/web ./apps/web
# Leave empty when the app and the API share an origin (the default, through this nginx).
ARG VITE_API_BASE_URL=""
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}
RUN pnpm --filter @guilddesk/web build

# Pin by digest when publishing (docs/operations/staging.md, section 5).
FROM nginxinc/nginx-unprivileged:1.28-alpine
COPY apps/web/deploy/security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY apps/web/deploy/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /src/apps/web/dist /usr/share/nginx/html
ENV GUILDDESK_API_UPSTREAM=http://api:8000 \
    GUILDDESK_DNS_RESOLVER=127.0.0.11
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --retries=5 CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
