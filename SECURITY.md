# Security Policy

## Threat Model & Scope

**Mentora AI** is designed as a **local, single-user** desktop web application. Its security boundaries are built to keep local student exercise containers, untrusted documentation pages, and local browser origins from accessing your personal files, AI credentials, or Mentora AI control endpoints.

### What Is Protected
- **Loopback & Cookie Isolation:** When key enforcement is enabled (`require_key=True`, the default outside tests and demo mode), the server refuses requests unless bound to IPv6 loopback (`::1`), enforces `TrustedHostMiddleware` (`localhost`, `127.0.0.1`, `[::1]`, `coach.localhost`), validates `Origin` headers on mutating routes and `/ws/session`, and scopes the `coach_key` cookie to `coach.localhost` so student class apps on `localhost:<port>` or `127.0.0.1:<port>` cannot read it or reach Mentora AI APIs via `host.docker.internal`.
- **Docker Container Hardening:** Class containers run non-root (`node`) with `--cap-drop ALL`, `--security-opt no-new-privileges`, `--pids-limit 512`, `--memory 2g`, and zero host environment variables. Preparation runs on an `--internal` network without internet access, and only the `project/` directory is mounted.
- **Package & Workspace Safety:** Only the host app performs networked package installs (`--ignore-scripts`, `--strict-peer-deps`, 14-day release age cutoff, and lockfile SHA-256 checks). Symlinks, Windows junctions, path traversal, and agent config tampering inside workspaces or character packs are rejected.
- **Fail-Closed Docs & Tool Sandboxing:** Official documentation fetches require HTTPS, exact allowlisted domains, `trust_env=False`, bounded redirects/payloads, and HTML sanitization. OpenAI-compatible agent sessions use sandboxed `WorkspaceTools` (`Read`, `Glob`, `Grep`, `Write`, `Edit`) and never expose shell or web tools.
- **Credential & Privacy Boundaries:** `.env` values never mutate `os.environ`, CLI backends scrub billing/API key variables (`ANTHROPIC_API_KEY`, `COACH_OPENAI_API_KEY`, etc.), and Story Bank private project names are filtered and blocked from interviewer prompts.

### Explicit Non-Goals (Out of Scope)
- **Public Internet Exposure:** Mentora AI is not intended to be exposed directly to the public internet, behind reverse proxies, or on untrusted LANs.
- **Multi-User / Multi-Tenant Hosting:** There is no multi-user authentication, role-based access control, or tenant isolation.
- **Untrusted Host OS Users:** Security boundaries assume a single trusted local OS user account running the server.

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues or pull requests.

Report vulnerabilities privately via GitHub Security Advisories:

- **https://github.com/YisusJe/mentora-ai/security/advisories**

Include as much detail as possible (affected file or route, reproduction steps, environment details, and potential impact) so the issue can be reproduced and addressed promptly.
