#!/usr/bin/env bash
# reload.sh — (re)start every repo-managed user service.
#
# Usage:
#   ./scripts/reload.sh          daemon-reload, then restart all units
#   ./scripts/reload.sh <unit>   restart one unit (with its .service suffix
#                                allowed); daemon-reload still runs first
#
# The unit list is derived from the repo's systemd/*.service files, so a new
# unit only needs to be added there. Run on the host: the ECA sandbox has no
# user-bus socket.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [ "$#" -gt 0 ]; then
	UNITS=("$@")
else
	UNITS=()
	for f in "$REPO"/systemd/*.service; do
		UNITS+=("$(basename "$f" .service)")
	done
fi

systemctl --user daemon-reload
systemctl --user restart "${UNITS[@]}"
echo "restarted: ${UNITS[*]}"
systemctl --user is-active "${UNITS[@]}" --no-pager