#!/usr/bin/env bash
# context-mode preToolCall hook for ECA (manual MCP install; no plugin).
#
# The eca-plugins "context-mode" plugin ships hooks/pretooluse.mjs, but
# context-mode 2.2.x replaced the per-hook mjs files with a single
# `context-mode hook --agent <id>` entrypoint (JSON on stdin, answer on
# stdout). This wrapper does two jobs:
#   1. translate ECA hook input (tool_name = eca__shell_command etc.) into
#      the claude-code shape the hook adapter expects (Bash/Read/Grep);
#   2. translate the claude-code decision output
#      (hookSpecificOutput.permissionDecision / .additionalContext) into
#      ECA's preToolCall shape (approval / additionalContext).
#
# Emits {} when context-mode has nothing to say, so the tool call proceeds.
set -euo pipefail

input="$(cat)"

MISE="$(command -v mise || echo /home/linuxbrew/.linuxbrew/bin/mise)"

cwd="$(jq -r '.cwd // empty' <<<"$input")"
# ECA sends NATIVE tool names (read_file, shell_command), not the
# approval-style eca__ prefixed names, so both spellings are mapped.
mapped="$(jq -c '{
  hook_event_name: "PreToolUse",
  tool_name: (if (.tool_name | test("^(eca__)?shell_command$")) then "Bash"
              elif (.tool_name | test("^(eca__)?read_file$")) then "Read"
              elif (.tool_name | test("^(eca__)?grep$")) then "Grep"
              else .tool_name end),
  tool_input: (.tool_input // {}),
  session_id: (.session_id // "eca"),
  cwd: (.cwd // ".")
}' <<<"$input")"

out="$(CLAUDE_PROJECT_DIR="${cwd:-$PWD}" "$MISE" exec -- context-mode hook --agent claude-code <<<"$mapped" 2>/dev/null || true)"

# Translate claude-code decision shape -> ECA preToolCall shape; anything
# unrecognized (including empty output) becomes {}.
[ -n "${out:-}" ] || out='{}'
jq -c '
  (.hookSpecificOutput // .) as $h
  | if $h.permissionDecision == "deny" then
      {approval: "deny",
       additionalContext: ($h.permissionDecisionReason // "blocked by context-mode")}
    elif $h.permissionDecision == "ask" then
      {approval: "ask", additionalContext: ($h.permissionDecisionReason // "")}
    elif ($h.additionalContext // null) != null then
      {additionalContext: $h.additionalContext}
    else {} end
' <<<"$out"