"""Visual questions: only the labels and generated IDs leave Home Assistant."""

import probatio

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, script, service

from .bridge.spoken_choice_contract import plain
from .const import DOMAIN

ASK_YES_NO = "ask_yes_no"
ASK_MULTIPLE_CHOICE = "ask_multiple_choice"


@callback
def async_setup_visual_services(hass, ask, guarded):
    """Validate local sequences before speaking; run one after offer cleanup."""
    async def handle(call):
        data = call.data
        if not plain(data["text"], 4096):
            raise ServiceValidationError("Enter a plain-text question of up to 4096 characters.")

        branches = {"timeout": data.get("on_timeout", [])}
        options = None
        if call.service == ASK_MULTIPLE_CHOICE:
            options = []
            for index, answer in enumerate(data["answers"], start=1):
                key = f"answer_{index}"
                options.append({"id": key, "label": answer["label"].strip()})
                branches[key] = answer.get("actions", [])
        else:
            branches["ResponseYes"] = data.get("on_yes", [])
            branches["ResponseNo"] = data.get("on_no", [])

        for key, sequence in branches.items():
            if sequence:
                branches[key] = await script.async_validate_actions_config(hass, sequence)

        result = await ask(call, visual_options=options)
        status = result["status"]
        if status == "answered":
            key = result["option_id"] if options is not None else result["event_response"]
        elif status == "timeout" or (
            status == "cancelled" and result.get("reason") in ("response_none", "timeout")
        ):
            # On yes/no questions the skill reports silence as an unqualified ResponseNone.
            key = "timeout"
        elif status in ("busy", "launch_failed", "error"):
            raise HomeAssistantError(
                "The speaker is busy." if status == "busy" else "Alexa could not complete the question."
            )
        else:
            return

        if sequence := branches.get(key):
            runner = script.Script(hass, sequence, f"Alexa question: {key}", DOMAIN)
            try:
                await runner.async_run(context=call.context)
            finally:
                await runner.async_unload()

    common = {**guarded, probatio.Optional("on_timeout"): cv.SCRIPT_SCHEMA}
    service.async_register_admin_service(
        hass, DOMAIN, ASK_YES_NO, handle,
        schema=probatio.Schema({
            **common,
            probatio.Optional("on_yes"): cv.SCRIPT_SCHEMA,
            probatio.Optional("on_no"): cv.SCRIPT_SCHEMA,
        }),
    )
    service.async_register_admin_service(
        hass, DOMAIN, ASK_MULTIPLE_CHOICE, handle,
        schema=probatio.Schema({
            **common,
            probatio.Required("answers"): probatio.All(
                [{
                    probatio.Required("label"): str,
                    probatio.Optional("actions"): cv.SCRIPT_SCHEMA,
                }],
                probatio.Length(min=1, max=5),
            ),
        }),
    )
