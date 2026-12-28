"""Opaque carried-token acquisition; all replies are bound to this ASK session.

No helper GET, Borg state, direct HA event endpoint, device-name/serial join,
HTTP retry or fallback to a different offer. Amazon verifies ASK requests before
the normal Lambda handler; HA authenticates the existing account token as before.
"""

import json
import re
import time
from functools import wraps
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

import isodate
import urllib3
import ask_sdk_core.utils as utils
from ask_sdk_core.dispatch_components import AbstractRequestHandler, AbstractExceptionHandler
from ask_sdk_model import SessionEndedReason
from ask_sdk_model.slu.entityresolution import StatusCode

import choices_v1 as choices
import spoken_choices
from skill_diagnostics import mark

KEY = "_alexa_actions_correlated_v2"
TOKEN = re.compile(r"[1-9][0-9]{31}\Z")
PROBE = "12345678901234567890123456789012"
# The guide and both hosts use the same English interaction model.
LOCALES = {
    "en-AU": "English (Australia)",
    "en-CA": "English (Canada)",
    "en-IN": "English (India)",
    "en-GB": "English (UK)",
    "en-US": "English (US)",
}


def identity(hi):
    system = hi.request_envelope.context.system
    values = dict(application=system.application.application_id,
                  user=system.user.user_id, device=system.device.device_id,
                  session=hi.request_envelope.session.session_id)
    if not all(isinstance(value, str) and value for value in values.values()):
        raise ValueError("Missing ASK identity")
    return values


class Client:
    """A fresh client for each request; credentials never enter session attrs."""

    def __init__(self, hi, url, domain, observe=None):
        if domain not in {"alexa_actionable_notifications", "adventures", "music_assistant_chapters"}:
            raise ValueError("Unknown notification backend")
        origin = urlsplit(url)
        if (origin.scheme != "https" or not origin.hostname or origin.username is not None
                or origin.path not in ("", "/") or origin.query or origin.fragment):
            raise ValueError("Expected the HTTPS origin of Home Assistant")
        self.hi = hi
        self.observe = observe
        self.endpoint = f"https://{origin.netloc}/api/services/{domain}/"
        self.token = utils.get_account_linking_access_token(hi)
        if not self.token:
            mark(ha="unlinked")
            raise ValueError("Link the skill to Home Assistant")

    def call(self, action, body):
        if action == "claim_actionable_offer":
            mark(action="claim")
        elif body.get("status") == "proposed":
            mark(action="proposal")
        elif body.get("response_type") == "ResponseNone":
            mark(action="no_answer")
        else:
            mark(action="reply")
        mark(ha="transport_error")
        response = urllib3.PoolManager(
            cert_reqs="CERT_REQUIRED",
            timeout=urllib3.Timeout(connect=5.0, read=5.0),
        ).request(
            "POST",
            self.endpoint + action + "?return_response",
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"},
            body=json.dumps(body, allow_nan=False).encode("utf-8"),
            retries=False, redirect=False,
        )
        if response.status != 200:
            mark(ha="auth_error" if response.status in (401, 403) else "http_error")
            raise ValueError("Authenticated action rejected")
        mark(ha="invalid_response")
        if len(response.data) > 65536:
            raise ValueError("Authenticated action rejected")
        result = json.loads(response.data.decode("utf-8"))["service_response"]
        if not isinstance(result, dict):
            raise ValueError("Invalid authenticated response")
        if action == "claim_actionable_offer":
            if isinstance(result.get("packet"), dict):
                mark(ha="claimed")
        elif result.get("status") == "confirming":
            mark(ha="confirming")
        elif result.get("status") == "delivered":
            mark(ha="delivered")
        else:
            mark(ha="rejected")
        return result

    def claim(self, token):
        result = self.call("claim_actionable_offer", dict(
            offer_id=token, request=self.hi.request_envelope.request.request_id,
            **identity(self.hi),
        ))
        if self.observe and isinstance(result.get("packet"), dict):
            self.observe("linked")
        return result

    def post_ha_event(self, response, response_type, **kwargs):
        attrs = self.hi.attributes_manager.session_attributes
        state = attrs[KEY]
        if state.get("terminal") or state.get("identity") != identity(self.hi):
            raise ValueError("Session is not active")
        state["terminal"] = True  # Mark before any I/O, one attempt only.
        body = dict(offer_id=state["offer_id"], response=response,
                    response_type=response_type, **identity(self.hi))
        if kwargs.get("event_status") is not None:
            body["status"] = kwargs["event_status"]
        person = self.hi.request_envelope.context.system.person
        if person is not None and person.person_id:
            body["person"] = person.person_id
        result = self.call("reply_actionable_offer", body)
        if result.get("status") != "delivered":
            raise ValueError("Reply rejected")
        if response_type != "ResponseNone" and state.get("silent_acknowledgement") is True:
            self.hi.attributes_manager.request_attributes["suppress_ack"] = True
        if self.observe and response_type != "ResponseNone":
            self.observe("answered")
        return "Okay"


def terminal(hi, text="This notification is no longer available."):
    attrs = hi.attributes_manager.session_attributes
    state = attrs.get(KEY)
    packet = state.get("packet") if isinstance(state, dict) else None
    quiet = any(isinstance(p, dict) and p.get("v") == 3
                for p in (packet, attrs.get(spoken_choices.KEY)))
    attrs.clear()
    builder = hi.response_builder
    if utils.is_request_type("SessionEndedRequest")(hi):
        return builder.response
    if not quiet:
        builder.speak(text)
    return (builder.add_directive(choices.clear_directive())
            .set_should_end_session(True).response)


def is_bedtime_resume_offer(packet):
    """Resume means Yes only for the existing bound bedtime-resume question."""
    if not isinstance(packet, dict) or "choices" in packet or "v" in packet:
        return False
    event, text = packet.get("event"), packet.get("text")
    prefix = "Would you like to continue "
    return (isinstance(event, str) and choices.EVENT_RE.fullmatch(event) is not None
            and isinstance(text, str) and text.startswith(prefix)
            and text.endswith("?") and bool(text[len(prefix):-1].strip()))


def resume_choice_title(packet):
    """Recognise only the exact, correlated new bedtime decision prompt."""
    if not isinstance(packet, dict) or "choices" in packet or "v" in packet:
        return None
    event, text = packet.get("event"), packet.get("text")
    prefix, suffix = "Would you like to continue ", ", or choose another book?"
    if (not isinstance(event, str) or not choices.EVENT_RE.fullmatch(event)
            or not isinstance(text, str) or not text.startswith(prefix)
            or not text.endswith(suffix)):
        return None
    title = text[len(prefix):-len(suffix)].strip()
    return title if title else None


def resume_choice_answer(hi, name, packet):
    """Map natural intents only inside the current resume/another decision."""
    title = resume_choice_title(packet)
    if title is None:
        return None
    if name == "ChooseAnotherBook":
        return "AMAZON.NoIntent"
    if name in ("ContinueReading", "AMAZON.ResumeIntent"):
        return "AMAZON.YesIntent"
    if name == "ContinueNamedBook":
        supplied = utils.get_slot_value(hi, "ResumeTitle")
        if (choices.normalize(supplied) == choices.normalize(title)
                or choices.fragment_candidates(supplied, [title]) == {title}):
            return "AMAZON.YesIntent"
    return None


def notification_voice(handle):
    """Apply one voice to the whole turn, even when the handler clears the session."""
    @wraps(handle)
    def wrapped(self, handler_input, *args, **kwargs):
        attrs = handler_input.attributes_manager.session_attributes

        def quiet():
            state = attrs.get(KEY)
            return isinstance(state, dict) and state.get("whisper") is True

        before = quiet()
        result = handle(self, handler_input, *args, **kwargs)
        # Only a delivered answer may suppress the closing line. Keep prompts,
        # errors, session termination and dynamic-entity cleanup intact.
        if (result.should_end_session is True
                and handler_input.attributes_manager.request_attributes.get("suppress_ack") is True):
            result.output_speech = None
        if quiet() or (KEY not in attrs and before):
            for part in (result, result.reprompt):
                speech = getattr(part, "output_speech", None)
                xml = getattr(speech, "ssml", None)
                if (xml and xml.startswith("<speak>") and xml.endswith("</speak>")
                        and xml[7:-8].strip()):
                    speech.ssml = ('<speak><amazon:effect name="whispered">'
                                   + xml[7:-8] + '</amazon:effect></speak>')
        return result
    return wrapped


def voice_settings(acquired, packet):
    """Preserve event IDs. Accept only a complete legacy wrapper, never raw SSML."""
    match = re.fullmatch(
        r"""<amazon:effect name=(["'])whispered\1>(.+)</amazon:effect>""",
        packet["text"].strip(), re.DOTALL,
    )
    if match:
        packet["text"] = match.group(2)
        return True
    if "whisper" in acquired:
        return acquired["whisper"] is True
    return "whisper" in packet["event"].split("_")


def confirmed_turn(hi, client, state, name, ended):
    """Stay in one ASK session. HA holds the candidate and rechecks quiet mode."""
    packet = state["packet"]
    builder = hi.response_builder

    def stop(status):
        client.post_ha_event("ResponseNone", "ResponseNone", event_status=status)
        return terminal(hi, "Okay, stopping.")

    if ended:
        return stop("timeout" if hi.request_envelope.request.reason
                    == SessionEndedReason.EXCEEDED_MAX_REPROMPTS else "session_ended")
    if name in ("AMAZON.CancelIntent", "AMAZON.StopIntent"):
        return stop("cancelled")
    if state.get("confirming") is True:
        if name not in ("AMAZON.YesIntent", "AMAZON.NoIntent"):
            return stop("invalid_answer")
        kind = "ResponseYes" if name == "AMAZON.YesIntent" else "ResponseNo"
        return terminal(hi, client.post_ha_event(kind, kind))

    if "options" in packet:
        option = spoken_choices.selected(hi, packet["options"]) if name == "Select" else None
        value, kind = option["id"] if option else None, "ResponseChoice"
    else:
        value = choices.number_slot(hi) if name == "Number" else None
        if not (isinstance(value, str) and re.fullmatch(r"[0-9]{1,4}(?:\.[0-9])?", value)
                and float(value) > 0):
            value = None
        kind = "ResponseNumeric"
    if value is None:
        if name in ("AMAZON.NoIntent", "AMAZON.YesIntent") or state.get("retried"):
            return stop("invalid_answer")
        state["retried"] = True
        prompt = escape(packet["text"])
        return builder.speak(prompt).ask(prompt).response

    result = client.call("reply_actionable_offer", dict(
        offer_id=state["offer_id"], **identity(hi), status="proposed",
        response_type=kind, response=value,
    ))
    remaining = result.get("expires_in")
    if (result.get("status") != "confirming" or type(result.get("whisper")) is not bool
            or not isinstance(result.get("text"), str) or not result["text"].strip()
            or type(remaining) not in (int, float) or not 0 < remaining <= 90):
        return terminal(hi)
    state.update(confirming=True, whisper=result["whisper"], expires=time.time() + remaining)
    prompt = escape(result["text"])
    return builder.speak(prompt).ask(prompt).add_directive(choices.clear_directive()).response


class RequestHandler(AbstractRequestHandler):
    """First, exhaustive handler: no reachable shared-mailbox legacy paths."""

    def __init__(self, factory):
        self.factory = factory

    def can_handle(self, handler_input):
        return True

    @notification_voice
    def handle(self, handler_input):
        hi = handler_input
        request = hi.request_envelope.request
        attrs = hi.attributes_manager.session_attributes
        is_intent = utils.is_request_type("IntentRequest")(hi)
        name = utils.get_intent_name(hi) if is_intent else None
        if utils.is_request_type("SessionEndedRequest")(hi):
            mark(turn="ended")
        else:
            mark(turn={"OpenOffer": "open", "Number": "number",
                       "AMAZON.FallbackIntent": "fallback"}.get(name, "other"))
        if not isinstance(request.locale, str) or request.locale not in LOCALES:
            mark(result="unsupported_locale")
            return terminal(hi, "This language is not supported by the notification skill.")
        if name == "OpenOffer":
            # Reject a transformed token rather than stripping/normalizing.
            token = utils.get_slot_value(hi, "OfferToken")
            attrs.clear()
            if not isinstance(token, str) or not TOKEN.fullmatch(token) or token == PROBE:
                mark(result="invalid_offer")
                return terminal(hi)
            acquired = self.factory(hi).claim(token)
            packet = acquired["packet"]
            remaining = acquired["expires_in"]
            if (not isinstance(packet, dict) or not isinstance(packet.get("text"), str)
                    or not isinstance(packet.get("event"), str)
                    or type(remaining) not in (int, float) or not 0 < remaining <= 180):
                return terminal(hi)
            attrs[KEY] = dict(offer_id=token, identity=identity(hi), terminal=False,
                              silent_acknowledgement=acquired.get("silent_acknowledgement") is True,
                              whisper=voice_settings(acquired, packet),
                              expires=time.time() + remaining, packet=packet)
            if packet.get("v") == 4:
                if "options" in packet:
                    response = spoken_choices.launch(hi, dict(packet, v=2), attrs[KEY]["expires"])
                    # Only reuse the dynamic entities; v4 owns all follow-up turns.
                    attrs.pop(spoken_choices.KEY, None)
                    return response
                prompt = escape(packet["text"])
                return hi.response_builder.speak(prompt).ask(prompt).add_directive(choices.clear_directive()).response
            if type(packet.get("v")) is int and packet["v"] in (2, 3):
                return spoken_choices.launch(hi, packet, attrs[KEY]["expires"])
            if "v" in packet or "choices" in packet:
                # Existing canonical-title/dynamic-entity implementation,
                # but backed by the exact atomic claim, never the helper.
                proxy = type("Packet", (), {"question_packet": packet})()
                response = choices.launch(hi, proxy)
                if choices.valid_session(attrs.get(choices.SESSION_KEY)):
                    attrs[choices.SESSION_KEY]["expires"] = min(
                        attrs[choices.SESSION_KEY]["expires"], attrs[KEY]["expires"])
                return response
            return (hi.response_builder.speak(escape(packet["text"])).ask("")
                    .add_directive(choices.clear_directive()).response)

        state = attrs.get(KEY)
        if (not isinstance(state, dict) or state.get("terminal") is not False
                or state.get("identity") != identity(hi)
                or not isinstance(state.get("offer_id"), str)
                or not TOKEN.fullmatch(state["offer_id"])
                or type(state.get("expires")) not in (int, float)):
            mark(result="invalid_session")
            return terminal(hi)
        ended = utils.is_request_type("SessionEndedRequest")(hi)
        if state.get("packet", {}).get("v") == 3:
            turn = attrs.get(spoken_choices.KEY)
            if (not isinstance(turn, dict)
                    or spoken_choices.session_packet(turn) != state["packet"]):
                return terminal(hi)
        if state.get("packet", {}).get("v") == 4:
            if time.time() >= state["expires"]:
                mark(result="expired")
                return terminal(hi)
            return confirmed_turn(hi, self.factory(hi), state, name, ended)
        if spoken_choices.KEY in attrs:
            return spoken_choices.handle(hi, self.factory)
        if choices.SESSION_KEY in attrs:
            return choices.ChoicesRequestHandler(
                lambda handler_input, **ignored: self.factory(handler_input)
            ).handle(hi)
        if time.time() >= state["expires"]:
            mark(result="expired")
            return terminal(hi)

        client = self.factory(hi)
        if ended:
            if request.reason == SessionEndedReason.EXCEEDED_MAX_REPROMPTS:
                client.post_ha_event("ResponseNone", "ResponseNone")
            else:
                # Retire silently; ordinary legacy session ends never emitted
                # a response event. Still block any later replay of the claim.
                state["terminal"] = True
                client.call("reply_actionable_offer", dict(
                    offer_id=state["offer_id"], **identity(hi), emit=False,
                    response_type="ResponseNone", response="ResponseNone",
                ))
            attrs.clear()
            return hi.response_builder.response
        decision_title = resume_choice_title(state.get("packet"))
        if decision_title is not None:
            mapped = resume_choice_answer(hi, name, state["packet"])
            if mapped is not None:
                name = mapped
            elif name not in ("AMAZON.CancelIntent", "AMAZON.StopIntent"):
                # Bare Yes/No is ambiguous in an either/or question.
                return (hi.response_builder
                        .speak("Say continue reading, or choose another book.")
                        .ask("Continue reading, or choose another book?").response)
        elif name == "AMAZON.ResumeIntent" and is_bedtime_resume_offer(state.get("packet")):
            name = "AMAZON.YesIntent"
        if name in ("AMAZON.CancelIntent", "AMAZON.StopIntent"):
            # Explicit cancellation is terminal for bedtime, not a No.
            client.post_ha_event("ResponseNone", "ResponseNone", event_status="cancelled")
            return terminal(hi, "Okay, stopping.")
        if name in ("AMAZON.YesIntent", "AMAZON.NoIntent"):
            kind = "ResponseYes" if name == "AMAZON.YesIntent" else "ResponseNo"
            speech = client.post_ha_event(kind, kind)
        elif name == "Number":
            number = choices.number_slot(hi)
            if number is None:
                return terminal(hi, "I couldn't understand that number.")
            speech = client.post_ha_event(number, "ResponseNumeric")
        elif name == "Duration":
            value = utils.get_slot_value(hi, "Durations")
            duration = isodate.parse_duration(value).total_seconds()
            speech = client.post_ha_event(duration, "ResponseDuration")
        elif name == "Select":
            slot = utils.get_slot(hi, "Selections")
            selection = None
            for resolved in (getattr(slot.resolutions, "resolutions_per_authority", None) or []) if slot else []:
                if resolved.status and resolved.status.code == StatusCode.ER_SUCCESS_MATCH:
                    for value in resolved.values or []:
                        if value.value and value.value.name:
                            selection = value.value.name
                            break
                    if selection:
                        break
            if not selection:
                return (hi.response_builder.speak("Please say a valid selection.")
                        .ask("Please say a valid selection.").response)
            client.post_ha_event(selection, "ResponseSelect")
            speech = f"Selected {escape(selection)}."
        elif name == "Date":
            return hi.response_builder.speak("Please try a different answer.").ask("").response
        else:
            return (hi.response_builder.speak("Please answer the current question.")
                    .ask("Please answer the current question.").response)
        attrs.clear()
        return hi.response_builder.speak(speech).set_should_end_session(True).response


class ExceptionHandler(AbstractExceptionHandler):
    """Intercept even localization/parse failures; no legacy exception fallback."""

    def can_handle(self, handler_input, exception):
        return True

    @notification_voice
    def handle(self, handler_input, exception):
        # Never log raw exceptions, request bodies, IDs, credentials or URLs.
        mark(result="handler_error")
        return terminal(handler_input, "I couldn't process this notification.")
