# Sockets Worth Locking Down

Status: design note. The socket masks described here are not implemented.

## Scope

The `eca-netns` firewall controls IP egress, but `nft` does not mediate Unix
sockets. A jailed process can therefore reach a host service through a visible
filesystem socket without making an IP connection through `jai-net`.

The activated environment was inspected without connecting to host services or
reading application data. The inventory found multiple writable host-service
sockets under `/run`. Their presence does not automatically grant root access,
because each service can still enforce peer-UID checks, Polkit rules, and its
own authorization policy.

## Why Lock Them Down

1. Reduce accidental host-side effects from tools that discover local services
   automatically.
2. Prevent host services from acting as confused deputies for network access,
   package management, authentication, or system configuration.
3. Close paths that bypass the intended IP-only SSH and Git restrictions.
4. Reduce the number of privileged host parsers and services exposed to agent
   generated input.
5. Prevent journal injection or log flooding through writable logging sockets.
6. Make the intended execution boundary easier to understand: ECA needs its
   files, MCP bridges, model providers, and `jai-net`, not general host-control
   interfaces.

## Why Not Lock Them Down Yet

1. The current threat model is a non-malicious agent, so accidental access is a
   lower probability event than deliberate exploitation.
2. Host services still apply their own authorization checks. A world-writable
   socket is not equivalent to unrestricted administrative access.
3. No evidence shows that the current ECA workload uses these sockets for
   required functionality.
4. Every mask adds compatibility risk. A future service or legitimate ECA
   integration may require an explicit exception.
5. A path denylist needs maintenance as Ubuntu and host services add, remove,
   or rename sockets.
6. Hiding all of `/run` could break `jai` runtime dependencies and service
   discovery. A reviewed path list is safer as a first step.
7. Socket masks do not make `jai` casual mode a confidentiality boundary and do
   not replace secret isolation, proxy destination policy, or host service ACLs.

## Threat-Level Guidance

| Threat level | Recommendation | Reason |
| --- | --- | --- |
| Non-malicious agent | Optional defense in depth | The main benefit is preventing accidental discovery and host-side effects. |
| Curious or partially trusted agent | Mask high-risk sockets | There is no legitimate ECA dependency on host package, VPN, SSH, or system-control sockets. |
| Deliberately malicious agent | Mount masks alone are insufficient | Namespace root may be able to unmount the masks if `CAP_SYS_ADMIN` remains available. Drop capabilities and consider host-enforced MAC policy as well. |

MAC means a mandatory access control mechanism such as AppArmor or SELinux.

## Observed Sockets at Risk

### Highest Priority

| Socket | Reason to hide it |
| --- | --- |
| `/run/snapd.socket` | Exposes host package-management control through snapd. |
| `/run/snapd-snap.socket` | Exposes the snap-facing snapd control API. |
| `/run/mullvad-vpn` | Can influence host networking outside the jailed IP namespace. |
| `/run/golim/authd.sock` | Exposes an authentication service that ECA does not need. |
| `/run/polkit/agent-helper.socket` | Exposes an authorization helper that ECA does not need. |
| `/run/ssh-unix-local/socket` | Provides an SSH-related path outside the IP firewall. |
| `/run/dbus/system_bus_socket` | Exposes system D-Bus services, subject to D-Bus and service authorization. |

### Systemd Control and Logging

| Socket class | Reason to hide it |
| --- | --- |
| `/run/systemd/io.systemd.*` | Covers writable Varlink services such as Manager, Hostname, Login, Credentials, FactoryReset, and AskPassword. |
| `/run/systemd/notify` | Accepts service-notification messages that ECA does not need to send. |
| Socket files under `/run/systemd/journal` | Reduces log injection, log flooding, and unintended journal interaction. |
| Socket files under `/run/systemd/resolve` | Hides host resolver control interfaces. The proxy handles external name resolution. |
| Socket files under `/run/systemd/userdb` | Hides host account and group lookup services that ECA does not require. |
| Socket files under `/run/systemd/oom` | Hides the host out-of-memory management interface. |

### Other Nonessential Services

| Socket | Reason to hide it |
| --- | --- |
| `/run/avahi-daemon/socket` | Exposes local service discovery. |
| `/run/cups/cups.sock` | Exposes host printing services. |
| `/run/rpcbind.sock` | Exposes RPC service registration and lookup. |
| `/run/usbmuxd` | Exposes attached-device services. |
| `/run/uuidd/request` | Exposes a host UUID service that ECA does not need. |

## Existing Protections

1. `/run/docker.sock` links to Podman, but `/run/podman` is mode `0700`, so the
   jailed identity cannot traverse to the socket.
2. `/run/systemd/private` and the checked udev control sockets are inaccessible.
3. `/run/user/1000` is replaced by a private jail tmpfs. The checked user-bus,
   SSH-agent, and GPG-agent paths are absent there.
4. `/tmp` is also a private jail tmpfs.
5. No abstract Unix sockets were visible in `/proc/net/unix` during the
   activated test.
6. Existing `jai` descriptor scrubbing closes inherited descriptors except the
   standard streams and its internal descriptor. Keep `JAI_KEEP_FDS` unset.
7. These observations describe the inspected host state and should be rechecked
   after host package or service changes.

## Implementation Plan

1. Keep the existing `jai` to `pasta` to `nft` startup sequence in
   `jai/eca-netns.sh`.
2. After firewall setup succeeds, create a private mount namespace with
   `unshare --mount --propagation private`.
3. Iterate over a reviewed list containing the exact paths above, the systemd
   Varlink glob, and socket files beneath the selected systemd directories.
4. Skip paths that are absent or are not Unix sockets. Unmatched globs should
   therefore be harmless.
5. For each existing socket, bind `/run/systemd/inaccessible/sock` over the
   target with `mount --bind`.
6. Never mask `/run/systemd/inaccessible/sock`, because it is the bind source.
7. Abort ECA startup if any selected bind mount fails. Do not continue with a
   partially applied policy.
8. Execute the original ECA command with unchanged arguments only after all
   masks are installed.
9. For a malicious-agent threat model, drop `CAP_SYS_ADMIN` from the effective,
   permitted, and bounding capability sets before executing ECA. Setting
   `no_new_privs` provides an additional barrier against privilege recovery.
10. Add static checks to `scripts/check.sh` and document any required socket
    exceptions in `README.md` and `docs/setup.md`.

## Verification Evidence and Acceptance Tests

A temporary private-mount test replaced `/run/dbus/system_bus_socket` with the
inaccessible socket. The masked path changed from mode `0666` to `0000`, and a
connection failed with `EACCES`. The surrounding namespace retained mode
`0666`, confirming that the host mount namespace was unchanged.

A complete implementation should additionally verify:

1. ECA starts and existing chats remain available under `/home/mj`.
2. `jai-net`, working model providers, and MCP bridges remain reachable.
3. Masked sockets fail with `EACCES` or an equivalent connection error.
4. Host socket paths and mounts remain unchanged outside the jail.
5. `nft` denial records still reach the host kernel journal, because masking
   journal sockets inside the jail does not suppress kernel-generated records.
6. Namespace root cannot unmount the masks after the optional capability drop.
7. A missing socket does not prevent startup, while a failed mask on an
   existing selected socket does prevent startup.
