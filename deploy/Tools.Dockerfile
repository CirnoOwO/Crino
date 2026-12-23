ARG BASE=rust:1-slim-bookworm
FROM ${BASE}
USER root
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources && apt-get update -o Acquire::Retries=2 && apt-get install -y --no-install-recommends procps sqlite3 python3 python3-websockets ca-certificates && apt-get clean
USER 1000:1000
