# Microsandbox Network Assessment

Note, 2026-12-18: this audit predates the removal of `distill-mcp`. Port 5557 no longer exists, so the Distill
mentions below are historical, and `bin/eca-msb` now forwards `8005 8042 5555 5556 5558`.

The only-MCP claim is false. The launcher configures default-deny unmatched egress, but explicitly permits non-MCP host services and seven external HTTPS destinations.

## Verified Network Policy

Static launcher evidence and installed `msb 0.8.2` semantics establish the configured boundary.

1. **Host services:** TCP ports 8005 and 8042 forward LLM services, while 5555, 5556, and 5557 forward Kagi, Kiwix, and Distill MCP (`bin/eca-msb:47-58`).
2. **FlowStorm:** An additional host TCP allowance defaults to port 7722 (`bin/eca-msb:118-123`).
3. **Direct HTTPS:** The guest can connect to OpenRouter, models.dev, Maven Central, Clojars, GitHub, Codeload, and `*.githubusercontent.com` on TCP 443 (`bin/eca-msb:139-147`).
4. **Other egress:** Unmatched direct egress is denied, while gateway DNS over TCP and UDP port 53 is allowed (`bin/eca-msb:88-90`).
5. **Ingress:** The default remains allow, with four development ports published (`bin/eca-msb:125-133`, `bin/eca-msb:250-256`).
6. **Verification status:** The policy is source-confirmed, but guest-runtime enforcement remains unverified because sandbox creation was unavailable.

## High-Priority Findings

Two issues can materially expand the intended sandbox boundary.

1. **High, project-controlled host access:** `.eca-ports.edn` controls the FlowStorm port inserted into `allow@host:tcp:$P_FLOWSTORM`, so an untrusted project can select another host TCP service for the next launch (`bin/eca-msb:106-123`).
2. **Confirmed proxy primitive:** The host `jai-net` proxy accepted a benign `CONNECT example.com:80`, returned `200 Connection established`, and then returned an origin HTTP 200.
3. **Resulting bypass chain:** Setting the project FlowStorm port to 3128 should expose that unrestricted proxy through the host allowance, bypassing the guest's external-domain allowlist.
4. **Chain limitation:** The host proxy behavior is runtime-confirmed, but the final guest-to-proxy hop could not be tested inside a microsandbox.
5. **High if non-loopback:** The published nREPL and Reveal io-prepl sockets provide unauthenticated code execution and bind `0.0.0.0` inside the guest (`bin/eca-repl:59-67`).
6. **Conditional network exposure:** Publication mappings omit an explicit host bind address despite the host-loopback comment, leaving exposure dependent on the `msb` default (`bin/eca-msb:125-133`).
7. **Local exposure:** Even with loopback publication, any host-local process can reach the development services; remontoire and Portal are also published.

## Additional Security Gaps

Host-side deputies, weak inspection, and logging gaps remain after unmatched direct egress is denied.

1. **Host MCP deputies:** Distill deliberately fetches arbitrary public URLs outside the guest's network policy, while Kagi provides host-side web capabilities (`bin/eca-msb:56-57`).
2. **Tool filtering:** Disabling `kagi__extract` in ECA is client configuration, not enforcement at the shared MCP bridge; `bin/kagi-mcp-bridge:13-15` configures no tool allowlist.
3. **SSRF boundary:** Distill's unit documents refusal of loopback, private, and link-local targets, but the external executable's enforcement was not reviewed (`systemd/distill-mcp.service:12-20`).
4. **Mandatory host egress:** Kagi and Distill receive proxy environment variables, but their units contain no mandatory network-namespace or firewall enforcement (`systemd/kagi-mcp.service:15-18`, `systemd/distill-mcp.service:17-20`).
5. **OpenRouter deputy:** Any guest process able to use the placeholder can make credential-authorized OpenRouter requests, not merely ECA's expected model calls (`bin/eca-msb:60-70`, `bin/eca-msb:171`).
6. **Weakened hostname checks:** `--net-strict=false` uses DNS and SNI matching rather than requiring inspectable request authority (`bin/eca-msb:134-140`).
7. **Reduced content inspection:** Maven, Clojars, GitHub, Codeload, and wildcard GitHubusercontent traffic bypass TLS interception, so policy does not constrain HTTP paths, methods, or content (`bin/eca-msb:163-176`).
8. **DNS channel:** Gateway DNS prevents direct arbitrary-resolver access, but recursive queries for attacker-controlled names can provide a low-bandwidth exfiltration channel [plausible].
9. **Audit gap:** Direct microsandbox connections do not traverse `jai-net`, so its HTTP and tunnel metadata logging does not cover those flows.
10. **Host audit gap:** Forwarded MCP traffic reaches `jai-net` only when the host applications honor their proxy environment variables; `jai-net` itself listens on `127.0.0.1:3128` (`systemd/jai-net.service:7-10`).

## Configuration Drift

Current provider configuration does not match the forwarding policy.

1. **Default model:** `llmhub/01/paiton/qwen4` selects llmhub at localhost port 8377, but the wrapper neither forwards nor allows that port (`eca-config/config.json:57-59`, `eca-config/config.json:84`).
2. **Paiton:** Current configuration uses port 8000, while the wrapper forwards port 8042 (`eca-config/config.json:22-24`, `bin/eca-msb:58`).
3. **Strata:** Port 8080 is configured but has no forwarding rule (`eca-config/config.json:14-16`).
4. **Kimi:** `api.kimi.com` has neither an external allow rule nor protected-secret configuration (`eca-config/config.json:76`).
5. **Impact:** The default local model route is unavailable through this wrapper, while OpenRouter remains a working non-MCP external route.

## Recommended Remediation

The highest-value fixes reduce host-port control and development listener exposure first.

1. **FlowStorm:** Move its host-port override into trusted host-side configuration, or validate it against a fixed permitted port.
2. **Proxy isolation:** Prevent guest access to the general `jai-net` listener and use a separate destination-restricted proxy where guest proxying is required.
3. **Development ports:** Bind publications explicitly to `127.0.0.1`, publish them only when needed, and add authentication to code-execution endpoints.
4. **Runtime egress:** Separate dependency download from server runtime, then remove repository, GitHub, and model-catalog allowances from the runtime sandbox.
5. **MCP enforcement:** Apply tool allowlists at the host bridges and enforce host egress with operating-system network controls rather than environment variables alone.
6. **Inspection:** Prefer strict hostname authority checking, configure the JVM truststore for the sandbox CA, and minimize TLS-bypass entries.
7. **Observability:** Add microsandbox flow-metadata logging or route provider traffic through an audited proxy without logging request payloads.

## Runtime Limits and Changes

The review did not alter an active sandbox or repository file.

1. **Environment:** `msb doctor` reported working KVM virtualization, but `list`, `image list`, and disposable creation all failed with `catalog ancestor / permits path substitution`.
2. **Cause:** The activated jail exposes `/` with unmapped `nobody:nogroup` ownership, which triggers the `msb` storage-path safety guard.
3. **Unverified runtime cases:** Actual guest DNS resolution, allowed and denied TCP behavior, and published bind addresses require a host-side disposable sandbox run.
4. **Positive control:** Real OpenRouter and Kagi credentials remain host-side; the guest receives placeholders, and the Kagi token is not mounted into the guest.
5. **Changed files during the review:** None.
6. **Secrets:** No credential values were inspected or transmitted.
