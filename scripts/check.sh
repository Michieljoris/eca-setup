#!/usr/bin/env bash
# check.sh — standalone verification for the ECA setup repo.
# Fails loudly on anything unhealthy; run from anywhere.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> repo: $REPO"

echo "==> config.json parses"
python3 -m json.tool "$REPO/eca-config/config.json" > /dev/null
echo "  ok"

echo "==> overrides parse"
python3 -m json.tool "$REPO/images/eca-sandbox-overrides.json" > /dev/null
echo "  ok"

echo "==> no credential values in the tracked config"
if grep -E 'sk-[A-Za-z0-9]|Bearer[[:space:]]' "$REPO/eca-config/config.json" > /dev/null; then
	echo "check: suspicious credential-looking content in config.json" >&2
	exit 1
fi
echo "  ok"

echo "==> the secrets example has no values"
if grep -v -E '^\s*#|^\s*$' "$REPO/.env.example" | grep -vE '^[A-Z0-9_]+=$' > /dev/null; then
	echo "check: .env.example contains a value — must be empty" >&2
	exit 1
fi
echo "  ok"

echo "==> systemd units verify"
# systemd-analyze re-parses the whole system unit database on every run and
# reprints fixup warnings for vendor units that use legacy PIDFile=/var/run/
# paths (here: vsmserver, vsmagent, tlwebadm, tlwebaccess). Those lines are
# environmental noise, identical for any unit verified; drop them so real
# diagnostics stand out, and keep everything else.
verify_rc=0
verify_log="$(systemd-analyze verify \
	"$REPO/systemd/kagi-mcp.service" \
	"$REPO/systemd/kiwix-mcp.service" \
	"$REPO/systemd/distill-mcp.service" \
	"$REPO/systemd/eca-changes-web.service" \
	"$REPO/systemd/jai-monitoring.service" \
	"$REPO/systemd/jai-net.service" \
	"$REPO/systemd/llmhub.service" 2>&1)" || verify_rc=$?
printf '%s\n' "$verify_log" | grep -v 'legacy directory /var/run/' || true
if [ "$verify_rc" -ne 0 ]; then
	echo "check: systemd-analyze verify failed (rc=$verify_rc)" >&2
	exit 1
fi
echo "  ok"

echo "==> wrapper scripts syntax"
for f in "$REPO/bin/eca-msb" "$REPO/bin/eca-jailed" "$REPO/bin/kagi-mcp-bridge" "$REPO/bin/eca-repl" "$REPO/bin/eca-flowstorm" "$REPO/bin/eca-reveal" "$REPO/bin/jai-monitoring-start" "$REPO/bin/jai-watch"; do
	bash -n "$f"
done
for f in "$REPO"/scripts/*.sh; do
	bash -n "$f"
done
echo "  ok"

echo "==> python scripts compile"
for f in "$REPO/bin/jai-watch-view" "$REPO/bin/audit-view" "$REPO/bin/jai-net-log.py" "$REPO/llmhub/llmhub.py" "$REPO/llmhub/fake-backend.py"; do
	python3 -m py_compile "$f"
done
find "$REPO" -name __pycache__ -type d -exec rm -rf {} +
echo "  ok"

echo "==> live paths resolve (symlinks)"
for l in \
	"$HOME/.config/eca" \
	"$HOME/.local/bin/eca-msb" \
	"$HOME/.local/bin/eca-jailed" \
	"$HOME/.local/bin/kagi-mcp-bridge" \
	"$HOME/.local/bin/eca-repl" \
	"$HOME/.local/bin/eca-flowstorm" \
	"$HOME/.local/bin/eca-reveal" \
	"$HOME/.local/bin/jai-monitoring-start" \
	"$HOME/.local/bin/jai-watch" \
	"$HOME/.local/bin/jai-watch-view" \
	"$HOME/.local/bin/audit-view" \
	"$HOME/.config/jai-net/log.py" \
	"$HOME/.config/systemd/user/kagi-mcp.service" \
	"$HOME/.config/systemd/user/kiwix-mcp.service" \
	"$HOME/.config/systemd/user/distill-mcp.service" \
	"$HOME/.config/systemd/user/eca-changes-web.service" \
	"$HOME/.config/systemd/user/jai-monitoring.service" \
	"$HOME/.config/systemd/user/jai-net.service" \
	"$HOME/.config/systemd/user/llmhub.service" \
	"$HOME/.local/share/eca-images/eca-sandbox-overrides.json"; do
	if [ ! -e "$l" ]; then
		echo "check: missing live path: $l" >&2
		exit 1
	fi
done
echo "  ok"

echo "==> no secrets/env files reachable in the repo"
if find "$REPO" -name "*.env" ! -name ".env.example" -not -path "*/.git/*" | grep . > /dev/null; then
	echo "check: found .env files in the repo" >&2
	exit 1
fi
echo "  ok"

echo "check: OK"
