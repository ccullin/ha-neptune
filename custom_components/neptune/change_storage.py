"""Home Assistant adapter for the safety journal's durable, fail-closed storage."""

import json
from pathlib import Path

from homeassistant.core import HomeAssistant
from homeassistant.util.file import WriteError, write_utf8_file_atomic

from .changes import ChangeJournal
from .const import DOMAIN

_KEY = f"{DOMAIN}.plan_change_journal"


class JournalFile:
    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._path = Path(hass.config.path(".storage", _KEY))

    async def load(self) -> dict | None:
        return await self._hass.async_add_executor_job(self._load)

    def _load(self) -> dict | None:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if not isinstance(data, dict):
            raise ValueError("Invalid plan change journal.")
        return data

    async def save(self, data: dict) -> None:
        # Store.async_save can defer on shutdown and suppress write failures.
        # Require the atomic, fsynced write to finish and propagate failure.
        try:
            await self._hass.async_add_executor_job(self._save, data)
        except WriteError:
            raise OSError("Could not save the plan change journal.") from None

    def _save(self, data: dict) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        write_utf8_file_atomic(str(self._path), json.dumps(data, allow_nan=False), private=True)


def get_change_journal(hass: HomeAssistant) -> ChangeJournal:
    """Use one journal across entry reloads and across any overlapping service selections."""
    if _KEY not in hass.data:
        hass.data[_KEY] = ChangeJournal(JournalFile(hass))
    return hass.data[_KEY]
