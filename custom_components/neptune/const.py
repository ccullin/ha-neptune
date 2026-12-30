"""Constants for the Neptune Home Assistant integration."""

from datetime import timedelta

DOMAIN = "neptune"
NAME = "Neptune Internet"
SCAN_INTERVAL = timedelta(minutes=30)
PLATFORMS = ("switch",)
ENTRY_VERSION = 3
CONF_SELECTED_SERVICES = "selected_services"
CONF_PREFERRED_PLANS = "preferred_plans"
AWAY_SWITCH_KEY = "away_mode"
