# Checks image for Go 1.22 suites: the toolchain plus Python 3 to run the stage programs.
FROM golang:1.22-bookworm
USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
ENV GOCACHE=/tmp/gocache GOPATH=/tmp/gopath GOTOOLCHAIN=local GOFLAGS=-buildvcs=false
COPY programs/ /opt/stage/
LABEL org.opencontainers.image.title="agenttrial-stage-go-checks"
WORKDIR /workspace
