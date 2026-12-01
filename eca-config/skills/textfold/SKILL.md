---
name: textfold
description: >
  Read and fold documents into five levels of detail with the TextFold CLI
  (python3 -m textfold). Load this skill when the user wants to read a long document,
  web page, arXiv paper, PDF, Word file or agent reply in stages — map first, then the
  parts that matter — before spending context on the whole text. Also use when
  documenting the TextFold format or asking about TextFold itself.
license: Apache-2.0
---

# TextFold

TextFold folds any text into five levels, coarsest first:
`topic` → `takeaway` → `key` → `brief` → `full`. An agent reads the map first,
then unfolds one section, rather than loading the whole text.

## Commands (package already installed: `python3 -m textfold`)

```bash
# The map: every section's topic (default)
python3 -m textfold get <ref>

# One section, deeper (topic|takeaway|key|brief|full)
python3 -m textfold get <ref> --level key --section 3

# The whole document, in the TextFold format (docs/format.md)
python3 -m textfold get <ref> --json

# Only levels already written, never call a model
python3 -m textfold get <ref> --level topic --no-generate
```

`<ref>` is a link (any web page, arXiv, PubMed Central, bioRxiv, medRxiv, Wikipedia, GitHub), an arXiv id, a DOI, or a file (.pdf, .docx, .pptx, .xlsx, .epub, .html, a picture, .md, .txt).

Other commands:

- `python3 -m textfold serve [--port PORT]` — local reader UI on localhost:3017 (or `--port`); not needed for CLI work
- `python3 -m textfold export <ref>` — save a page as one file
- `python3 -m textfold capture install` — browser extension install (not needed for agent use)

## Levels

| Level | What each paragraph becomes | In whose words |
| --- | --- | --- |
| topic | a few words; the text becomes a map of section cards | AI |
| takeaway | one line on the spine of its section | AI |
| key | its point and the reason for it | AI, resting on Brief |
| brief | its one to three key sentences, verbatim | the author's |
| full | the paragraph as written | the author's |

## When and how to use

- Use the CLI, not the app, for agent reads. Never load a whole document into context when a level-one or level-three read would do — ask for the level, then unfold only what the task needs.
- `get` on an un-folded document **folds it first, calling the connected model** (returns when it returns; the fold costs no time beyond that model's call). Pass `--no-generate` to call no model — use it for repeated reads of already-folded documents or when the user did not authorize model calls.
- `--section` takes a section number (3.2), its id (S3), or its place in the list (1 = the first).
- `--lang` reads it in another language (default: the one it is written in).
- `--json` output is the whole document in the TextFold format; every line a model wrote is marked as such and anchored to the author's sentences it rests on (see docs/format.md).
- Folding is local; the library lives in `~/.local/share/textfold`. No network reads from TextFold other than to fetch the source, and text goes only to the model you connected, never anywhere else.
