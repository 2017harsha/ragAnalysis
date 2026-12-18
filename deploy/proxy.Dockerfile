# Proxy image: builds the React app, then serves it with Caddy and
# forwards /api to the backend. Build context: the Software folder.
FROM node:22-alpine AS build
WORKDIR /src
COPY frontEnd/package.json frontEnd/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontEnd/ ./
RUN npm run build

FROM caddy:2-alpine
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /src/dist /srv
