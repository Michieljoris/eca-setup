#!/usr/bin/env bash
# check-services.sh — health gate for the repo-managed user services.
#
# Usage:
#   ./scripts/check-services.sh          check every unit derived from
#                                        the repo's systemd/*.service files
#   ./scripts/check-services.sh <unit>   check one unit
#
# Per unit: active + enabled state, and an HTTP probe where the service
# owns a loopback port. Exits 1 if anything is inactive, disabled, or its
# probe fails. Run on the host: the ECA sandbox has no user-bus socket.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# unit -> "port:path" probe URL (units without an entry are state-checked only)
probe_url() {
	case "$1" in
		kagi-mcp)         echo "5555:/healthz" ;;
		kiwix-mcp)        echo "5556:/healthz" ;;
		distill-mcp)      echo "5557:/healthz" ;;
		eca-changes-web)  echo "8642:/" ;;
		llmhub)           echo "8377:/" ;;
		jai-net)          echo "3128:/" ;;  # proxy port: any HTTP answer counts
		jai-monitoring)   echo "8737:/" ;;  # jai-watch-view child; audit-view is 8741
		*)                echo "" ;;
	esac
}

if [ "$#" -gt 0 ]; then
	UNITS=("$@")
else
	UNITS=()
	for f in "$REPO"/systemd/*.service; do
		UNITS+=("$(basename "$f" .service)")
	done
fi

FAIL=0
for u in "${UNITS[@]}"; do
	u="${u%.service}"
	state="$(systemctl --user is-active "$u" 2>&1)" || true
	enabled="$(systemctl --user is-enabled "$u" 2>&1)" || true
	line="$(printf '%-22s active=%-9s enabled=%s' "$u" "$state" "$enabled")"

	probe="$(probe_url "$u")"
	if [ -n "$probe" ]; then
		url="http://127.0.0.1:${probe%%:*}${probe#*:}"
		code="$(curl -s -o /dev/null -m 3 -w '%{http_code}' "$url" 2>/dev/null)" || code="000"
		line="$line  $url -> $code"
		if [ "$code" = "000" ]; then
			FAIL=1
		fi
	fi

	[ "$state" = "active" ] || FAIL=1
	[ "$enabled" = "enabled" ] || FAIL=1
	echo "$line"
done

echo
if [ "$FAIL" = 1 ]; then
	echo "services: problems found — see the lines above" >&2
	exit 1
fi
echo "services: OK"