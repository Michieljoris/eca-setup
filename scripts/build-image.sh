#!/usr/bin/env bash
# build-image.sh — assemble the build context, build and load eca-clojure.
#
# Usage: scripts/build-image.sh [--dir DIR]... [--alias ALIAS]...
#
#   --dir DIR      project whose deps.edn gets pre-warmed in the image
#                  (repeatable, 0 or more). The deps.edn is copied to
#                  prewarm/<n>/deps.edn in the build context and the
#                  Dockerfile loop resolves each project's own basis.
#                  No default and no positional dir: with zero --dir the
#                  image warms only the dev-JVM deps.
#   --alias ALIAS  extra alias combination to warm for EVERY passed project
#                  (repeatable, 0 or more), e.g. --alias :test --alias
#                  :test:build. Plain (alias-less) deps are always warmed;
#                  each alias combination resolves its own basis. When no
#                  --alias is given the default list is :test :test:build
#                  (the historical focus trio); passing any --alias replaces
#                  that default.
#
# The context is a scratch directory assembling the tracked files plus the
# copied deps.edn files — symlinks pointing outside the build context are
# rejected by docker's COPY, so the files are always real copies here. The
# image is always freshly built from the repo; only layers that changed
# re-execute.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

die() { echo "build-image: $*" >&2; exit 1; }

DIRS=()
ALIASES=()
add_dir() {
	[ -d "$1" ] || die "--dir '$1' is not a directory"
	[ -r "$1/deps.edn" ] || die "missing $1/deps.edn"
	DIRS+=("$(cd "$1" && pwd -P)")
}
add_alias() {
	case "$1" in
	:*) ALIASES+=("$1") ;;
	*) ALIASES+=(":$1") ;;
	esac
}

while [ $# -gt 0 ]; do
	case "$1" in
	--dir)
		[ $# -ge 2 ] || die "--dir needs an argument"
		add_dir "$2"; shift 2 ;;
	--dir=*) add_dir "${1#--dir=}"; shift ;;
	--alias)
		[ $# -ge 2 ] || die "--alias needs an argument"
		add_alias "$2"; shift 2 ;;
	--alias=*) add_alias "${1#--alias=}"; shift ;;
	*) die "unknown argument '$1' (usage: build-image.sh [--dir DIR]... [--alias ALIAS]...)" ;;
	esac
done

# Default alias list when none is given: the historical focus trio
# (base deps + :test + :test:build). Any --alias replaces it.
if [ "${#ALIASES[@]}" -eq 0 ]; then
	ALIASES=(:test :test:build)
fi

BUILD_DIR="$(mktemp -d /tmp/eca-image-build.XXXXXX)"
trap 'rm -rf "$BUILD_DIR"' EXIT

cp "$REPO/images/clojure/Dockerfile" "$BUILD_DIR/Dockerfile"
cp "$REPO/images/clojure/eca-dev-jvm.edn" "$BUILD_DIR/eca-dev-jvm.edn"

# Always create prewarm/ so COPY succeeds with zero projects (empty dir).
mkdir -p "$BUILD_DIR/prewarm"
n=0
for d in ${DIRS[@]+"${DIRS[@]}"}; do
	n=$((n + 1))
	mkdir -p "$BUILD_DIR/prewarm/$n"
	cp "$d/deps.edn" "$BUILD_DIR/prewarm/$n/deps.edn"
done

ALIAS_STR=""
if [ "${#ALIASES[@]}" -gt 0 ]; then
	ALIAS_STR="${ALIASES[*]}"
fi

DIRS_STR=""
if [ "${#DIRS[@]}" -gt 0 ]; then
	DIRS_STR="${DIRS[*]}"
fi

echo "==> building eca-clojure:latest"
echo "    repo:     $REPO"
echo "    projects: ${n} pre-warm dir(s) ${DIRS_STR:-none}"
echo "    aliases:  ${ALIAS_STR:-none}"

DOCKER_BUILDKIT=1 docker build -t eca-clojure:latest \
	--build-arg "PREWARM_ALIASES=$ALIAS_STR" \
	"$BUILD_DIR"
docker save eca-clojure:latest | msb load -t eca-clojure:latest
echo "build-image: OK (eca-clojure:latest)"
