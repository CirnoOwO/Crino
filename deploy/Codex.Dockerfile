FROM rust:1-slim-bookworm AS certs
FROM node:22-bookworm-slim
COPY --from=certs /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
RUN npm install --global --ignore-scripts --no-audit --no-fund @openai/codex@0.180.0 && codex --version
ENV HOME=/home/node CODEX_HOME=/home/node/.codex
WORKDIR /app
USER node
ENTRYPOINT ["codex"]
