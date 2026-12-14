FROM python:3.12-alpine

ARG APK_MIRROR=""

# Install headless Chromium + CJK / Emoji / DejaVu fonts for crisp offline rendering
RUN if [ -n "$APK_MIRROR" ]; then \
        sed -i -E "s|https?://[^/]+(/alpine)?/|https://${APK_MIRROR}/alpine/|g" /etc/apk/repositories; \
    fi \
    && apk add --no-cache \
        chromium \
        fontconfig \
        font-noto-cjk \
        font-noto-emoji \
        font-dejavu \
        ttf-liberation \
    && fc-cache -f \
    && rm -rf /var/cache/apk/* /tmp/*

WORKDIR /sandbox
COPY render.py /sandbox/render.py
RUN chmod 0555 /sandbox/render.py

USER 65534:65534
ENTRYPOINT ["python3", "/sandbox/render.py"]
