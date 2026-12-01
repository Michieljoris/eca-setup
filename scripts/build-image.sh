#!/usr/bin/env bash
# build-image.sh — assemble the build context, build and load eca-clojure.
#
# Usage: scripts/build-image.sh [project-dir]
#   project-dir  the project whose deps.edn is pre-warmed (default: ~/src/focus).
#
# The context is a scratch directory assembling the tracked files plus the
# focus deps.edn — symlinks pointing outside the build context are rejected by
# docker's COPY, so the files are always real copies here. The image is always
# freshly built from the repo; only layers that changed re-execute.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT_DIR="${1:-$HOME/src/focus}"

if [ ! -r "$PROJECT_DIR/deps.edn" ]; then
	echo "build-image: missing $PROJECT_DIR/deps.edn" >&2
	exit 1
fi

BUILD_DIR="$(mktemp -d /tmp/eca-image-build.XXXXXX)"
trap 'rm -rf "$BUILD_DIR"' EXIT

cp "$REPO/images/clojure/Dockerfile" "$BUILD_DIR/Dockerfile"
cp "$REPO/images/clojure/eca-dev-jvm.edn" "$BUILD_DIR/eca-dev-jvm.edn"
cp "$PROJECT_DIR/deps.edn" "$BUILD_DIR/deps.edn"

echo "==> building eca-clojure:latest"
echo "    project:  $PROJECT_DIR"
echo "    repo:     $REPO"

docker build -t eca-clojure:latest "$BUILD_DIR"
docker save eca-clojure:latest | msb load -t eca-clojure:latest
echo "build-image: OK (eca-clojure:latest)"
