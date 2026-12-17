FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# The sandbox the pull request's code runs in (decision D12). The build context is the root of the
# patch-evidence repository. The sandbox starts this image with `sleep infinity`, mounts the trees at
# their runner paths, installs the project with the network on, then cuts the network before any
# test runs.

# The action passes the runner's uid so that the mounted trees stay writable.
ARG UID=1001

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# patch_evidence must be importable here: the coverage plugin and the differential worker run inside.
COPY pyproject.toml /opt/patch-evidence/pyproject.toml
COPY src /opt/patch-evidence/src
COPY schema /opt/patch-evidence/schema
RUN pip install --no-cache-dir /opt/patch-evidence pytest==9.2.0

RUN useradd --uid "${UID}" --create-home --shell /bin/bash sandbox
USER sandbox
