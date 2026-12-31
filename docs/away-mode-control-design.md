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

The card keeps showing the confirmed plan and toggle position during submission, pending changes and holds. It disables the toggle when eligibility is blocked or unknown. It distinguishes pending confirmation, an unresolved attempt, unavailable eligibility, and a genuinely unreadable subscription. A provider calendar date is displayed without time arithmetic; unrecognized date wording uses the original hold message. HA may suppress extra attributes while the switch is genuinely unavailable. The card hides only the price display below 300 px; no switch attributes change. It uses HA’s [Sections sizing API](https://developers.home-assistant.io/docs/frontend/custom-ui/custom-card/#sizing-in-the-sections-view) with a 12-column default, a 6-column minimum, and content-fit height by default. Two rows are the minimum if fixed height is selected.

## Safeguards and reconciliation

- Normal-to-Away requests the qualified Away Mode offer. Away-to-normal requests the exact configured preferred normal plan. A matching switch position does not send a request, provided pending and unresolved checks pass. Qualification and form details must be current and valid. Malformed or contradictory control data blocks writes even if the current plan remains displayable.
- All entry points share a per-service lock. An attempt is recorded in HA’s private, durable `.storage/neptune.plan_change_journal` before a possible send. Storage failures block writes. A known-unsent reservation is released; a process crash at the send boundary can leave an ambiguous record. The journal does not impose a cooldown or coordinate writes with the portal or bridge.
- Send at most one POST. The action requests one immediate coordinator readback, bounded by 120 seconds; subsequent scheduled reads continue. A readback showing the exact requested plan pending returns normally without a service error, while retaining the journal and disabled switch. A duplicate request during preflight or a recovery request while pending is still blocked, and uncertain submissions still report errors. Exact target active and no pending change are required to confirm. The per-service lock covers preflight, send and initial readback; after that, the durable reservation blocks a duplicate until a strict result verifies it. Unknown status, timeouts and HTTP errors alone never authorize a replay or a journal reset.
- No plan change on setup, polling, reauthentication, reload, upgrade or configuration save. Authentication denial or challenge stops polling without retrying sign-in. Ordinary transient failures recover on later polls.

## Polling and dashboard refresh

**v0.3.0 gap:** The action’s verifier did not stop on a matching pending acknowledgement. It stopped after its five-read sequence or 120-second budget if not already confirmed. Its intermediate reads were not published directly; the coordinator refreshed when the action finished. A change that outlasted readback then had only the 30-minute routine timer. This explains a reproducible delay, but the exact live completion-to-display interval was not measured. Loading a card in v0.3.0 rendered HA’s cached state and sent no refresh action.

**v0.3.1:** One HA coordinator timer changes cadence when a local send is attempted or a provider pending change is seen, including on setup/reload. It checks watched services about every 30 seconds for the first three minutes, then at 60, 120 and at most 300 seconds for longer changes. A verified result is published on any poll; exact completion reconciles the journal and ends the watch. An unresolved watch may stay at the capped rate; the journal does not expire based on time. The 30-minute discovery/qualification scan also runs during extended pending periods so other services are refreshed. Intermediate polls omit discovery and skip qualification while pending or unresolved unless the exact target is confirmed. Explicit write actions still require fresh preflight and qualification.

A `429` pauses all account requests (including refresh or new actions) for the provider’s valid `Retry-After` delay, with at least a minute and a two-minute default. Access denial and reauthentication keep existing fail-closed behavior. Transient read errors retain the watch for a later poll. No displayed date or polling timeout permits a change.

Mounting a card, including after a browser refresh, requests `homeassistant.update_entity` once for the selected native switch. HA authorizes this with its standard entity-control permission. A shared ten-second account limiter and HA’s coordinator debouncer coalesce near-simultaneous requests, reusing the current session. A throttled view shares fresh/in-flight data and does not create a second read. Routine renders and state pushes do not schedule requests. No browser polling or separate provider refresh loop is used.

## Diagnose an unavailable switch

Verify that the dashboard entity is the native Neptune switch, not a similarly named bridge entity; the [corrected 0.2.0 record](plan-change-protocol.md#corrected-live-validation-record) explains why this matters. Compare `last_reported` in HA Developer Tools (rather than the age of the last state change) and inspect existing `custom_components.neptune.coordinator` logs for discovery, subscription, control-context, qualification, journal or authentication failures. Logs contain only fixed classifications and counts, not identifiers or raw payloads. A blocked write is not necessarily an unavailable switch. Do not toggle, reload or acknowledge recovery just to check status.

## Recover an unresolved submission

1. Do not retry or use recovery while the outcome is uncertain. Pause plan-change automations for this service. Confirm with Neptune that the previous request has settled and no change from it is still outstanding.
2. As a logged-in HA administrator, open **Developer tools → Actions → Acknowledge resolved plan change** (`neptune.acknowledge_plan_change_resolved`). Select the exact native switch and set **Confirmed with Neptune**. Do not automate this action.
3. HA checks service membership and reads the subscription fresh. If no change is pending, it clears only the local record. The recovery action never sends or schedules a POST. A later switch action requires fresh preflight. Do not edit or delete the journal file.

## Controlled manual validation

1. Select one authorized service and exact target, confirm the cost and restore preference, and avoid concurrent plan changes from the portal, bridge or HA automations.
2. Verify the native entity, confirmed active plan and eligibility, then operate the switch once. Observe the pending state and exact final plan, where Neptune reports them. Stop on denial, challenge, rate limit or uncertainty; do not retry an ambiguous attempt.
3. Native Away Mode activation was verified by the owner in v0.3.0. Still validate native restore to the configured normal plan, provider hold clearance, and v0.3.1 automatic and card-triggered refresh timing. Validate each direction separately with fresh eligibility checks.
