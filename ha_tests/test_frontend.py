"""Check the bundled card's HA resource registration without serving HTTP."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL, UrlManager  # noqa: E402

from custom_components.neptune.frontend import CARD_URL, async_setup_card  # noqa: E402


@pytest.mark.asyncio
async def test_bundled_card_is_served_and_registered_as_frontend_module():
    register = AsyncMock()
    urls = UrlManager(lambda *_: None, [])
    hass = SimpleNamespace(http=SimpleNamespace(async_register_static_paths=register),
                           config=SimpleNamespace(components={"frontend"}), data={DATA_EXTRA_MODULE_URL: urls})
    await async_setup_card(hass)
    register.assert_awaited_once()
    (asset,), = register.await_args.args
    assert asset.url_path == CARD_URL and not asset.cache_headers
    assert Path(asset.path).is_file()
    assert urls.urls == {CARD_URL}


@pytest.mark.asyncio
async def test_card_registration_is_optional_in_headless_ha():
    await async_setup_card(SimpleNamespace(http=None))
