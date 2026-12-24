#!/usr/bin/env bash
# check-services.sh — health gate for the repo-managed user services.
#
# Usage:
#   ./scripts/check-services.sh          check every unit derived from
#                                        the repo's systemd/*.service files
#   ./scripts/check-services.sh <unit>   check one unit
#
# Per unit: active + enabled state, and a probe where the service owns a port
# or speaks proxy (see probe_url below). Exits 1 if anything is inactive,
# disabled, or its probe never answered. Run on the host: the ECA sandbox has
# no user-bus socket.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# unit -> "mode|url[|target]" probe (units without an entry are state-checked
# only). mode http: plain GET on the unit's own port. mode mcp: POST a minimal
# MCP initialize request and require HTTP 200. mode proxy: GET through the unit
# as an HTTP proxy, which is the request a forward proxy understands; an
# origin-form GET to a proxy port answers 502 "Request destination unknown"
# even when the proxy is perfectly healthy.
#
# The llmhub dashboard runs this script on an interval (default 15 s), so every
# probe lands in whatever the probed service logs. Probes therefore target
# something that answers quietly: the supergateway MCP services own a /healthz
# route, fetch-mcp answers initialize without fetching a URL, and jai-net owns
# a host the proxy answers itself.
probe_url() {
	case "$1" in
		kagi-mcp)         echo "http|http://127.0.0.1:5555/healthz" ;;
		kiwix-mcp)        echo "http|http://127.0.0.1:5556/healthz" ;;
		fetch-mcp)        echo "mcp|http://127.0.0.1:5558/mcp" ;;
		eca-changes-web)  echo "http|http://127.0.0.1:8642/" ;;
		llmhub)           echo "http|http://127.0.0.1:8377/" ;;
		# PROBE_HOST in bin/jai-net-log.py: the addon replies 200 without a DNS
		# lookup or an upstream hop, and writes no audit record, so 000 here
		# means "proxy down" and nothing else.
		jai-net)          echo "proxy|http://127.0.0.1:3128|http://healthcheck.jai-net/" ;;
		# Same PROBE_HOST trick, but through the MCP proxy, whose addon is
		# bin/jai-net-log.py only: no allowlist, so the probe is answered and
		# logged in ~/jai-net/audit-mcp.jsonl.
		jai-net-mcp)      echo "proxy|http://127.0.0.1:3129|http://healthcheck.jai-net/" ;;
		jai-monitoring)   echo "http|http://127.0.0.1:8737/" ;;  # jai-watch-view child; audit-view is 8741
		textfold-serve)   echo "http|http://127.0.0.1:3017/" ;;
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
		mode="${probe%%|*}"
		rest="${probe#*|}"
		if [ "$mode" = "proxy" ]; then
			px="${rest%%|*}"
			target="${rest#*|}"
			code="$(curl -s -o /dev/null -m 5 -x "$px" -w '%{http_code}' "$target" 2>/dev/null)" || code="000"
			line="$line  $target via $px -> $code"
		elif [ "$mode" = "mcp" ]; then
			code="$(curl -s -o /dev/null -m 5 -w '%{http_code}' \
				-H 'Content-Type: application/json' \
				-H 'Accept: application/json, text/event-stream' \
				--data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"check-services","version":"1"}}}' \
				"$rest" 2>/dev/null)" || code="000"
			line="$line  $rest MCP initialize -> $code"
		else
			code="$(curl -s -o /dev/null -m 3 -w '%{http_code}' "$rest" 2>/dev/null)" || code="000"
			line="$line  $rest -> $code"
		fi
		if [ "$code" = "000" ]; then
			FAIL=1
		fi
		if [ "$mode" = "mcp" ] && [ "$code" != "200" ]; then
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