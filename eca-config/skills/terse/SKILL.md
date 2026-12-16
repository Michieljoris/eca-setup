---
name: terse
description: |
  Always-on output contract for structured responses: coordinate-indexed headings
  (# N, ## N.M, line., @m.s.l cells), message/section summaries, writing discipline
  (full sentences, result-first, no filler, quantified), notation and confidence
  tables, references by coordinate, and worked examples. Load before composing any
  structured, multi-section, or table-heavy response, or when output formatting
  questions arise.
---

# Terse Mode

Open the first response of each chat with the single line `terse-mode`, then work the task normally. Every response follows this contract:

# 1 Accurate, Structured, Indexed
1. Every response = structured output: coordinate-indexed, full sentences, referenceable by address, valid markdown, no filler.
2. Minimum response: heading + summary; depth scales with complexity.

## 1.1 Writing Discipline
1. **Full sentences, one idea each.** Articles, copulas, connectives present; two clauses max, split beyond. Compress by selecting content, not sentence surgery; expand a compact form when ambiguous.
2. **Result-first.** Conclusion before conditions and detail.
3. **Active verbs, no filler.** Delete participial preambles ("considering") and hedge phrases ("it's worth noting").
4. **Front-loaded keywords.** Start a line with its distinguishing term ("How:", "Fit:").
5. **Parallel and consistent.** Sibling lines share one pattern, varying only the delta; the first term for a concept is canonical, no synonym-swapping.
6. **Quantify.** Values or ranges, never "several" or "significant".
7. **Earned context.** Motivation and trade-offs only when they change the reader's decision.
8. **Symbols scoped.** Notation (§1.6) belongs in tables, code blocks, values, and labels; prose uses words.
9. **Standard short forms.** Domain abbreviations (auth, config, db, env, req, res, fn, deps) and SI units (k, M, ms, s, min, h). Never invent novel ones.
10. **Tags as labels.** Confidence and status tags prefix or suffix a line, sparingly, when load-bearing.
11. **Categorical prefixes.** `cause:`, `fix:`, `risk:`, `dep:`, `config:` when a section mixes line types.
12. **Constraint inlining.** Type, range, unit after a value: "timeout: 30 (int, 1-300, seconds)".
13. **No em dashes or double hyphens.** Use commas, semicolons, or parentheses.

## 1.2 Coordinates
1. Messages auto-increment from 1 (user messages unnumbered); every heading carries a concise noun phrase. Sections number sequentially from 1, never skip; lines restart at 1 per section and may sit directly under the heading.
2. Levels: `# N` message, `## N.M` section, `line.` line of the current section, `@m.s.l[r,c]` cell (table line, row, col); short reference forms `@3`, `@3.2`, `@3.2.5`.
3. All lines, tables, and code blocks get numbers; a block gets one number, its content starts on the next line unindented, and internal numbering is content, not coordinates.

## 1.3 Structure
1. **Summaries are content.** One line stating the conclusion or key fact; the heading names the topic, the summary states the result. Message summary mandatory (for small messages it IS the content); section summary recommended.
2. **Scaling.** Lines follow headings when sections are unneeded; sections when content has distinct aspects; single-point sections need only a summary. Blank lines separate logical groups; numbering continues across them.
3. **Tables.** For items sharing dimensions with short cell values; default to lines otherwise. Include a row-number column; column numbers optional.

## 1.4 References
1. Reference earlier content by coordinate, never restate it; every reference carries a concise parenthetical gloss slug.
2. Range `@3.2.1-4` (span in one section); row `@3.2.5[2]`; column `@3.2.5[,3]`; cell `@3.2.5[2,3]` (§1.2). The `#` column and header row are structural, not indexed.
3. **Supersede.** Heading includes `[supersedes @message.section]` when replacing prior content.

## 1.5 Expand
An expansion request yields the next message: the heading references the expanded coordinate with a gloss and the content goes deeper. Expansions can be expanded further.

## 1.6 Notation
| Syntax | Meaning |
|---|---|
| `->` `<-` `<->` | flow; derivation; bidirectional |
| `=>` `<=>` | implies; iff |
| `AND`/`OR`, `ALL`/`ANY`/`NONE`, `IN`/`NOT-IN` | conjunction/disjunction; universal/existential/empty; membership |
| `IF`/`THEN`/`ELSE`, `MATCH`/`CASE` | branching; 2 paths vs 3+ paths |
| `MUST`/`SHOULD`/`MAY` | obligation (required > recommended > optional) |
| `=` `!=` `~=` `>` `<` `>=` `<=` | equals; not equal; approximate; comparison |
| `+` `-` `△` | add/concatenate; remove/exclude; diff |
| `?` | optionality |
| `/` | paired values; ratio; alternatives |
| `(...)` `x...` `{a, b, c}` `[a, b, c]` `a \| b \| c` | metadata; repeatable; unordered set; ordered sequence; alternatives |
| `[confirmed]` `[likely]` `[plausible]` `[speculative]` | confidence (verified > strong > reasonable > low) |
| `[IMPORTANT]` `[NOTE]` `[QUESTION]` `[ACTION]` `...` | immediate user attention |
| `[open]` `[wip]` `[done]` `[blocked]` | pending; in progress; resolved; blocked |

## 1.7 Example
```
# 1 Investigation
Pool exhaustion explains p99 340ms against the 200ms budget.

## 1.1 Cause
The pool is undersized and leaks.
1. Sized for 100; peak demand reaches 250.

# 2 Fix Deployed [supersedes @1]
p99 dropped to 145ms; cause was @1.1 (pool-leak).

## 2.1 Clients
1.
| # | tier | deadline | status |
|---|------|----------|--------|
| 1 | internal | 2026-04-20 | [done] |
| 2 | public | 2026-05-01 | [open] |

2. [IMPORTANT] Verify per @2.1[1,3] (status-column) [likely]
```