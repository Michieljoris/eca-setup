---
name: semble
description: Code search for the current repository or a git URL. Use it before Grep or Glob for concept questions with no name to match, for docs and config search, and for lookups spanning several repos. It cannot list files and cannot return a whole symbol. For structure, use ast-bro instead.
user-invocable: true
---

Use semble's MCP tools to find code by describing what it does or naming a symbol, instead of grep. They return file paths and line numbers; the index is built on the first call and cached for the session.

- `search`: pass a natural-language or code `query` and the repository path or git URL as `repo` (a list searches several repos together). Results show the signature and first lines; set `max_snippet_lines` to `null` for the full chunk, or raise `top_k` for more results. Set `content` to `docs`, `config` or `all` to search beyond code.
- `find_related`: pass `file_path` and `line` from a search result, plus the same `repo` and `content`, to find similar code.

### Workflow

1. Start with `search`; set `content` when searching beyond code.
2. Navigate directly to the returned file and line. Do not re-search or grep for the same content.
3. Optionally use `find_related` with a result's `file_path` and `line` to discover related code.
4. If the answer may live in a sibling repo, pass all relevant repo paths to one `search` call.
5. Use a literal text search only when you need every occurrence of a literal string across the whole repo (e.g., all callers of a renamed function).

### CLI fallback

If the MCP tools are unavailable, the same two operations run from a shell. The installed CLI is v0.9.1 and needs no extra; MCP mode is registered as `uvx --from "semble[mcp]==0.9.1" semble`.

```bash
semble search "authentication flow" ./my-project --max-snippet-lines 10  # signature + first lines only
semble search "deployment guide" ./my-project --content docs             # also: config, all
semble find-related src/auth.py 42 ./my-project                          # code similar to a location
semble search "invoice endpoint" ./service-a ../service-b                # several repos together
semble clear orphans                                                      # drop indexes whose path is gone
```

### Routing against ast-bro

semble and ast-bro cover disjoint halves of a lookup; measured on this repo, the same 5-result query cost about 2.5 KB through semble and about 12.3 KB through ast-bro `search`, with only 2 of 10 hits in common.

| Question | Tool |
|----------|------|
| Where might this live, described by behavior, with no name to match? | semble `search` |
| Same question across docs, config, or several repos at once | semble `search` with `content: "all"` or a repo list |
| What else looks like this chunk? | semble `find_related` |
| What is in this file or directory? | ast-bro `map` / `digest` |
| Give me this symbol's body | ast-bro `show` / `context` |
| Who calls it, what breaks if it changes? | ast-bro `callers` / `impact` |
| What did this change touch, by declaration? | ast-bro `diff` / `review` |

semble never lists files and never returns a whole symbol: chunks are capped near 750 characters, so a long definition can split across chunks. Treat a semble hit as a pointer, then use ast-bro for the structure and the exact source.

### Clojure

semble indexes `.clj`, `.cljc`, and `.cljs` through a tree-sitter Clojure grammar (`libtree_sitter_clojure.so`), confirmed on 0.9.1. ast-bro does not parse Clojure at all. Use `clj-surgeon` for namespace extraction, renames, and guarded edits.

### Caveats

1. `find_related` resolves its path against the index root: pass the same relative form the index recorded (`src/auth.py`), not an absolute path or a differently-rooted one, or it answers "No chunk found".
2. Scores are unanchored. Search hits landed between 0.007 and 0.026 and related chunks between 0.39 and 0.43 on this machine, so there is no documented threshold for trusting a hit.
3. A missing grammar degrades silently: "WARNING: Language nginx not found, falling back to line chunking" means that file was chunked by lines, not parsed.
4. `max_snippet_lines: 0` (CLI `--max-snippet-lines 0`) returns paths and line ranges with no code, the cheapest way to enumerate candidates before reading anything.
5. Indexes live in memory for the server's lifetime; `SEMBLE_MCP_IDLE_TIMEOUT` evicts idle ones and reloads them from disk on the next search.