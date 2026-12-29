#!/usr/bin/env bash
#
# build-image.sh — assemble the build context, build and load eca-clojure.
#
# Usage: scripts/build-image.sh
#
# The context is a scratch directory assembling the tracked files the
# Dockerfile COPYs (the Dockerfile and the shared dev-JVM deps file) —
# symlinks pointing outside the build context are rejected by docker's COPY,
# so the files are always real copies here. The image is always freshly built
# from the repo; only layers that changed re-execute.
#
# There is no dependency pre-warm: BuildKit cache mounts do not ship in the
# image, so warmed downloads never reach a sandbox. Deps are fetched into the
# guest's m2/gitlibs volumes on first boot and persist there across sessions.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

die() { echo "build-image: $*" >&1; exit 1; }

[ $# -eq 0 ] || die "no arguments (usage: build-image.sh)"

BUILD_DIR="$(mktemp -d /tmp/eca-image-build.XXXXXX)"
trap 'rm -rf "$BUILD_DIR"' EXIT

cp "$REPO/images/clojure/Dockerfile" "$BUILD_DIR/Dockerfile"
cp "$REPO/images/clojure/eca-dev-jvm.edn" "$BUILD_DIR/eca-dev-jvm.edn"

echo "==> building eca-clojure:latest"
echo "    repo:     $REPO"

DOCKER_BUILDKIT=1 docker build -t eca-clojure:latest "$BUILD_DIR"
docker save eca-clojure:latest | msb load -t eca-clojure:latest
echo "build-image: OK (eca-clojure:latest)"