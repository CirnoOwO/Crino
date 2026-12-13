FROM python:3.12-alpine

# Install minimal runtime tools: antiword for legacy .doc (best-effort)
RUN apk add --no-cache antiword \
    && pip install --no-cache-dir \
        pypdf==5.1.0 \
        python-docx==1.1.2 \
        openpyxl==3.1.5 \
        python-pptx==1.0.2 \
        defusedxml==0.7.1 \
        charset-normalizer==3.4.0 \
    && rm -rf /root/.cache

WORKDIR /sandbox
COPY extract.py /sandbox/extract.py
RUN chmod 0555 /sandbox/extract.py

USER 65534:65534
ENTRYPOINT ["python3", "/sandbox/extract.py"]
