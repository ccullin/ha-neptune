# Product architecture

Neptune Internet 0.1.0 is a read-only Home Assistant beta. The browser-free [HTTP protocol](http-authentication.md), discovery, and subscription reads were verified live independently of Home Assistant. The production `../neptune/` bridge is a read-only reference, not a runtime dependency.

| Component | Responsibility |
| --- | --- |
| `config_flow.py` | Validates username/password, discovery, and every returned subscription. Deduplicates by Ory identity UUID when available, otherwise a deterministic key of the normalized username. Reauthentication verifies the same account before replacing credentials. |
| `coordinator.py` | One account-level `DataUpdateCoordinator`, initially polling every 30 minutes. An update publishes only after every discovered service has a verified subscription. Temporary read failures mark the snapshot unavailable. |
| `account.py`, `session.py` | Read all services through one owned aiohttp session and cookie jar. Serialize access, reuse the session across polls, permit one replacement and read retry after explicit local expiry, and close the old session or the entry-owned resources on unload. |
| `http_portal.py`, `discovery.py` | The verified cookie flow and scoped GET requests. Discovery reads service links from the authenticated, server-rendered Internet section; it does not navigate the links. |
| `client.py`, `transport.py`, `decoder.py`, `parser.py`, `models.py` | The shared read-only client; the parser requires both plan and service loader IDs to match the selected service. `away_active` is the current plan, not a pending target. A clear hold is not write eligibility. |
| `entity.py`, `sensor.py`, `binary_sensor.py` | One HA device per internal service ID, with the discovered name shown in HA. Entity unique IDs combine the stable service ID and sensor key. A renamed service keeps its entities. |
| `tools/neptune_status.py`, `tools/local_keychain.py` | One-shot standalone CLI. Local Keychain access is not imported by Home Assistant. |

Automatic reauthentication is limited to an established portal cookie aging out of the local jar. An advertised cookie lifetime is not a promise of server-side validity. If Neptune explicitly requests sign-in before that deadline, Home Assistant asks for reauthentication instead of assuming expiry. An explicit denial or interactive challenge stops polling and does not trigger a login retry. An arbitrary redirect, outage or malformed payload is not proof of expiry.

HA config entries store credentials using the standard Home Assistant mechanism. Session cookies are kept only in memory; a fresh login is needed after reload or restart. No service-state processing may log raw payloads or credentials. No write endpoints or switches are exposed. The HACS package is only `custom_components/neptune/`; developer tooling, tests, and `archive/` are excluded.

Automated integration tests run against Home Assistant Core 2026.10.4 with a mocked provider. Hassfest validates the component, and the live standalone diagnostic validates Neptune's HTTP behavior. Actual HA OS/Container installation alongside the bridge, HACS download from a published repository, and elapsed server-side expiry remain separate validation steps.
