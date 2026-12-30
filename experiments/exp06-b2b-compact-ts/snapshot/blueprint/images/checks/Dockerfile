# Checks image for TypeScript (Node.js 24, types stripped, no build step) suites: the toolchain plus Python 3 to run the stage programs.
FROM node:24-slim
USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
COPY programs/ /opt/stage/
LABEL org.opencontainers.image.title="agenttrial-stage-typescript-checks"
WORKDIR /workspace
