"""Alexa Actionable Notifications."""

from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .services_spoken import async_setup_spoken_services, cancel_pending
from .services_transport import async_setup_transport_services, registry

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass, config):
    """Register actions once, including while the entry is disabled."""
    async_setup_transport_services(hass)
    async_setup_spoken_services(hass)
    return True


async def async_setup_entry(hass, entry):
    """The invocation name is read at send time."""
    return True


async def async_unload_entry(hass, entry):
    """Prevent a late reply from reaching an unloaded integration."""
    registry(hass).revoke_entry(entry.entry_id)
    cancel_pending(hass, entry.entry_id)
    return True
