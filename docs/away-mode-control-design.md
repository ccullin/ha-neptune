# Away Mode control and dashboard contract

One native **Away Mode** switch per explicitly selected Neptune service is the primary interface. It is on for confirmed Away Mode, off for a confirmed normal plan, and unavailable when the current subscription cannot be verified. Qualification and restrictions do not define switch state. The bundled card calls `switch.turn_on`/`switch.turn_off` on the selected entity. The preferred normal plan is an integration option, not a dashboard selector.

## Switch and dashboard contract

| Attribute | Meaning |
| --- | --- |
| `neptune_away_mode`, `service_name` | Native switch marker and discovered display name. |
| `current_plan`, `monthly_cost`, `download_mbps`, `upload_mbps` | Confirmed active plan, AUD per month, and subscribed speeds. These are not the target or its quoted price. |
| `pending_plan` | Known target label while submitting locally or when Neptune reports a pending plan. `null` if absent or unnamed. |
| `plan_change_in_progress` | A local send/verification is underway, Neptune reports a pending change, or a local attempt is still unresolved. This does not imply acceptance. |
| `plan_change_allowed` | Advisory eligibility of the opposite transition. Every action independently performs fresh preflight. |
| `plan_change_reason` | Stable code or `null`. Examples: `provider_change_pending`, `local_submission_in_progress`, `local_submission_unconfirmed`, `provider_plan_hold`, `target_not_qualified`, and `data_unavailable`. |
| `provider_restriction_reason` | Printable provider hold message when supplied, or `null`. |
| `next_change_date`, `next_change_at` | Recognized Neptune-supplied calendar date as `YYYY-MM-DD`; separately, an authoritative timestamp if Neptune supplies one. Timestamp support is reserved (`null` for the observed protocol). No time or timezone is inferred. |

The card keeps showing the confirmed plan and toggle position during submission, pending changes and holds. It disables the toggle when eligibility is blocked or unknown. It distinguishes pending confirmation, an unresolved attempt, unavailable eligibility, and a genuinely unreadable subscription. A provider calendar date is displayed without time arithmetic; unrecognized date wording uses the original hold message. HA may suppress extra attributes while the switch is genuinely unavailable.

## Safeguards and reconciliation

- Normal-to-Away requests the qualified Away Mode offer. Away-to-normal requests the exact configured preferred normal plan. A matching switch position does not send a request, provided pending and unresolved checks pass. Qualification and form details must be current and valid. Malformed or contradictory control data blocks writes even if the current plan remains displayable.
- All entry points share a per-service lock. An attempt is recorded in HA’s private, durable `.storage/neptune.plan_change_journal` before a possible send. Storage failures block writes. A known-unsent reservation is released; a process crash at the send boundary can leave an ambiguous record. The journal does not impose a cooldown or coordinate writes with the portal or bridge.
- Send at most one POST. Verify by up to five uncached reads with backoff inside a 120-second budget. Exact target active and no pending change are required to confirm. Verification releases the account HTTP lock between reads, but does not permit another same-service write. Later strict coordinator reads can reconcile a confirmed outcome. Unknown status, timeouts and HTTP errors alone never authorize a replay or a journal reset.
- No plan change on setup, polling, reauthentication, reload, upgrade or configuration save. Authentication denial or challenge stops polling without retrying sign-in. Ordinary transient failures recover on later polls.

## Diagnose an unavailable switch

Verify that the dashboard entity is the native Neptune switch, not a similarly named bridge entity; the [corrected 0.2.0 record](plan-change-protocol.md#corrected-live-validation-record) explains why this matters. Compare `last_reported` in HA Developer Tools (rather than the age of the last state change) and inspect existing `custom_components.neptune.coordinator` logs for discovery, subscription, control-context, qualification, journal or authentication failures. Logs contain only fixed classifications and counts, not identifiers or raw payloads. A blocked write is not necessarily an unavailable switch. Do not toggle, reload or acknowledge recovery just to check status.

## Recover an unresolved submission

1. Do not retry or use recovery while the outcome is uncertain. Pause plan-change automations for this service. Confirm with Neptune that the previous request has settled and no change from it is still outstanding.
2. As a logged-in HA administrator, open **Developer tools → Actions → Acknowledge resolved plan change** (`neptune.acknowledge_plan_change_resolved`). Select the exact native switch and set **Confirmed with Neptune**. Do not automate this action.
3. HA checks service membership and reads the subscription fresh. If no change is pending, it clears only the local record. The recovery action never sends or schedules a POST. A later switch action requires fresh preflight. Do not edit or delete the journal file.

## Controlled manual validation

1. Select one authorized service and exact target, confirm the cost and restore preference, and avoid concurrent plan changes from the portal, bridge or HA automations.
2. Verify the native entity, confirmed active plan and eligibility, then operate the switch once. Observe the pending state and exact final plan, where Neptune reports them. Stop on denial, challenge, rate limit or uncertainty; do not retry an ambiguous attempt.
3. Validate the other direction separately with fresh eligibility checks. Native writes have not yet been validated live in either direction.
