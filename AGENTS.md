# Neptune Internet for Home Assistant

## Repository boundaries

Start with `pwd` and `git status --short --branch`. All development and file writes must occur in `~/Code/ha-neptune/`. The sibling `~/Code/neptune/` repository is the working production bridge and is a strictly read-only reference. Never modify it, run commands that write its state, or change its deployment. If the working directory is wrong, stop and correct it before proceeding.

Runtime independence does not mean development independence. Reuse and adapt existing Neptune source code and tests where the owner has confirmed reuse rights; do not copy secrets, private configuration, saved sessions or deployment state. Ask about uncertain licensing before copying or publishing. Preserve existing useful work in ha-neptune. Prefer reuse over rediscovery and simple code over speculative abstractions.

## Objective and architecture

Build a self-contained, browser-free Home Assistant HACS integration for Neptune, with service selection, plan status, Away Mode and unattended session recovery. No external bridge or browser on the HA host. Read-only operation is the first milestone, not the permanent scope.

Keep portal queries, response decoding and business rules separate from authentication. Use the same client for the diagnostic CLI and eventual HA integration. The [HTTP-only Ory browser protocol](docs/http-authentication.md) is the verified path. See [the architecture](docs/architecture.md) before changing the selected client. Do not assume an identity session is a portal session or repeat retired feasibility work. `archive/` contains local history only: do not import, run, lint, package or commit it, and do not place secrets or runtime state there.

## Testing and safety

- Run the retained suite with `python3 -B -m unittest discover -s tests -t . -v` using the environment with `requirements-live.txt` installed. Keep the core tests runnable without HA; add separate HA-specific tests when needed. Automated tests must mock Neptune.
- Development approval and live-operation approval are separate. Within the agreed milestone and active execution constraints, develop and test plan-management code only with simulated responses or mocked transports that cannot reach Neptune's live subscription-changing routes. Development approval does not authorize deployment, write enablement, or a live plan change. Each live plan-changing activity requires separate explicit approval for the specific test. Do not replay a write after an ambiguous outcome.
- Live sign-in and authenticated reads must stay within an explicitly approved scope; standing approval covers routine tests within that scope, not new flows, accounts, credential recipients, or plan changes.
- Use documented or provider-approved authentication flows with an authorized test account. Do not guess private authentication routes or bypass provider challenges. Stop on denial, interactive challenges or revocation. Keep the anonymous public probe anonymous and do not follow its redirects.
- PI runs approved live commands directly from `ha-neptune/`. Ask for owner intervention only if genuinely required, such as interactive sign-in, Keychain access, unavailable credentials, or scope approval. Use authorized environment variables, local Keychain or hidden prompts; never request secrets in chat or expose them through arguments, logs, Git or diagnostic output.
- Allow useful sanitized diagnostics: status, method, content type, endpoint path with identifiers removed, redirect origin and fixed error classifications. Never print raw account responses, cookies, tokens, credentials, service IDs or private HA configuration. Never forward credentials across origins unless their intended audience and authorization are established.
- Keep exact service/target matching, fresh provider eligibility and qualification checks, provider hold and pending checks, per-service concurrency protection, and at most one POST per operation. Track ambiguous submissions durably and reconcile through fresh provider reads; never automatically replay them. Review the design before enabling writes.
- Neptune is authoritative for plan-change eligibility. Do not impose a local rolling 24-hour restriction or derive a local next-change deadline. Report a next-change deadline only when Neptune supplies an authoritative one.
- Obtain approval before committing, adding a remote, pushing or publishing. Do not revert unrelated user changes.

## Working method

Read README.md and docs/development-plan.md. Establish the current source baseline before editing. Work one milestone at a time, report files changed, tests and unresolved assumptions. Distinguish confirmed live results, mock results, inference and unverified claims. Do not silently change project scope or authentication terminology. Update relevant documentation after meaningful findings.

## Development autonomy and credential handling

PI is expected to operate as an autonomous coding agent, not simply a code generator.

- Execute development commands, tests and diagnostics directly wherever possible.
- Use available environment variables and authorised macOS Keychain entries for authentication.
- Credentials and session tokens may be consumed programmatically but must not be printed, logged, committed or included in conversation output.
- Routine live authentication and read-only Neptune requests using the authorised test account are permitted within the explicitly approved scope and the safeguards above.
- Do not require the user to execute commands that PI can execute itself.
- Only request user intervention when genuinely required, such as interactive authentication, Keychain approval or unavailable credentials.
- Capture useful sanitised diagnostic information, including HTTP status codes, content types, endpoint paths and response classifications.
- Stop on provider security challenges or access denial. Do not bypass challenges or repeatedly retry failed authentication.
- Live plan changes require explicit approval.
- All development must remain within ha-neptune/. The existing neptune/ repository is strictly read-only.
- Git commits, pushes and publication require approval.

The user provides development direction, architectural decisions and approval for significant changes. PI is responsible for implementation, testing, diagnostics and reporting findings.