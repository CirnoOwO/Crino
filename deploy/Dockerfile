FROM local/cirno-cli:0.180.0
USER root
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources && apt-get update && apt-get install -y --no-install-recommends procps python3 python3-websockets && apt-get clean
COPY --chmod=755 cirno /usr/local/bin/cirno
COPY SOUL.example.md /app/SOUL.md
COPY SOUL_LIGHT.example.md /app/SOUL_LIGHT.md
COPY kovi.plugin.example.toml /app/kovi.plugin.toml
COPY cirno.template.toml /app/cirno.template.toml
ENV RUST_LOG=info
USER node
ENTRYPOINT ["cirno"]
