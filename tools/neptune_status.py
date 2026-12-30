"""List live internet services or display the status of one subscription."""

import argparse
import asyncio
import sys
from pathlib import Path

from custom_components.neptune.client import NeptuneClient
from custom_components.neptune.decoder import MAX_BYTES
from custom_components.neptune.discovery import ServiceDiscoveryError, select_service
from custom_components.neptune.exceptions import ReadError
from custom_components.neptune.models import AWAY_PLAN_ID, Subscription
from custom_components.neptune.plans import ServicePlanOptions
from custom_components.neptune.transport import FixtureTransport
from custom_components.neptune.validation import valid_label

_FIXTURE_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
_FIXTURE_SERVICE_ID = "example-holiday"
_FIXTURES = (
    "normal", "custom-normal", "away", "held-normal", "held-away", "pending-away", "pending-partial",
    "pending-restore",
)


def _display_status(sub: Subscription, *, service_name: str | None = None) -> None:
    plan = sub.current_plan
    pending = sub.pending_change
    hold = sub.plan_change_held_reason
    if service_name is not None:
        print("Subscription ID verified: Yes")
    print(f"Service: {service_name or sub.service_label or 'Unnamed service'}")
    print(f"Current plan: {plan.label}\nPlan ID: {plan.neptune_id}\nMonthly cost: AUD ${plan.cost:.2f}")
    print(f"Download: {plan.down_mbps:g} Mbps\nUpload: {plan.up_mbps:g} Mbps")
    print(f"Pending plan: {pending.label if pending else 'None'}")
    print(f"Plan change in progress: {'Yes' if pending else 'No'}")
    print(f"Away Mode: {'On' if sub.away_active else 'Off'}")
    print(f"State: {sub.state.value.replace('_', ' ')}")
    # A clear provider hold is not a check of local eligibility or write enablement.
    print(f"Provider plan-change hold: {'Unknown' if hold is None else 'Held' if hold else 'Clear'}")


def _display_plan_options(options: ServicePlanOptions) -> None:
    print(f"\nProvider restriction: {options.provider_restriction}")
    print("Provider next change time: not supplied")
    print("Qualified plans (read checks only; not authorization to change):")
    offered = options.normal_plans
    if options.away_plan is None:
        print(f"- Away Mode [{AWAY_PLAN_ID}]: no provider price quote")
    else:
        offered = (options.away_plan, *offered)
    for plan in offered:
        name = plan.name or "Plan name not supplied"
        speeds = "speeds not supplied"
        if plan.down_mbps is not None and plan.up_mbps is not None:
            speeds = f"{plan.down_mbps:g}/{plan.up_mbps:g} Mbps"
        interval = {"monthly": "/month", "daily": "/day", None: " (billing interval not supplied)"}[plan.billing_cycle]
        price = f"AUD ${plan.cost:.2f}{interval}" if plan.cost is not None else "price not supplied"
        print(f"- {name} [{plan.plan_id}] — {speeds}, {price}; {options.eligibility_for(plan.plan_id)}")


def _live_status(service_name: str | None, *, plans: bool = False) -> int:
    try:
        from custom_components.neptune.http_portal import PortalAuthError, portal_session
    except ImportError:
        print("Error: install requirements-live.txt to use the live status command.", file=sys.stderr)
        return 1
    from . import local_keychain as keychain

    async def report_status(identifier: str, password: str) -> None:
        async with portal_session(identifier, password, allow_plan_changes=False) as portal:
            services = await portal.list_services()
            if service_name is None:
                if services:
                    print("Internet services:")
                    for service in services:
                        print(f"- {service.name}")
                else:
                    print("No internet services found.")
                return
            service = select_service(services, service_name)
            if plans:
                options = await portal.plan_options(service.service_id)
                _display_status(options.subscription, service_name=service.name)
                _display_plan_options(options)
            else:
                client = NeptuneClient(portal.plan_transport(service.service_id))
                sub = await client.get_subscription(service.service_id)
                _display_status(sub, service_name=service.name)

    try:
        credentials = keychain.load_cli_credentials()
        asyncio.run(report_status(credentials.identifier, credentials.password))
    except PortalAuthError as exc:
        status = f" (HTTP {exc.status})" if exc.status is not None else ""
        print(f"Error: {exc.stage}: {exc}{status}", file=sys.stderr)
        return 1
    except keychain.KeychainStopped as exc:
        print(f"Error: local_keychain: {exc}", file=sys.stderr)
        return 1
    except ServiceDiscoveryError as exc:
        print(f"Error: service_discovery: {exc}", file=sys.stderr)
        return 1
    except ReadError as exc:
        stage = "plan_options" if plans else "plan_read"
        print(f"Error: {stage}: {exc.outcome.value}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Error: cancelled", file=sys.stderr)
        return 1
    except Exception:
        print("Error: unexpected_live_status_failure", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", choices=_FIXTURES, help="bundled fictional subscription")
    source.add_argument("--live", action="store_true", help="read using authorized macOS Keychain credentials")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--list-services", action="store_true", help="list live internet service names")
    selection.add_argument("--service", metavar="NAME", help="select a live internet service by its exact name")
    parser.add_argument("--plans", action="store_true", help="include the selected service's qualified plans and read-only eligibility")
    args = parser.parse_args(argv)
    if args.plans and not (args.live and args.service is not None):
        parser.error("--plans requires --live --service NAME")
    if args.live and not (args.list_services or args.service is not None):
        parser.error("--live requires --list-services or --service NAME")
    if not args.live and (args.list_services or args.service is not None):
        parser.error("--list-services and --service require --live")
    if args.service is not None and not valid_label(args.service):
        parser.error("--service must be a valid display name")
    if args.live:
        return _live_status(args.service, plans=args.plans)
    try:
        with (_FIXTURE_DIR / f"{args.fixture}.data").open("rb") as stream:
            body = stream.read(MAX_BYTES + 1)
    except OSError:
        print("Error: could not read the subscription fixture.", file=sys.stderr)
        return 1

    client = NeptuneClient(FixtureTransport(body))
    try:
        sub = asyncio.run(client.get_subscription(_FIXTURE_SERVICE_ID))
    except ReadError as exc:
        print(f"Error: {exc.outcome.value}", file=sys.stderr)
        return 1
    print("Offline fixture (not live Neptune status)")
    _display_status(sub)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
