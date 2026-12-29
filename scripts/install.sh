#!/usr/bin/env bash
# install.sh — wire the eca-setup repo into the live system.
#
# Usage:
#   ./scripts/install.sh           create the symlinks, enable+start units, verify
#   ./scripts/install.sh --check   report what is missing / present; no changes
#   ./scripts/install.sh --force   also replace stray live files/dirs that are
#                                  NOT symlinks to the repo, keeping a backup
#                                  next to each as <path>.repo-bak
#
# The installer does NOT install prerequisites (msb, node/npx, docker/image
# load) and does NOT fill in secrets — those are reported when missing.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

DRY=0
FORCE=0
for a in "$@"; do
	case "$a" in
		--check|--dry-run) DRY=1 ;;
		--force|-f)        FORCE=1 ;;
		*) echo "usage: install.sh [--check] [--force]" >&2; exit 2 ;;
	esac
done

FAIL=0
info() { printf '  %s\n' "$*"; }
fail() { printf '  MISSING: %s\n' "$*" >&2; FAIL=1; }

# --- 1. prerequisites ---------------------------------------------------
echo "==> prerequisites"
if command -v msb >/dev/null 2>&1; then
	info "msb: $(command -v msb)"
else
	fail "msb not found in PATH — install microsandbox first"
fi
if command -v npx >/dev/null 2>&1; then
	info "npx: $(command -v npx)"
else
	info "npx not on PATH — the bridges need a node-derived npx (e.g. via mise)"
fi

# The secrets directory is masked from the jail (jai/eca.conf: mask
# .config/eca-secrets), so only host-side processes can read it. File mode is
# not the control: the jail runs at the host uid.
SECRETS_DIR="$HOME/.config/eca-secrets"
SECRETS="$SECRETS_DIR/eca-secrets.env"
if [ -d "$SECRETS_DIR" ] && [ -r "$SECRETS" ]; then
	info "secrets file: present (never printed or copied)"
else
	fail "missing $SECRETS — create $SECRETS_DIR (chmod 700) and the file by hand (OPENROUTER_API_KEY + KAGI_MCP_TOKEN + MOONSHOT_API_KEY, chmod 600)"
fi

# Machine-specific inputs: the bridge shim and the units pin absolute paths
# (node npx and the uv-installed kagimcp binary). The shim and units are
# repo-tracked, but the machine-specific values are not portable — verify the
# real paths exist and report them if not.
if [ -f "$HOME/.local/share/mise/installs/node/latest/bin/npx" ]; then
	info "node npx: mise layout present"
else
	info "note: node npx not at the expected mise path — the shim and units pin absolute paths"
fi

if command -v jai >/dev/null 2>&1; then
	info "jai: $(command -v jai)"
else
	fail "jai not found in PATH — eca-jailed needs it to run the ECA server"
fi

for tool in pasta nft; do
	if command -v "$tool" >/dev/null 2>&1; then
		info "$tool: $(command -v "$tool")"
	else
		fail "$tool not found in PATH — eca-jailed network isolation needs it"
	fi
done

# The jail's nft chain logs denied packets with the eca-netns-deny prefix, but
# netfilter only keeps a logger for the init network namespace unless
# nf_log_all_netns is set. pasta puts the chain in a child namespace, so with
# the default 0 the log verdict is inert: packets are still dropped and still
# counted, but journalctl -k -g 'eca-netns-deny' returns nothing.
if [ "$(cat /proc/sys/net/netfilter/nf_log_all_netns 2>/dev/null)" = 1 ]; then
	info "nf_log_all_netns: 1 (denial records reach the journal)"
elif [ -e /etc/sysctl.d/99-eca-netns-logging.conf ]; then
	info "note: nf_log_all_netns is $(cat /proc/sys/net/netfilter/nf_log_all_netns 2>/dev/null) — /etc/sysctl.d/99-eca-netns-logging.conf exists but has not been applied; run: sudo sysctl --system"
else
	fail "nf_log_all_netns is $(cat /proc/sys/net/netfilter/nf_log_all_netns 2>/dev/null) — denied packets in the jail namespace are dropped silently. Persist it: echo 'net.netfilter.nf_log_all_netns=1' | sudo tee /etc/sysctl.d/99-eca-netns-logging.conf >/dev/null && sudo sysctl --system"
fi

if [ -x "$HOME/.local/bin/mitmdump" ]; then
	info "mitmdump: present (jai-net proxy)"
else
	info "note: mitmdump binary not at ~/.local/bin/mitmdump — jai-net.service needs it (pip/uv install; mitmproxy ships mitmdump, mitmweb and mitmproxy together)"
fi

# clj-surgeon toolchain (bin/clj-surgeon wrapper): native bb + clj-kondo +
# the analyzer gate in ~/.local/bin, and the clone the wrapper execs.
for tool in bb clj-kondo clj-kondo-admission; do
	if command -v "$tool" >/dev/null 2>&1; then
		info "$tool: $(command -v "$tool")"
	else
		info "note: $tool not on PATH — clj-surgeon structural ops will fail (install: GitHub release binaries + resources/clj-kondo-admission.py from the clone)"
	fi
done
if [ -d "$HOME/src/clojure/clj-surgeon/src" ]; then
	info "clj-surgeon clone: ~/src/clojure/clj-surgeon"
else
	info "note: clj-surgeon clone missing — git clone https://github.com/realgenekim/clj-surgeon ~/src/clojure/clj-surgeon"
fi

# --- 2. links -----------------------------------------------------------
echo "==> links"

link() {
	local live="$1" target="$2"
	if [ -L "$live" ] && [ "$(readlink "$live")" = "$target" ]; then
		info "ok      $live"
		return 0
	fi
	if [ -e "$live" ] || [ -L "$live" ]; then
		if [ "$FORCE" != 1 ]; then
			fail "$live exists and is NOT a symlink to the repo — refusing to replace it (rerun with --force)"
			return 1
		fi
		if [ "$DRY" = 1 ]; then
			info "would-replace $live -> $target (backup: $live.repo-bak)"
			return 0
		fi
		# Keep the stray copy next to the link; a previous backup is replaced.
		mv -f "$live" "$live.repo-bak"
		ln -sn "$target" "$live"
		info "replaced $live -> $target (backup: $live.repo-bak)"
		return 0
	fi
	if [ "$DRY" = 1 ]; then
		info "would-link $live -> $target"
		return 0
	fi
	mkdir -p "$(dirname "$live")"
	ln -s "$target" "$live"
	info "linked   $live -> $target"
}

link "$HOME/.config/eca"                                     "$REPO/eca-config"      || true
# Desktop preferences: the desktop owns ~/.eca-desktop (binary, sessions), so
# only the preferences file is linked into the repo, not the whole directory.
link "$HOME/.eca-desktop/preferences.json"                   "$REPO/eca-config/eca-desktop/preferences.json" || true
link "$HOME/.local/bin/eca-jailed"                     "$REPO/bin/eca-jailed"         || true
link "$HOME/.local/bin/eca-msb"                        "$REPO/bin/eca-msb"           || true
link "$HOME/.local/bin/eca-secret-get"                 "$REPO/bin/eca-secret-get"    || true
link "$HOME/.local/bin/kagi-mcp-bridge"                 "$REPO/bin/kagi-mcp-bridge"    || true

link "$HOME/.local/bin/eca-clj-repl"                   "$REPO/bin/eca-clj-repl"       || true
link "$HOME/.local/bin/clj-surgeon"                    "$REPO/bin/clj-surgeon"         || true
link "$HOME/.local/bin/eca-flowstorm"                  "$REPO/bin/eca-flowstorm"       || true
link "$HOME/.local/bin/eca-reveal"                     "$REPO/bin/eca-reveal"          || true
link "$HOME/.local/bin/eca-changes"                    "$REPO/bin/eca-changes"         || true
link "$HOME/.local/bin/jai-monitoring-start"           "$REPO/bin/jai-monitoring-start" || true
link "$HOME/.local/bin/jai-watch"                      "$REPO/bin/jai-watch"            || true
link "$HOME/.local/bin/jai-watch-view"                 "$REPO/bin/jai-watch-view"       || true
link "$HOME/.local/bin/audit-view"                     "$REPO/bin/audit-view"           || true
link "$HOME/.config/jai-net/log.py"                    "$REPO/bin/jai-net-log.py"       || true
# The jail proxy's destination allowlist and the addon that enforces it.
link "$HOME/.config/jai-net/allow.py"                  "$REPO/bin/jai-net-allow.py"      || true
link "$HOME/.config/jai-net/allowlist.txt"             "$REPO/bin/jai-net-allowlist.txt" || true

# The jail needs only the mitmproxy CA public certificate; the private key and
# the other five files in ~/.mitmproxy belong to the host-side proxies. Copy the
# cert into the jai-net config dir, which the jail sees read-only, and refresh it
# whenever the CA changes so a rotated CA cannot break TLS inside the jail.
MITM_CA_SRC="$HOME/.mitmproxy/mitmproxy-ca-cert.pem"
MITM_CA_DST="$HOME/.config/jai-net/mitmproxy-ca-cert.pem"
if [ ! -r "$MITM_CA_SRC" ]; then
	fail "$MITM_CA_SRC missing — run mitmdump once so the CA is generated"
elif [ ! -e "$MITM_CA_DST" ] || ! cmp -s "$MITM_CA_SRC" "$MITM_CA_DST"; then
	if [ "$DRY" = 1 ]; then
		info "would-copy $MITM_CA_SRC -> $MITM_CA_DST"
	else
		mkdir -p "$(dirname "$MITM_CA_DST")"
		cp -f "$MITM_CA_SRC" "$MITM_CA_DST"
		info "copied  $MITM_CA_DST (jail-visible CA cert)"
	fi
else
	info "ok      $MITM_CA_DST"
fi

# The jail has no DNS, so dep fetches go through the jai-net proxy. The Clojure
# CLI resolver reads proxies from a Maven settings.xml, not from the JVM proxy
# properties, so the repo master has to be copied to the directory maven.home
# points at in jai/eca.conf. ~/.cache/eca is granted to the jail (dir .cache/eca
# in eca.conf), which is what makes the copy visible inside.
MAVEN_SETTINGS_SRC="$REPO/jai/maven-settings.xml"
MAVEN_SETTINGS_DST="$HOME/.cache/eca/maven/conf/settings.xml"
if [ ! -e "$MAVEN_SETTINGS_DST" ] || ! cmp -s "$MAVEN_SETTINGS_SRC" "$MAVEN_SETTINGS_DST"; then
	if [ "$DRY" = 1 ]; then
		info "would-copy $MAVEN_SETTINGS_SRC -> $MAVEN_SETTINGS_DST"
	else
		mkdir -p "$(dirname "$MAVEN_SETTINGS_DST")"
		cp -f "$MAVEN_SETTINGS_SRC" "$MAVEN_SETTINGS_DST"
		info "copied  $MAVEN_SETTINGS_DST (jail maven proxy settings)"
	fi
else
	info "ok      $MAVEN_SETTINGS_DST"
fi

link "$HOME/.config/systemd/user/kagi-mcp.service"     "$REPO/systemd/kagi-mcp.service"   || true
link "$HOME/.config/systemd/user/kiwix-mcp.service"   "$REPO/systemd/kiwix-mcp.service"   || true
link "$HOME/.config/systemd/user/fetch-mcp.service"    "$REPO/systemd/fetch-mcp.service"    || true

link "$HOME/.config/systemd/user/eca-changes-web.service" "$REPO/systemd/eca-changes-web.service" || true
link "$HOME/.config/systemd/user/jai-monitoring.service" "$REPO/systemd/jai-monitoring.service" || true
link "$HOME/.config/systemd/user/jai-net.service"      "$REPO/systemd/jai-net.service"      || true
link "$HOME/.config/systemd/user/jai-net-mcp.service"  "$REPO/systemd/jai-net-mcp.service"  || true
link "$HOME/.config/systemd/user/llmhub.service"       "$REPO/systemd/llmhub.service"       || true
link "$HOME/.config/systemd/user/textfold-serve.service" "$REPO/systemd/textfold-serve.service" || true
# llmhub config: the repo copy (llmhub/config.toml) is the tracked master;
# the live path is a symlink to it. A stray live file is kept as
# config.toml.repo-bak under --force; without --force the installer only
# reports, so machine-local edits are never silently discarded.
link "$HOME/.config/llmhub/config.toml"                "$REPO/llmhub/config.toml"           || true

# RAPL: llmhub's user unit reads CPU package power from
# /sys/class/powercap/intel-rapl:0/energy_uj, which is root-only by default.
if [ ! -e /etc/udev/rules.d/60-powercap.rules ]; then
	fail "/etc/udev/rules.d/60-powercap.rules missing — copy scripts/60-powercap.rules there (sudo) and run: sudo udevadm control --reload && sudo udevadm trigger -s powercap"
else
	info "udev rule: /etc/udev/rules.d/60-powercap.rules present"
fi

# llmhub's Disks panel shells out to smartctl for the SMART wear counters,
# which need root; a passwordless sudoers rule keeps the user service quiet.
if [ ! -e /etc/sudoers.d/llmhub-smartctl ]; then
	fail "/etc/sudoers.d/llmhub-smartctl missing — run: sudo install -m 440 -o root -g root scripts/llmhub-smartctl.sudoers /etc/sudoers.d/llmhub-smartctl (llmhub Disks panel)"
else
	info "sudoers: /etc/sudoers.d/llmhub-smartctl present"
fi
link "$HOME/.local/share/eca-images/eca-sandbox-overrides.json" "$REPO/images/eca-sandbox-overrides.json" || true

# jai configuration. jai resolves $JAI_CONFIG_DIR (default ~/.jai) on the host,
# and it picks the config file from the *cmd* argument, not from -j, so
# eca-jailed passes --conf explicitly; the files below must therefore be at
# those host paths. A casual jail masks ~/.jai with a private root-owned tmpfs,
# so run this installer from a host shell — from inside the sandbox the links
# would be created in the mask and disappear with the jail.
# .defaults, default.conf and default.jail are jai-generated and stay untracked.
link "$HOME/.jai/eca.conf"                                     "$REPO/jai/eca.conf"       || true
link "$HOME/.jai/eca.jail"                                     "$REPO/jai/eca.jail"       || true
link "$HOME/.jai/.jairc"                                       "$REPO/jai/.jairc"         || true
link "$HOME/.jai/eca-netns.sh"                                 "$REPO/jai/eca-netns.sh"   || true
link "$HOME/.jai/changes.ignore"                               "$REPO/jai/changes.ignore" || true

# --- 3. units -----------------------------------------------------------
echo "==> systemd units"
UNITS="kagi-mcp.service kiwix-mcp.service fetch-mcp.service eca-changes-web.service jai-monitoring.service jai-net.service jai-net-mcp.service llmhub.service textfold-serve.service"
if [ "$DRY" = 1 ]; then
	for u in $UNITS; do
		info "$u: $(systemctl --user is-active "$u" 2>/dev/null || echo unknown)"
	done
else
	systemctl --user daemon-reload
	systemctl --user enable --now --quiet $UNITS
	info "enabled and started: $UNITS"
fi

# --- 4. verify -----------------------------------------------------------
echo "==> repo checks"
if ! "$REPO/scripts/check.sh"; then
	fail "repo checks failed — see the output above"
fi

echo
if [ "${FAIL:-0}" = 1 ]; then
	echo "install: problems found — see the output above" >&2
	exit 1
fi

if [ "$DRY" = 1 ]; then
	echo "install: check complete (no changes made)"
else
	echo "install: OK"
fi
