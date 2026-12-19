#!/usr/bin/env bash
# preToolCall hook: inject a default User-Agent into fetch MCP tool calls.
#
# mcp-fetch-server (fetch.zach.dev) has no operator env var for default
# headers (only DEFAULT_LIMIT, MAX_RESPONSE_BYTES, proxy vars). Some sites
# (e.g. codeberg.org's Anubis gate) 403 the server's default UA. This hook
# adds a modern browser UA to every fetch__fetch_* call that did not supply
# its own User-Agent header. Caller-supplied headers win per-key.
set -euo pipefail

input="$(cat)"

tool="$(jq -r '.tool_name // empty' <<<"$input")"
if ! [[ "$tool" =~ ^(fetch__)?fetch_(html|markdown|readable|text|json)$ ]]; then
  echo '{}'
  exit 0
fi

DEFAULT_UA="Mozilla/5.0 (X11; Linux x86_64; rv:142.0) Gecko/20100101 Firefox/142.0"

headers="$(jq -c '.tool_input.headers // {}' <<<"$input")"

# Skip injection when the caller already set any User-Agent variant.
has_ua="$(jq -r '[keys_unsorted[] | select(ascii_downcase == "user-agent")] | length' <<<"$headers")"
if [ "$has_ua" != "0" ]; then
  echo '{}'
  exit 0
fi

merged="$(jq -c --arg ua "$DEFAULT_UA" '. + {"User-Agent": $ua}' <<<"$headers")"
jq -nc --argjson h "$merged" '{updatedInput: {headers: $h}}'