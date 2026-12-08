# ECA setup — versioned source of truth

Single git repo for the paiton ECA setup: the launcher, the host-side MCP
bridges, the sandbox image definition, the global config, the agents/skills,
and the documentation.

## Layout

- `eca-config/` — the global ECA config directory (mounted read-only into the
  guest at `/root/.config/eca`; `config.json` holds `${cmd:...}` snippets and
  no secret values — credentials live in `~/.config/eca-secrets.env`, which is
  never tracked here).
- `bin/` — the host-side scripts: `eca-msb` (the launcher the editor calls),
  `kagi-mcp-bridge` (host-side kagi shim), `eca-repl` (guest dev JVM),
  `eca-jailed` (jail wrapper the desktop spawns as its server: it nulls
  `params.processId` in the first `initialize` frame, then execs the real
  binary under `jai -j eca`), `eca-flowstorm` (host debug UI),
  `eca-reveal` (host Reveal GUI), plus the
  jai stack: `jai-monitoring-start` (supervisor for the watch/audit viewers),
  `jai-watch` (overlay-write desktop notifications), `jai-watch-view`
  (watch-log page on 127.0.0.1:8737), `audit-view` (proxy audit page on
  127.0.0.1:8741), and `jai-net-log.py` (the mitmproxy addon that writes the
  audit log).
- `systemd/` — the three bridge units (`kagi`, `kiwix`, `distill`), each
  bridging a stdio MCP server to streamable HTTP on 127.0.0.1:5555/5556/5557,
  plus `eca-changes-web` (jail overlay review UI on 127.0.0.1:8642, serving
  `eca-changes-web/` from this repo),
  `jai-monitoring` (the jai watch stack), `jai-net` (the mitmdump proxy on
  127.0.0.1:3128; `mitmdump` writes its flow detail to stdout, so the flows
  land in the user journal — `journalctl --user -u jai-net -f` — and there is
  no mitmweb UI on 8081; the mitmproxy binary itself is a prerequisite, never
  tracked),
  and `llmhub` (the local-LLM proxy).
- `llmhub/` — the llmhub app (`llmhub.py`, `dashboard.html`,
  `fake-backend.py`, `config-example.toml`; stdlib Python only, no pip
  dependencies). Its unit is `systemd/llmhub.service` on 127.0.0.1:8377. The
  dashboard's Services box runs `scripts/check-services.sh` on an interval, so
  the same gate that backs `./scripts/check-services.sh` on the command line
  also appears in the UI. The live config (`~/.config/llmhub/config.toml`) is
  machine-local and never tracked; the unit names this directory's `llmhub.py`
  by its real path, so no `~/src/llmhub` alias is needed.
- `eca-changes-web/` — the jail overlay review UI (`server.py`, `index.html`;
  stdlib Python only, no pip dependencies). Its unit is
  `systemd/eca-changes-web.service` on 127.0.0.1:8642, and it runs on the host,
  never in the jail, because copying staged changes into the real home has to
  happen outside the sandbox. `server.py` serves `index.html` from its own
  directory and shells out to `eca-changes`, so no path beyond the unit's
  `ExecStart` is pinned; the noise-filter glob list lives in `index.html`
  (`NOISE_BUILTIN`), merged with `~/.jai/.defaults` at load.
- `images/` — `clojure/Dockerfile` (the `eca-clojure:latest` image), `clojure/eca-dev-jvm.edn` (the shared dev-JVM deps file, used by both the pre-warm and the `eca-repl` boot), and `eca-sandbox-overrides.json` (the credential overrides copied into the guest).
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
- `.env.example` — the shape of the host-only secrets file. **Values never
  live here.**

## How it stays in sync with the live system

Everything is symlinked from the live path to the repo (e.g.
`~/.local/bin/eca-msb` → `bin/eca-msb`; the guest mounts the repo's
`eca-config/` directory directly). Edits go to the repo, never to a stray
copy elsewhere. `./scripts/check.sh` verifies the repo is coherent.

## Fresh machine

Run `./scripts/install.sh --check` first — it reports what is missing (msb, npx,
the secrets file, the mitmdump binary, which links) with no changes made.
Provide the prerequisites (install msb, a node/npx, mitmproxy (for
`mitmdump`),
`~/.config/eca-secrets.env` chmod 600, the `eca-clojure:latest` image or an
`ECA_MSB_IMAGE`), then run
`./scripts/install.sh` to create the links, enable+start the bridge
units, and verify. The installer never patches machine-specific paths (the
bridge shim's pinned node/kagimcp paths) — it reports them; a new machine may
need the repo paths adjusted by hand. The secrets file is created by the
operator, never by the installer.

## Building + updating the clojure image

The `eca-clojure:latest` image is built from `images/clojure/Dockerfile` (the ECA
sandbox base image plus JDK 21, rlwrap, socat, the Clojure CLI, the pinned
clj-surgeon toolchain and brepl, with deps pre-warmed). Ship the build through
the repo's own script:

```bash
./scripts/build-image.sh [project-dir]   # default project: ~/src/focus
```

The script assembles a scratch build context from the tracked files plus the
project's `deps.edn` (copied from `<project-dir>/deps.edn`, never tracked),
then `docker build` and `docker save | msb load` — symlinks pointing outside
the context are rejected by docker's COPY, so the build always gets real
copies. The shared `eca-dev-jvm.edn` is the single source of the dev-JVM deps:
the image pre-warms them from it, and `eca-repl` resolves the baked copy
inside the guest at boot time — do not fork the list.

When to rebuild:
- After any Dockerfile change (new tool, image-layout change, pin changes).
- After the project's `deps.edn` changes — `build-image.sh` re-copies it each
  time, so just re-run the script.
- The `--pull never` flag means a registry never refreshes the image, so the
  load after rebuild is the only way to ship a new image; existing sandboxes
  also keep their current image until the next `msb create` (the wrapper
  replaces sandboxes by design on session end).

When not needed:
- Dependency drift without a Dockerfile change — the `m2`/`gitlibs` mounts are
  persistent, so a rebuilt image is not required just to get new crates; Clojure
  re-resolves against the mount.

Known gap (tracked in the HTML, §12): the dev-JVM pre-warm is shared across
projects, but the project's own deps only pre-warm for the project the
context was built from (focus). Other projects re-download the project deps
inside the guest on first run.

## Never commit

- `~/.config/eca-secrets.env` — the host-only credentials file.
- Anything matching `*.env` / `*.key` in this repo (enforced by `.gitignore`).
- `~/.config/xi/**` — the xi tool's own config (plaintext openrouter key).
- `.nrepl-port` / `.eca-ports.edn` — project-local runtime files.

## Source control hygiene

- Commit after each deliberate change to the setup; no stray temp files.
- `./scripts/check.sh` before committing (and whenever the wrapper, units, or
  image change).
- Keep `eca-setup-paiton.html` and `eca-setup-paiton-agents.md` (in `eca-config/`)
  in sync with the setup.
