# The next two stages build at the same time as the runtime stage's FFmpeg layer.
FROM python:3.12-slim-bookworm AS dependencies

COPY pyproject.toml /tmp/
RUN --mount=type=bind,from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f,source=/uv,target=/tmp/uv \
    /tmp/uv pip install --python /usr/local/bin/python --prefix /dependencies --no-cache \
        --compile-bytecode --requirement /tmp/pyproject.toml \
    && rm -f /dependencies/.lock

FROM python:3.12-slim-bookworm AS build

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY pyproject.toml setup.py MANIFEST.in README.md LICENSE ./
COPY licenses/ ./licenses/
COPY src/ ./src/
RUN printf '[build_ext]\nparallel = %s\n' "$(nproc)" > /tmp/parallel.cfg \
    && CC=gcc DIST_EXTRA_CONFIG=/tmp/parallel.cfg python -m pip wheel --no-deps --wheel-dir /wheels .

FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libsndfile1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=dependencies /dependencies /usr/local
# Mount the wheel: a copied file stays in its image layer after it is deleted.
RUN --mount=type=bind,from=build,source=/wheels,target=/tmp/wheels \
    python -m pip install --no-index --find-links=/tmp/wheels dopplergeist \
    && python -m pip check \
    && python -c "from dopplergeist import _native_ridge, _native_acoustic, _native_cpa, _native_index, _native_screen, _native_trials, _native_inputs"
RUN useradd --create-home --uid 10001 --user-group dopplergeist \
    && mkdir -p /data/jobs /home/dopplergeist/.cache/dopplergeist \
    && chown -R dopplergeist:dopplergeist /data /home/dopplergeist
WORKDIR /data
USER 10001:10001
EXPOSE 8765
# Reuse the service's KeyboardInterrupt shutdown path to stop its job workers.
STOPSIGNAL SIGINT
ENTRYPOINT ["dopplergeist"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8765", "--jobs", "/data/jobs"]

# Only Fly's explicit build target initializes a newly mounted root-owned volume.
FROM runtime AS fly
USER root
COPY deploy/fly_start.py /usr/local/bin/dopplergeist-fly-start.py
ENTRYPOINT ["python", "/usr/local/bin/dopplergeist-fly-start.py"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8765", "--jobs", "/data/jobs", "--online", "--max-runtime", "14400"]

# Preserve the default local image, including its non-root startup user.
FROM runtime AS default
