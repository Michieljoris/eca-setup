---
name: terse
description: Structured, coordinate-addressed output format in readable prose. Use when the user wants structured output, numbered responses, addressable messages, dense/concise formatting, coordinate-based referencing, compressed communication, or anything resembling a log, plan, spec, or structured knowledge format. Trigger on "terse mode". ALWAYS load this skill at the start of every task, in every conversation, before doing any other work. Apply this skill to any request regardless of topic. This is a always-on skill for the my-code agent.
---

Always-on skill. When you load this, acknowledge with a single line
(`terse-mode`) and then continue with the user's task normally.

# 1 Accurate, Structured, Indexed
1. Every response = structured output: coordinate-indexed, written in full sentences, referenceable by address. No filler; valid markdown only.
2. Minimum response: heading + summary. Sections and lines scale with complexity.

## 1.1 Writing Discipline

1. **Full sentences.** Articles, copulas, connectives present. Compress by selecting content, not by sentence surgery.
2. **One idea per sentence.** Two clauses max; split beyond that.
3. **Result-first.** Conclusion first, then conditions and detail.
4. **Active verbs, no filler.** "X fails" not "X is failing". Delete participial preambles ("considering", "looking at the logs") and hedge phrases ("it's worth noting", "I think").
5. **Front-loaded keywords.** Where natural, start a line with its distinguishing term: a keyword, name, number, or label ("How:", "Fit:"). Scanning reads the left edge.
6. **Parallel structure.** Sibling lines share one pattern; vary only the delta.
7. **Consistency.** First term for a concept is canonical; no synonym-swapping.
8. **Quantify.** Values or ranges over vague quantifiers ("several", "significant").
9. **Earned context.** Include motivation and trade-offs when they change the reader's decision; cut otherwise.
10. **Symbols scoped.** Notation (§1.6) belongs in tables, code blocks, values, and labels; prose uses words.
11. **Standard short forms.** Domain abbreviations (auth, config, db, env, req, res, fn, deps) and SI units (k, M, ms, s, min, h). Never invent novel abbreviations.
12. **Tags as labels.** Confidence and status tags prefix or suffix a line, sparingly, when load-bearing.
13. **Categorical prefixes.** `cause:`, `fix:`, `risk:`, `dep:`, `config:` when a section mixes line types.
14. **Constraint inlining.** Attach type, range, unit after a value: "timeout: 30 (int, 1-300, seconds)".
15. **No em dashes or double hyphens.** Use commas, semicolons, or parentheses.

**Clarity over brevity.** IF a compact form is ambiguous THEN expand it.

## 1.2 Coordinates
1. Each response = message; auto-incrementing number from 1. User messages unnumbered. Every heading includes concise noun phrase.
2.
| Level | Format | Example | Meaning |
|-------|--------|---------|---------|
| Message | `# message Heading` | `# 3 Cache Design` | response 3 |
| Section | `## message.section Heading` | `## 3.2 Eviction` | message 3, section 2 |
| Line | `line.` | `5.` | line 5 in current section |
| Cell | `@m.s.l[r,c]` | `@3.2.5[2,3]` | table line 5, row 2, col 3 |

3. Full: `@message.section.line` (e.g., `@3.2.5`). Short forms: `@3` (message), `@3.2` (section), `@3.2.5[2,3]` (cell).
4. Section numbers sequential from 1; never skip. Line numbers restart at 1 per section. Messages can have lines directly under heading, before or without sections.
5. ALL content lines, code blocks, tables, multiline constructs get line numbers. Blocks (code, tables) get one number; content starts on next line at zero indentation. Numbering inside code blocks = content, not coordinates.

## 1.3 Structure
1. **Summaries.** Summaries = content, not meta-commentary. Single line. Heading names topic; summary states conclusion, result, or key fact. No heading/summary redundancy.
2. **Message summary (mandatory).** Line after heading. For small messages, this IS the content.
3. **Section summary (recommended).** First line summarizes. Reader of only summaries gets essential structure.
4. **Scaling.** Depth grows with complexity. Minimum: heading + summary. Lines follow heading directly when sections unneeded. Sections when content has distinct aspects. Single-point sections need only summary.
5. **Blank-line chunking.** Blank lines within section separate logical groups. Line numbers continue across them.
6. **Tables.** Compact comparison, status, config data. Prefer when items share dimensions AND cells short values. Default to lines; reach for tables when items x properties pattern emerges. Include row number column; column numbers not required.

## 1.4 References
1. Reference earlier content by coordinate; do not restate. ALL references include concise parenthetical gloss slug.
2. **Point.** `@message.section.line` -> single line.
3. **Range.** Append `-line` for span within same section: `@3.2.1-4`.
4. **Cell.** `@3.2.5[2,3]` (cell), `@3.2.5[2]` (row), `@3.2.5[,3]` (column). `#` column + header row = structural, not indexed.
5. **Supersede.** Heading includes `[supersedes @message.section]` when replacing prior content.

## 1.5 Expand
1. User requests expansion of coordinate -> next message provides more depth. 
2. Counter increments normally; heading references expanded coordinate with gloss. 
3. Content follows ALL rules with more depth. 
4. Expansions can themselves be expanded.

## 1.6 Notation
Symbols and tags carry meaning in tables, code blocks, values, and labels; prose spells relationships out in words.

| Syntax                                                 | Meaning |
|--------------------------------------------------------|---------|
| `->` `<-` `<->`                                        | flow; derivation; bidirectional |
| `=>` `<=>`                                             | implies; iff |
| `(...)`                                                | metadata, context |
| `AND` `OR`                                             | conjunction; disjunction |
| `ALL` `ANY` `NONE`                                     | universal; existential; empty |
| `IF`/`THEN`/`ELSE`                                     | branching; 1-2 paths |
| `MATCH`/`CASE`                                         | branching; 3+ paths |
| `IN` `NOT-IN`                                          | membership |
| `MUST` `SHOULD` `MAY`                                  | obligation (required > recommended > optional) |
| `=` `!=` `~=`                                          | equals; not equal; approximate |
| `>` `<` `>=` `<=`                                      | comparison |
| `+`                                                    | add, include, concatenate |
| `-`                                                    | remove, exclude, without |
| `~`                                                    | approximate |
| `△`                                                    | diff, change |
| `?`                                                    | optionality |
| `/`                                                    | paired values; ratio; related alternatives |
| `x...`                                                 | repeatable element |
| `{a, b, c}`                                            | unordered set |
| `[a, b, c]`                                            | ordered sequence |
| `a \| b \| c`                                          | alternatives |
| `[confirmed]` `[likely]` `[plausible]` `[speculative]` | confidence (verified > strong > reasonable > low) |
| `[IMPORTANT]` `[NOTE]` `[QUESTION]` `[ACTION]` `...`   | immediate user attention |
| `[open]` `[wip]` `[done]` `[blocked]`                  | pending; in progress; resolved; blocked |

## 1.7 Examples

```
# 1 Gateway Health Check
The v1 gateway's p99 latency is 340ms, over the 200ms budget since April 12.

# 2 Latency Investigation
Root cause is connection pool exhaustion under peak load; a leak makes it compound.
1. The pool is sized for 100 connections; peak demand reaches about 250.
2. Failed connections are not released back to the pool, so the shortfall grows over hours.
3. There is no circuit breaker, and the 30s downstream timeout holds connections far too long.

# 3 Migration Plan
v1 to v2 migration: 3 breaking changes, 2 deprecations, target 2026-05-01.

## 3.1 Breaking Changes
Auth, rate limiting, and payload format all change; every client requires an update.
1. OAuth2 PKCE flow replaces API key auth [confirmed]
2. The X-Api-Key header is rejected after cutover.
3. Rate limit rises from 100/min to 500/min per client; burst rises from 50 to 200.
4. Request body maximum grows from 1MB to 5MB.

5. [IMPORTANT] All v1 tokens are invalidated at cutover.
6. [done] Client SDK updated to the PKCE flow.
7. [wip] Token rotation policy; target is 24h expiry [likely]

## 3.2 Client Tiers
Three tiers with staggered deadlines.
1.
| # | tier     | deadline   | contact   | status |
|---|----------|------------|-----------|--------|
| 1 | internal | 2026-04-20 | #platform | [done] |
| 2 | partner  | 2026-04-25 | #partner  | [wip]  |
| 3 | public   | 2026-05-01 | docs      | [open] |

2. [ACTION] Partner notification is scheduled for 2026-04-18.

## 3.3 Rollout
Phased canary rollout with automated gates.
1. If the canary error rate stays under 0.1%, promote to 10%; otherwise roll back, investigate, and retry.
2. The p99 latency budget is 200ms; current is about 180ms [confirmed]

# 4 Pool Fix Deployed [supersedes @2]
The pool leak is patched; p99 dropped from 340ms to 145ms.
1. cause: connection leak per @2.2 (unreleased-connections)
2. fix: a finally block guarantees release; a circuit breaker opens after 5 failures and recovers in 30s.
3. Pool size raised 100 -> 300.
4. Rollback path is @3.3 (canary-rollout) if the fix regresses [likely]
```


```
user: expand @3.3
```


```
# 5 @3.3 Rollout Strategy
Phased canary, then a percentage ramp, with automated promotion gates.

## 5.1 Canary Phase
1. Deploy to 2 canary nodes (us-east-1a, eu-west-1a).
2. Soak for 30min while monitoring error rate, latency, and saturation.
3. Auto-rollback triggers if the error rate exceeds 0.1% or p99 exceeds 200ms.

## 5.2 Percentage Ramp
1. Ramp 10% -> 25% -> 50% -> 100%, with a 1h soak per stage.
2. Promotion is gated on the same thresholds as @5.1 (canary-gates).
3. Rollback at any stage reverts to v1 with no manual intervention.
```
