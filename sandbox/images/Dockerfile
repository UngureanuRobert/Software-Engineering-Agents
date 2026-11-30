# Sandbox image for one target repository profile (shopapi, ledgerlib).
#
#   docker build -f sandbox/images/Dockerfile --build-arg PROFILE=shopapi -t engineering-agents-sandbox-shopapi:latest .
#
# Stage 1 builds a wheelhouse with everything any task may legitimately install (both profiles' pins, the checking
# tools and both ledgerfmt versions). Stage 2 is what runs untrusted code: a venv with the profile's pins and the
# tools, the wheelhouse for offline installs, an unprivileged user and no compilers.

FROM python:3.12-slim AS wheelhouse
WORKDIR /build
COPY targets/wheelhouse/ ./src/
COPY targets/shopapi/requirements.txt ./req-shopapi.txt
COPY targets/ledgerlib/requirements.txt ./req-ledgerlib.txt
COPY sandbox/images/tools.txt ./tools.txt
RUN set -eux; \
    for pkg in ./src/ledgerfmt-*/; do pip wheel --no-cache-dir --no-deps -w /wheelhouse "$pkg"; done; \
    pip download --no-cache-dir -d /wheelhouse --find-links /wheelhouse \
        -r req-shopapi.txt -r req-ledgerlib.txt -r tools.txt

FROM python:3.12-slim
ARG PROFILE
# Security updates of the base image (checked with trivy image). Bump SECURITY_REFRESH when a scan finds a fixed
# package: a cached layer with the same command would otherwise keep the old packages.
ARG SECURITY_REFRESH=2026-11-30
RUN echo "security refresh $SECURITY_REFRESH" \
 && apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin sandbox
COPY --from=wheelhouse /wheelhouse /wheelhouse
COPY targets/${PROFILE}/requirements.txt /opt/engineering-agents/requirements.txt
COPY sandbox/images/tools.txt /opt/engineering-agents/tools.txt
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir --no-index --find-links /wheelhouse \
        -r /opt/engineering-agents/requirements.txt -r /opt/engineering-agents/tools.txt \
 && mkdir /workspace && chown sandbox:sandbox /workspace
COPY sandbox/images/entry.py /opt/engineering-agents/entry.py
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_INDEX=1 \
    PIP_FIND_LINKS=/wheelhouse \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ENGINEERING_AGENTS_PROFILE=${PROFILE}
LABEL org.opencontainers.image.title="engineering-agents-sandbox-${PROFILE}" engineering_agents.sandbox="1"
USER 1000:1000
WORKDIR /workspace
ENTRYPOINT ["python", "/opt/engineering-agents/entry.py"]
