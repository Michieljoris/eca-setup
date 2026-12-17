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

	# Host-side MCP bridges bind loopback only and are part of the ECA session.
	# Keep the exception to their exact contiguous range.
	"$nft_bin" add rule "$nft_family" "$nft_table" "$nft_chain" \
		oif lo ip daddr 127.0.0.1 tcp dport 5555-5558 accept

	# The serena dashboard auto-increments from 24282 when the port is taken, and
	# pasta forwards host-side connects into the jail. Without this, the guest-side
	# SYN from pasta is locally generated (ct state new), misses the established
	# rule, and the dashboard hangs with SYN-SENT sockets. Allow the small range;
	# the port cannot be pinned in the serena config.
	"$nft_bin" add rule "$nft_family" "$nft_table" "$nft_chain" \
		oif lo ip daddr 127.0.0.1 tcp dport 24282-24292 accept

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

	exec "$program" "${eca_args[@]}"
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
	local guest_source guest_payload
	guest_source="$(declare -f eca_netns_guest_main)"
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