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

`jai/eca.conf` points `JAVA_TOOL_OPTIONS` at that keystore and grants
`dir .local/share`. After changing `bin/jai-net-log.py` or the `jai-net`
unit, reload from the host:

```sh
systemctl --user daemon-reload && systemctl --user restart jai-net
```

The jail has no user-bus socket, so the proxy can only be restarted this way.
