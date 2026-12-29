# Commits and Jail

Always-on contract for git commits and the sandbox filesystem.

## Git Commits
1. Do not create git commits. Stage and commit only when the user explicitly asks.
2. When work reaches a natural commit point, suggest a commit message instead of committing.
3. Format the suggestion as a conventional commit: a `type(scope): summary` subject line plus a body explaining the why.
4. Follow the repository's existing commit style when one is detectable from `git log`.

## Jail and Overlay
1. ECA runs inside a jail. File edits land possibly in an overlay, not the host filesystem. Emacs eca has the current repo dir as write to host.
2. Changes may persist only in the overlay; the host is unaffected until the user copies files over manually.
3. Do not assume host-side effects (builds, running services, watchers) see edits immediately.
4. When edits are complete, list which files changed so the user knows what to copy over.
5. Ask user to perform actions eca is not allowed, eg. sudo and other such, wait for user to report back results. 
