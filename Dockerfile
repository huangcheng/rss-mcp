FROM python:3.13-slim

WORKDIR /app
# Dependencies come from uv.lock (hash-pinned, the same resolution CI tests),
# not from a fresh pip resolve at build time.
RUN pip install --no-cache-dir 'uv==0.11.28'
COPY pyproject.toml README.md LICENSE uv.lock ./
COPY src ./src
RUN uv sync --frozen --no-cache --no-dev --no-editable --extra postgres --extra otel \
    && useradd --create-home --uid 10001 rss \
    && mkdir -p /data && chown rss:rss /data

ENV PATH="/app/.venv/bin:$PATH"
USER rss
ENV RSS_MCP_DB=/data/rss.db
VOLUME /data
EXPOSE 8000
# Flags live in CMD so `docker run <image> status` reaches the status
# subcommand while a bare `docker run <image>` still serves HTTP. The
# absolute path keeps the entrypoint working when a deployment replays its
# own PATH into the container.
ENTRYPOINT ["/app/.venv/bin/rss-mcp"]
CMD ["serve", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8000"]
