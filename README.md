# eca-setup

Vibe coded. An agent wrote all of it, including these words, and a human only
steered. Read the code before trusting any of it.

The ECA setup for this machine: launcher scripts, MCP bridges, the Clojure
sandbox image, the global config, agents and skills. The live system is
symlinks into this repo, so edits belong here and nowhere else.

Two commands matter:

```sh
./scripts/check.sh          # is the repo coherent
./scripts/install.sh        # wire a fresh machine (add --check to look first)
```

Layout, the image build, and the rest: [`docs/setup.md`](docs/setup.md).