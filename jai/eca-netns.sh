# ECA network isolation for the jai command hook.
#
# jai starts first on the host. This function then puts only the ECA command in
# a user and network namespace. splice-only provides host-loopback forwarding
# without an external interface; nft restricts that forwarding to an explicit
# loopback port allowlist. Keep pasta's default guest-to-init TCP forwarding:
# the proxy path uses it, and pasta mirrors every host loopback listener onto
# guest loopback, so a port the nft chain drops is unreachable even though it
# is listening.

eca_netns() {
	local uid_gid
	uid_gid="$(/usr/bin/id -u):$(/usr/bin/id -g)"
	exec /usr/bin/pasta \
		-4 \
		--splice-only \
		--no-udp \
		--no-icmp \
		--runas "$uid_gid" \
		-- \
		/bin/bash -c '
			set -e
			/usr/sbin/nft add table inet eca_egress
			/usr/sbin/nft add chain inet eca_egress output \
				"{ type filter hook output priority 0; policy drop; }"
			/usr/sbin/nft add rule inet eca_egress output \
				ct state established,related accept
			/usr/sbin/nft add rule inet eca_egress output \
				oif lo ip daddr 127.0.0.1 tcp dport 3128 accept
			# Host-side MCP bridges bind loopback only and are part of the
			# ECA session. Keep the exception to their exact contiguous range.
			/usr/sbin/nft add rule inet eca_egress output \
				oif lo ip daddr 127.0.0.1 tcp dport 5555-5558 accept
			# The serena dashboard auto-increments from 24282 when the port
			# is taken, and pasta forwards host-side connects into the jail.
			# Without this, the guest-side SYN from pasta is locally
			# generated (ct state new), misses the established rule, and
			# the dashboard hangs with SYN-SENT sockets. Allow the small
			# range; the port cannot be pinned in the serena config.
			/usr/sbin/nft add rule inet eca_egress output \
				oif lo ip daddr 127.0.0.1 tcp dport 24282-24292 accept
			# Log packet metadata, not payloads. Rate-limit journal noise, but
			# count and drop every denied packet with the final rule.
			/usr/sbin/nft add rule inet eca_egress output \
				limit rate 10/second burst 20 packets \
				counter log prefix \"eca-netns-deny \" level info
			/usr/sbin/nft add rule inet eca_egress output counter drop
			exec "$@"
		' eca-netns "$@"
}
