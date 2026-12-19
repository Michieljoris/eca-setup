# Remaining network vulnerabilities and remedies

Status: implemented in `jai/eca-netns.sh` and gated in `scripts/check.sh`. The
rehearsal below ran the patched guest payload; the live ECA session checks are
still open and are listed as such.

Source of the inventory: [`net-topology.html`](net-topology.html), traffic-class
table rows 8 and 9, and the verified-fact table. Two classes are still marked
`LEAK`. Both are measured, both are still open, and both have a remedy that runs
inside the existing `jai` -> `pasta` -> `nft` startup sequence.

## Open items

| # | Class | Today | Measurement | Severity |
| --- | --- | --- | --- | --- |
| V1 | Unix sockets (class 8) | No enforcement. The jail reaches host service sockets under `/run`. | 9 of 15 probed sockets accepted an `AF_UNIX` connect. A re-check on the current host found 36 sockets under `/run`, 30 of them world-accessible. | High. Host package management, VPN, authentication, authorization, printing, and journal interfaces are reachable without any IP connection, so `nft` and `allow.py` never see the traffic. |
| V2 | Firewall rewrite (class 9) | No enforcement. The jailed process holds `CAP_NET_ADMIN`. | `CapEff 000001ffffffffff`, `NoNewPrivs 0`, `Seccomp 0`. Table `create` and `delete` verified from inside the jail. | High. `pasta --splice-only` mirrors every host loopback listener onto guest loopback. The `eca_egress` chain is the only thing that limits which of those mirrored ports are reachable. Flushing it opens all of them, including ports that `allow.py` pins, because a direct connect never passes through the proxy. |

V2 is the more urgent of the two. V1 exposes host services that still apply their
own authorization checks. V2 removes the control that makes the loopback port
allowlist real.

## Residual items, not classified as leaks

| # | Item | Position |
| --- | --- | --- |
| R1 | Bridge egress on `:3129` has no allowlist. `kagi`, `kiwix`, and `fetch` reach arbitrary URLs by design (`bin/jai-net-allow.py` header, lines 10-11). | Accepted by design. Mitigation is the audit record in `~/jai-net/audit-mcp.jsonl`, not a block. |
| R2 | `Seccomp 0`. No syscall filter is installed. | Not worth a remedy. After the V2 capability drop, `unshare` itself fails with `EPERM`, which is the escape the filter would have to stop. Verified below. |
| R3 | The allowlist is edited by hand. Class 13 says "add a host to the allowlist to allow it". | Operational, not a vulnerability. `scripts/check.sh` already gates the entries that must never be removed and rejects a bare `localhost` rule. |
| R4 | Deny volume is unbounded in the audit log. `allow.py` writes one record per denial. | Low. Rotation is not implemented; `jai-watch` and `bin/audit-view` read the file as it grows. |

## What landed

| # | File | Change |
| --- | --- | --- |
| 1 | `jai/eca-netns.sh` | `eca_netns_guest_main` hands over to a new `eca_netns_lockdown`, which unshares a private mount namespace, and two new functions mask the sockets and drop the capabilities. `eca_netns` ships all three by `declare -f`. |
| 2 | `jai/eca-netns.sh` | `ECA_LOCKDOWN=0` in the environment of the `jai` process leaves both helpers out of the payload, and the guest falls through to its plain `exec`. |
| 3 | `scripts/check.sh` | A `jail lockdown` section with five static assertions. |
| 4 | `docs/setup.md`, `docs/socket-lockdown.md`, `docs/net-topology.html` | Status lines and diagrams updated to the locked-down state. |

Two defects surfaced during the rehearsal and are fixed in the shipped version.
`$(declare -f)` strips the trailing newline, so the concatenated payload glued a
closing brace to the next definition and failed to parse; the shipped code adds an
explicit newline. `bash -c` takes one argument for `$0`, so an extra name token
shifted the program into `$1` and `env` tried to execute it; the shipped code
passes the name and the arguments with no filler.

## V1 remedy: mask the host service sockets

`nft` does not mediate `AF_UNIX`, so the paths are masked with the socket systemd
ships for exactly this purpose, `/run/systemd/inaccessible/sock`. A bind mount
over the target changes its mode from `0666` to `0000` and every connect returns
`EACCES`.

The masks go into a private mount namespace created inside the guest, after `pasta`
has started and before the capability drop. That ordering matters twice: the mount
needs `CAP_SYS_ADMIN`, which V2 removes, and `pasta`, `jai`, and every host-side
unit keep the real sockets because the namespace is private to the guest.

### Socket list

The list is a denylist of paths, not of `/run`. Absent paths and paths that are not
sockets are skipped, so the list survives host package changes without an edit.
Unmatched globs are therefore harmless.

Mask, 11 explicit paths plus 6 globs:

```
/run/avahi-daemon/socket
/run/cups/cups.sock
/run/dbus/system_bus_socket
/run/golim/authd.sock
/run/mullvad-vpn
/run/polkit/agent-helper.socket
/run/rpcbind.sock
/run/snapd-snap.socket
/run/snapd.socket
/run/ssh-unix-local/socket
/run/uuidd/request
/run/systemd/io.systemd.*
/run/systemd/journal/*
/run/systemd/notify
/run/systemd/oom/*
/run/systemd/resolve/*
/run/systemd/userdb/*
```

Leave alone:

1. `/run/systemd/inaccessible/sock`, because it is the bind source.
2. `/run/docker.sock`, which links to Podman behind a `0700` directory.
3. Mode-`0600` and mode-`0700` sockets, which the jailed identity cannot traverse.
   The globs above cover a few of them anyway, and masking those costs nothing.

`NOTIFY_SOCKET` and `SD_LISTEN_FDS_START` are absent from the jailed environment,
so masking `/run/systemd/journal/*` does not orphan a notification descriptor.
Verified on the running jail.

### Patch

Three changes in `jai/eca-netns.sh`. The file is staged by `jai` under a random
`/tmp` name and sourced from there, so every helper has to travel as function
text, exactly as `eca_netns_guest_main` already does.

1. Replace the final `exec` of `eca_netns_guest_main`:

```bash
	eca_netns_lockdown "$program" "${eca_args[@]}"
```

2. Add two functions after `eca_netns_guest_main`.

```bash
# Guest-side lockdown. Runs inside the namespace, after the nft rules are in.
#
# A private mount namespace comes first because the masks need CAP_SYS_ADMIN,
# and the capability drop that follows removes it. The namespace is private to
# the guest, so pasta, jai, and every host unit keep the real sockets.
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
		# Skip anything that is not a live socket, so a path that a host
		# package removed or renamed does not stop ECA from starting.
		[ -S "$path" ] || continue
		# A mask that fails on a path that does exist is a policy failure,
		# not a cosmetic one. Never start half-masked.
		mount --bind /run/systemd/inaccessible/sock "$path" || {
			printf 'eca-netns: could not mask %s\n' "$path" >&2
			exit 1
		}
	done

	# CAP_SYS_ADMIN would unmount the masks and remount over them.
	# CAP_NET_ADMIN would flush the eca_egress chain and open every mirrored
	# host loopback port. Both go before ECA starts, and no_new_privs stops
	# the process from recovering either through a setuid path.
	exec /usr/sbin/capsh \
		--drop=cap_net_admin,cap_sys_admin \
		--no-new-privs --noamb \
		--shell=/usr/bin/env -- \
		"$program" "${eca_args[@]}"
}
```

3. Ship both helpers. In `eca_netns`, replace the `guest_source` assignment with
   a conditional build:

```bash
	local lockdown="${ECA_LOCKDOWN:-1}"
	guest_source="$(declare -f eca_netns_guest_main)"
	if [[ "$lockdown" != 0 ]]; then
		# The leading newline is load-bearing: $(declare -f) strips the trailing
		# one, so without it the closing brace of the previous function lands on
		# the same line as the next definition and the payload fails to parse.
		guest_source+="
$(declare -f eca_netns_lockdown)
$(declare -f eca_netns_mask_and_exec)"
	fi
```

The `bash -c` call passes one name for `$0` and then the program and its
arguments, so a path or argument containing spaces survives intact. Verified.

`capsh` is at `/usr/sbin/capsh` and `unshare` at `/usr/bin/unshare`. Both are
already reachable from inside the jail. Use absolute paths, as the `nft` calls
above do, because `eca.conf` does not guarantee a `PATH` that contains `/usr/sbin`.

## V2 remedy: drop the capabilities

The V2 remedy is the last block of the patch above. Two capabilities matter:

| Capability | What it protects |
| --- | --- |
| `CAP_NET_ADMIN` | The `eca_egress` chain. Without it, `nft add`, `nft flush`, and `nft delete table` all return `EPERM`. |
| `CAP_SYS_ADMIN` | The V1 masks. Without it, `umount` and a further `mount --bind` both fail, and `unshare` fails outright. |

`--no-new-privs` is the barrier against recovery: no later `execve` can regain a
capability the process does not hold.

Widening the drop beyond these two is a separate decision. A malicious-agent model
would also drop `CAP_SYS_PTRACE`, `CAP_DAC_OVERRIDE`, `CAP_SETUID`, `CAP_SETGID`,
`CAP_SYS_MODULE`, and `CAP_BPF`. Each addition raises the chance that ECA or the
JVM hits something unexpected, so the two-capability drop lands first and the rest
is measured afterwards.

## Verification

Every control below was rehearsed against the patched `jai/eca-netns.sh`. The
harness sourced the file, built the guest payload the same way `eca_netns` does,
and ran it inside a fresh network namespace with a dummy program. No service,
proxy, or host file was changed.

| # | Probe | Expected | Rehearsed result |
| --- | --- | --- | --- |
| 1 | `stat -c %A /run/dbus/system_bus_socket` inside a session | `s---------` | `s---------` |
| 2 | `AF_UNIX` connect to a masked path | `EACCES` (errno 13) | errno 13 on 4 probed sockets |
| 3 | `stat` on the same path from a host shell | `srw-rw-rw-` | unchanged, host mount namespace intact |
| 4 | `nft add table inet probe` inside a session | `EPERM` | `EPERM`, rc 1 |
| 5 | `umount /run/dbus/system_bus_socket` inside a session | `must be superuser` | rc 32 |
| 6 | A second `mount --bind` after the drop | fails | rc 32 |
| 7 | `unshare --mount` after the drop | `Operation not permitted` | confirmed, rc 1 |
| 8 | `grep CapEff /proc/self/status` inside a session | `000001ffffdfefff` | `000001ffffdfefff` |
| 9 | `grep NoNewPrivs /proc/self/status` inside a session | `1` | `1` |
| 10 | Mask count | every listed socket masked | 12 explicit plus 19 from globs, 31 total |
| 11 | Arguments survive the `exec` chain | unchanged | `arg with spaces` delivered intact |
| 12 | `ECA_LOCKDOWN=0` | no masks, no drop | `CapEff 000001ffffffffff`, `NoNewPrivs 0`, sockets connectable, `nft` write allowed |

Probes 1 to 12 were run from inside the jail in a throwaway namespace. Probe 3 was
run against the host-visible path. Probes 1 to 9 repeat inside a live ECA session
as the functional check below.

Functional checks that must still pass after the change:

1. ECA starts, and existing chats under `/home/mj` are available.
2. The model providers on `:3128` answer, so TLS through
   `SSL_CERT_FILE=/home/mj/.config/jai-net/mitmproxy-ca-cert.pem` still works.
3. The MCP bridges on ports 5555, 5556, and 5558 initialize without the 10 s
   timeout that a missing `nft` rule produces.
4. `~/jai-net/audit.jsonl` keeps growing, and kernel `eca-netns-deny` records
   still reach the host journal. Masking the journal sockets inside the guest does
   not suppress kernel-generated records.

## Static checks

Add a section to `scripts/check.sh`, next to the existing `==> jai config links`
block near line 289. Four assertions:

1. `jai/eca-netns.sh` contains `--drop=cap_net_admin,cap_sys_admin`.
2. `jai/eca-netns.sh` contains `--no-new-privs`.
3. `jai/eca-netns.sh` contains `/run/systemd/inaccessible/sock`.
4. `jai/eca-netns.sh` does not mask `/run/systemd/inaccessible/sock`, the bind
   source.
5. `eca_netns` ships `declare -f eca_netns_mask_and_exec`, so the helper actually
   reaches the namespace instead of dying on the host side.

Assertion 5 is the one that catches the real failure mode: `jai` sources the
staged copy from `/tmp`, so a helper that is defined but not shipped is simply
absent at runtime, and ECA would start unmasked with no error.

All five were exercised. The section passes against the repository file, and each
assertion was made to fail by mutating a copy: removing the drop string, removing
`--no-new-privs`, renaming the bind source, masking the bind source, and renaming
the shipped helper. Every mutation produced rc 1 with its own message.

## Rollback

The change is confined to `jai/eca-netns.sh`, `scripts/check.sh`, and three
documents. `git checkout -- jai/eca-netns.sh` restores the previous behaviour on
the next ECA start; no host service, proxy unit, or overlay needs rebuilding.

The kill switch is in place: `eca_netns` reads `ECA_LOCKDOWN`, defaults to `1`,
and leaves both helpers out of the payload when it is `0`. That turns a bisect of
"masks or capabilities" into an environment variable instead of a file edit, which
matters when a JVM failure has to be attributed quickly. Probe 12 above verified
the off path: no masks, no drop, `NoNewPrivs 0`, sockets connectable.

The overlay caveat applies to any change here. ECA edits land in an overlay, so
`~/.jai/eca-netns.sh` has to point at the updated file and the jail has to be
restarted for the new guest payload to take effect.

## Residual risk

| # | Risk | Position |
| --- | --- | --- |
| 1 | A future host integration needs a masked socket. | The list is a denylist of exact paths plus globs. Adding an exception is one line, and the skip-non-socket rule keeps a stale entry harmless. |
| 2 | The JVM or a native library needs `CAP_SYS_ADMIN` or `CAP_NET_ADMIN`. | Unverified. The rehearsal covered `bash`, `cat`, and `python3`, not the ECA binary. Probe: start a session and watch for a `PermissionError` or an `EPERM` in the ECA log before attributing it elsewhere. |
| 3 | A malicious agent with `CAP_SYS_ADMIN` could still defeat host-side controls. | Out of scope. Masks are a boundary for a non-malicious agent. A malicious-agent model needs `CAP_SYS_ADMIN` dropped plus host-enforced MAC policy, which is what [`socket-lockdown.md`](socket-lockdown.md) recommends. |
| 4 | Socket masks are not a confidentiality boundary. | They hide paths. They do not replace secret isolation, proxy destination policy, or host service ACLs. |
| 5 | The host gains and renames sockets over time. | 36 sockets exist today against the 15 in the original probe. A quarterly `find /run -xtype s` diff against the denylist keeps the list honest. |

## Order of work

1. [done] Patch `jai/eca-netns.sh` with the three changes above, plus the
   `ECA_LOCKDOWN` switch.
2. [open] Run the twelve probes inside a live ECA session, with a host shell
   available for probe 3.
3. [open] Run the four functional checks: ECA starts, providers answer, MCP
   bridges initialize, and the audit log keeps growing.
4. [done] Add the five `check.sh` assertions and verify each one fails on a
   mutated copy.
5. [done] Update [`setup.md`](setup.md) and
   [`socket-lockdown.md`](socket-lockdown.md): neither claims the masks are
   unimplemented, and both link this document.
6. [done] Update [`net-topology.html`](net-topology.html): rows 8 and 9 no longer
   read `LEAK`, the second view is relabelled "Before lockdown", and the node
   captions and fact rows carry the post-lockdown values.

Remaining work outside this repository: restart the ECA desktop server so the new
guest payload takes effect, then run step 2 and step 3 against the live session.