#!/usr/bin/env bash
set -euo pipefail

# BuildKit can build successfully without populating the Docker image store
# that lzc-cli inspects when exporting the embedded base layers.
image="${1:?missing dashboard base image}"
if [[ ! "$image" =~ ^node:24-alpine@sha256:[0-9a-f]{64}$ ]]; then
  echo "ERROR: expected a digest-pinned Node 24 Alpine image" >&2
  exit 1
fi

inspect_platform() {
  docker image inspect "$image" --format '{{.Os}}/{{.Architecture}}'
}

if [[ "$(inspect_platform 2>/dev/null || true)" != linux/amd64 ]]; then
  docker pull --platform linux/amd64 "$image"
  if [[ "$(inspect_platform)" != linux/amd64 ]]; then
    echo "ERROR: pulled dashboard base is not linux/amd64" >&2
    exit 1
  fi
fi
