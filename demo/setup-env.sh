#!/bin/sh
# Create ./.env with fresh random secrets and an Ed25519 key pair. Needs only Docker: the generator runs in the
# project's own backend image (pinned `cryptography`). Never overwrites an existing .env. Prints no secret values.
set -eu
cd "$(dirname "$0")/.."
TARGET="${1:-.env}"
[ -e "$TARGET" ] && { echo "refusing: $TARGET already exists (nothing changed)"; exit 1; }
docker build -q -t warden-env-tool ./backend >/dev/null
docker run --rm --network none -u "$(id -u):$(id -g)" -v "$PWD:/w" -w /w warden-env-tool \
  python /w/demo/generate_env.py /w/.env.example "/w/$TARGET"
