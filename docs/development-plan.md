# Development milestones

**0.1.0 read-only beta:** the native HTTP protocol, discovery, and subscription retrieval are verified live. The Home Assistant integration configures one account and discovers its devices without service ID setup. The standalone CLI remains the live diagnostic reference. No plan-changing features are included.

1. **Validate the beta on stock HA.** Install alongside the bridge-dependent setup, compare service devices and their states, and verify config entry restart, unload and removal. Test HA OS and Container on supported architectures. Validate HACS installation after publication approval.
2. **Observe real session lifecycle.** Verify whether ordinary expiry matches the local cookie deadline, and confirm the fail-closed behavior for denial, outage and reauthentication. The simulated expiry retry is not evidence of uninterrupted unattended recovery for an actual account.
3. **Release review.** Confirm supported runtimes, manifest repository URLs, dependency and reuse licenses, and resolve packaging validation before approval to publish.
4. **Optional plan changes, separately designed.** Require explicit approval, exact service and target matching, provider hold and pending checks, an explicit normal restore target, fresh provider eligibility checks and at most one POST. Track unresolved submissions durably and never replay an ambiguous write.

**Beta 0.2.0:** service selection, preferred plan configuration and 0.1.0 migration are implemented. The Home Assistant switch opts into native submission for explicitly configured service selections. Authenticated form construction, fresh provider preflight, durable duplicate protection and read-after-submit reconciliation are mock-tested. Neptune controls eligibility; HA does not enforce a local waiting period. An administrator can acknowledge a provider-resolved outcome without resubmitting. The standalone CLI remains read-only.

**Live validation remains outstanding.** Review the [protocol evidence and uncertainties](plan-change-protocol.md) before any separately authorized manual validation using the [Away Mode control procedure](away-mode-control-design.md#controlled-manual-validation-task-22b). Assess native write acceptance, CSRF/form requirements and asynchronous behavior. Task 2.3 consumes the switch attribute contract and simplifies entities separately.

`../neptune/` remains strictly read-only. Automated tests mock Neptune. See [AGENTS.md](../AGENTS.md) for live-test and credential-handling rules.
