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
  eca caches, `.jai/*`). One control, the "noise filters" dropdown:
  - "show all" clears every filter: all rows show, META/NOOP included.
    "hide all" applies the whole set.
  - "noise filters" dropdown toggles each filter group separately (shell
    history & atuin, npm state, secret/credential files, browser profiles,
    app state & tool caches, generic caches, eca/jai state, python bytecode,
    plus the server-supplied `~/.jai/.defaults` list); each entry shows how
    many listed rows it matches. The summary reads "showing all" /
    "hiding all" / "n/m" accordingly.
  Default is all filters applied (noise hidden), matching the `eca-changes`
  CLI. Patterns come from two sources merged at load: the server forwards
  `~/.jai/.defaults` (jai's own mask list, host-side only) and `index.html`
  carries the builtin groups (`NOISE_FILTERS`). A pattern `X` or `X/*`
  hides the entry and everything under it, including whole-dir whiteouts.
- Column headers sort on click (status/path/size/changed); default order is
  severity (DEL > MOD > ADD first). Size sorts numerically.
- Row clicks are split by column: the checkbox, the status badge and the path
  select or deselect the file; clicking the size or changed cell shows that
  file's colored unified diff (real file vs staged copy), served by
  `eca-changes --diff`. There is no separate diff button.
- `refresh` and the three apply buttons sit on their own left-aligned header
  row (`header .actions`). `main` sizes itself from the header with flex
  instead of a hardcoded `calc(100vh - 53px)`, so the extra row cannot push
  the panes off screen.
- Confirmations are an in-page dialog (`#modal`), not `window.confirm`. Orange
  (copy down) and red (delete) both ask "Are you sure?" and list the affected
  paths (12 shown, then "and N more"). The red variant adds a danger border,
  a red title and confirm button, and states that the deletion cannot be
  undone from the page. Green (copy up) uses the same dialog with neutral
  styling. Enter confirms, Escape or cancel declines.
- "copy up (host -> jail)" is green and pushes real `$HOME` files over the
  staged copies, discarding jail-side edits. It accepts any selection. For a
  directory the staged copy mirrors the host (rsync `--delete`, `.wh.*`
  markers protected), and a DEL row's `.wh.*` marker is dropped so the file
  reappears inside the jail.
- "copy down (jail -> host)" is orange and rsyncs the staged files into
  `$HOME`. Selecting DEL rows also enables "delete", which removes the
  matching real file/directory (whiteout apply). Nested `.wh.*` entries inside
  a selected directory are applied and never copied as literal files. DEL rows
  are excluded from copy down because they have no staged file.
- rsync runs with `-c` (checksum): the staged copy and the real file often
  share size and mtime because both came from the same `rsync -a`, and the
  size+mtime quick check alone would skip the transfer.

## API

| Method | Path                  | Purpose                                   |
|--------|-----------------------|-------------------------------------------|
| GET    | `/api/list`           | parsed overlay listing                    |
| GET    | `/api/diff?path=REL`  | unified diff, real vs staged              |
| POST   | `/api/jail-to-host`   | `{"paths": [...], "force_delete": bool}`  |
| POST   | `/api/host-to-jail`   | `{"paths": [...]}`                        |

## Caveats

- Applying changes into a mounted jail overlay may be undone on
  remount; for a clean apply consider `jai -u -j eca` (unmount) first.
- Copy down merges (staged files are added/overwritten in `$HOME`); copy up
  mirrors for directories (host is the source of truth), so files that exist
  only in the staged copy of a directory are removed there.
- Path traversal is rejected; all targets are resolved and confined to
  `$HOME` (jail -> host) or the changes dir (host -> jail), and every source
  to the other side.