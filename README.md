# eca-setup

Vibe coded with a local llm on a r9700. An agent (mostly qwen4-35b-a3b on paiton) wrote all of it, including these words, and a human only steered. Read the code before trusting any of it.

The ECA setup for this machine: launcher scripts, MCP bridges, the Clojure
sandbox image, the global config, agents and skills. The live system is
symlinks into this repo, so edits belong here and nowhere else.

Two commands matter:

```sh
./scripts/check.sh          # is the repo coherent
./scripts/install.sh        # wire a fresh machine (add --check to look first)
```

Layout, the image build, and the rest: [`docs/setup.md`](docs/setup.md).

## ECA-jailed network isolation

`jai/eca.conf` loads `jai/eca-netns.sh`, which wraps only the ECA command in
`pasta --splice-only` and an inside-namespace `nft` firewall. The jail has no
external network route and can make outbound TCP connections only to the host
`jai-net` proxy at `127.0.0.1:3128` and the loopback MCP bridges on ports
5555-5558. Direct access to other host-loopback ports, IPv6, UDP, and ICMP is
denied. This is independent of the `eca-msb` network policy.

The proxy addon records HTTP response statuses, CONNECT outcomes, and bounded
SSH or native-Git protocol metadata without storing protocol payloads.
`audit-view` shows response and tunnel records by default. One connection
(CONNECT, request, response) renders as a single summary row: click it, or use
the `grouped` button or the `g` key, to expand the steps or to switch the whole
table to one row per record. Groups with a failed step expand on their own.
Denied IP output is
counted and logged with the `eca-netns-deny` prefix in the host kernel journal;
inspect it on the host with `journalctl -k -g 'eca-netns-deny'`. Kernel logging
is rate-limited to 10 messages per second with a 20-packet burst, while the
final `nft` drop counter counts every denied packet. Denials do not appear in
`audit-view`, and reading the kernel buffer inside the jail is not permitted.

`bin/eca-jailed` passes native `-Duser.home` and `-Duser.name` properties
explicitly because the namespace UID would otherwise make ECA use `/root` for
its database and configuration. The wrapper requires `/usr/bin/pasta` and
`/usr/sbin/nft`. After installing the repository links, restart the ECA desktop
server and validate external provider access, local providers, MCP servers, and
direct-bypass failures from the host. The `jai-net` proxy still needs its own
destination policy; this wrapper makes the proxy unavoidable rather than making
every destination safe.

## Host-side cert trust (one-time)

The jailed ECA reaches the network through the `jai-net` mitmdump proxy
(127.0.0.1:3128), which intercepts TLS. The jail reads the proxy's CA from its
overlay home, but Java and the system trust stores live outside it, so once
per machine run, on the host:

```sh
# Java (ECA server): import the mitmproxy CA into a user truststore
mkdir -p ~/.local/share/java
keytool -importcert -noprompt -alias mitmproxy \
  -file ~/.mitmproxy/mitmproxy-ca-cert.pem \
  -keystore ~/.local/share/java/cacerts -storepass changeit

# System (curl, python, ...): add the CA to the system trust store
sudo cp ~/.mitmproxy/mitmproxy-ca-cert.pem /usr/local/share/ca-certificates/mitmproxy.crt
sudo update-ca-certificates
```

Node does not use the system store. `systemd/fetch-mcp.service` sets
`NODE_EXTRA_CA_CERTS=/home/mj/.mitmproxy/mitmproxy-ca-cert.pem` directly.

`jai/eca.conf` points `JAVA_TOOL_OPTIONS` at that keystore and grants
`dir .local/share`. After changing `bin/jai-net-log.py` or the `jai-net`
unit, reload from the host:

```sh
systemctl --user daemon-reload && systemctl --user restart jai-net
```

The jail has no user-bus socket, so the proxy can only be restarted this way.
