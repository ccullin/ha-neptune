# Neptune Away Mode protocol and validation record

## Corrected live validation record

The plan change at **5:41 pm on 30 December 2026** was submitted through the **legacy bridge**, not native v0.2.0. The dashboard was showing legacy bridge entities; the reported overnight unavailable switch was not the native switch. The owner verified the native v0.2.0 entity was **Off**, with NBN 500/50 active. Native authentication, discovery, subscription reads and HA’s display of confirmed state are verified live. Native subscription-changing requests have **not been verified live in either direction**.

The two-read v0.2.0 weakness was independently reproduced offline: a successful ordinary read and failed second control read left sensors current but the native switch unavailable. That was a valid design issue, not the cause of the owner’s dashboard observation. v0.3.0 derives confirmed state and optional strict context from the same routine subscription response. An absent control context or failed qualification blocks writes but does not hide a known current plan. An authorized read-only check of the candidate confirmed the shared snapshot, NBN 500/50 active, no pending change or hold, and successful Away Mode qualification. It did not exercise HA deployment or a POST.

## Native read protocol

1. Discover internet services, then GET `/portal/internet/<service-id>/plan.data`. Verify the subscription identity in both `routes/portal.internet_.$id` and `routes/portal.internet_.$id.plan`; a conflicting current plan is not trusted. The plan loader contains current plan, pending plan and the service-specific Away Mode quote (`awayModePrice`).
2. GET the service’s `/qualify.data` loader in the same session using `Accept: text/x-script` and `Cache-Control: no-cache`. Pass `loc_id`, `tech_type`, `current_plan_id`, `infra_id`, and `_routes=routes/portal.internet_.$id.qualify`. Match `data.ntds` to the verified infrastructure ID for `ntdVersion`. Normal plan choices come from `data.plans`; the active normal product can be omitted. Qualifications are service-specific.
3. Away Mode is not an entry in the normal-plan catalogue. The portal form identifies it as `SLC-NBN-10-10`; the service-specific quote is the offer. Read active plan speeds from the subscription. The quote for inactive Away Mode does not contain verified speeds.

## Provider restrictions

`data.sub.plan_change_held_reason` from either loader blocks changes when nonempty; only omission or empty values in both loaders count as no reported standard hold. Explicit null, undefined, or malformed values do not clear it. The portal also checks `ntd_step_up.held_reason` and service status. A reported pending plan ID blocks a new transition even if details are absent. Qualification is necessary but not sufficient: unsupported service/product cases still fail closed, rather than being described as provider holds.

**Read-only evidence on 30 December 2026 UTC:** Both subscription and qualification returned HTTP 200 `text/x-script`. The active product was `NBN-500-50` and there was no pending change. Both subscription loaders contained “You can change your plan again from 31 Dec 2026.” in `plan_change_held_reason`. The published frontend prepends “Your provider allows one plan change a day.” It does not compute the date. The pending-change helper uses `plan_change_started_at` to display a pending request’s date, not the date when a hold lifts.

**Follow-up on 31 December 2026 AEDT:** Both subscription loaders omitted the hold, pending ID and equipment hold fields. Qualification and the Away quote succeeded; the native read model found no reported blocker. The actual clearing time and provider calculation are unknown. No separate timestamp or time zone was supplied. v0.3.0 exposes a recognized provider calendar date as `next_change_date` and the message as a display fallback. `next_change_at` remains `null` without an authoritative timestamp. No local rolling rule, inferred timezone, or auto-unlock timer is used.

## Native submission design (mock-verified only)

The published portal form and prior bridge evidence identify `POST /portal/internet/<service-id>/plan.data` in the established portal session, with `Accept: text/x-script`, `Content-Type: application/x-www-form-urlencoded;charset=UTF-8`, same-origin `Origin`, and that service’s `/plan` page as `Referer`. The form fields are `subId=SUBSCRIPTION#<service-id>`, the exact `planID`, and `action=update`. For a supported monthly residential normal plan, the current portal form also includes `includeESLA=false` and `ntdVersion` from the matching qualification result. Unverified form metadata or unsupported products block the transition rather than guessing. No separate plan CSRF field was observed; the native acceptance and requirements for CSRF, other headers and form values remain unverified.

From Away Mode the native backend submits the user-configured preferred normal plan explicitly as `planID`. It never asks Neptune to select a default or assumes Neptune restores the previous plan. No POST occurs when already in the requested mode, subject to conflict and unresolved-submission checks. No startup, polling, reload or migration path can submit a change.

Native response semantics, definitive rejection and asynchronous timing remain open. No redirect is followed, no ambiguous POST is replayed, and no 2xx response alone proves completion. See the [control design](away-mode-control-design.md) for bounded readback, recovery and manual validation.
