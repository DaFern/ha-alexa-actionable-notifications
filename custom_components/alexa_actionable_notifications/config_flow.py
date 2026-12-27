"""Configure the skill name used by Alexa Media Player."""

import probatio
from homeassistant.config_entries import ConfigFlow

from .bridge.actionable_offers import CONF_INVOCATION, OfferError, invocation_name
from .const import DEFAULT_INVOCATION, DOMAIN


class NotificationFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                name = invocation_name(user_input[CONF_INVOCATION].strip().lower())
            except OfferError:
                errors[CONF_INVOCATION] = "invalid_invocation"
            else:
                return self.async_create_entry(title=name, data={CONF_INVOCATION: name})
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema({
                probatio.Required(CONF_INVOCATION, default=DEFAULT_INVOCATION): str,
            }),
            errors=errors,
        )
