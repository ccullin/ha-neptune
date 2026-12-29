# Neptune Internet for Home Assistant

A native, **read-only 0.1.0 beta** for Neptune Internet. It signs in directly over HTTP and discovers all internet services on an account. There is no browser, external bridge, service ID setup, or Away Mode switch. It can run alongside the existing REST bridge setup; leave that setup in place until you have verified the beta.

## Install and configure

The beta files are prepared for HACS, but this change does not publish a repository or release. The beta targets Home Assistant 2026.10 or later.

- **HACS, once the repository is published:** In HACS, open **Custom repositories**, add the GitHub repository URL as an **Integration**, and download **Neptune Internet**. Restart Home Assistant.
- **Local beta test:** Copy the `custom_components/neptune/` directory from this checkout into Home Assistant's `custom_components/` directory, then restart. Do not copy this repository's developer tooling, archive, or test dependencies.

In **Settings → Devices & services → Add integration**, choose **Neptune Internet** and enter the Neptune username and password. Home Assistant stores them in the standard config entry; protect your HA configuration and backups. No Keychain or additional packages are required on the HA host.

Each internet service gets a device. Its sensors show the current plan, monthly cost (AUD), subscribed download and upload speed, Away Mode, the pending plan and whether a change is in progress, and Neptune's provider hold. A clear hold is **not** confirmation that a plan change is allowed. Missing pending-plan details or an unknown hold are shown as unknown.

The account polls every 30 minutes over one in-memory session. One automatic sign-in is attempted when an established local session expires. If the portal requires sign-in for another reason or rejects the credentials, use Home Assistant's **Reauthenticate** prompt. An access denial or security challenge stops polling; resolve it separately and reload the entry. See [architecture](docs/architecture.md) for the beta's validation limits.

To remove it, delete the account entry in **Devices & services**, then uninstall the integration through HACS (or remove its manually copied directory) and restart. This does not change any Neptune service or remove the existing bridge setup.

## Development and standalone CLI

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
```

See the [verified HTTP protocol](docs/http-authentication.md), [development milestones](docs/development-plan.md), and [repository rules](AGENTS.md). `archive/` is local feasibility history and is excluded from Git and development tooling. `../neptune/` remains a read-only reference.
