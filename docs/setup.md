# ECA setup — reference

Long-form reference; the short version is [`../README.md`](../README.md).
Socket threat models are in [`socket-lockdown.md`](socket-lockdown.md). The
socket masks and the capability drop that close the two open network leaks are
implemented in `jai/eca-netns.sh`; their measurements and rollback path are in
[`net-topology-remedies.md`](net-topology-remedies.md).

Single git repo for the paiton ECA setup: the launcher, the host-side MCP
bridges, the sandbox image definition, the global config, the agents/skills,
and the documentation. Everything in the live system is a symlink into this
repo, so this file describes what is actually running.

## Layout

- `eca-config/` — the global ECA config directory (mounted read-only into the
  guest at `/root/.config/eca`; `config.json` holds no secret values and no
  credential references — the openrouter and moonshot providers carry no `key`,
  and credentials live in `~/.config/eca-secrets/`, which is masked from the
  jail and never tracked here). Its `eca-desktop/preferences.json` subtree holds the
  desktop's preferences file, symlinked from `~/.eca-desktop/preferences.json`
  (only that file is linked; the desktop keeps the binary and sessions in
  `~/.eca-desktop` for itself). The file pins
  `serverBinaryPath` to `~/.local/bin/eca-jailed`, which is why the desktop
  session runs through the jail wrapper.
- `bin/` — the host-side scripts: `eca-msb` (the launcher the editor calls),
  `eca-jailed` (jail wrapper the desktop spawns as its server; it nulls
  `params.processId` in the first `initialize` frame, passes native
  `-Duser.home` and `-Duser.name` properties so namespace root cannot redirect
  ECA state to `/root`, then execs the real binary under `jai -j eca`),
  `kagi-mcp-bridge` (host-side kagi shim),
  `eca-clj-repl` (standalone long-running dev JVM in its own msb sandbox),
  `eca-flowstorm` (host debug UI), `eca-reveal` (host Reveal GUI), and the
  jai stack: `jai-monitoring-start` (supervisor for
  the watch/audit viewers), `jai-watch` (overlay-write desktop notifications),
  `jai-watch-view` (watch-log page on 127.0.0.1:8737), `audit-view` (proxy
  audit page on 127.0.0.1:8741), `jai-net-log.py` (the mitmproxy addon that
  writes the audit log, including HTTP response statuses, CONNECT outcomes, and
  bounded SSH or native-Git protocol metadata without protocol payloads).
  `audit-view` shows response and tunnel records by default, and collapses the
  records of one connection (CONNECT, request, response) into a single row that
  expands on click and expands by itself when a step failed. The `grouped`
  button or the `g` key switches the table back to one row per record;
  `AUDIT_VIEW_GROUPED=0` serves that flat view as the default.
- `systemd/` — the three bridge units (`kagi`, `kiwix`, `fetch`), exposing
  streamable HTTP on 127.0.0.1:5555/5556/5558, plus the two proxies
  (`jai-net` on 3128 for the jail, `jai-net-mcp` on 3129 for the bridges). The
  first two bridges
  bridge stdio servers through supergateway; `fetch` runs the pinned native
  HTTP `mcp-fetch-server@2.0.1` and trusts the jai-net CA through
  `NODE_EXTRA_CA_CERTS`, plus `eca-changes-web` (jail overlay review UI on
  127.0.0.1:8642, serving `eca-changes-web/` from this repo),
  `jai-monitoring` (the jai watch stack),
  `jai-net` (the mitmdump proxy on 127.0.0.1:3128; `flow_detail=0` disables
  mitmdump's normal per-flow journal output, while the addon writes structured
  metadata to `/home/mj/jai-net/audit.jsonl`; there is no mitmweb UI on 8081,
  and the mitmproxy binary itself is a prerequisite, never tracked), and
  `llmhub` (the local-LLM proxy).
- `jai/` — the jai configuration for the `eca` jail, symlinked into
  `~/.jai/`: `eca.conf` (the `dir`/`setenv` directives the jail runs with; it
  starts with `conf .defaults` because a `<name>.conf` replaces `default.conf`
  entirely, so without that line the mask list and the unsetenv filters are
  lost), `eca-netns.sh` (defines `eca_netns()`, which `eca.conf`'s `script`
  line loads and its `command` hook invokes to wrap only the ECA command in a
  `pasta --splice-only` namespace with a default-drop `nft` egress chain that
  allows the jai-net proxy on 127.0.0.1:3128 and the loopback MCP bridges on
  ports 5555, 5556 and 5558). Denied output is counted and
  rate-limited into the host kernel journal with the `eca-netns-deny` prefix;
  inspect it on the host with `journalctl -k -g 'eca-netns-deny'`. These records
  are packet metadata, not payloads, and do not appear in `audit-view`. The
  records depend on one host sysctl: netfilter keeps a logger only for the init
  network namespace unless `net.netfilter.nf_log_all_netns` is `1`, and `pasta`
  puts the chain in a child namespace. With the kernel default of `0` the packets
  are still dropped and still counted, but nothing is logged and the command
  above returns nothing. Persist it with
  `echo 'net.netfilter.nf_log_all_netns=1' | sudo tee /etc/sysctl.d/99-eca-netns-logging.conf >/dev/null && sudo sysctl --system`,
  or apply it for one boot with `sudo sysctl -w net.netfilter.nf_log_all_netns=1`.
  `scripts/install.sh` and `scripts/check.sh` both report the current value.
  `eca.jail` (`mode casual`, `nocwd`; read after the `.conf`), and
  `.jairc` (shell functions sourced into every jail by `.defaults`). jai reads
  all of them on the host, because a casual jail masks `~/.jai` with a private
  root-owned tmpfs. `bin/eca-jailed` passes `--conf` explicitly: jai derives the
  config file name from the `cmd` argument, not from `-j`, and the ECA binary is
  an absolute path, so `-j eca` alone would fall back to `default.conf` and
  silently drop every directive. `.defaults`, `default.conf`, and
  `default.jail` are jai-generated and stay untracked.
- `llmhub/` — the llmhub app (`llmhub.py`, `dashboard.html`,
  `fake-backend.py`, `config.toml`; stdlib Python only, no pip
  dependencies). Its unit is `systemd/llmhub.service` on 127.0.0.1:8377. The
  dashboard's Services box runs `scripts/check-services.sh` on an interval, so
  the same gate that backs `./scripts/check-services.sh` on the command line
  also appears in the UI. `llmhub/config.toml` is the tracked master config;
  the live path (`~/.config/llmhub/config.toml`) is a symlink to it
  (`scripts/install.sh` wires it, `--force` backs up a stray live copy).
  Backend keys stay as `${cmd:...}` substitutions — never literals, since the
  file is tracked. The unit names this directory's `llmhub.py` by its real
  path, so no `~/src/llmhub` alias is needed.
- `eca-changes-web/` — the jail overlay review UI (`server.py`, `index.html`;
  stdlib Python only, no pip dependencies). Its unit is
  `systemd/eca-changes-web.service` on 127.0.0.1:8642, and it runs on the host,
  never in the jail, because copying staged changes into the real home has to
  happen outside the sandbox. `server.py` serves `index.html` from its own
  directory and shells out to `eca-changes`, so no path beyond the unit's
  `ExecStart` is pinned; the noise-filter glob list lives in `index.html`
  (`NOISE_BUILTIN`), merged with `~/.jai/.defaults` at load.
- `textfold serve` — the TextFold reader UI on 127.0.0.1:3017, unit
  `systemd/textfold-serve.service`. Host-side only: textfold reads model
  settings from `~/.textfold` and keeps its fold library in
  `~/.local/share/textfold`, both masked in the jail. The binary is the pipx
  install reached via `~/.local/bin/textfold`.
- `images/` — `clojure/Dockerfile` (the `eca-clojure:latest` image), `clojure/eca-dev-jvm.edn` (the shared dev-JVM deps file the dev-JVM starter reads), and `eca-sandbox-overrides.json` (the credential overrides copied into the guest).
- `scripts/check.sh` — the standalone verification gate (`./scripts/check.sh`).
- `scripts/reload.sh` — daemon-reload + restart the repo's units (all, or
  named units); the unit list derives from `systemd/*.service`.
- `scripts/check-services.sh` — per-unit active/enabled state plus an HTTP
  probe on each service's loopback port; exits non-zero on any problem.
- `scripts/install.sh` — fresh-machine wiring (`./scripts/install.sh [--check]
  [--force]`): links + units + check. `--force` replaces stray live files that
  are not symlinks to the repo, keeping each as `<path>.repo-bak`. Never
  installs prerequisites or secrets; reports the machine-specific inputs
  (node npx, kagimcp path, mitmdump, secrets file).
- `.env.example` — the shape of the host-only secrets file. Values never live
  here.
- `docs/` — this file.

## How it stays in sync with the live system

Everything is symlinked from the live path to the repo (e.g.
`~/.local/bin/eca-msb` → `bin/eca-msb`; `~/.jai/eca.conf` → `jai/eca.conf`; the
guest mounts the repo's `eca-config/` directory directly). Edits go to the repo,
never to a stray copy elsewhere. `./scripts/check.sh` verifies the repo is
coherent, including that the `~/.jai` links are symlinks into `jai/` — that
section is skipped when `~/.jai` is unreadable, which is the normal state inside
a casual jail.

## Fresh machine

Run `./scripts/install.sh --check` first. It reports what is missing (msb, npx,
the secrets file, the mitmdump binary, which links) and changes nothing.

Provide the prerequisites by hand: msb, a node/npx, jai, mitmproxy (for `mitmdump`),
pasta and nft (for the ECA-jailed network isolation),
`~/.config/eca-secrets/eca-secrets.env` (directory chmod 700, file chmod 600,
created by the operator, never by the installer; the directory is masked from
the jail by `jai/eca.conf`), and the `eca-clojure:latest` image or an `ECA_MSB_IMAGE`.

Then run `./scripts/install.sh` to create the links, enable and start the
units, and verify. The installer never patches machine-specific paths (the
bridge shim pins a node path and a kagimcp path); it only reports them, so a
new machine may need those paths adjusted by hand.

## Building + updating the clojure image

The `eca-clojure:latest` image is built from `images/clojure/Dockerfile` (the
ECA sandbox base image plus JDK 21, rlwrap, socat, the Clojure CLI, the pinned
clj-surgeon toolchain and brepl). Build it with the repo's own script:

```bash
./scripts/build-image.sh
```

The script assembles a scratch build context from the tracked files the
Dockerfile COPYs (the Dockerfile and the shared `eca-dev-jvm.edn`), then
`docker build` and `docker save | msb load` — symlinks pointing outside the
context are rejected by docker's COPY, so the build always gets real copies.
The shared `eca-dev-jvm.edn` is the single source of the dev-JVM deps: do
not fork the list.

There is no dependency pre-warm: BuildKit cache mounts do not ship in the
image, so warmed downloads would never reach a sandbox. Deps are fetched
into the guest's m2/gitlibs volumes on first boot and persist there across
sessions.

When to rebuild:
- After any Dockerfile change (new tool, image-layout change, pin changes).
- After `eca-dev-jvm.edn` changes that must ship in the image; until then the
  dev JVM can be pointed at another deps file with `ECA_DEV_JVM_DEPS`
  (eca-clj-repl).
- The `--pull never` flag means the registry never refreshes the image, so the
  load after a rebuild is the only way to ship a new one. Existing sandboxes
  also keep their current image until the next `msb create`; the wrapper
  replaces sandboxes by design on session end.

When not needed:
- Dependency drift in a project's `deps.edn` — the `m2`/`gitlibs` mounts are
  persistent, so a rebuilt image is not required just to get new jars;
  Clojure re-resolves against the mount on first run.

## Never commit

- `~/.config/eca-secrets/` — the host-only credentials directory (masked from
  the jail by `jai/eca.conf`).
- Anything matching `*.env` / `*.key` in this repo (enforced by `.gitignore`).
- `~/.config/xi/**` — the xi tool's own config (plaintext openrouter key).
- `.nrepl-port` / `.eca-ports.edn` / `.eca-dirs.edn` — project-local runtime
  files (`.eca-dirs.edn` lists extra dirs to mount alongside the project, e.g.
  sibling repos used as `:local/root` deps).

## Emacs client + msb dev-JVM workflow

The Emacs side of the split architecture (see `docs/msb-repl-topology.html`):
the ECA server runs in the jai file+net jail; the Clojure dev JVM runs in an
msb microsandbox with opt-in mounts and an allowlisted egress policy.

The dev JVM runs only in the standalone path, reading the project's
`.eca-ports.edn` for host ports (defaults nrepl 7889, remontoire 7888,
portal 17777, reveal 7890, flow-storm ws 7722):

- **Standalone** — `eca-clj-repl --dir <repo>` starts a LONG-RUNNING
  sandbox named `clj-<project>` (a distinct name, so `eca-msb --replace`
  cannot clobber it); it survives ECA session restarts. Stop with
  `eca-clj-repl stop --dir <repo>`, inspect with `eca-clj-repl status --dir <repo>`.
- **Paired** — `eca-msb` (the editor launches the ECA server inside a
  sandbox named `eca-<project>`) runs no dev JVM; ECA does not start one.
  Everything in that sandbox dies with the editor session.

Workspace dirs are opt-in only across all wrappers: nothing is derived from
`$PWD` or a git root, and positionals are never dirs.

Per-project session setup, all manual:

1. Start the Emacs ECA client with the server binary set to
   `~/.local/bin/eca-jailed` (jai jail path) — or `eca-msb` for the paired
   path.
2. Grant the repo directory. Emacs does this automatically through
   `eca-process-wrapper-function`, which appends one `--dir DIR` per
   workspace folder to whichever binary is configured:
   `(lambda (cmd roots) (append cmd (cl-loop for d in roots append (list "--dir" d))))`.
   `eca-jailed` turns each `--dir` into a `jai -d` grant; `eca-msb` uses the
   first as the mount root and the rest as extra mounts. Without that
   wrapper an Emacs session gets no workspace access. `eca-desktop` cannot
   pass `--dir` (it spawns the binary with no arguments), so it only gets
   the static `dir` lines in `jai/eca.conf` on the jai path and nothing on
   the msb path. The grant is what makes agent edits visible to the msb
   sandbox and the host GUIs without a sync step.
3. Start the project's dev box: `eca-clj-repl --dir <repo>`.
4. Connect: CIDER via `.nrepl-port` auto-discovery or `cider-connect`
   localhost + the `.eca-ports.edn` nrepl port; the ECA agent reaches
   remontoire at `localhost:<remontoire>/mcp` and nREPL through pasta's
   loopback mirror. The nft chain in `jai/eca-netns.sh` allows 7888–7889;
   per-project port overrides must stay on those numbers or the chain must
   be extended.
5. GUIs (native on the host): `eca-flowstorm --dir <repo>` (debugger UI;
   guest callback via `host.microsandbox.internal:7722`) and
   `eca-reveal --dir <repo>` (io-prepl socket). Both read the project's
   `.eca-ports.edn` from the `--dir` ROOT and check the listener before
   launching.

## Source control hygiene

- Commit after each deliberate change to the setup; no stray temp files.
- `./scripts/check.sh` before committing (and whenever the wrapper, units, or
  image change).
- Keep `eca-setup-paiton.html` and `eca-setup-paiton-agents.md` (in `eca-config/`)
  in sync with the setup.


## ECA-jailed network isolation

`jai/eca.conf` loads `jai/eca-netns.sh`, which wraps only the ECA command in
`pasta --splice-only` and an inside-namespace `nft` firewall. The jail has no
external network route and can make outbound TCP connections only to the host
`jai-net` proxy at `127.0.0.1:3128` and the loopback MCP bridges on ports
5555, 5556 and 5558. Direct access to other host-loopback ports, IPv6, UDP, and
ICMP is denied. This is independent of the `eca-msb` network policy.

After the firewall rules are installed, the same script masks the host service
sockets and drops two capabilities. `nft` does not mediate `AF_UNIX`, so the
reviewed list under `/run` is bind-mounted over with
`/run/systemd/inaccessible/sock` inside a private mount namespace, and every
connect to a masked path returns `EACCES`. The namespace is private to the guest,
so `pasta`, `jai`, and every host-side unit keep the real sockets. Then
`capsh` drops `CAP_NET_ADMIN`, which would flush the `nft` chain and open every
mirrored host loopback port, and `CAP_SYS_ADMIN`, which would undo the masks,
with `no_new_privs` set. `ECA_LOCKDOWN=0` skips both steps. The measurements are
in [`net-topology-remedies.md`](net-topology-remedies.md).

Two proxies carry outbound traffic, and neither one is a policy on its own.
`jai-net` on 3128 serves the jail and runs `bin/jai-net-allow.py`, which reads
`bin/jai-net-allowlist.txt` and answers 403 for any host that is not listed:
model providers, package registries, and the local model proxy on port 8377.
Without that addon the proxy is an open forward proxy, so anything in the jail
could fetch any host and the `nft` chain would guard nothing. `jai-net-mcp` on
3129 serves the host MCP bridges, has no allowlist because the fetch bridge must
reach arbitrary URLs, and writes `~/jai-net/audit-mcp.jsonl`. `audit-view` reads
both logs and labels every row with its source. Loopback is never allowlisted
without a port, because the proxies run on the host and a bare `localhost` rule
would reach every host loopback service.

The proxy addon records HTTP response statuses, CONNECT outcomes, and bounded
SSH or native-Git protocol metadata without storing protocol payloads.
`audit-view` shows response and tunnel records by default. One connection
(CONNECT, request, response) renders as a single summary row: click it, or use
the `grouped` button or the `g` key, to expand the steps or to switch the whole
table to one row per record. Groups with a failed step expand on their own.
Denied IP output is
counted and logged with the `eca-netns-deny` prefix in the host kernel journal,
provided `net.netfilter.nf_log_all_netns` is `1`; inspect it on the host with
`journalctl -k -g 'eca-netns-deny'`. The sysctl dependency is documented in the
layout section above. Kernel logging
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
`NODE_EXTRA_CA_CERTS=/home/mj/.mitmproxy/mitmproxy-ca-cert.pem` directly, which
is correct: that unit runs on the host.

The jail reads a copy instead. `~/.mitmproxy` holds the CA private key plus five
files no jail process needs, and the jail runs as your user, so file modes hide
nothing there. `scripts/install.sh` copies the public certificate to
`~/.config/jai-net/mitmproxy-ca-cert.pem`, `eca.conf` points `SSL_CERT_FILE` at
the copy, and `eca-config/config.json` sets `network.caCertFile` to it as well.
`scripts/check.sh` fails when the copy is missing, when it no longer matches the
CA, or when `eca.conf` stops masking `~/.mitmproxy`.

The mask takes two host steps, because jai only masks when it first builds an
overlay: run `jai -u` to unmount the existing `eca` overlay, then start the jail
again. Masked paths are deleted from the new overlay rather than hidden. Host
consumers are unaffected: both proxies sign with the real key, and `fetch-mcp`
points `NODE_EXTRA_CA_CERTS` at the real directory.

Note what masking cannot fix on its own. `eca-config/config.json` used to read
`~/.config/eca-secrets/eca-secrets.env` through a `${cmd:...}` provider key, so
the ECA server inside the jail needed that file, and the jail runs with your
UID. The provider `key` fields are gone: llmhub, a host-side unit, holds the
openrouter and moonshot keys and supplies them to its own backends, so no
jailed process needs a credential.

`jai/eca.conf` points `JAVA_TOOL_OPTIONS` at that keystore and grants
`dir .local/share`. After changing `bin/jai-net-log.py` or the `jai-net`
unit, reload from the host:

```sh
systemctl --user daemon-reload && systemctl --user restart jai-net
```

The jail has no user-bus socket, so the proxy can only be restarted this way.

## Maven dep resolution in the jail

The jail resolves no DNS names, so a dep fetch reaches the network through the
`jai-net` proxy on 127.0.0.1:3128. TLS already works there on the copied CA. The
Clojure CLI does not follow the proxy properties `eca.conf` puts in
`JAVA_TOOL_OPTIONS`: its resolver, mima over maven-resolver HttpClient4, takes
proxy settings from a Maven `settings.xml`, and without one every fetch dies
with `Temporary failure in name resolution`.

`jai/maven-settings.xml` is the tracked master. `scripts/install.sh` copies it
to `~/.cache/eca/maven/conf/settings.xml`, a path the jail can see because
`eca.conf` grants `dir .cache/eca`. The file declares the proxy once per
protocol, because Maven matches a proxy on protocol and a single entry leaves
the other protocol routing direct.

`eca.conf` exports `CLJ_JVM_OPTS` with two properties:

- `-Dmaven.home` points the resolver at the directory holding
  `conf/settings.xml`.
- `-Duser.home` overrides the value Java takes from passwd. The jail runs at
  uid 0, so that value is `/root`, which sends Maven at `/root/.m2/repository`
  and tools.deps at `/root/.clojure/deps.edn` instead of the real home.

The variable name matters. The clojure CLI passes `-J` options only to the
`-M`/`-X` JVM, never to the classpath resolver that downloads, so `-J-D...`
configures nothing here.

`scripts/check.sh` fails when the copy is missing or stale, when the XML does
not parse, when a protocol or the proxy port drifts from
`systemd/jai-net.service`, when `eca.conf` loses the `.cache/eca` grant, or when
`CLJ_JVM_OPTS` stops carrying both properties.

`setenv` lines are read when the jail starts, so apply changes from the host and
restart the jail rather than the ECA server alone.
