"""Constants for the Neptune Home Assistant integration."""

from datetime import timedelta

DOMAIN = "neptune"
NAME = "Neptune Internet"
SCAN_INTERVAL = timedelta(minutes=30)
PLATFORMS = ("sensor", "binary_sensor")
