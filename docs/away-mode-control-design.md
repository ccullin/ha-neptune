# Beta 0.2.0: native Away Mode control

The Home Assistant runtime opts into subscription writes when services have been explicitly selected. The standalone CLI, short-lived onboarding sessions, and migrated entries without explicit selections remain read-only. [Protocol evidence](plan-change-protocol.md) distinguishes verified live reads from the native write path, which has been tested offline only.

## Switch and dashboard contract

There is one `switch` with the `away_mode` translation key per explicitly selected internet service. Legacy entries retain all-service monitoring and get controls only after an explicit selection. The Beta 1 Away Mode binary sensor and all other subscription sensors remain. From normal mode, turning on targets that service's qualified Away Mode offer. From Away Mode, turning off restores the exact configured normal plan, without fallback. On while already in Away Mode and off while on **any** normal plan are no-ops, but only after a fresh read finds no pending change and any unresolved local submission is reconciled. Turning off does not enforce the preferred plan on an already-normal subscription.

The switch is on only when the verified **current** subscription is Away Mode, off when a normal plan is current, and unavailable when the subscription cannot be verified. A pending target, successful HTTP status, or local reservation never sets the switch position. A provider may report the requested plan as current while a pending change still exists: the switch reflects current state, but the action is not confirmed until pending has cleared.

| Attribute | Value |
| --- | --- |
| `plan_change_allowed` | Boolean advisory eligibility for the opposite of the **confirmed** switch position. `false` for a blocked or unverified transition, including live writes disabled. Action calls always repeat preflight; the card should not infer authorization from these attributes. |
| `plan_change_reason` | `null` when allowed, otherwise a stable code (below). No raw provider messages or account data are included. |
| `next_change_at` | ISO 8601 UTC timestamp with offset only when available from an authoritative Neptune deadline. No such field has been verified, so it is currently `null`. |
| `plan_change_in_progress` | Boolean: a verified provider pending change or an unresolved local reservation. A local reservation may precede sending, or remain after a timeout, so this does not imply provider acceptance. |

| Reason group | Attribute codes |
| --- | --- |
| Pending or unresolved | `provider_change_pending`, `local_submission_unconfirmed` |
| Provider restrictions | `provider_plan_hold`, `provider_equipment_hold`, `provider_service_not_ready`, `provider_restriction_unknown` |
| Transition cannot be verified | `data_unavailable`, `preferred_plan_not_configured`, `target_not_qualified` |
| Integration safeguards | `local_manual_review_required`, `local_normal_form_unverified`, `local_storage_unavailable`, `live_writes_disabled` |

An in-progress reason takes precedence over other advisory blockers. Neptune is authoritative for eligibility; the integration imposes no time-based plan-change restriction. Home Assistant service calls return translated errors, including separate failures for concurrent calls, denied/challenged access, sign-in required, and unconfirmed submission. A known matching pending target after the verification window returns “pending,” not success. Neither the switch nor the future card should retry on that result.

## Preflight, persistence and reconciliation

- All switch invocations (UI, card, automation or script) use one backend. It rejects concurrent operations for the same service rather than queueing them. Discovery, subscription and qualification run against the same authenticated account under its existing session serialization. A no-op skips qualification only after verifying the current subscription, pending status and journal. For a real change, verify exact service and target identity, qualification, form fields and provider restrictions. Pending or malformed data blocks submission.
- The per-service journal records an unresolved target and attempt timestamp **before** a possible send. It lives in Home Assistant's `.storage/neptune.plan_change_journal`, shared across entries and reloads and keyed by a digest of the service ID. The timestamp is bookkeeping, not an eligibility input. Writes use HA's private atomic/fsynced helper; failed or malformed storage blocks changes. This is not a distributed lock with the portal or bridge.
- Normal cancellation during reservation or a missing cookie before the HTTP handoff releases the reservation because no POST was possible. Once handed to the transport, an interrupted send is ambiguous. Abrupt process loss after durable reservation can leave a record even if the transport never sent it; there is no atomic transaction across the disk and Neptune.
- Send at most one POST. After any possibly accepted send, make up to five uncached reads with backoff within a 120-second verification budget. Release the account HTTP lock between reads but keep the same-service lock. Confirm only when the exact target is verified active and no pending change remains. Matching pending is not success; a conflict, timeout, malformed data, unchanged subscription, or an unverified HTTP error does not establish definitive rejection. No action response has been verified to establish definitive rejection, so HTTP statuses alone never clear the record. Rate limits, denial, challenges, and sign-in requirements stop immediate verification; denial/challenge stops polling until resolved, while sign-in uses HA reauthentication.
- A confirming read, including a later coordinator poll, removes the reservation. Old journal entries that already record confirmation do not block another change. Unresolved records do not expire or replay automatically.

## Recover an unresolved submission

1. Do not retry or use recovery while the provider outcome is uncertain. Pause plan-change automations and other changes for that service. Check the exact service in Neptune; if the portal does not prove the outcome, ask Neptune support to confirm that the previous request is settled and no change from it is outstanding.
2. As a logged-in Home Assistant administrator, go to **Developer tools → Actions → Acknowledge resolved plan change** (`neptune.acknowledge_plan_change_resolved`). Select the exact Away Mode switch and set **Confirmed with Neptune**. Do not automate this action.
3. The action rechecks service membership and obtains a fresh verified subscription with no pending change. If that passes, it clears only the local journal record. It never sends or queues a POST. Any later switch operation is separate and subject to fresh qualification, provider holds, pending checks and the transport gate. Do not delete or edit the journal file.

## Controlled manual validation (Task 2.2B)

1. Select one authorized test service and exact target, confirm the price and impact, and plan recovery before making a live change. Keep other Home Assistant automations, the Neptune portal, and the existing bridge from changing the same service concurrently.
2. Begin with read-only checks: verify the current plan, qualified target, appropriate restore preference, and absence of holds, pending changes, or unresolved submissions.
3. Operate the exact Home Assistant switch once. Observe the confirmed plan and pending state; an HTTP status alone does not prove completion. If collecting diagnostics, keep only sanitized status/media type and outcome classifications. Stop on denial, rate limiting, a challenge, or uncertainty. Do not bypass provider protections or retry an ambiguous submission.
4. Restoring normal service is a separate operation with fresh provider preflight. If the outcome remains uncertain, investigate it before trying anything further.
