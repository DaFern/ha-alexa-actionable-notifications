"""Generic listen-before-launch spoken choices; no reminder/device actions."""

import asyncio
import math
import secrets

import probatio

from homeassistant.const import ATTR_CONFIG_ENTRY_ID
from homeassistant.core import SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, service

from .bridge.actionable_offers import PRIVATE_PUBLISHED, Confirmation, OfferError
from .const import DOMAIN
from .services_transport import async_send_offer, registry
from .bridge.spoken_choice_contract import ChoiceError, make_packet, match_event

PENDING = f"{DOMAIN}_spoken_choice_pending"


def finite_timeout(value):
    if isinstance(value, bool):
        raise probatio.Invalid("Timeout must be a finite number")
    try:
        seconds = float(value)
    except (ValueError, TypeError, OverflowError):
        raise probatio.Invalid("Timeout must be a finite number") from None
    if not math.isfinite(seconds) or not 1 <= seconds <= 90:
        raise probatio.Invalid("Timeout must be between 1 and 90 seconds")
    return seconds


@callback
def cancel_pending(hass, entry_id=None):
    for (owner, _target), future in list(hass.data.get(PENDING, {}).items()):
        if (entry_id is None or owner == entry_id) and not future.done():
            future.set_result({"status": "cancelled", "reason": "unloaded"})


@callback
def async_setup_spoken_services(hass):
    async def ask(call):
        entry = service.async_get_config_entry(hass, DOMAIN, call.data[ATTR_CONFIG_ENTRY_ID])
        target = call.data["alexa_device"]
        event_id = "cb" + secrets.token_hex(8)
        confirmed = call.service == "ask_confirmed_answer"
        if not confirmed:
            try:
                packet = make_packet(call.data["text"], event_id, call.data["options"],
                                     read_options=call.data["read_options"],
                                     dialogue=call.data.get("dialogue"))
            except ChoiceError as err:
                raise ServiceValidationError(str(err)) from None
        pending = hass.data.setdefault(PENDING, {})
        key = (entry.entry_id, target)
        # No await before this check/insert: parallel speakers work, same key is busy.
        if key in pending:
            return {"status": "busy"}
        future = asyncio.get_running_loop().create_future()
        pending[key] = future
        owned = {}

        @callback
        def on_answer(event):
            token = owned.get("offer_id")
            if token is not None and not future.done():
                result = match_event(event.data, event_id, token, packet["options"])
                if result is not None:
                    future.set_result(result)

        def cancel(reason):
            if not future.done():
                future.set_result({"status": "cancelled", "reason": reason, "event_id": event_id})

        @callback
        def on_offer(event):
            if event.data.get("target") == target and event.data.get("event_id") != event_id:
                cancel("superseded")

        @callback
        def on_state(event):
            if event.data.get("entity_id") == target:
                state = event.data.get("new_state")
                if state is None or state.state in {"unknown", "unavailable"}:
                    cancel("speaker_unavailable")

        def quiet():
            return call.data["whisper"] or any(
                hass.states.is_state(entity, "on") for entity in call.data.get("quiet_entities", ())
            )

        def deliver(result):
            if not future.done():
                future.set_result(result)

        seconds = call.data["timeout"]
        timer = asyncio.timeout(seconds)

        def restart_timer():
            if future.done() or timer.expired():
                raise OfferError("Question expired")
            timer.reschedule(asyncio.get_running_loop().time() + seconds)

        flow = Confirmation(call.data["confirmation"], quiet, restart_timer, deliver) if confirmed else None
        unsubs = []
        try:
            if not confirmed:
                unsubs.append(hass.bus.async_listen("alexa_actionable_notification", on_answer))
            unsubs.append(hass.bus.async_listen(PRIVATE_PUBLISHED, on_offer))
            unsubs.append(hass.bus.async_listen("state_changed", on_state))
            async with timer:
                await async_send_offer(
                    hass, entry, text=call.data["text"], event_id=event_id,
                    alexa_device=target, options=call.data.get("options"),
                    read_options=call.data.get("read_options", False),
                    dialogue=call.data.get("dialogue"), whisper=quiet(), confirmation=flow,
                    ttl=seconds if confirmed else seconds + 10, context=call.context,
                    on_publish=lambda token: owned.update(offer_id=token),
                )
                return await future
        except TimeoutError:
            return {"status": "timeout", "event_id": event_id}
        except asyncio.CancelledError:
            raise
        except OfferError:
            return {"status": "launch_failed", "event_id": event_id}
        except Exception:
            return {"status": "launch_failed", "event_id": event_id}
        finally:
            for unsubscribe in reversed(unsubs):
                unsubscribe()
            if "offer_id" in owned:
                registry(hass).revoke(owned["offer_id"])
            if not future.done():
                future.cancel()
            pending.pop(key, None)

    common = {
        probatio.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        probatio.Required("alexa_device"): cv.entity_id,
        probatio.Required("text"): cv.string,
        probatio.Optional("whisper", default=False): cv.boolean,
    }
    options = [{
        probatio.Required("id"): cv.string,
        probatio.Required("label"): cv.string,
        probatio.Optional("synonyms"): [cv.string],
    }]
    service.async_register_admin_service(
        hass, DOMAIN, "ask_confirmed_answer", ask,
        schema=probatio.Schema({
            **common,
            probatio.Required("confirmation"): cv.string,
            probatio.Optional("options"): options,
            probatio.Optional("quiet_entities"): [cv.entity_id],
            probatio.Optional("timeout", default=45): finite_timeout,
        }),
        supports_response=SupportsResponse.ONLY,
    )
    service.async_register_admin_service(
        hass, DOMAIN, "ask_spoken_choice", ask,
        schema=probatio.Schema({
            **common,
            probatio.Required("options"): options,
            probatio.Optional("read_options", default=True): cv.boolean,
            probatio.Optional("dialogue"): dict,
            probatio.Optional("timeout", default=35): finite_timeout,
        }),
        supports_response=SupportsResponse.ONLY,
    )
