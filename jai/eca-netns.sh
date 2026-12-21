# ECA network isolation for the jai command hook.
#
# jai starts first on the host. This function then puts only the ECA command in
# a user and network namespace. splice-only provides host-loopback forwarding
# without an external interface; nft restricts that forwarding to an explicit
# loopback port allowlist. Keep pasta's default guest-to-init TCP forwarding:
# the proxy path uses it, and pasta mirrors every host loopback listener onto
# guest loopback, so a port the nft chain drops is unreachable even though it
# is listening.
#
# See eca.conf for where this fn is executed. The guest-side rules live in
# eca_netns_guest_main() below and travel into the namespace as function text,
# not as a file path: jai copies each conf `script` file to a random name under
# /tmp and sources it from there (observed: BASH_SOURCE and $JAI_SCRIPT both
# /tmp/.jaircXk3dQ2=av, with PWD still /home/mj). The staged copy has no
# extension and no sibling, so a guest script next to ${BASH_SOURCE[0]} can
# never be found; the rules have to travel as text.

# Guest-side main, run inside the namespace before the ECA command starts.
#
# argv: $1 = program ("eca"), $2.. = the ECA arguments.
# Requires: /usr/sbin/nft and an empty ruleset, which a fresh netns provides.
#
# eca_netns() ships this function's text into the namespace shell with
# `declare -f`, so every rule below is ordinary bash: no escaped quotes and no
# second round of quoting to read through.
eca_netns_guest_main() {
	set -e

	local program="${1:?eca-netns: missing program; expected eca plus its arguments}"
	local -a eca_args=("${@:2}")

	local nft_bin=/usr/sbin/nft
	local nft_family=inet
	local nft_table=eca_egress
	local nft_chain=output

	"$nft_bin" add table "$nft_family" "$nft_table"
	"$nft_bin" add chain "$nft_family" "$nft_table" "$nft_chain" \
		"{ type filter hook output priority 0; policy drop; }"
	"$nft_bin" add rule "$nft_family" "$nft_table" "$nft_chain" \
		ct state established,related accept

	# Accept one contiguous loopback TCP port range. nft accepts a single port
	# or a range in the same position.
	#
	# The jai-net proxy path. pasta mirrors host loopback listeners onto guest
	# loopback, so a dropped port stays unreachable even while it is listening.
	"$nft_bin" add rule "$nft_family" "$nft_table" "$nft_chain" \
		oif lo ip daddr 127.0.0.1 tcp dport 3128 accept

	# Host-side MCP bridges bind loopback only and are part of the ECA session:
	# 5555 kagi, 5556 kiwix, 5558 fetch. Port 5557 (distill) went with its unit.
	# These rules are required, not a convenience: the ECA MCP client connects
	# directly and ignores HTTP_PROXY, so removing them makes every HTTP MCP
	# server fail at startup with "Unexpected error initializing MCP server
	# <name>: HTTP connect timed out" after a 10 s timeout each. Keep the
	# exception to the exact ports, not to a range.
	"$nft_bin" add rule "$nft_family" "$nft_table" "$nft_chain" \
		oif lo ip daddr 127.0.0.1 tcp dport 5555-5556 accept
	"$nft_bin" add rule "$nft_family" "$nft_table" "$nft_chain" \
		oif lo ip daddr 127.0.0.1 tcp dport 5558 accept

	# Dev-JVM REPL sandbox (msb) published ports. The ECA jail reaches the
	# msb-published remontoire (:7888) and nREPL (:7889) through pasta's
	# loopback mirror; the default-drop chain needs the explicit allows.
	# Per-project .eca-ports.edn overrides must stay on these numbers or the
	# chain must be extended to match.
	"$nft_bin" add rule "$nft_family" "$nft_table" "$nft_chain" \
		oif lo ip daddr 127.0.0.1 tcp dport 7888-7889 accept

	# Log packet metadata, not payloads. Rate-limit journal noise, but count and
	# drop every denied packet with the final rule.
	#
	# The prefix keeps its trailing space so journal records read
	# "eca-netns-deny IN=..." instead of gluing the prefix to IN=. nft trims
	# trailing whitespace from a bare token, so the double quotes must reach
	# nft's own parser: the single quotes here pass them through verbatim.
	"$nft_bin" add rule "$nft_family" "$nft_table" "$nft_chain" \
		limit rate 10/second burst 20 packets \
		counter log prefix '"eca-netns-deny "' level info
	"$nft_bin" add rule "$nft_family" "$nft_table" "$nft_chain" \
		counter drop

	# Hand over to the lockdown step when it was shipped. eca_netns leaves both
	# helpers out when ECA_LOCKDOWN is 0, and this branch then falls through to
	# the plain exec below, which is the pre-lockdown behaviour.
	if declare -F eca_netns_lockdown >/dev/null 2>&1; then
		eca_netns_lockdown "$program" "${eca_args[@]}"
	fi

	exec "$program" "${eca_args[@]}"
}

# Guest-side lockdown, run inside the namespace after the nft rules are in.
#
# A private mount namespace comes first because the masks need CAP_SYS_ADMIN,
# and the capability drop that follows removes it. The namespace is private to
# the guest, so pasta, jai, and every host-side unit keep the real sockets.
#
# Arguments travel as separate argv entries through bash -c, so a path or an
# argument containing spaces survives intact. bash -c takes one name for $0
# and everything after it becomes $1.., which is exactly the layout
# eca_netns_mask_and_exec expects: $1 is the program, $2.. its arguments.
eca_netns_lockdown() {
	local payload
	payload="$(declare -f eca_netns_mask_and_exec)
eca_netns_mask_and_exec \"\$@\""

	exec /usr/bin/unshare --mount --propagation private \
		/bin/bash -c "$payload" eca-netns-mask "$@"
}

# Mask the host service sockets, then drop the two capabilities that would undo
# the work above, then exec ECA with unchanged arguments.
eca_netns_mask_and_exec() {
	set -eu

	local program="${1:?eca-netns: missing program; expected eca plus its arguments}"
	local -a eca_args=("${@:2}")
	local path

	# nft cannot mediate AF_UNIX, so the host service sockets are masked with
	# the socket systemd ships for exactly this purpose. A bind mount over the
	# target changes its mode from 0666 to 0000 and every connect returns
	# EACCES. The bind source is never in this list.
	for path in \
		/run/avahi-daemon/socket \
		/run/cups/cups.sock \
		/run/dbus/system_bus_socket \
		/run/golim/authd.sock \
		/run/mullvad-vpn \
		/run/polkit/agent-helper.socket \
		/run/rpcbind.sock \
		/run/snapd-snap.socket \
		/run/snapd.socket \
		/run/ssh-unix-local/socket \
		/run/uuidd/request \
		/run/systemd/io.systemd.* \
		/run/systemd/journal/* \
		/run/systemd/notify \
		/run/systemd/oom/* \
		/run/systemd/resolve/* \
		/run/systemd/userdb/*
	do
		# Skip anything that is not a live socket, so a path a host package
		# removed or renamed does not stop ECA from starting. An unmatched
		# glob expands to itself and is skipped by the same test.
		[ -S "$path" ] || continue
		# A mask that fails on a path that does exist is a policy failure,
		# not a cosmetic one. Never start half-masked.
		mount --bind /run/systemd/inaccessible/sock "$path" || {
			printf 'eca-netns: could not mask %s\n' "$path" >&2
			exit 1
		}
	done

	# CAP_SYS_ADMIN would unmount the masks and mount over them again.
	# CAP_NET_ADMIN would flush the eca_egress chain, and pasta mirrors every
	# host loopback listener onto guest loopback, so that would open ports the
	# allowlist on 3128 pins. Both go before ECA starts, and no_new_privs stops
	# a later execve from recovering either through a setuid path.
	exec /usr/sbin/capsh \
		--drop=cap_net_admin,cap_sys_admin \
		--no-new-privs --noamb \
		--shell=/usr/bin/env -- \
		"$program" "${eca_args[@]}"
}

# Host side. eca.conf's command hook calls it as: eca_netns "$0" "$@".
eca_netns() {
	# eca_argv = the full ECA invocation: argv[0] = "eca", argv[1..] = arguments.
	local -a eca_argv=("$@")

	# guest_uid_gid = the host uid:gid that the namespaced processes run as.
	local guest_uid_gid
	guest_uid_gid="$(/usr/bin/id -u):$(/usr/bin/id -g)"

	# guest_payload = the whole -c argument: the function definition, then the
	# call that installs the rules and exec's the ECA command. Both halves are
	# built as variables, so neither has to survive quoting by hand. The trailing
	# "eca-netns" is bash's $0 for -c; it is a name, not part of the command.
	#
	# Every helper has to be shipped by name. jai stages this file under a random
	# name in /tmp and sources it from there, so a function that is defined but
	# not declared here simply does not exist inside the namespace.
	#
	# ECA_LOCKDOWN is the kill switch. It reads the environment of the jai
	# process, so it can be set at the desktop launch. With it at 0 the lockdown
	# helpers are not shipped, eca_netns_guest_main falls through to its plain
	# exec, and the session runs as it did before the masks and the drop.
	local lockdown="${ECA_LOCKDOWN:-1}"
	local guest_source guest_payload
	guest_source="$(declare -f eca_netns_guest_main)"
	if [[ "$lockdown" != 0 ]]; then
		# The leading newline is load-bearing: $(declare -f) strips the trailing
		# one, so without it the closing brace of the previous function lands on
		# the same line as the next definition and the payload fails to parse.
		guest_source+="
$(declare -f eca_netns_lockdown)
$(declare -f eca_netns_mask_and_exec)"
	fi
	guest_payload="$guest_source"'
eca_netns_guest_main "$@"'

	exec /usr/bin/pasta \
		-4 \
		--splice-only \
		--no-udp \
		--no-icmp \
		--runas "$guest_uid_gid" \
		-- \
		/bin/bash -c "$guest_payload" eca-netns "${eca_argv[@]}"
}