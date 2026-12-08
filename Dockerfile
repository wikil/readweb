FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.18 /uv /usr/local/bin/uv
WORKDIR /app
RUN groupadd --system readweb && useradd --system --gid readweb --home-dir /data readweb \
    && install -d -o readweb -g readweb -m 0700 /data
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN uv sync --no-cache --frozen --no-dev --extra remote
ENV READWEB_STORE=/data
EXPOSE 8000
VOLUME ["/data"]
USER readweb
ENTRYPOINT ["/app/.venv/bin/readweb"]
CMD ["serve", "--host", "0.0.0.0", "--no-open"]
