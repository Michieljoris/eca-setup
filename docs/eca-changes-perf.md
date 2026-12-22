# eca-changes performance notes

Remaining efficiency gains for `bin/eca-changes`, `eca-changes-web/server.py`,
and `eca-changes-web/index.html`. Written after the pruning and
stale-while-revalidate work landed; items already done are listed first so
nobody re-implements them.

Measure before implementing: run `time eca-changes -a -m` and a forced
server refresh during a real npm/pip install. If a pruned walk stays under
~1s, skip the Python rewrite (script item 1) and go straight to the
incremental merge (server item 1).

## Already implemented

| # | change | effect |
|---|--------|--------|
| 1 | directory pruning: ignore globs ending `/*` become `find -path/-prune` terms | walk cost becomes O(relevant files), not O(total); 25k-file fixture 950ms -> 84ms |
| 2 | `-P/--no-prune` escape hatch | pruned subtrees recoverable from CLI and UI |
| 3 | stale-while-revalidate, single-flight refresh, changes-dir mtime trigger, `LIST_TTL` 120s -> 10s | polls never stack or block; top-level activity visible within one poll tick |
| 4 | lazy diffstat (`--stats` opt-in) and cmp skipped when sizes differ | removes 3 forks per changed row and full reads on edited files |
| 5 | `+A/-D` counts moved to the `/api/diff` response | same forks, paid once per viewed row instead of per listed row |

## Script: bin/eca-changes

1. **Python walk (largest remaining gain).** The per-file classification
   (stat, getfattr, cmp) spawns 3-6 subprocesses per relevant file at
   1-2ms each. A Python walker using `os.scandir`, `os.lstat`, and
   `os.listxattr` does the same work with zero forks: 100k relevant files
   in about 1s instead of minutes. Cleanest shape: a
   `eca-changes.py --json` helper the server calls directly; the bash CLI
   stays for terminal use. Parallelizing bash instead (`xargs -P`) is
   strictly worse effort-to-outcome.

2. **Compiled ignore matching.** `ignored()` loops ~20 bash globs per path;
   at 100k paths that is seconds of pure bash even without forks. A single
   precompiled matcher (Python `fnmatch`, or one `case` over a hash of
   directory prefixes) removes it. Only matters if item 1 is skipped.

3. **Top-level glob gap. [done]** `*/node_modules/*` requires a parent
   segment, so `node_modules/` directly under `$HOME` was neither ignored nor
   pruned. Same for any pattern of the form `*/X/*`. `add_ignore()` in
   `bin/eca-changes` and `bin/jai-watch` now normalizes each pattern at load
   time: a `*/X/*` glob also adds the bare `X/*` glob and the `X` directory
   prefix, so the top-level subtree is ignored and pruned too.

4. **Incremental listings.** `--since` already exists. A `--json` mode
   (item 1) plus stable row identity would let a refresh walk only
   `-newermt <last-start minus overlap>` and let the caller merge by path.
   Refresh cost becomes O(changes since last walk). Pair with server item 1.

5. **Micro-forks.** `stat` + `numfmt` per row, `readlink` twice per symlink
   pair. Individually small; collectively ~30% of a pruned walk's time on
   small overlays. Fold into the Python rewrite rather than optimizing bash.

## Server: server.py

1. **Incremental merge.** Keep the previous rows per variant; on refresh,
   run the script with `--since <last walk start minus 5s>` and merge:
   new rows replace by path, vanished paths drop. Depends on script item 4
   for a clean interface. Turns every tick into a near-zero walk on quiet
   overlays.

2. **Event-driven invalidation.** inotify on the changes dir (the jail
   upperdir) would replace polling entirely: one event collapses into one
   debounced walk. Caveat: inotify propagation through overlayfs mounts is
   unreliable; watching the upperdir directly on the host works. The mtime
   trigger already covers top-level changes cheaply, so this is optional.

3. **Cross-variant single-flight.** The walking flags are per
   `no_prune` variant; a tab with the toggle on and one with it off can run
   two walks concurrently. Serialize across variants if overlay I/O becomes
   the bottleneck. Rare in practice.

4. **Payload size.** Pruning shrank `/api/list` bodies, but a `-P` full
   walk on a cache-heavy overlay can still emit tens of thousands of rows.
   Options: gzip the response (`Content-Encoding`), or stream NDJSON so the
   UI renders progressively. Only worth it if full-walk payloads are seen
   in practice.

## Web view: index.html

1. **Row cap or virtualization.** `render()` rebuilds the whole `<tbody>`
   and `signature()` joins every row into one string on each tick; both are
   O(total rows). Fine at hundreds of rows, sluggish at tens of thousands
   (full-walk mode). A visible-row cap with "showing first N" or windowed
   rendering bounds both.

2. **Shared noise config.** The UI's `NOISE_FILTERS` and the script's ignore
   list are two divergent lists; `~/.jai/changes.ignore` is no longer a third,
   since `bin/eca-changes` and `bin/jai-watch` both read it directly. One config
   file with named groups, read by both (script `--group` flag; server
   passes groups through), removes double filtering and makes the
   per-group hidden counts real again. This is the 1.3.2 task; it is a
   maintainability win first, a speed win second.

3. **Diff pane on huge diffs.** `renderDiff` splits and maps every line of
   the diff text; a 50k-line generated file stalls the tab. Cap rendered
   hunks with a "truncated, N more lines" footer, or render in a Worker.

4. **Incremental signature.** Hash rows into a short digest as they arrive
   instead of rebuilding one giant string per poll. Only matters together
   with item 1 at scale.

## Suggested order

1. Measure on a real npm-sized overlay (no code).
2. Script item 3 (one-line correctness + coverage fix).
3. Server item 1 + script item 4 together, if walks are still slow after
   pruning; otherwise stop here.
4. Script item 1 (Python walk) if relevant-file counts routinely reach tens
   of thousands.
5. UI items 1 and 3 only if full-walk payloads appear in practice.