"""Authenticated HA services only; no HTTP routes, credentials or speaker maps."""

from xml.sax.saxutils import escape

import probatio

from homeassistant.const import ATTR_CONFIG_ENTRY_ID, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry, service

from .bridge.actionable_offers import (
    CONF_INVOCATION, PRIVATE_PUBLISHED, STORE, OfferError, OfferRegistry, invocation_name,
)
from .bridge.spoken_choice_contract import plain
from .const import DOMAIN


@callback
def registry(hass):
    return hass.data.setdefault(STORE, OfferRegistry())


def _speaker(hass, alexa_device):
    record = entity_registry.async_get(hass).async_get(alexa_device)
    if record is None or record.platform != "alexa_media" or record.domain != "media_player":
        raise OfferError("Target must be a registered Alexa Media Player speaker")
    state = hass.states.get(alexa_device)
    if state is None or state.state in ("unknown", "unavailable"):
        raise OfferError("Target speaker is unavailable")
    return record.id


def _recheck(hass, entry, target, speaker):
    if (service.async_get_config_entry(hass, DOMAIN, entry.entry_id) is not entry
            or _speaker(hass, target) != speaker):
        raise OfferError("Notification target changed")


async def async_send_offer(hass, entry, *, text, event_id, alexa_device,
                           choices=None, ttl=90, context=None, on_publish=None, options=None,
                           read_options=True, dialogue=None, whisper=False, confirmation=None,
                           on_reply=None, silent_acknowledgement=False, cancelled=None):
    """Shared implementation for generic callers and the listen-first broker."""
    name = invocation_name(entry.data[CONF_INVOCATION])
    speaker = _speaker(hass, alexa_device)
    store = registry(hass)
    async with store.dispatch(entry.entry_id, alexa_device, cancelled=cancelled):
        _recheck(hass, entry, alexa_device, speaker)
        token = store.publish(entry.entry_id, alexa_device, text, event_id, choices, ttl,
                              options=options, read_options=read_options, dialogue=dialogue,
                              whisper=confirmation.quiet() if confirmation else whisper,
                              confirmation=confirmation, on_reply=on_reply,
                              silent_acknowledgement=silent_acknowledgement)
    try:
        if on_publish is not None:
            on_publish(token)
        hass.bus.async_fire(PRIVATE_PUBLISHED, {
            ATTR_CONFIG_ENTRY_ID: entry.entry_id, "target": alexa_device, "event_id": event_id,
        }, context=context)
        await hass.services.async_call(
            "media_player", "play_media",
            {"entity_id": alexa_device, "media_content_type": "custom",
             "media_content_id": f"ask {name} to open offer {token}"},
            blocking=True, context=context,
        )
    except BaseException:
        # AMP may already have queued its background task. Revoking the exact
        # token makes every delayed launch harmless; no "current offer" lookup.
        store.revoke(token)
        raise
    return {"status": "submitted", "offer_id": token}


@callback
def async_setup_transport_services(hass):
    @callback
    def on_stop(event):
        from .services_spoken import cancel_pending

        registry(hass).shutdown()
        cancel_pending(hass)

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_stop)
    async def send(call):
        entry = service.async_get_config_entry(hass, DOMAIN, call.data[ATTR_CONFIG_ENTRY_ID])
        try:
            return await async_send_offer(
                hass, entry, text=call.data["text"], event_id=call.data["event_id"],
                alexa_device=call.data["alexa_device"], choices=call.data.get("choices"),
                ttl=call.data["ttl"], context=call.context, whisper=call.data["whisper"],
                silent_acknowledgement=call.data["silent_acknowledgement"],
            )
        except OfferError as err:
            raise ServiceValidationError(str(err)) from None
        except Exception:
            raise HomeAssistantError("Could not submit correlated notification") from None

    async def speak(call):
        entry = service.async_get_config_entry(hass, DOMAIN, call.data[ATTR_CONFIG_ENTRY_ID])
        target = call.data["alexa_device"]
        text = call.data["text"]
        if not plain(text, 250):
            raise ServiceValidationError("Use 1–250 characters of plain text")
        message = escape(text)
        if call.data["whisper"]:
            message = f'<amazon:effect name="whispered">{message}</amazon:effect>'
        store = registry(hass)
        try:
            speaker = _speaker(hass, target)
            async with store.dispatch(entry.entry_id, target, speech=True):
                _recheck(hass, entry, target, speaker)
                try:
                    await hass.services.async_call(
                        "notify", "alexa_media",
                        {"target": target, "message": message, "data": {"type": "tts", "method": "speak"}},
                        blocking=True, context=call.context,
                    )
                finally:
                    # AMP queues speech in the background, even on uncertain completion.
                    store.protect(target)
        except OfferError as err:
            raise ServiceValidationError(str(err)) from None

    service.async_register_admin_service(
        hass, DOMAIN, "speak_follow_up", speak,
        schema=probatio.Schema({
            probatio.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
            probatio.Required("alexa_device"): cv.entity_id,
            probatio.Required("text"): cv.string,
            probatio.Optional("whisper", default=False): cv.boolean,
        }),
    )

    def identity(call):
        # HA supplies this principal after REST authentication. No owner/user_id
        # field is accepted from the JSON caller. Existing admin boundary stays.
        owner = call.context.user_id
        if not owner:
            raise ServiceValidationError("Authenticated HA caller required")
        return dict(owner=owner, **{key: call.data[key]
                                   for key in ("application", "user", "device", "session")})

    async def claim(call):
        try:
            return registry(hass).claim(
                call.data["offer_id"], **identity(call), request=call.data["request"],
            )
        except OfferError as err:
            raise ServiceValidationError(str(err)) from None

    async def reply(call):
        try:
            if call.data.get("status") == "proposed":
                return registry(hass).propose(
                    call.data["offer_id"], **identity(call),
                    response_type=call.data["response_type"], response=call.data["response"],
                )
            event = registry(hass).complete(
                call.data["offer_id"], **identity(call),
                response_type=call.data["response_type"], response=call.data["response"],
                status=call.data.get("status"), person=call.data.get("person"),
                emit=call.data["emit"],
            )
        except OfferError as err:
            raise ServiceValidationError(str(err)) from None
        # No await between the atomic complete and dispatch.
        if event is not None:
            hass.bus.async_fire("alexa_actionable_notification", event, context=call.context)
        return {"status": "delivered" if event is not None else "retired", "event": event}

    bounded = probatio.All(cv.string, probatio.Length(min=1, max=1024))
    common = {probatio.Required(key): bounded
              for key in ("offer_id", "application", "user", "device", "session")}
    actions = [
        ("send_actionable_notification", send, {
            probatio.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
            probatio.Optional("whisper", default=False): cv.boolean,
            probatio.Optional("silent_acknowledgement", default=False): cv.boolean,
            probatio.Required("text"): cv.string,
            probatio.Required("event_id"): cv.string,
            probatio.Required("alexa_device"): cv.entity_id,
            probatio.Optional("choices"): probatio.Any(None, [cv.string]),
            probatio.Optional("ttl", default=90): probatio.All(
                probatio.Coerce(float), probatio.Range(min=1, max=180)),
        }),
        ("claim_actionable_offer", claim, {
            **common, probatio.Required("request"): bounded,
        }),
        ("reply_actionable_offer", reply, {
            **common, probatio.Required("response_type"): bounded,
            probatio.Required("response"): probatio.Any(
                probatio.All(str, probatio.Length(max=1024)), int, float),
            probatio.Optional("status"): bounded,
            probatio.Optional("person"): bounded,
            probatio.Optional("emit", default=True): cv.boolean,
        }),
    ]
    for name, handler, schema in actions:
        service.async_register_admin_service(
            hass, DOMAIN, name, handler, schema=probatio.Schema(schema),
            supports_response=SupportsResponse.ONLY,
        )
