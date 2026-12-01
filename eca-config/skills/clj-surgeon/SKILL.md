---
name: clj-surgeon
description: >-
  Structural Clojure reads and guarded refactors with the clj-surgeon CLI
  (babashka + clj-kondo). Use for namespace extraction, namespace rename,
  declare cleanup, dependency inspection before large refactors, and atomic
  multi-form/multi-file edit transactions with undo receipts. Do not use for
  ordinary small reads/edits — native tools remain the default there.
---

# clj-surgeon (CLI route)

`clj-surgeon` parses Clojure/CLJS/CLJC with rewrite-clj and returns EDN.
Every call is **`:op <name>` plus key-value pairs** — there are no positional
arguments. `clj-surgeon outline file.clj` fails with `Unknown op: .`; that
means YOUR syntax, not a broken tool. Never respond to it by silently falling
back to text surgery — fix the call.

Known-good smoke test:

```bash
clj-surgeon :op :ls :file src/my/ns.clj
```

Availability: installed in the `eca-clojure` sandbox image
(`/usr/local/bin/clj-surgeon`). If `command -v clj-surgeon` fails you are in
an unsandboxed session without the tool — use native tools instead.
There is NO clj-surgeon MCP server here; ignore any MCP tool names
(`inspect_clojure`, `apply_clojure_changes`, ...) — the CLI is the only route.

## Routing: when to use it

Native read + native patch stays the default for ordinary Clojure edits
(measured by the upstream project: layering Surgeon onto a native loop costs
~2x wall time with no quality gain). Reach for clj-surgeon when one of these
applies — each has no native equivalent or a measured win:

- `:extract!` — move forms to a new namespace (dependency-aware, guarded).
- `:rename-ns!` — structural namespace rename across files.
- `:fix-declares!` — eliminate removable `(declare ...)` forms.
- `:ls-deps` / `:topo` / `:deps` — dependency structure before a large
  refactor.
- One known multi-form/multi-file decision → one `:change!` transaction
  instead of many fragile patches (exact before/after forms and counts
  known up front).
- Structural selection/computation over forms (`:cat`, `:match-form`,
  `:xray`) when text search would need line-number choreography.

Do NOT use per-form Surgeon writes for a fan-out change one native patch can
do, and do not re-read files a verified apply receipt already proves.

## Smallest structural read

- Unknown top-level form: `clj-surgeon :op :ls :file FILE`.
- Known owner, line, or distinctive text: `:cat` with exactly one of
  `:form`, `:forms`, `:line`, or `:contains`. `:cat` never dumps a whole file.
- Unknown owner, known EDN pattern: `:match-form` (NOT a regex; `_` matches
  exactly one subtree).
- Computed facts over syntax: `:xray` (capability-limited SCI, read-only).
- `:format :semantic` omits comments/layout; omit it when exact source is
  required.

## Guarded writes

- Several exact edits known → ONE `:change!` transaction via
  `:spec-file -` (heredoc EDN), with `:expect` cardinality guards and
  `:receipt-out`. Count mismatch, overlap, parse failure, or stale bytes
  refuses the WHOLE transaction before writing.
- Single literal edit with known exact before-state → `:edit` with
  `:expect`. Computed edit → `:edit ... :plan-out plan.edn`, review the
  diff, then `:op :replace-subform! :plan plan.edn`. Never chain plan
  generation and application in one guess; never hand-edit a plan.
- A successful receipt is terminal read-back evidence (`:verified` +
  hashes). Do not re-read or diff the files afterward.
- Undo only while all result hashes still match:
  `clj-surgeon :op :undo-change! :receipt /path/receipt.edn`.
- Stop on nonzero exit or EDN `:error`. Use `clj-surgeon :op OP --help`
  when this skill does not cover an operation. Invalid calls often return
  executable `:command-args` remedies — run the remedy, don't guess.

## Load only the required reference

- [CLI operations](references/cli-operations.md) — full read/select/xray
  path DSL, transaction spec schema, delete/insert/rename-binding actions,
  plan/apply details.
- [Advanced operations](references/advanced-operations.md) — dependency
  inspection, extraction (`:extract`/`:extract!`, require policies, caller
  evidence), safe form movement (`:mv`), namespace rename, CLJC ops.

Do not reopen a reference already consumed in this task. After any structural
write, compile/lint/test through the project's normal commands.