"""Generic listen-before-launch spoken choices; no reminder/device actions."""

import asyncio
import math
import secrets

import probatio

from homeassistant.const import ATTR_CONFIG_ENTRY_ID
from homeassistant.core import SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, service

from .bridge.actionable_offers import (
    PRIVATE_PUBLISHED, Confirmation, EchoBusy, OfferError, make_packet as question_packet,
)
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
        question = call.service == "ask_question"
        choices = call.data.get("choices")
        required = call.data.get("require_on")
        player = call.data.get("cancel_on_playback")
        watch_title = call.data.get("cancel_on_title_change", False)
        if not confirmed:
            try:
                if question:
                    packet = question_packet(call.data["text"], event_id, choices)
                else:
                    packet = make_packet(call.data["text"], event_id, call.data["options"],
                                         read_options=call.data["read_options"],
                                         dialogue=call.data.get("dialogue"))
            except (ChoiceError, OfferError) as err:
                raise ServiceValidationError(str(err)) from None
        dialogue = not confirmed and not question and packet.get("v") == 3
        pending = hass.data.setdefault(PENDING, {})
        key = (entry.entry_id, target)
        # No await before this check/insert: parallel speakers work, same key is busy.
        if key in pending:
            return {"status": "busy"}
        future = asyncio.get_running_loop().create_future()
        pending[key] = future
        owned = {}

        def accept_choice(data):
            token = owned.get("offer_id")
            if token is not None and not future.done():
                result = match_event(data, event_id, token, packet["options"])
                if result is not None:
                    future.set_result(result)

        @callback
        def on_answer(event):
            accept_choice(event.data)

        def cancel(reason):
            if not future.done():
                future.set_result({"status": "cancelled", "reason": reason, "event_id": event_id})

        def on_reply(event):
            if dialogue:
                # Only the bound offer's authenticated completion can decide a turn.
                if event.get("target") == target:
                    accept_choice(event)
                return
            if future.done() or event["event_id"] != event_id:
                return
            kind, value = event["event_response_type"], event["event_response"]
            if kind == "ResponseNone":
                cancel(event.get("event_status", "response_none"))
                return
            result = {"status": "answered", "event_id": event_id,
                      "event_response_type": kind, "event_response": value}
            if choices is not None and kind == "ResponseSelect" and value in packet["choices"]:
                result["choice_index"] = packet["choices"].index(value)
            elif choices is not None or kind not in ("ResponseYes", "ResponseNo") or kind != value:
                cancel("invalid_answer")
                return
            future.set_result(result)

        @callback
        def on_offer(event):
            if event.data.get("target") == target and event.data.get("event_id") != event_id:
                cancel("superseded")

        @callback
        def on_state(event):
            entity, state = event.data.get("entity_id"), event.data.get("new_state")
            if required and entity == required and (state is None or state.state != "on"):
                cancel("requirement_lost")
            if player and entity == player and state is not None and state.state == "playing":
                cancel("other_playback")
            if entity == target:
                if state is None or state.state in {"unknown", "unavailable"}:
                    cancel("speaker_unavailable")
                elif watch_title and state.attributes.get("media_title") != initial_title:
                    cancel("other_playback")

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
            if not confirmed and not question and not dialogue:
                unsubs.append(hass.bus.async_listen("alexa_actionable_notification", on_answer))
            unsubs.append(hass.bus.async_listen(PRIVATE_PUBLISHED, on_offer))
            unsubs.append(hass.bus.async_listen("state_changed", on_state))
            if question:
                speaker = hass.states.get(target)
                if speaker is None or speaker.state in {"unknown", "unavailable"}:
                    cancel("speaker_unavailable")
                elif required and not hass.states.is_state(required, "on"):
                    cancel("requirement_lost")
                elif player and hass.states.is_state(player, "playing"):
                    cancel("other_playback")
                if future.done():
                    return future.result()
                initial_title = speaker.attributes.get("media_title")
            async with timer:
                await async_send_offer(
                    hass, entry, text=call.data["text"], event_id=event_id,
                    choices=choices, on_reply=on_reply if question or dialogue else None,
                    alexa_device=target, options=call.data.get("options"),
                    read_options=call.data.get("read_options", False),
                    dialogue=call.data.get("dialogue"), whisper=call.data["whisper"], confirmation=flow,
                    silent_acknowledgement=call.data.get("silent_acknowledgement", False),
                    cancelled=future,
                    ttl=seconds if confirmed or question else seconds + 10, context=call.context,
                    on_publish=lambda token: owned.update(offer_id=token),
                )
                return await future
        except TimeoutError:
            return {"status": "timeout", "event_id": event_id}
        except asyncio.CancelledError:
            raise
        except EchoBusy:
            return {"status": "busy"}
        except Exception:
            # A playback change or reply may have won while launch was in flight.
            if future.done() and not future.cancelled() and (
                    question or dialogue or future.result().get("status") == "cancelled"):
                return future.result()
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
        probatio.Optional("silent_acknowledgement", default=False): cv.boolean,
    }
    options = [{
        probatio.Required("id"): cv.string,
        probatio.Required("label"): cv.string,
        probatio.Optional("synonyms"): [cv.string],
    }]
    service.async_register_admin_service(
        hass, DOMAIN, "ask_question", ask,
        schema=probatio.Schema({
            **common,
            probatio.Optional("choices"): probatio.All([cv.string], probatio.Length(min=1, max=5)),
            probatio.Optional("require_on"): cv.entity_id,
            probatio.Optional("cancel_on_playback"): cv.entity_id,
            probatio.Optional("cancel_on_title_change", default=False): cv.boolean,
            probatio.Optional("timeout", default=35): finite_timeout,
        }),
        supports_response=SupportsResponse.ONLY,
    )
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
