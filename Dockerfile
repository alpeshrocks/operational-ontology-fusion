FROM node:22-alpine AS web-build
WORKDIR /app/web
COPY web/package.json web/package-lock.json* ./
RUN npm ci || npm install
COPY web/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock .python-version ./
COPY src/ ./src/
COPY scripts/ ./scripts/
RUN uv sync --frozen --no-dev
COPY --from=web-build /app/web/dist ./web/dist
EXPOSE 8811
ENV ONTOFUSION_HOST=0.0.0.0
ENV ONTOFUSION_PORT=8811
CMD ["uv", "run", "ontofusion", "serve", "--host", "0.0.0.0", "--port", "8811"]
