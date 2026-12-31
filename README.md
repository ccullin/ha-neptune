# Neptune Away Mode for Home Assistant

Use Neptune Away Mode to reduce internet costs at a holiday home while keeping Home Assistant, cameras, and other equipment connected. **v0.3.2** provides one switch per selected Neptune service and a bundled dashboard card. It runs directly over Neptune’s HTTP portal; no external bridge or browser is required on the HA host.

**Live verification:** The owner activated Away Mode using native v0.3.0 and saw the confirmed plan, pending change, completion, and provider date in Home Assistant. Restoring the configured normal plan, automatic recovery of eligibility, and v0.3.1 polling and refresh timing still need live validation. The earlier 30 December restore used the legacy bridge.

## Install and configure

1. In **HACS (Home Assistant Community Store)**, search for **Neptune Internet**. If it is not listed, add `https://github.com/ccullin/ha-neptune` as a custom repository of type **Integration**. Download the desired release and restart Home Assistant. Requires Home Assistant 2026.10 or later.
2. In Neptune, create a dedicated subaccount for Home Assistant and restrict its access to the intended internet services using Neptune’s access settings. Grant only the access needed to read those services and change their plans. HA service selection does not restrict the portal account itself. Protect the credentials and HA backups.
3. In **Settings → Devices & services → Add integration → Neptune Internet**, sign in with that account. Select the internet services to control; a sole service is selected automatically.
4. For each service, choose **Plan when Away Mode is off**. Change the selection or preference later under **Configure**. Saving settings never submits a plan change.

Turning **on** requests the service’s qualified Away Mode plan. Turning **off** from Away Mode requests the preferred normal plan you chose, not a presumed previous plan. Neither action resubmits if the service is already in the requested mode and no conflicting change is outstanding.

## Add the bundled dashboard card

After installation or upgrade, refresh the browser/app, edit your dashboard, and add the **Neptune Away Mode** card. In its visual editor, select the native Neptune Away Mode switch for the desired service. An optional display name overrides the service name. Repeat for other services if needed.

The integration serves the card and registers it with HA’s frontend. No separately maintained JavaScript file is required. If it is not listed on a frontend that does not load extra modules automatically, add `/neptune_card/neptune-away-mode-card.js` as a **JavaScript module** in **Settings → Dashboards → Resources** and refresh the frontend. A manual card configuration looks like:

```yaml
type: custom:neptune-away-mode-card
entity: switch.your_neptune_away_mode
name: Holiday home  # Optional
```

The confirmed plan sits below the service title, beside the fixed **Away Mode** label and toggle. The monthly price (`/mo`) is shown from 300 px of card width; narrower cards hide it to save a line. Price and speeds remain available as switch attributes. In a Sections dashboard, the card defaults to 12 columns and can be narrowed to 6. Leave **Fit to content** on to let the card grow for longer plan names and messages; it reserves one line for routine messages like `Changing to NBN 500/50…` or `Next change: 2 Jan 2027`. The display-name override only changes the service title. Opening the card or refreshing the browser asks HA for fresh status. Requests from multiple cards and tabs are grouped; the card does not poll the browser or contact Neptune itself. If the card is initially absent after installation or upgrade, refresh the browser or HA app.

When Neptune reports the requested plan as pending, the switch action returns normally and the card shows progress with the toggle disabled. It does not show a separate pending error notification. Failed checks and unconfirmed submissions still report errors.

Neptune controls eligibility. A provider-supplied next-change date is informational: the toggle stays blocked until Neptune actually clears the hold and the other checks pass. No plan change is queued or retried when eligibility returns.

## Automate Away Mode

Use standard Home Assistant switch actions. Replace the example entity with your native Neptune switch. For example, in an automation that runs when the home becomes vacant:

```yaml
actions:
  - action: switch.turn_on
    target:
      entity_id: switch.your_neptune_away_mode
```

Use `switch.turn_off` in a separate automation for when people return. Test both directions manually on one service before relying on automations. Do not run bridge or portal plan changes for the same service in parallel. The backend checks eligibility on every action and never automatically replays an uncertain submission. See [administrator recovery](docs/away-mode-control-design.md#recover-an-unresolved-submission) if Neptune has resolved a request but HA still has an unresolved record.

## Upgrade from earlier betas

- **0.3.0 or 0.3.1:** No configuration, device or switch ID changes. Refresh the browser/app to load the updated card.
- **0.2.0:** Credentials, service selections, preferred plans, device IDs, and native switch IDs are retained. The old native subscription sensors (including the duplicate Away Mode binary sensor) are removed. Replace their dashboard references with the bundled card or use the [switch attributes](docs/away-mode-control-design.md#switch-and-dashboard-contract) in automations. Existing bridge entities and bridge configuration are untouched; select the native switch explicitly rather than a similarly named bridge entity.
- **0.1.0:** Credentials are retained, but the old monitoring sensors are retired. Open **Configure** and select services and preferred plans to get the new switches; no restore plan is inferred.

HA normally polls every 30 minutes. After submission or while Neptune reports a pending change, HA checks the affected service about every 30 seconds initially and gradually slows if the change takes longer. It shows completion when confirmed and returns to its normal schedule. Temporary failures recover on a later successful poll; provider rate limits may lengthen the wait. If Neptune requires sign-in again, follow HA’s **Reauthenticate** prompt; an explicit denial or challenge stops polling rather than retrying access. Removing the integration does not change the subscription.

## Development and read-only CLI

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-live.txt
.venv/bin/python -B -m unittest discover -s tests -t . -v
.venv/bin/python -B -m tools.neptune_status --fixture normal
node --test frontend_tests/*.test.mjs
```

For HA tests, install `requirements-test-ha.txt` in a separate Python 3.14 environment and run `python -B -m pytest ha_tests`. All automated Neptune requests are mocked. Authorized live CLI diagnostics use the locally provisioned test credentials; discovery, subscription status and qualification are read-only with respect to subscriptions. See the [protocol evidence](docs/plan-change-protocol.md), [development milestones](docs/development-plan.md), and [repository rules](AGENTS.md).
