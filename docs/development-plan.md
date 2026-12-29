# Development milestones

**0.1.0 read-only beta:** the native HTTP protocol, discovery, and subscription retrieval are verified live. The Home Assistant integration configures one account and discovers its devices without service ID setup. The standalone CLI remains the live diagnostic reference. No plan-changing features are included.

1. **Validate the beta on stock HA.** Install alongside the bridge-dependent setup, compare service devices and their states, and verify config entry restart, unload and removal. Test HA OS and Container on supported architectures. Validate HACS installation after publication approval.
2. **Observe real session lifecycle.** Verify whether ordinary expiry matches the local cookie deadline, and confirm the fail-closed behavior for denial, outage and reauthentication. The simulated expiry retry is not evidence of uninterrupted unattended recovery for an actual account.
3. **Release review.** Confirm supported runtimes, manifest repository URLs, dependency and reuse licenses, and resolve packaging validation before approval to publish.
4. **Optional plan changes, separately designed.** Require explicit approval, exact service and target matching, provider hold and pending checks, an explicit normal restore target, the rolling safety guard, fresh eligibility checks and at most one POST. Never replay an ambiguous write.

`../neptune/` remains strictly read-only. Automated tests mock Neptune. See [AGENTS.md](../AGENTS.md) for live-test and credential-handling rules.
