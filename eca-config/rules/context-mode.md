# context-mode — MANDATORY routing rules

context-mode MCP tools available. Rules protect context window from flooding.
One unrouted `eca__shell_command` can dump 56 KB into context.
Hooks enforce routing for `eca__shell_command`, `eca__read_file`, and `eca__grep`.
Rules cover redirections hooks cannot catch.

## Think in Code — MANDATORY

Analyze/count/filter/compare/search/parse/transform data: **write code** via
`context-mode__ctx_execute(language, code)`, `console.log()` only the answer.
Do NOT read raw data into context. PROGRAM the analysis, not COMPUTE it.
Pure JavaScript — Node.js built-ins only (`fs`, `path`, `child_process`).
`try/catch`, handle `null`/`undefined`. One script replaces ten tool calls.

## BLOCKED — do NOT use

### curl / wget — FORBIDDEN (hook-enforced)
Do NOT use `curl`/`wget` in `eca__shell_command`. Hook blocks it.
Use: `context-mode__ctx_execute(language: "javascript", code: "const r = await fetch(...)")`
     then `context-mode__ctx_index(content, source)` to make the body searchable.

### Inline HTTP — FORBIDDEN
No `node -e "fetch(..."`, `python -c "requests.get(..."`. Bypasses sandbox.
Use: `context-mode__ctx_execute(language, code)` — only stdout enters context.

### Direct web fetching — FORBIDDEN
Use: `context-mode__ctx_execute(language: "javascript", code: "await fetch(url)")`
     then `context-mode__ctx_index(content, source)`, then `context-mode__ctx_search(queries)`.
`context-mode__ctx_index(url, source)` fetches in one step but needs a live HTTPS proxy.

## REDIRECTED — use sandbox

### eca__shell_command (>20 lines output)
Use ONLY for: `git add/commit/push/checkout`, `mkdir`, `rm`, `mv`, `cd`, `echo`.
Otherwise: `context-mode__ctx_batch(commands, queries)` or `context-mode__ctx_execute(language: "shell", code: "...")`

### eca__read_file (for analysis)
Reading to **edit** → `eca__read_file` correct.
Reading to **analyze/explore/summarize** → `context-mode__ctx_execute(file: path, language, code)`;
the file path arrives in the `CTX_FILE` env var inside the sandbox.

### eca__grep (large results)
Use `context-mode__ctx_execute(language: "shell", code: "grep ...")` in sandbox.

## Tool selection

0. **MEMORY**: `context-mode__ctx_search(sort: "timeline")` — after resume, check prior context before asking user.
1. **GATHER**: `context-mode__ctx_batch(commands, queries)` — ONE call replaces 30+.
2. **FOLLOW-UP**: `context-mode__ctx_search(queries: ["q1", "q2", ...])` — ONE call.
3. **PROCESSING**: `context-mode__ctx_execute(language, code)` | `context-mode__ctx_execute(file, language, code)`.
4. **WEB**: `context-mode__ctx_execute(language: "javascript", code: "await fetch(url)")`
   then `context-mode__ctx_index(content, source)` then `context-mode__ctx_search(queries)`.
5. **INDEX**: `context-mode__ctx_index(path, source)` — use `path` not `content` for large data.

## Session Continuity

On resume, search BEFORE asking the user. DO NOT ask "what were we working on?" — SEARCH FIRST.

| Need | Command |
|------|---------|
| What were we working on? | `context-mode__ctx_search(queries: ["summary"], sort: "timeline")` |
| What did we decide? | `context-mode__ctx_search(queries: ["decision"], source: "decision", sort: "timeline")` |
| What constraints exist? | `context-mode__ctx_search(queries: ["constraint"], source: "constraint")` |
