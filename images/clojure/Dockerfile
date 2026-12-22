# ECA sandbox image with a Clojure toolchain.
# Build:  docker build -t eca-clojure:latest .
# Import: docker save eca-clojure:latest | msb load -t eca-clojure:latest
# syntax=docker/dockerfile:1.7
FROM ghcr.io/editor-code-assistant/eca-sandbox-image:latest

# JDK 21 headless is enough to run Clojure, tools.build and the test runner.
# rlwrap gives the `clj` wrapper readline support.
# socat forwards guest localhost ports to host services (LLM + MCP servers),
# see the eca-msb wrapper.
RUN apt-get update \
    && apt-get install -y --no-install-recommends openjdk-21-jre-headless rlwrap socat \
    && rm -rf /var/lib/apt/lists/*

# Official Clojure CLI installer (tools.deps).
RUN curl -fsSL -o /tmp/linux-install.sh \
    https://github.com/clojure/brew-install/releases/latest/download/linux-install.sh \
    && chmod +x /tmp/linux-install.sh \
    && /tmp/linux-install.sh \
    && rm /tmp/linux-install.sh

# Pre-warm the Maven/git deps of passed projects so the agent can run tests
# without downloading the world. build-image.sh copies each --dir project's
# deps.edn to prewarm/<n>/deps.edn in the build context (the directory may be
# empty: zero --dir means no project pre-warm).
# Per project: clojure -Spath runs the tools.deps resolver on that project's
# own manifest and prints the classpath; the print is incidental, the side
# effect is the downloads into /root/.m2/repository and /root/.gitlibs.
# The base classpath is always warmed, then every alias combination listed
# in PREWARM_ALIASES (space-separated, from --alias args; build-image.sh
# defaults it to ":test :test:build" when no --alias is passed) because each
# combination resolves its own basis —
# :test adds :extra-deps, :test:build pulls a newer clojure transitively.
# The scratch dir (including its .cpcache) is removed; stale entries are
# simply re-resolved at runtime.
ARG PREWARM_ALIASES=""
COPY prewarm /tmp/prewarm
RUN --mount=type=cache,target=/root/.m2 \
    --mount=type=cache,target=/root/.gitlibs \
    set -eu; \
    for d in /tmp/prewarm/*/; do \
        [ -d "$d" ] || continue; \
        cd "$d"; \
        clojure -Spath >/dev/null; \
        for a in $PREWARM_ALIASES; do \
            clojure -Spath -M"$a" >/dev/null; \
        done; \
    done; \
    cd /; rm -rf /tmp/prewarm

# Pre-warm the DEV JVM deps (the same file the dev-JVM starter reads) so the
# guest's first boot needn't download the world: ClojureStorm + FlowStorm
# runtime, nREPL, refactor-nrepl, remontoire, Portal. Single source of truth
# lives in the repo at images/clojure/eca-dev-jvm.edn — do not fork it here.
COPY eca-dev-jvm.edn /usr/local/share/eca-dev-jvm.edn
RUN --mount=type=cache,target=/root/.m2 \
    --mount=type=cache,target=/root/.gitlibs \
    cd /tmp \
    && clojure -Sdeps /usr/local/share/eca-dev-jvm.edn -A:storm -Spath >/dev/null \
    && rm -rf /tmp/*

# clj-surgeon: structural Clojure reads/refactors (rewrite-clj based).
# Babashka is its runtime (rewrite-clj + cheshire are built in), clj-kondo
# its analyzer (:ls, :fix-declares!, forward-reference detection). Pinned
# static binaries from the official GitHub releases.
ARG BB_VERSION=1.13.230
ARG KONDO_VERSION=2026.10.26
RUN curl -fsSL -o /tmp/bb.tar.gz \
    "https://github.com/babashka/babashka/releases/download/v${BB_VERSION}/babashka-${BB_VERSION}-linux-amd64-static.tar.gz" \
    && tar -xzf /tmp/bb.tar.gz -C /usr/local/bin bb \
    && rm /tmp/bb.tar.gz \
    && curl -fsSL -o /tmp/kondo.zip \
        "https://github.com/clj-kondo/clj-kondo/releases/download/v${KONDO_VERSION}/clj-kondo-${KONDO_VERSION}-linux-static-amd64.zip" \
    && unzip -o /tmp/kondo.zip -d /usr/local/bin clj-kondo \
    && rm /tmp/kondo.zip

# clj-surgeon CLI at a pinned commit. `make install-cli` copies src/ into a
# content-addressed read-only package under /root/.local/share/clj-surgeon
# and writes a stable launcher to CLI_DEST. The checkout stays at
# /opt/clj-surgeon: the install records it as the control-plane root.
# `make` is the only build tool missing from the base image.
#
# install-clj-kondo-admission is REQUIRED, not optional: every clj-kondo
# call from the CLI goes through the ~/bin/clj-kondo-admission gate (a
# stdlib-only python3 script that serializes analyzer launches and writes
# admission evidence). Without it :ls/:fix-declares! refuse with
# :analyzer-authority-unverified. The gate is resolved via user.home
# (/root), not PATH; the neighboring ~/bin/clj-kondo shim only matters if
# ~/bin is prepended to PATH.
ARG SURGEON_COMMIT=838ff88a511eed49c5f519afde63c12f4906ffb0
RUN apt-get update \
    && apt-get install -y --no-install-recommends make \
    && rm -rf /var/lib/apt/lists/* \
    && git clone https://github.com/realgenekim/clj-surgeon.git /opt/clj-surgeon \
    && git -C /opt/clj-surgeon checkout --detach "$SURGEON_COMMIT" \
    && make -C /opt/clj-surgeon install-cli install-clj-kondo-admission \
        CLI_DEST=/usr/local/bin/clj-surgeon

# Build-time smoke test: the CLI must run from the installed launcher alone
# (no checkout on the classpath) and :ls must work with clj-kondo.
RUN bb --version \
    && clj-kondo --version \
    && clj-surgeon :op :ls :file /opt/clj-surgeon/src/clj_surgeon/core.clj >/dev/null

# brepl: bracket-fixing REPL for ECA. Project hooks (`brepl eca install`)
# run `brepl eca validate/eval` as pre/postToolCall shell actions INSIDE the
# guest, so the binary must live in the image. Single bb uberscript (bb is
# installed above); parmezan/edamame repair needs no extra deps. Pinned tag.
ARG BREPL_VERSION=2.8.0
RUN curl -fsSL -o /usr/local/bin/brepl \
    "https://raw.githubusercontent.com/licht1stein/brepl/v${BREPL_VERSION}/brepl" \
    && chmod +x /usr/local/bin/brepl

# Build-time smoke test: version + the ECA pre-hook JSON contract must
# repair an unbalanced form and return it via updatedInput.
RUN brepl --version \
    && echo '{"tool_name":"eca__write_file","tool_input":{"path":"/tmp/t.clj","content":"(defn foo ["}}' \
    | brepl eca validate | grep -Fq '"content":"(defn foo [])"'
