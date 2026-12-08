# eca-changes-web

Single-page local web UI for reviewing and applying `eca-changes` jail
overlay changes (`~/.jai/*.changes`) into your real home directory.

Tracked in the eca-setup repo; the live unit is `systemd/eca-changes-web.service`
(`scripts/install.sh` symlinks it into `~/.config/systemd/user/` and starts it).
`server.py` serves `index.html` from its own directory, so the two files only
need to sit next to each other.

## Run (on the host, outside the jail)

```sh
python3 ~/src/clojure/eca-setup/eca-changes-web/server.py          # default port 8642
python3 ~/src/clojure/eca-setup/eca-changes-web/server.py 9000     # custom port
```

Then open http://127.0.0.1:8642. The server binds 127.0.0.1 only and
needs no dependencies beyond Python 3 stdlib (rsync and `eca-changes`
are used when present).

## What it does

- Lists all overlay entries via `eca-changes -a -m` (statuses: MOD, ADD,
  DEL, OPAQUE, META, NOOP), with search and status filters.
- Noise is hidden by default (agent bash churn: atuin state `.atuin/*`,
  `.bash_history`, the z.sh ranking database `~/.z`, jai-masked secret files,
  eca caches, `.jai/*`); toggle with the "show noise"
  checkbox. Patterns come from two sources merged at load: the server forwards
  `~/.jai/.defaults` (jai's own mask list, host-side only) and `index.html`
  carries a builtin fallback list (`NOISE_BUILTIN`). A pattern `X` or `X/*`
  hides the entry and everything under it, including whole-dir whiteouts.
- Column headers sort on click (status/path/size/changed); default order is
  severity (DEL > MOD > ADD first). Size sorts numerically.
- Click any row to see a colored unified diff (real file vs staged copy),
  served by `eca-changes --diff`.
- Select rows and press "copy up" to rsync staged files into `$HOME`.
  Selecting DEL rows offers "delete", which removes the matching real
  file/directory (whiteout apply). Nested `.wh.*` entries inside a
  selected directory are applied and never copied as literal files.

## API

| Method | Path                  | Purpose                                   |
|--------|-----------------------|-------------------------------------------|
| GET    | `/api/list`           | parsed overlay listing                    |
| GET    | `/api/diff?path=REL`  | unified diff, real vs staged              |
| POST   | `/api/copy`           | `{"paths": [REL, ...]}` -> copy/delete    |

## Caveats

- Applying changes into a mounted jail overlay may be undone on
  remount; for a clean apply consider `jai -u -j eca` (unmount) first.
- Path traversal is rejected; all targets are resolved and confined to
  `$HOME`, all sources to the changes dir.