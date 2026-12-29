# Verified browser-free HTTP protocol

The account owner verified these seven steps with curl and the subscription parser. The native Python aiohttp CLI subsequently verified the same sequence end to end. Ory calls this a **browser flow** because it uses cookies and CSRF, but the client does not run a browser or JavaScript or use a native Ory API token.

Use one scoped in-memory cookie jar with verified TLS. Do not automatically follow redirects. Validate every destination before sending credentials or continuing the handoff, and stop on denial or an interactive challenge.

| Step | Request and observed result |
| --- | --- |
| 1. Portal entry | `GET https://www.neptune.net.au/auth/ory/login` → **302** to `https://identity.neptune.net.au/login`, carrying `return_to` for the Neptune callback. No initial application cookie was needed. |
| 2. Initialize flow | GET that validated identity URL → **200 HTML**. Keep identity cookies and extract the flow UUID from `x-middleware-rewrite`. Do not fetch the rewrite URL or render the HTML. |
| 3. Look up flow | `GET https://identity.neptune.net.au/self-service/login/flows?id=<flow-id>` with `Accept: application/json`. Confirm a browser flow for that ID and the expected return destination. Read its advertised `identifier_first` method, `ui.action`, and hidden CSRF field. |
| 4. Submit identifier | Send `method=identifier_first`, the identifier, and CSRF token as a URL-encoded form to the validated identity action, with `Accept: application/json`. The observed **400** advanced to a valid browser flow offering password. Re-read and validate the action and CSRF token; 400 alone is not success. |
| 5. Submit password | Submit `method=password`, the identifier, password, and updated CSRF token the same way. **200 JSON** contained an active session and a `redirect_browser_to` continuation for the Neptune callback. Retain cookies according to their scope. |
| 6. Establish portal session | GET the validated `https://www.neptune.net.au/identity/callback?redirect=%2Fportal`. The observed **302** returns `/portal` and a portal `auth-session` cookie. Do not automatically follow the redirect. The CLI explicitly requests `/portal` to discover services, then uses the same cookie jar for any selected plan read. |
| 7. Read subscription | `GET https://www.neptune.net.au/portal/internet/<service-id>/plan.data` with `Accept: text/x-script` and `Cache-Control: no-cache`. The successful **200** response decodes as Turbo Stream; both the service loader and plan loader must identify the selected subscription before status is shown. |

`http_portal.py` implements steps 1–6 and the authenticated GET transport for step 7. The shared client, decoder, and parser validate step 7. The CLI uses a fresh session on each invocation and clears the jar at exit. It does not depend on the intermediate identity cookie's exact name; successful callback and a newly applicable portal cookie are required. Sign-in does not take a service ID.

## Service discovery between steps 6 and 7

`GET https://www.neptune.net.au/portal` with `Accept: text/html` and the existing jar returned 200 with the Internet section rendered in the HTML. `discovery.py` reads that section under the main content and matches same-origin `/portal/internet/<service-id>` links (optionally ending in `/plan`) to their display names. It does not navigate those links. The CLI lists names or selects one exact name and passes only its internal ID to the verified step 7 client. Unexpected status, media type, or page structure is rejected. This is an observed portal HTML contract, not a separate discovery API.

The curl experiment observed advertised lifetimes of roughly 72 hours for the identity cookie and 30 days for the portal cookie. These are not evidence that the server honors either lifetime or that a session can renew unattended. Keep diagnostics to status, stage, fixed result categories and redacted routing information; never record credentials, cookies, CSRF tokens, per-flow URLs, or response bodies.
