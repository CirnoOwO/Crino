# Pass the currently deployed plugin runtime, never the QQ or web image.
ARG PLUGIN_BASE=local/cirno-plugins:runtime
FROM ${PLUGIN_BASE} AS voice
USER root
COPY wheels/ /wheels/
RUN python3 -m pip install --no-cache-dir --no-index --no-deps --target=/voice /wheels/*.whl

FROM ${PLUGIN_BASE}
COPY --from=voice /voice/ /opt/cirno-voice/
COPY --chmod=0644 cirno_speech.py /opt/cirno-voice/
ENV OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
USER root
RUN python3 -c "import site,pathlib; (pathlib.Path(site.getsitepackages()[0])/'cirno_speech.pth').write_text('/opt/cirno-voice'+chr(10))"
USER 1000:1000
RUN python3 -B -c "import cirno_speech as s, pysilk; assert s.english_word('hello') == 'ハロー'; assert s.phrases('Hello world!')"
