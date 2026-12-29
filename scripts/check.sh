#!/usr/bin/env bash
# check.sh — standalone verification for the ECA setup repo.
# Fails loudly on anything unhealthy; run from anywhere.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> repo: $REPO"

echo "==> config.json parses"
python3 -m json.tool "$REPO/eca-config/config.json" >/dev/null
echo "  ok"

echo "==> desktop preferences parse"
python3 -m json.tool "$REPO/eca-config/eca-desktop/preferences.json" >/dev/null
echo "  ok"

echo "==> overrides parse"
python3 -m json.tool "$REPO/images/eca-sandbox-overrides.json" >/dev/null
echo "  ok"

echo "==> no credential values in the tracked config"
if grep -E 'sk-[A-Za-z0-9]|Bearer[[:space:]]' "$REPO/eca-config/config.json" >/dev/null; then
	echo "check: suspicious credential-looking content in config.json" >&2
	exit 1
fi
echo "  ok"

echo "==> the secrets example has no values"
if grep -v -E '^\s*#|^\s*$' "$REPO/.env.example" | grep -vE '^[A-Z0-9_]+=$' >/dev/null; then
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
	"$REPO/systemd/fetch-mcp.service" \
	"$REPO/systemd/eca-changes-web.service" \
	"$REPO/systemd/jai-monitoring.service" \
	"$REPO/systemd/jai-net.service" \
	"$REPO/systemd/jai-net-mcp.service" \
	"$REPO/systemd/llmhub.service" \
	"$REPO/systemd/textfold-serve.service" 2>&1)" || verify_rc=$?
printf '%s\n' "$verify_log" | grep -v 'legacy directory /var/run/' || true
if [ "$verify_rc" -ne 0 ]; then
	echo "check: systemd-analyze verify failed (rc=$verify_rc)" >&2
	exit 1
fi
echo "  ok"

echo "==> fetch-mcp wiring"
if ! grep -Fq 'mcp-fetch-server@2.0.1' "$REPO/systemd/fetch-mcp.service" ||
	! grep -Fq 'NODE_EXTRA_CA_CERTS=/home/mj/.mitmproxy/mitmproxy-ca-cert.pem' "$REPO/systemd/fetch-mcp.service" ||
	! grep -Fq -- '--host 127.0.0.1 --port 5558' "$REPO/systemd/fetch-mcp.service"; then
	echo "check: fetch-mcp.service is missing its pinned package, CA, or loopback endpoint" >&2
	exit 1
fi
if ! grep -Fq 'http://localhost:5558/mcp' "$REPO/eca-config/config.json"; then
	echo "check: config.json does not expose the fetch MCP endpoint" >&2
	exit 1
fi
if ! grep -Fq 'HOST_PORTS="47831 47832 8000 8377 8888 5555 5556 5558"' "$REPO/bin/eca-msb"; then
	echo "check: eca-msb HOST_PORTS does not match the provider/MCP/proxy set" >&2
	exit 1
fi
echo "  ok"

echo "==> jai-net proxies"
# 3128 carries jail traffic behind a destination allowlist; 3129 carries host
# MCP bridge traffic with no allowlist and its own audit log. Both must stay
# wired, or the jail proxy becomes an open forward proxy again and the bridges
# lose their logging.
if ! grep -Fq -- '-s %h/.config/jai-net/allow.py' "$REPO/systemd/jai-net.service" ||
	! grep -Fq -- '--listen-port 3128' "$REPO/systemd/jai-net.service"; then
	echo "check: jai-net.service is not the allowlisted jail proxy on 3128" >&2
	exit 1
fi
if ! grep -Fq -- '--listen-port 3129' "$REPO/systemd/jai-net-mcp.service" ||
	! grep -Fq 'JAI_NET_AUDIT_LOG=/home/mj/jai-net/audit-mcp.jsonl' "$REPO/systemd/jai-net-mcp.service"; then
	echo "check: jai-net-mcp.service is not the MCP proxy on 3129 with its own log" >&2
	exit 1
fi
for unit in kagi-mcp fetch-mcp; do
	if ! grep -Fq 'http://127.0.0.1:3129' "$REPO/systemd/$unit.service"; then
		echo "check: $unit.service does not send its outbound calls to the MCP proxy" >&2
		exit 1
	fi
	if grep -Fq '127.0.0.1:3128' "$REPO/systemd/$unit.service"; then
		echo "check: $unit.service still points at the jail proxy on 3128" >&2
		exit 1
	fi
done
for entry in openrouter.ai registry.npmjs.org repo1.maven.org repo.clojars.org 'localhost:8377'; do
	if ! grep -Fxq "$entry" "$REPO/bin/jai-net-allowlist.txt"; then
		echo "check: jai-net-allowlist.txt is missing $entry" >&2
		exit 1
	fi
done
# Loopback must never be allowed wholesale: the proxy runs on the host, so a
# bare localhost rule would reach every host loopback service and bypass the
# nft chain in jai/eca-netns.sh.
if grep -Eqx 'localhost|127\.0\.0\.1' "$REPO/bin/jai-net-allowlist.txt"; then
	echo "check: jai-net-allowlist.txt allows loopback without a port" >&2
	exit 1
fi
echo "  ok"

# The repo-hosted apps (llmhub, eca-changes-web) are started by their units
# under an absolute path, because the units are symlinked into
# ~/.config/systemd/user and cannot be relative. Verify those paths still land
# inside THIS repo: a moved or renamed checkout would otherwise only show up as
# a unit failing to start.
echo "==> unit ExecStart repo paths exist"
unit_repo_paths=0
while IFS= read -r tok; do
	if [ ! -e "$tok" ]; then
		echo "check: a unit's ExecStart points at missing $tok" >&2
		exit 1
	fi
	unit_repo_paths=$((unit_repo_paths + 1))
done < <(grep -ho "$REPO[^ \"]*" "$REPO"/systemd/*.service | sort -u)
if [ "$unit_repo_paths" -lt 2 ]; then
	echo "check: found only $unit_repo_paths repo paths in the units; expected llmhub + eca-changes-web" >&2
	exit 1
fi
echo "  ok ($unit_repo_paths paths)"

echo "==> wrapper scripts syntax"
for f in "$REPO/bin/eca-msb" "$REPO/bin/eca-jailed" "$REPO/bin/kagi-mcp-bridge" "$REPO/bin/eca-clj-repl" "$REPO/bin/eca-flowstorm" "$REPO/bin/eca-reveal" "$REPO/bin/eca-changes" "$REPO/bin/jai-monitoring-start" "$REPO/bin/jai-watch"; do
	bash -n "$f"
done
bash -n "$REPO/jai/eca-netns.sh"
for f in "$REPO"/scripts/*.sh; do
	bash -n "$f"
done
if ! grep -Fq '"-Duser.home=$HOME"' "$REPO/bin/eca-jailed" || ! grep -Fq '"-Duser.name=$ECA_HOST_USER"' "$REPO/bin/eca-jailed"; then
	echo "check: eca-jailed does not preserve native ECA user.home and user.name" >&2
	exit 1
fi
for pattern in 'def http_connected' 'def http_connect_error' 'def tcp_message' 'def tcp_end' 'def tcp_error'; do
	if ! grep -Fq "$pattern" "$REPO/bin/jai-net-log.py"; then
		echo "check: jai-net-log.py is missing $pattern" >&2
		exit 1
	fi
done
if ! grep -Fq '"exclude_src": ["server"]' "$REPO/bin/audit-view"; then
	echo "check: audit-view must show response and tunnel records by default" >&2
	exit 1
fi
# The guest rules are written as ordinary bash inside eca_netns_guest_main() and
# shipped into the namespace with `declare -f`, so the deny prefix carries no
# escaped quotes any more.
if ! grep -Fq 'declare -f eca_netns_guest_main' "$REPO/jai/eca-netns.sh"; then
	echo "check: eca-netns.sh does not ship the guest rules into the namespace" >&2
	exit 1
fi
if ! grep -Fq 'eca-netns-deny' "$REPO/jai/eca-netns.sh"; then
	echo "check: eca-netns.sh is missing denial logging" >&2
	exit 1
fi
if ! grep -Fq 'tcp dport 5555-5556 accept' "$REPO/jai/eca-netns.sh" ||
	! grep -Fq 'tcp dport 5558 accept' "$REPO/jai/eca-netns.sh"; then
	echo "check: eca-netns.sh does not admit the loopback MCP bridge ports" >&2
	exit 1
fi
if grep -Fq 'dport 5557' "$REPO/jai/eca-netns.sh"; then
	echo "check: eca-netns.sh still admits the removed distill port 5557" >&2
	exit 1
fi
echo "  ok"

echo "==> python scripts compile"
for f in "$REPO/bin/jai-watch-view" "$REPO/bin/audit-view" "$REPO/bin/jai-net-log.py" "$REPO/bin/jai-net-allow.py" "$REPO/llmhub/llmhub.py" "$REPO/llmhub/fake-backend.py" "$REPO/eca-changes-web/server.py"; do
	python3 -m py_compile "$f"
done
# __pycache__ never lives under .git, and pruning it also keeps find away from
# the object database, where the jail's overlayfs can leave a dangling readdir
# entry (a name that lists but does not stat). The cleanup is cosmetic, so a
# failed traversal must not fail the gate.
find "$REPO" -name .git -prune -o -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
echo "  ok"

echo "==> live paths resolve (symlinks)"
for l in \
	"$HOME/.config/eca" \
	"$HOME/.eca-desktop/preferences.json" \
	"$HOME/.local/bin/eca-msb" \
	"$HOME/.local/bin/eca-jailed" \
	"$HOME/.local/bin/kagi-mcp-bridge" \
	"$HOME/.local/bin/eca-flowstorm" \
	"$HOME/.local/bin/eca-reveal" \
	"$HOME/.local/bin/eca-changes" \
	"$HOME/.local/bin/jai-monitoring-start" \
	"$HOME/.local/bin/jai-watch" \
	"$HOME/.local/bin/jai-watch-view" \
	"$HOME/.local/bin/audit-view" \
	"$HOME/.config/jai-net/log.py" \
	"$HOME/.config/jai-net/allow.py" \
	"$HOME/.config/jai-net/allowlist.txt" \
	"$HOME/.config/jai-net/mitmproxy-ca-cert.pem" \
	"$HOME/.config/systemd/user/kagi-mcp.service" \
	"$HOME/.config/systemd/user/kiwix-mcp.service" \
	"$HOME/.config/systemd/user/fetch-mcp.service" \
	"$HOME/.config/systemd/user/eca-changes-web.service" \
	"$HOME/.config/systemd/user/jai-monitoring.service" \
	"$HOME/.config/systemd/user/jai-net.service" \
	"$HOME/.config/systemd/user/jai-net-mcp.service" \
	"$HOME/.config/systemd/user/llmhub.service" \
	"$HOME/.config/llmhub/config.toml" \
	"$HOME/.local/share/eca-images/eca-sandbox-overrides.json"; do
	if [ ! -e "$l" ]; then
		echo "check: missing live path: $l" >&2
		exit 1
	fi
done
echo "  ok"

echo "==> secrets are out of the jail's reach"
# Two independent guards. (1) No provider in the global config may carry a key
# or a credential reference: the jail mounts eca-config read-only and runs at
# the host uid, so anything readable there is readable from inside. (2) The
# secrets directory must exist and be masked in jai/eca.conf; the mask is the
# control, file mode is not. Inside the jail the directory is masked away, so
# only the host can verify (2).
if grep -qE '"key"[[:space:]]*:' "$REPO/eca-config/config.json"; then
	echo "check: eca-config/config.json still carries a provider \"key\" — remove it" >&2
	exit 1
fi
if [ -n "${JAI_JAIL:-}" ]; then
	echo "  ok (config clean; secrets dir masked, unverifiable from inside the jail)"
elif [ ! -d "$HOME/.config/eca-secrets" ]; then
	echo "check: missing $HOME/.config/eca-secrets — create it (chmod 700)" >&2
	exit 1
elif ! grep -qE '^[[:space:]]*mask[[:space:]]+\.config/eca-secrets([[:space:]]|$)' "$REPO/jai/eca.conf"; then
	echo "check: jai/eca.conf does not mask .config/eca-secrets — add the mask line" >&2
	exit 1
else
	echo "  ok"
fi

echo "==> jail CA cert"
# The jail reads one file out of ~/.mitmproxy: the CA public certificate, copied
# there by install.sh. The private key and the five other files stay host-side,
# so the copy must exist and must match the CA. A rotated CA that was not
# re-copied shows up here as TLS failures inside the jail.
MITM_CA_SRC="$HOME/.mitmproxy/mitmproxy-ca-cert.pem"
MITM_CA_DST="$HOME/.config/jai-net/mitmproxy-ca-cert.pem"
if [ ! -r "$MITM_CA_SRC" ]; then
	echo "check: missing CA cert $MITM_CA_SRC — run mitmdump once" >&2
	exit 1
fi
if ! cmp -s "$MITM_CA_SRC" "$MITM_CA_DST"; then
	echo "check: $MITM_CA_DST is missing or stale — run scripts/install.sh" >&2
	exit 1
fi
if ! grep -Fq "setenv SSL_CERT_FILE=$MITM_CA_DST" "$REPO/jai/eca.conf" ||
	! grep -Fq "\"caCertFile\": \"$MITM_CA_DST\"" "$REPO/eca-config/config.json"; then
	echo "check: the jail still points at ~/.mitmproxy instead of the copied cert" >&2
	exit 1
fi
# The CA private key must stay out of the jail. Masking is the only lever: a
# casual jail runs with your UID, so no file mode helps, and dropping an rdir?
# line hides nothing because the overlay still exposes $HOME.
if ! grep -Eqx 'mask[[:space:]]+\.mitmproxy' "$REPO/jai/eca.conf"; then
	echo "check: eca.conf does not mask .mitmproxy, so the CA private key stays readable in the jail" >&2
	exit 1
fi
if grep -Eqx 'rdir\?[[:space:]]+\.mitmproxy' "$REPO/jai/eca.conf"; then
	echo "check: eca.conf still exposes .mitmproxy read-only to the jail" >&2
	exit 1
fi
echo "  ok"

echo "==> jail dep resolution (maven proxy settings)"
# The jail has no DNS: dep fetches go to the jai-net proxy. The Clojure CLI
# resolver (mima over maven-resolver HttpClient4) ignores the proxy properties
# JAVA_TOOL_OPTIONS sets and reads proxies from a Maven settings.xml only, so
# four links must hold or every fetch dies with "Temporary failure in name
# resolution".
#   1. install.sh copied the tracked master into the maven.home directory.
#   2. That copy declares the jail proxy for both protocols, on the port the
#      proxy actually listens on.
#   3. eca.conf grants .cache/eca, without which the copy is invisible in the
#      jail.
#   4. eca.conf exports CLJ_JVM_OPTS: the resolver JVM never sees -J options,
#      and Java takes user.home from passwd (/root at the jail's uid 0), which
#      would send Maven at /root/.m2/repository.
MAVEN_SETTINGS_SRC="$REPO/jai/maven-settings.xml"
MAVEN_SETTINGS_DIR="$HOME/.cache/eca/maven"
MAVEN_SETTINGS_DST="$MAVEN_SETTINGS_DIR/conf/settings.xml"
if [ ! -e "$MAVEN_SETTINGS_DST" ]; then
	echo "check: missing $MAVEN_SETTINGS_DST — run scripts/install.sh" >&2
	exit 1
fi
if ! cmp -s "$MAVEN_SETTINGS_SRC" "$MAVEN_SETTINGS_DST"; then
	echo "check: $MAVEN_SETTINGS_DST is missing or stale — run scripts/install.sh" >&2
	exit 1
fi
# A malformed settings file makes the resolver fall back to direct connections,
# so it has to parse, not merely contain the right strings.
if ! python3 -c 'import sys, xml.etree.ElementTree as ET; ET.parse(sys.argv[1])' "$MAVEN_SETTINGS_DST" 2>/dev/null; then
	echo "check: $MAVEN_SETTINGS_DST is not well-formed XML" >&2
	exit 1
fi
jail_proxy_port="$(grep -o -- '--listen-port [0-9]\+' "$REPO/systemd/jai-net.service" | head -1 | awk '{print $2}')"
if [ -z "$jail_proxy_port" ]; then
	echo "check: jai-net.service carries no --listen-port to match the maven proxy against" >&2
	exit 1
fi
for protocol in http https; do
	if ! grep -Fq "<protocol>$protocol</protocol>" "$MAVEN_SETTINGS_DST"; then
		echo "check: $MAVEN_SETTINGS_DST does not proxy $protocol traffic" >&2
		exit 1
	fi
done
if ! grep -Fq "<port>$jail_proxy_port</port>" "$MAVEN_SETTINGS_DST" ||
	! grep -Fq '<host>127.0.0.1</host>' "$MAVEN_SETTINGS_DST" ||
	! grep -Fq '<active>true</active>' "$MAVEN_SETTINGS_DST"; then
	echo "check: $MAVEN_SETTINGS_DST does not route through an active proxy on 127.0.0.1:$jail_proxy_port" >&2
	exit 1
fi
if ! grep -Eq '^dir[[:space:]]+\.cache/eca([[:space:]]|$)' "$REPO/jai/eca.conf"; then
	echo "check: jai/eca.conf does not grant .cache/eca, so the copied settings stay invisible in the jail" >&2
	exit 1
fi
if ! grep -Fq 'setenv CLJ_JVM_OPTS=' "$REPO/jai/eca.conf" ||
	! grep -Fq -- "-Dmaven.home=$MAVEN_SETTINGS_DIR" "$REPO/jai/eca.conf" ||
	! grep -Fq -- "-Duser.home=$HOME" "$REPO/jai/eca.conf"; then
	echo "check: jai/eca.conf does not export CLJ_JVM_OPTS with -Dmaven.home=$MAVEN_SETTINGS_DIR and -Duser.home=$HOME" >&2
	exit 1
fi
echo "  ok"

# The preferences link must point into THIS repo: the desktop rewrites the file
# on every UI change, so a stray copy would silently diverge from the tracked one.
if [ "$(readlink "$HOME/.eca-desktop/preferences.json" 2>/dev/null)" != "$REPO/eca-config/eca-desktop/preferences.json" ]; then
	echo "check: ~/.eca-desktop/preferences.json is not a symlink to $REPO/eca-config/eca-desktop/preferences.json — run scripts/install.sh --force" >&2
	exit 1
fi

# The llmhub config lives in the repo as the tracked master
# (llmhub/config.toml); the live path must be a symlink to it, or edits to
# one copy would silently miss the other.
if [ "$(readlink "$HOME/.config/llmhub/config.toml" 2>/dev/null)" != "$REPO/llmhub/config.toml" ]; then
	echo "check: ~/.config/llmhub/config.toml is not a symlink to $REPO/llmhub/config.toml — run scripts/install.sh --force" >&2
	exit 1
fi
# The master is tracked, so it may never carry a literal api_key: only
# ${cmd:...} / ${ENV_VAR} substitutions are allowed on api_key lines.
llmhub_bad_keys=$(grep -E '^[[:space:]]*api_key[[:space:]]*=' "$REPO/llmhub/config.toml" | grep -cvF '"${' || true)
if [ "$llmhub_bad_keys" != "0" ]; then
	echo "check: llmhub/config.toml carries $llmhub_bad_keys literal api_key value(s) — use a \$\{cmd:...\} or \$\{ENV_VAR\} substitution (the file is tracked)" >&2
	exit 1
fi

echo "==> jai config links"
# jai resolves $JAI_CONFIG_DIR (default ~/.jai) on the host, and eca-jailed
# passes --conf=$HOME/.jai/eca.conf because jai otherwise derives the file name
# from the cmd argument. A casual jail masks ~/.jai with a private root-owned
# tmpfs, so these links are observable only from a host shell: skip rather than
# fail when it is masked, so check.sh still gates a sandboxed run.
if [ ! -d "$HOME/.jai" ]; then
	echo "check: missing jai config dir $HOME/.jai — run scripts/install.sh" >&2
	exit 1
elif [ ! -r "$HOME/.jai" ]; then
	echo "  skipped: \$HOME/.jai exists but is unreadable (masked inside the jail)"
else
	while IFS='|' read -r live target; do
		if [ ! -e "$live" ]; then
			echo "check: missing jai config $live — run scripts/install.sh" >&2
			exit 1
		fi
		if [ "$(readlink "$live" 2>/dev/null)" != "$target" ]; then
			echo "check: $live is not a symlink to $target" >&2
			exit 1
		fi
	done <<EOF
$HOME/.jai/eca.conf|$REPO/jai/eca.conf
$HOME/.jai/eca.jail|$REPO/jai/eca.jail
$HOME/.jai/.jairc|$REPO/jai/.jairc
$HOME/.jai/eca-netns.sh|$REPO/jai/eca-netns.sh
$HOME/.jai/changes.ignore|$REPO/jai/changes.ignore
EOF
	# eca.conf replaces default.conf, so it MUST re-include the shipped
	# defaults; without that line the mask list and the *_TOKEN / *_KEY
	# unsetenv filters are silently dropped for the eca jail.
	if ! grep -Eq '^conf[[:space:]]+\.defaults' "$REPO/jai/eca.conf"; then
		echo "check: jai/eca.conf does not re-include .defaults" >&2
		exit 1
	fi
	if ! grep -Eq '^script[[:space:]]+eca-netns\.sh[[:space:]]*$' "$REPO/jai/eca.conf"; then
		echo "check: jai/eca.conf does not load eca-netns.sh" >&2
		exit 1
	fi
	if ! grep -Eq '^command[[:space:]].*eca_netns[[:space:]]' "$REPO/jai/eca.conf"; then
		echo "check: jai/eca.conf does not use the eca_netns command hook" >&2
		exit 1
	fi
	echo "  ok"
fi

echo "==> jail lockdown"
# jai/eca-netns.sh masks the host service sockets inside a private mount
# namespace and then drops CAP_NET_ADMIN and CAP_SYS_ADMIN. These four
# assertions are static because the failure they catch is a payload that never
# reaches the namespace: jai sources a staged copy from /tmp, so a helper that
# is defined but not shipped by declare -f simply does not exist at runtime and
# ECA starts unmasked with no error.
if ! grep -Fq -- '--drop=cap_net_admin,cap_sys_admin' "$REPO/jai/eca-netns.sh"; then
	echo "check: jai/eca-netns.sh does not drop cap_net_admin and cap_sys_admin" >&2
	exit 1
fi
if ! grep -Fq -- '--no-new-privs' "$REPO/jai/eca-netns.sh"; then
	echo "check: jai/eca-netns.sh does not set no_new_privs" >&2
	exit 1
fi
# The bind source has to be present for every mask to work, and masking it
# would remove the one path the masks depend on.
if ! grep -Fq '/run/systemd/inaccessible/sock' "$REPO/jai/eca-netns.sh"; then
	echo "check: jai/eca-netns.sh does not bind /run/systemd/inaccessible/sock" >&2
	exit 1
fi
if grep -Fq 'mount --bind /run/systemd/inaccessible/sock /run/systemd/inaccessible/sock' "$REPO/jai/eca-netns.sh"; then
	echo "check: jai/eca-netns.sh masks the bind source /run/systemd/inaccessible/sock" >&2
	exit 1
fi
if ! grep -Fq 'declare -f eca_netns_mask_and_exec' "$REPO/jai/eca-netns.sh"; then
	echo "check: jai/eca-netns.sh does not ship eca_netns_mask_and_exec into the namespace" >&2
	exit 1
fi
# The log verdict above only emits when netfilter keeps a logger outside the
# init namespace. That is a host sysctl, not something the repo controls, so a
# 0 is a warning rather than a failure: the chain still drops and still counts,
# only journalctl -k -g 'eca-netns-deny' stays empty.
nf_log_all_netns="$(cat /proc/sys/net/netfilter/nf_log_all_netns 2>/dev/null)"
if [ "$nf_log_all_netns" = 1 ]; then
	echo "  ok"
else
	echo "  warning: net.netfilter.nf_log_all_netns is ${nf_log_all_netns:-unreadable}, so the eca-netns-deny log verdict is inert and denied packets leave no journal record" >&2
	echo "  warning: persist it with: echo 'net.netfilter.nf_log_all_netns=1' | sudo tee /etc/sysctl.d/99-eca-netns-logging.conf >/dev/null && sudo sysctl --system" >&2
	echo "  ok"
fi

echo "==> no secrets/env files reachable in the repo"
# Prune .git rather than filtering with -not -path: pruning skips the object
# database entirely, so a dangling overlayfs entry there cannot leak a
# "No such file or directory" into the log.
if find "$REPO" -name .git -prune -o -name "*.env" ! -name ".env.example" -print | grep . >/dev/null; then
	echo "check: found .env files in the repo" >&2
	exit 1
fi
echo "  ok"

echo "==> nft allow entries for msb REPL ports"
# The ECA jail reaches the msb-published dev-JVM remontoire (:7888) and
# nREPL (:7889) through pasta's loopback mirror; the default-drop chain
# needs explicit allows, and the drop policy must stay.
if ! grep -Fq 'tcp dport 7888-7889 accept' "$REPO/jai/eca-netns.sh"; then
	echo "check: jai/eca-netns.sh does not allow loopback 7888-7889 (REPL-jail ports)" >&2
	exit 1
fi
if ! grep -Fq 'policy drop' "$REPO/jai/eca-netns.sh"; then
	echo "check: jai/eca-netns.sh lost its default-drop policy" >&2
	exit 1
fi
echo "  ok"

echo "==> clj-surgeon toolchain"
# bin/clj-surgeon execs the clone with native bb; the analyzer gate and
# clj-kondo live beside it in ~/.local/bin. All must be present or the
# structural ops fail inside the ECA jail.
bash -n "$REPO/bin/clj-surgeon" || {
	echo "check: bin/clj-surgeon syntax" >&2
	exit 1
}
for tool in bb clj-kondo clj-kondo-admission; do
	if ! command -v "$tool" >/dev/null 2>&1; then
		echo "check: $tool not on PATH — clj-surgeon needs it (see scripts/install.sh notes)" >&2
		exit 1
	fi
done
if [ ! -d "$HOME/src/clojure/clj-surgeon/src" ]; then
	echo "check: clj-surgeon clone missing at ~/src/clojure/clj-surgeon" >&2
	exit 1
fi
echo "  ok"

echo "check: OK"
