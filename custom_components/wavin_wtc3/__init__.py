"""Wavin WTC-3 / WTC-NET native Home Assistant integration."""
from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_NAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import WavinState, WavinWTC3Api, WavinWTC3Error
from .const import (
    CONF_ADDRESS_OFFSET,
    CONF_HOST,
    CONF_PORT,
    CONF_SLAVE_ID,
    CONF_TIMEOUT,
    CONF_ZONE_COUNT,
    CONF_ZONE_NAMES,
    DEFAULT_ADDRESS_OFFSET,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DEFAULT_SLAVE_ID,
    DEFAULT_TIMEOUT,
    DEFAULT_ZONE_COUNT,
    DOMAIN,
    PLATFORMS,
    POLL_INTERVAL_SECONDS,
    RETRY_INTERVALS_MINUTES,
)

_LOGGER = logging.getLogger(__name__)


def _platforms() -> list[Platform]:
    return [Platform(platform) for platform in PLATFORMS]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Wavin WTC-3 from a config entry."""
    data = {**entry.data, **entry.options}
    host = data[CONF_HOST]
    port = data.get(CONF_PORT, DEFAULT_PORT)
    slave_id = data.get(CONF_SLAVE_ID, DEFAULT_SLAVE_ID)
    timeout = data.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)
    address_offset = data.get(CONF_ADDRESS_OFFSET, DEFAULT_ADDRESS_OFFSET)

    api = WavinWTC3Api(
        host=host,
        port=port,
        slave_id=slave_id,
        timeout=timeout,
        address_offset=address_offset,
    )

    zone_count = int(data.get(CONF_ZONE_COUNT, DEFAULT_ZONE_COUNT))
    zone_names = data.get(CONF_ZONE_NAMES) or [f"TH{i}" for i in range(1, zone_count + 1)]
    if isinstance(zone_names, str):
        zone_names = [name.strip() for name in zone_names.split(",") if name.strip()]
    zone_names = (zone_names + [f"TH{i}" for i in range(1, 8)])[:zone_count]

    normal_interval = timedelta(seconds=POLL_INTERVAL_SECONDS)
    # Index of the next retry step in RETRY_INTERVALS_MINUTES; -1 = online.
    retry_step = -1

    async def _async_update_data():
        nonlocal retry_step
        try:
            data = await api.read_all(zone_count)
        except WavinWTC3Error as err:
            # WTC-NET unreachable: back off 1, 2, 5, 10, 30, 60 min, then
            # start again from 1 min, until the gateway answers again.
            retry_step = (retry_step + 1) % len(RETRY_INTERVALS_MINUTES)
            minutes = RETRY_INTERVALS_MINUTES[retry_step]
            coordinator.update_interval = timedelta(minutes=minutes)
            _LOGGER.warning(
                "Wavin WTC-NET %s:%s nem elérhető (%s); következő próbálkozás %d perc múlva",
                api.host, api.port, err, minutes,
            )
            raise UpdateFailed(str(err)) from err

        if retry_step != -1:
            _LOGGER.info(
                "Wavin WTC-NET %s:%s újra elérhető, normál lekérdezés (%d mp)",
                api.host, api.port, POLL_INTERVAL_SECONDS,
            )
            retry_step = -1
            coordinator.update_interval = normal_interval
        return data

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        config_entry=entry,
        name=entry.title or DEFAULT_NAME,
        update_method=_async_update_data,
        update_interval=normal_interval,
        always_update=False,
    )

    # Do not fail setup when the gateway is offline at startup: the entities
    # are created as unavailable and the coordinator keeps retrying on the
    # backoff schedule above.
    await coordinator.async_refresh()
    if coordinator.data is None:
        coordinator.data = WavinState()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "api": api,
        "coordinator": coordinator,
        "zone_count": zone_count,
        "zone_names": zone_names,
        "name": data.get(CONF_NAME, entry.title or DEFAULT_NAME),
    }

    await hass.config_entries.async_forward_entry_setups(entry, _platforms())
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry so changed options (zones, timeout, offset) apply."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, _platforms())
    if unload_ok:
        stored = hass.data[DOMAIN].pop(entry.entry_id)
        await stored["api"].close()
    return unload_ok
