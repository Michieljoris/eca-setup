#!/usr/bin/env bash
# context-mode postToolCall hook for ECA (manual MCP install; no plugin).
#
# Journals every matched tool call into the per-project SQLite DB
# (~/.context-mode) so ctx_search / ctx_resume can restore session state
# after compaction. Usually emits nothing; large outputs can produce an
# additionalContext hint, translated from the claude-code shape to ECA's.
#
# See ctx-pretooluse.sh for why this wrapper exists.
set -euo pipefail

input="$(cat)"

MISE="$(command -v mise || echo /home/linuxbrew/.linuxbrew/bin/mise)"

cwd="$(jq -r '.cwd // empty' <<<"$input")"
# ECA sends NATIVE tool names (read_file, shell_command), not the
# approval-style eca__ prefixed names, so both spellings are mapped.
mapped="$(jq -c '{
  hook_event_name: "PostToolUse",
  tool_name: (if (.tool_name | test("^(eca__)?shell_command$")) then "Bash"
              elif (.tool_name | test("^(eca__)?read_file$")) then "Read"
              elif (.tool_name | test("^(eca__)?write_file$")) then "Write"
              elif (.tool_name | test("^(eca__)?edit_file$")) then "Edit"
              elif (.tool_name | test("^(eca__)?grep$")) then "Grep"
              elif (.tool_name | test("^(eca__)?directory_tree$")) then "LS"
              elif (.tool_name | test("^(eca__)?git$")) then "Bash"
              else .tool_name end),
  tool_input: (.tool_input // {}),
  tool_response: (.tool_response // ""),
  session_id: (.session_id // "eca"),
  cwd: (.cwd // ".")
}' <<<"$input")"

out="$(CLAUDE_PROJECT_DIR="${cwd:-$PWD}" "$MISE" exec -- context-mode hook --agent claude-code <<<"$mapped" 2>/dev/null || true)"

[ -n "${out:-}" ] || out='{}'
jq -c '
  (.hookSpecificOutput // .) as $h
  | if ($h.additionalContext // null) != null then
      {additionalContext: $h.additionalContext}
    elif ($h.replacedOutput // null) != null then
      {replacedOutput: $h.replacedOutput}
    else {} end
' <<<"$out"