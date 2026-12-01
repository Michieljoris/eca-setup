# ECA setup — agents handoff

Handoff note for a future agent resuming this conversation on ECA later. Keep the
companion document (`eca-setup-paiton.html`, same directory) in sync with whatever
changes are made here.

## Purpose

Sandboxed ECA (Editor Code Assistant) for Clojure development on the paiton
workstation: one microVM per project root, per-project nREPL/remontoire/Portal
inside the guest, host-side MCP servers shared by Desktop and sandboxes, and a
default-deny network policy.

## Where everything lives

- `~/.config/eca/config.json` — global config (plain JSON; `mcpServers` entries are
  shared loopback URLs; `${cmd:...}` interpolation for the openrouter key; the kagi
  token never appears here).
- `~/.local/bin/eca-msb` — the launcher the editor calls. Sources the host-only
  secrets file, creates/replaces the sandbox, starts socat forwarders, execs the
  server with `--stream`.
- `~/.local/bin/kagi-mcp-bridge` — shim that sources the host-only secrets file,
  exports `KAGI_API_KEY`, and execs supergateway in front of stdio `kagimcp`.
- `~/.local/bin/eca-repl`, `~/.local/bin/eca-flowstorm` — guest dev JVM / host debug UI.
- `~/.local/share/eca-images/clojure/Dockerfile` — `eca-clojure:latest` image.
- `~/.local/share/eca-images/eca-sandbox-overrides.json` — guest config override
  (`${env:...}` refs, remote UI disabled).
- `~/.config/eca/agents/my-code.md` — the primary agent.
- `~/.config/eca/skills/{brepl,clj-surgeon}` — the two skills.
- `~/.config/eca/eca-setup-paiton.html` — the full human-readable doc. Read it first.
- `~/.config/eca-secrets.env` — host-only secrets (never mount, never commit,
  never echo). Git-unaware.
- `~/.config/systemd/user/{kagi,kiwix,distill}-mcp.service` — the three bridge units.
- `~/.bun/bin/xi` (the `xi` tool) + `~/.config/xi/` — a separate host-side local-LLM
  tool; its own config is intentionally omitted from the doc (see §11/§12 of the HTML).

## Key decisions (2026-12-01)

- All MCP servers run as **stdio processes on the host**, behind
  **supergateway@4.3.0** on `127.0.0.1:5555/5556/5557` (`--stateful
  --healthEndpoint /healthz`), shared by host Desktop sessions and sandboxes via
  the socat forwarders on guest loopback (`HOST_PORTS`) plus
  `allow@host:tcp:<port>` rules.
- **kagi**: token stays host-side only. The shim translating
  `KAGI_MCP_TOKEN` → `KAGI_API_KEY` is the only path that touches it; the guest
  holds nothing and presents no token. No msb protected secret, no `--secret-conf`,
  no URL rewrite for kagi.
- **openrouter** (LLM traffic): msb protected secret,
  `headers=authorization@openrouter.ai`, TLS interception for the LLM path only.
- **Wrapper**: two-stage launch (`msb create` idle, then `msb exec --stream`);
  never `msb run` (buffers output, hangs). Cleanup trap on EXIT/TERM/INT.
  `HOST_PORTS="8005 8042 5555 5556 5557"` (redshift, paiton, kagi, kiwix, distill).
- Guest network: default-deny egress + allow@dns + host rules + HTTPS allowlist
  (openrouter.ai, models.dev, maven/clojars/github/codeload/githubusercontent);
  `--net-strict=false` so `Host: localhost` forwarded traffic passes. TLS
  interception only for the openrouter path.

## Snapshot state (2026-12-01)

- All three bridge units enabled/active; `/healthz` on 5555/5556/5557 returns `ok`.
- `eca-drift`, `eca-eca-images`, `eca-bin` running at snapshot time.
- No sandbox for `focus` at snapshot time.

## Open items — NOT fixed, do not implement without an explicit request

1. `defaultModel` (`paiton/qwen/inkling-2-mini`) does not match the served id
   (`inkling-2-mini`, verified 2026-12-01 via `curl localhost:8042/v1/models`).
   Config is the user's to own; do not edit it unilaterally.
2. `remote.password` is the placeholder `something`.
3. The image pre-warms the `focus` project's deps (`COPY deps.edn`); other
   projects re-download inside the guest.
4. xi's `mcp.edn` still carries Bearer headers to the bridges (now ignored); xi
   also carries a plaintext openrouter key in its own config.
5. `brepl eca install` is per-project; hooks duplicate file edits.
6. `eca-repl` clobbers the host `.nrepl-port` file in the same directory.
7. Source control for the setup (see proposal below) — none exists yet; do not
   `git init` unilaterally.

## Conventions and rules for future agents

- Do not kill or reconfigure the three systemd user units except explicitly
  requested; verify with `systemctl --user status` / `curl 127.0.0.1:5555/healthz`
  after any wrapper or service change.
- Do not print, echo, or quote secret values from `~/.config/eca-secrets.env` or
  from `~/.config/xi/config.edn`. Cite the locations, never the contents.
- Do not hand-edit `~/.config/eca/config.json` — it is the user's file. Edit the
  doc and report conflicts instead.
- Keep the HTML doc and this file in sync with any change.
- After wrapper/service changes: `bash -n` the wrappers, `curl /healthz`,
  `msb list`; after config/doc changes: re-render the HTML (headless Chrome)
  and check the changed regions.
- `paths`: the wrapper, units, image and secret shims all live outside any git
  repo (see §7 of the HTML for the full inventory); the setup is not under version
  control yet (proposal below).

## Source control proposal (not implemented)

Add a git repo, e.g. `~/src/clojure/eca-setup`, tracking: `~/.local/bin/eca-msb`,
`~/.local/bin/kagi-mcp-bridge`, `eca-repl`, `eca-flowstorm`,
`~/.config/systemd/user/{kagi,kiwix,distill}-mcp.service`,
`~/.local/share/eca-images/clojure/Dockerfile`, the overrides file,
`~/.config/eca/config.json` (holds no secret values — keys are `${cmd:...}` refs),
`agents/my-code.md`, `skills/`, `eca-setup-paiton.html`, and this file.
Do not track: `~/.config/eca-secrets.env` (track a `.env.example` instead),
`~/.config/xi/**` (plaintext keys), `.nrepl-port`, `.eca-ports.edn`.
Suggested gate: a small pre-commit (or just a `make check`) running
`python3 -m json.tool` on the config, `systemd-analyze verify` on the units, and
`bash -n` on the wrappers. Keep it local or on a private remote.

## How to verify the setup end-to-end

- `systemctl --user list-units '*mcp*'` — three units active.
- `curl -s 127.0.0.1:5555/healthz; curl -s 127.0.0.1:5556/healthz; curl -s 127.0.0.1:5557/healthz` — all `ok`.
- `msb list` — sandbox state.
- Config sanity: `python3 -c "import json;json.load(open(__import__('os').path.expanduser('~/.config/eca/config.json')))"`
- Boot/launch a sandbox via the wrapper for a scratch project before assuming a
  change works (the scratch-project pattern was used on 2026-12-01).
- Re-render `eca-setup-paiton.html` in headless Chrome after doc changes.
