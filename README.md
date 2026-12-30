# Neptune Internet for Home Assistant

**Beta 0.2.0** adds a native Away Mode switch for explicitly selected Neptune Internet services in Home Assistant. The integration signs in directly over HTTP and discovers services without a browser, external bridge, or service ID setup. The standalone CLI remains read-only for subscriptions.

## Install and configure

The beta targets Home Assistant 2026.10 or later.

- **HACS, once the repository is published:** In HACS, open **Custom repositories**, add the GitHub repository URL as an **Integration**, and download **Neptune Internet**. Restart Home Assistant.
- **Local beta test:** Copy the `custom_components/neptune/` directory from this checkout into Home Assistant's `custom_components/` directory, then restart. Do not copy this repository's developer tooling, archive, or test dependencies.

In **Settings → Devices & services → Add integration**, choose **Neptune Internet** and enter the Neptune username and password. Home Assistant stores them in the standard config entry; protect your HA configuration and backups. No Keychain or additional packages are required on the HA host.

Select the internet services to monitor (a sole service is selected automatically), then choose **Plan when Away Mode is off** for each service. You can edit both settings in the integration's **Configure** dialog. Saving configuration does not change a subscription. Upgraded 0.1.0 entries keep monitoring all services until you explicitly configure a selection; they do not get a switch or an inferred preferred plan through migration alone.

Each monitored service gets a device. Its sensors show the current plan, monthly cost (AUD), subscribed speeds, Away Mode, pending plan, change progress, and provider hold. Missing pending-plan details or an unknown hold are shown as unknown. A clear hold alone does not mean a plan change is allowed.

## Use Away Mode

The Away Mode switch can change your Neptune subscription and its price. Turning it **on** requests that service's qualified Away Mode plan. Turning it **off** restores the configured preferred plan only if Away Mode is active; it leaves an already-normal plan alone. The switch shows the confirmed subscription, not the requested state. See its [eligibility attributes](docs/away-mode-control-design.md#switch-and-dashboard-contract) for blockers and progress.

The integration checks Neptune's current eligibility, qualification, holds and pending changes before sending. It does not impose a local waiting period or automatically retry an uncertain change. If Neptune has resolved a request but the switch is still blocked, follow the [administrator recovery procedure](docs/away-mode-control-design.md#recover-an-unresolved-submission). Avoid changing the same service concurrently through the Neptune portal, existing bridge automations, or Home Assistant.

The native write path was tested with mocked transport. Live POST acceptance and completion timing still need manual validation; test one service at a time before relying on automations.

## Sessions and removal

The account polls every 30 minutes over one in-memory session. One automatic sign-in is attempted when an established local session expires. If the portal requires sign-in for another reason or rejects the credentials, use Home Assistant's **Reauthenticate** prompt. An access denial or security challenge stops polling; resolve it separately and reload the entry. See [architecture](docs/architecture.md) for the beta's validation limits.

To remove it, delete the account entry in **Devices & services**, then uninstall the integration through HACS (or remove its manually copied directory) and restart. This does not change any Neptune service or remove the existing bridge setup.

## Development and standalone CLI

The CLI reads discovery, subscription status, and plan qualification only. It cannot submit a plan change.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-live.txt
.venv/bin/python -B -m unittest discover -s tests -t . -v
.venv/bin/python -B -m tools.neptune_status --fixture normal
```

For Home Assistant integration tests, create a separate Python 3.14 environment, install `requirements-test-ha.txt`, and run `python -B -m pytest ha_tests`. All automated tests mock Neptune.

For an authorized live CLI check on macOS, grant access to the existing test Keychain item (`ha-neptune browser pilot`, account `local-test`). For new local test provisioning, use Keychain Access to store the JSON record `["test username", "test password"]` in the item's password field, not a file or command line. Legacy items remain compatible.

```sh
.venv/bin/python -B -m tools.neptune_status --live --list-services
.venv/bin/python -B -m tools.neptune_status --live --service 'Your exact service name'
.venv/bin/python -B -m tools.neptune_status --live --service 'Your exact service name' --plans
```

`--plans` adds that service's qualification catalogue, Away Mode quote, and read-only eligibility checks. A clear result reports no known blocker, not permission to change plans. See the [plan qualification and future change protocol](docs/plan-change-protocol.md).

See the [verified HTTP protocol](docs/http-authentication.md), [development milestones](docs/development-plan.md), and [repository rules](AGENTS.md). `archive/` is local feasibility history and is excluded from Git and development tooling. `../neptune/` remains a read-only reference.
