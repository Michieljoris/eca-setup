# ECA setup — agents handoff

Handoff note for a future agent resuming this conversation on ECA later. Keep the
companion document (`eca-setup-paiton.html`, same directory) in sync with whatever
changes are made here.

Note, 2026-12-18: `distill-mcp` has been removed from this repo, along with port 5557
and its health probe. The Distill references below describe the state at the time of
writing; the live setup runs kagi 5555, kiwix 5556 and fetch 5558.

## Purpose

Sandboxed ECA (Editor Code Assistant) for Clojure development on the paiton
workstation: one microVM per project root, per-project nREPL/remontoire/Portal
inside the guest, host-side MCP servers shared by Desktop and sandboxes, and a
default-deny network policy.

## Where everything lives

- `~/.config/eca/config.json` (symlink into the repo at
  `~/src/clojure/eca-setup/eca-config/config.json`) — global config (plain JSON;
  `mcpServers` entries are shared loopback URLs; `${cmd:...}` interpolation for
  the openrouter key; the kagi token never appears here).
- `~/.local/bin/eca-msb` (symlink) — the launcher the editor calls. Sources the
  host-only secrets file, creates/replaces the sandbox, starts socat forwarders,
  execs the server with `--stream`. The guest mounts the repo's `eca-config/`
  directory directly.
- `~/.local/bin/kagi-mcp-bridge` (symlink) — shim that sources the host-only
  secrets file, exports `KAGI_API_KEY`, and execs supergateway in front of
  stdio `kagimcp`.
- `~/.local/bin/eca-repl`, `~/.local/bin/eca-flowstorm`, `~/.local/bin/eca-reveal` (symlinks) — guest dev JVM / host debug UI / host Reveal GUI.
- `images/clojure/Dockerfile` + `images/clojure/eca-dev-jvm.edn` — the
  `eca-clojure:latest` image (built by `scripts/build-image.sh --dir <proj>...
  [--alias <a>]...`; each passed project's `deps.edn` is not tracked and is
  copied into the build context at build time; zero `--dir` warms only the
  dev-JVM deps).
- `~/.local/share/eca-images/eca-sandbox-overrides.json` (symlink) — guest config
  override (`${env:...}` refs, remote UI disabled).
- `~/.config/eca/agents/my-code.md`, `~/.config/eca/skills/{brepl,clj-surgeon}`
  (via symlinked `~/.config/eca`) — the agent and the two skills.
- `~/.config/eca/eca-setup-paiton.html` — the full human-readable doc. Read it first.
- `~/.config/eca-secrets/` — host-only secrets directory, masked from the jail
  (`jai/eca.conf`: `mask .config/eca-secrets`). Never mount, never commit, never
  echo. Read one value with `bin/eca-secret-get NAME`. Never reachable from the repo.
- `~/.config/systemd/user/{kagi,kiwix,distill}-mcp.service` (symlinks) — the three
  bridge units.
- `~/.config/systemd/user/{jai-monitoring,jai-net,llmhub}.service` (symlinks) —
  the jai watch stack, the mitmdump proxy unit, and the llmhub local-LLM proxy;
  scripts in `bin/` (`jai-monitoring-start`, `jai-watch`, `jai-watch-view`,
  `audit-view`, `jai-net-log.py`) and the `llmhub/` app directory, which the
  unit runs by its real path. The mitmproxy binaries are prerequisites, never tracked.
- `~/src/clojure/eca-setup/` — the git repo holding all of the above. See that
  repo's `README.md` + `docs/setup.md` + `./scripts/check.sh`.
- `~/.bun/bin/xi` (the `xi` tool) + `~/.config/xi/` — a separate host-side local-LLM
  tool; its own config is intentionally omitted from the doc (see §11/§12 of the HTML).

## Key decisions (2026-12-21) — supersede the 2026-12-20 REPL-jail entries

- **The parallel jai REPL jail is abandoned.** A filesystem-only jai instance
  for the dev JVM let the agent reach an unrestricted host network through
  eval (brepl/remontoire/nREPL), defeating the ECA jail's pasta+nft egress
  policy; pasta `-a` (the isolation-preserving alternative) does not work
  unprivileged, and the workarounds (reverse tunnels, overlay sync) added
  complexity for less isolation than msb already provides.
- **Split architecture (final):** the ECA server stays in the jai file+net
  jail (`eca-jailed`); the Clojure dev JVM and future toolchains run in msb
  microsandboxes — exact per-language dev envs, opt-in mounts, allowlisted
  egress, per-msb database grants, published repl ports.
- **`bin/eca-clj-repl`** (new): standalone LONG-RUNNING dev-JVM sandbox named
  `clj-<project>` (distinct from `eca-msb`'s `eca-<project>`, so `--replace`
  cannot clobber it); start/stop/status subcommands; survives ECA restarts.
  The paired `eca-msb` + `eca-repl` path stays for the all-in-one session.
- **`ports.edn` (tracked) removed.** Host ports come from the per-project
  `.eca-ports.edn` runtime files again (msb convention).
- **io-prepl `:accept` fix ported** to `bin/eca-repl` and `eca-clj-repl`:
  `(quote clojure.core.server/io-prepl)` — the value form and the alias both
  throw ClassCastException per connection.
- **processId finding:** the ECA server liveness-probes `params.processId`
  inside msb guests too; a client sending a host PID (desktop behavior) kills
  the server in the sandbox. The emacs client path omits processId (verified).
  `eca-msb` does not strip it; `eca-jailed` does (jai path unaffected).
- **Dir grants are opt-in only**: `eca-jailed`, `eca-msb`, `eca-clj-repl`
  and `eca-repl` accept a repeatable `--dir DIR` option (empty args still
  default to `server` for the server wrappers). Nothing derives a dir from
  `$PWD` or a git root, and no positional is a dir. `eca-jailed` translates
  each to a jai `-d`; the msb wrappers use the first as ROOT (same-path
  mount, `-w`) and mount extra dirs alongside; without `--dir` there is no
  workspace mount (sandbox `eca-nodir` / `clj-nodir`).
  The Emacs client passes the session's workspace folders via
  `eca-process-wrapper-function`, e.g.
  `(lambda (cmd roots) (append cmd (cl-loop for d in roots append (list "--dir" d))))`;
  without it an Emacs session has no workspace access. `eca-desktop` cannot
  pass `--dir`, so it gets only the static jai/eca.conf dir lines (jai path)
  and no workspace on the msb path. `jai/eca.conf` still supplies the fixed
  dir lines; `eca.jail`'s `nocwd` keeps jai's implicit cwd grant off.
- **nft 7888–7889 allow stays**: the ECA jail reaches msb-published remontoire
  and nREPL through pasta's loopback mirror; per-project port overrides must
  stay on those numbers or extend `jai/eca-netns.sh`.
- **msb-era `eca-flowstorm`/`eca-reveal` restored** (`host.microsandbox.internal`
  callback, `.eca-ports.edn`); `eca-reveal` now checks the listener port
  instead of the paired sandbox name (works for both paths).

## Key decisions (2026-12-20)

(The REPL-jail entries below are superseded by "Key decisions (2026-12-21)"
above; kept as the decision log of what was tried and why it was abandoned.)

- **REPL jail is filesystem-only** (no netns): pasta `-a` was tested and does not
  work unprivileged (no guest interface appears, and it broke the guest loopback
  probe). `bin/eca-repl-jail` runs the dev JVM under `jai -j eca-repl` with
  `jai/eca-repl.conf` (overlay + masks, no `eca_netns` hook), so its listeners
  are plain host loopback ports. No publisher/relay exists; the earlier
  `:host-*` port-offset scheme was removed.
- **`ports.edn` (repo root) is the tracked port convention**: nrepl 7889,
  remontoire 7888, reveal 7890, portal 7778 (7777 = ECA remote listener),
  flow-storm ws 7722. `.eca-ports.edn` stays the untracked runtime file.
- **nft**: the ECA jail chain allows loopback 7888–7889 (remontoire + nREPL via
  pasta's mirror). The 7722 callback rule is unnecessary now — the JVM shares
  the host netns, so FlowStorm's `:debugger-host` is plain `127.0.0.1`.
- **io-prepl `:accept`** must be the symbol `(quote clojure.core.server/io-prepl)`;
  a fn value or the `core-server` alias throws ClassCastException (or a
  FileNotFoundException on the alias) in `accept_connection`. Verified:
  `(+ 1 2)` evaluates over the socket.
- **clj-surgeon on the host**: native `bb` + `clj-kondo` + `clj-kondo-admission`
  in `~/.local/bin`, clone at `~/src/clojure/clj-surgeon`, wrapper
  `bin/clj-surgeon`. The wrapper passes `-Duser.home=$HOME` as a bb argument:
  jailed processes run as namespace root, native-image bb derives `user.home`
  from passwd (`/root`), and `JAVA_TOOL_OPTIONS`/`BB_OPTS` are ignored by
  Substrate VM builds. Analyzer-gated ops (`:ls`, `:forward-refs`) work inside
  the jail with this; large-file analyzer output can exceed the 1MB visible
  byte limit and surface as "returned invalid JSON".
- **Overlay freshness**: `jai -u` clears stale dentry views that hide newly
  installed host binaries (seen with `bb` in `~/.local/bin`).
- **`eca-flowstorm`/`eca-reveal`** rewritten for the jai era: they read
  `ports.edn`, check the listener is up, and use `127.0.0.1` callbacks.

## Key decisions (2026-12-02)

- **Reveal GUI on the host for the sandboxed dev JVM** (2026-12-03): the guest
  dev JVM (`eca-repl` BOOT) starts a second socket listener alongside nREPL —
  `clojure.core.server/io-prepl` on fixed guest 0.0.0.0:7890 — and
  `eca-msb` publishes host localhost:<.eca-ports.edn :reveal> to it. The host
  side is `eca-reveal` (new, mirrors `eca-flowstorm`): opens the Reveal GUI
  against that socket via `-X vlaaad.reveal/remote-prepl :port <host-port>`.
  No new guest deps (`clojure.core.server` ships in the ClojureStorm fork);
  no image rebuild; no network-policy change (host→guest published ingress
  is default-allow; the guest makes no outbound Reveal requests); no MCP/cred
  wiring (Reveal is a dev tool, not an ECA MCP server). The guest GUI is
  impossible (microVM is headless); nREPL middleware was rejected (opens the
  window in-process in the VM); the 3-machine socket-REPL-server pattern was
  rejected (editor path is already nREPL via CIDER; ECA speaks JSON-RPC).
- **Prepl `:address "0.0.0.0"`** is explicit — `clojure.core.server` defaults
  `:address` to loopback, which would strand the prepl on guest 127.0.0.1 and
  make it unreachable via the published port (nREPL binds 0.0.0.0 for the same reason).

## Key decisions (2026-12-01)

- All MCP servers run as **stdio processes on the host**, behind
  **supergateway@4.3.0** on `127.0.0.1:5555/5556` (kagi, kiwix; `--stateful
  --healthEndpoint /healthz`), shared by host Desktop sessions and sandboxes via
  the socat forwarders on guest loopback (`HOST_PORTS`) plus
  `allow@host:tcp:<port>` rules. fetch (5558) is native streamable HTTP on the host, not behind supergateway.
- **kagi**: token stays host-side only. The shim translating
  `KAGI_MCP_TOKEN` → `KAGI_API_KEY` is the only path that touches it; the guest
  holds nothing and presents no token. No msb protected secret, no `--secret-conf`,
  no URL rewrite for kagi.
- **openrouter** (LLM traffic): msb protected secret,
  `headers=authorization@openrouter.ai`, TLS interception for the LLM path only.
- **Wrapper**: two-stage launch (`msb create` idle, then `msb exec --stream`);
  never `msb run` (buffers output, hangs). Cleanup trap on EXIT/TERM/INT.
  `HOST_PORTS="47831 47832 8000 8377 8888 3128 5555 5556 5558"`
  (radiance 47832, strata 47831, paiton 8000, llmhub 8377, unsloth 8888,
  jai-net proxy 3128, kagi 5555, kiwix 5556, fetch 5558). redshift 8005 and
  distill 5557 were dropped; the provider set mirrors eca-config/config.json.
- Guest network: default-deny egress + allow@dns + host rules + HTTPS allowlist
  (openrouter.ai, models.dev, maven/clojars/github/codeload/githubusercontent);
  `--net-strict=false` so `Host: localhost` forwarded traffic passes. TLS
  interception only for the openrouter path.

## Snapshot state (2026-12-01)

- All three bridge units enabled/active; `/healthz` on 5555/5556/5557 returns `ok`.
- `eca-drift`, `eca-eca-images`, `eca-bin` running at snapshot time.
- No sandbox for `focus` at snapshot time.

## Open items — NOT fixed, do not implement without an explicit request

1. `defaultModel` — resolved 2026-12-02: `paiton/inkling-2-mini`, matching the declared
   and served id (was `paiton/qwen/inkling-2-mini` at the 2026-12-01 review).
2. `remote.password` is the placeholder `something`.
3. The image pre-warms the dev-JVM deps (`eca-dev-jvm.edn`) plus the deps of
   whichever projects were passed with `--dir` at build time (alias combos:
   `--alias` args, default `:test :test:build`); project deps of anything else
   still re-download inside the guest.
4. xi's `mcp.edn` still carries Bearer headers to the bridges (now ignored); xi
   also carries a plaintext openrouter key in its own config.
5. `brepl eca install` is per-project; hooks duplicate file edits.
6. `eca-repl` clobbers the host `.nrepl-port` file in the same directory.
7. Source control for the setup — DONE (2026-12-02): everything above lives in
   `~/src/clojure/eca-setup`, tracked by git. Edits go in the repo and are
   symlinked into the live system.

## Candid findings — 2026-12-01 review, reconciled 2026-12-02

Findings only — nothing here is fixed by this file. Full detail: HTML §12.

High:
1. Paiton unreachable from the sandbox — RESOLVED (paiton now forwarded on its current port 8000; the old 8042 mapping is gone).
2. `defaultModel` mismatch — RESOLVED 2026-12-02 (see item 1 above).
3. Image pre-warms dev-JVM deps (`eca-dev-jvm.edn`, single source for the
   image pre-warm and the guest-side `eca-repl` boot — resolved 2026-12-02)
   plus zero-or-more `--dir` project deps (2026-12-21); OTHER projects'
   project deps still re-download — by design.

Medium:
- Three `port_of()` helpers with the same defaults — OPEN.
- Two-and-a-half parallel pin lists (eca-repl now reads shared `eca-dev-jvm.edn`;
  eca-flowstorm inline; Dockerfile) — half-solved (2026-12-02); eca-flowstorm and
  the Dockerfile should reference the same file.
- `.nrepl-port` clobbering — OPEN (§11 ⑤).
- Approval regexes are a weak boundary by design — OPEN; belt-and-braces, not a
  security control (plain `push` passes; `-delete`/`-f` catches are suffix-matched).
- Orphaned helper sandboxes — RESOLVED: no sandboxes running at 2026-12-02.

Lower:
- `--replace` silently discards a running session's VM (incl. detached dev JVM)
  — OPEN.
- No pre-flight/doctor — partially mitigated by `install.sh` (reports inputs +
  runs checks; no LLM/MCP reachability) — OPEN.
- Inline boot expression in `eca-repl` — OPEN (a file on the image would help).
- `kagi__kagi_extract` disabled posture undocumented — OPEN.
- `.eca-ports.edn` duplicates defaults verbatim (focus) — OPEN (deliberate; a
  keep-in-sync comment would help).
- Documentation snapshot drift — OPEN (this page was invalidated by the 2026-12-02
  defaultModel fix the same way).
- Version manifest for the tools — OPEN.

Not flagged: secrets 600; no `eca-msb-secrets.yaml` (deleted 2026-12-01);
`--pull never`; bridge units pinned/`--host 127.0.0.1`/`Restart=on-failure`;
focus ports file matches defaults.

## Conventions and rules for future agents

- Do not kill or reconfigure the three systemd user units except explicitly
  requested; verify with `systemctl --user status` / `curl 127.0.0.1:5555/healthz`
  after any wrapper or service change.
- Do not print, echo, or quote secret values from `~/.config/eca-secrets/` or
  from `~/.config/xi/config.edn`. Cite the locations, never the contents. Tool
  arguments are logged verbatim to `~/.config/ECA/logs/`, so never write a
  secret value through a file-write or shell tool either.
- Do not hand-edit `~/.config/eca/config.json` — it is the user's file. Edit the
  doc and report conflicts instead.
- Keep the HTML doc and this file in sync with any change.
- After wrapper/service changes: `bash -n` the wrappers, `curl /healthz`,
  `msb list`; after config/doc changes: re-render the HTML (headless Chrome)
  and check the changed regions.
- All setup files are in the git repo `~/src/clojure/eca-setup` — edits go in the
  repo, not at live paths; live paths are symlinks into the repo.
- On a fresh machine, `./scripts/install.sh` wires links + units and verifies;
  `--check` reports problems without changing anything. The installer never
  fills in secrets or machine-specific paths — the bridge shim and units pin
  absolute node/kagimcp paths, so a new machine needs those checked/adjusted
  by hand.
- Commit on deliberate changes; no stray temp files.

## Source control — implemented

Everything lives in `~/src/clojure/eca-setup` (not a branch of any project repo):

- `eca-config/` — the global ECA config directory: `config.json` (holds no secret
  values and no credential references — the openrouter and moonshot providers
  carry no `key` at all; llmhub supplies both keys host-side),
  `agents/my-code.md`, `skills/`,
  `eca-setup-paiton.html`, `eca-setup-paiton-agents.md`. The guest mounts this
  directory directly; `~/.config/eca` is a symlink to it.
- `bin/` — the launcher and the host-side scripts: `eca-msb`, `kagi-mcp-bridge`,
  `eca-secret-get`, `eca-repl`, `eca-flowstorm` (all symlinked from
  `~/.local/bin/`).
- `systemd/` — the three bridge units (symlinked from `~/.config/systemd/user/`).
- `images/` — `clojure/Dockerfile`, `clojure/eca-dev-jvm.edn` (the shared dev-JVM
  deps), and `eca-sandbox-overrides.json` (symlinked; copied into the guest by
  the wrapper). Built via `scripts/build-image.sh` (scratch context assembled
  from these files + one `prewarm/<n>/deps.edn` per `--dir` project); passed
  project deps are not tracked.
- `scripts/check.sh` — the gate: configs parse, no credential-looking content in
  the config, `.env.example` value-free, units verify, wrappers syntax-check,
  live paths resolve, no env files leak in.
- `.env.example` — the shape of `~/.config/eca-secrets/eca-secrets.env`. Tracked, never filled.

Do not track: `~/.config/eca-secrets/` (the live secrets directory),
`~/.config/xi/**` (plaintext keys), `.nrepl-port`, `.eca-ports.edn`, or any
project `deps.edn` pre-warm file.

## How to verify the setup end-to-end

- `systemctl --user list-units '*mcp*'` — three units active.
- `curl -s 127.0.0.1:5555/healthz; curl -s 127.0.0.1:5556/healthz; curl -s 127.0.0.1:5557/healthz` — all `ok`.
- `msb list` — sandbox state.
- Config sanity: `python3 -c "import json;json.load(open(__import__('os').path.expanduser('~/.config/eca/config.json')))"`
- Boot/launch a sandbox via the wrapper for a scratch project before assuming a
  change works (the scratch-project pattern was used on 2026-12-01).
- Re-render `eca-setup-paiton.html` in headless Chrome after doc changes.
