"""Book choices v1; per-request transport, per-session correlation."""

import math
import re
import time
import unicodedata
from xml.sax.saxutils import escape

import ask_sdk_core.utils as ask_utils
from ask_sdk_core.dispatch_components import AbstractRequestHandler, AbstractExceptionHandler
from ask_sdk_model.dialog import DynamicEntitiesDirective
from ask_sdk_model import SessionEndedReason, SimpleSlotValue
from ask_sdk_model.er.dynamic import (
    Entity, EntityListItem, EntityValueAndSynonyms, UpdateBehavior,
)
from ask_sdk_model.slu.entityresolution import StatusCode
from skill_diagnostics import mark

SESSION_KEY = "_alexa_actions_choices_v1"
EVENT_RE = re.compile(r"cb[0-9a-f]{16}\Z")
MAX_INVALID = 2  # One reprompt, then correlated terminal ResponseNone.
SESSION_SECONDS = 90
MAX_SYNONYMS = 20
# Unicode whole words; retain an internal apostrophe, but split hyphens.
WORD_RE = re.compile(r"[^\W_]+(?:'[^\W_]+)*", re.UNICODE)
# Conservative title boilerplate, function words and generic dialogue terms.
COMMON_WORDS = frozenset("""
    a an the and or of to in on at by for from with without into out as is it its
    this that these those my your our their his her s
    book books audiobook audiobooks audio story stories tale tales novel novels
    chapter chapters volume volumes part parts edition editions collection series
    full cast unabridged abridged complete harry potter
    one two three four five six seven eight nine ten first second third fourth
    fifth sixth seventh eighth ninth tenth last next previous half
    yes no none please read play start continue resume choose select stop cancel
    another other new old big little great good best adventure adventures
""".split())


def normalize(value):
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value)
                    .replace("’", "'").replace("‘", "'").casefold().split())


def valid_offer(packet):
    if not isinstance(packet, dict) or type(packet.get("v")) is not int or packet["v"] != 1:
        return False
    choices = packet.get("choices")
    if not isinstance(choices, list) or not 1 <= len(choices) <= 5:
        return False
    if not isinstance(packet.get("event"), str) or not EVENT_RE.fullmatch(packet["event"]):
        return False
    if any(not isinstance(label, str) or not normalize(label) or len(label) > 255
           or any(ord(char) < 32 for char in label) for label in choices):
        return False
    return len({normalize(label) for label in choices}) == len(choices)


def clear_directive():
    return DynamicEntitiesDirective(update_behavior=UpdateBehavior.CLEAR)


def words(value):
    if not isinstance(value, str) or len(value) > 255:
        return ()
    return tuple(WORD_RE.findall(normalize(value)))


def meaningful(fragment):
    return any(len(word.replace("'", "")) >= 4
               and word.replace("'", "").isalpha()
               and word not in COMMON_WORDS for word in fragment)


def fragment_candidates(value, choices):
    """Entire input must be a meaningful contiguous whole-word title fragment."""
    fragment = words(value)
    if not fragment or not meaningful(fragment):
        return set()
    size = len(fragment)
    candidates = set()
    for label in choices:
        title = words(label)
        if any(title[index:index + size] == fragment
               for index in range(len(title) - size + 1)):
            candidates.add(label)
    return candidates


def safe_synonyms(label, choices):
    """Only unique offer-local fragments; no collision with any canonical name."""
    title = words(label)
    canonical = {normalize(value) for value in choices}
    synonyms = []
    # Single keywords first, then successively longer contiguous fragments.
    for size in range(1, len(title) + 1):
        for index in range(len(title) - size + 1):
            fragment = title[index:index + size]
            if fragment[0] in COMMON_WORDS or fragment[-1] in COMMON_WORDS:
                continue
            alias = " ".join(fragment)
            if (alias in canonical or alias in synonyms
                    or fragment_candidates(alias, choices) != {label}):
                continue
            synonyms.append(alias)
            if len(synonyms) == MAX_SYNONYMS:
                return synonyms
    return synonyms


def offer_directive(choices):
    return DynamicEntitiesDirective(
        update_behavior=UpdateBehavior.REPLACE,
        types=[EntityListItem(name="Selections", values=[
            Entity(id=str(index), name=EntityValueAndSynonyms(
                value=label, synonyms=safe_synonyms(label, choices) or None))
            for index, label in enumerate(choices)
        ])],
    )


def session_state(handler_input):
    return handler_input.attributes_manager.session_attributes.get(SESSION_KEY)


def valid_session(state):
    return (valid_offer(state) and type(state.get("invalid")) is int
            and 0 <= state["invalid"] <= MAX_INVALID
            and type(state.get("terminal")) is bool
            and type(state.get("expires")) in (int, float))


def speak_list(choices):
    labels = [escape(label) for label in choices]
    return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + ", or " + labels[-1]


def launch(handler_input, client):
    """Return None only for a legacy packet; never put a v1 packet in Borg."""
    packet = client.question_packet
    attrs = handler_input.attributes_manager.session_attributes
    attrs.pop(SESSION_KEY, None)
    if "v" not in packet and "choices" not in packet:
        return None
    # Keep a terminal marker even for malformed v1 data: no legacy fallthrough.
    attrs[SESSION_KEY] = {"terminal": True}
    if not valid_offer(packet):
        return (handler_input.response_builder
                .speak("I couldn't load those book choices.")
                .add_directive(clear_directive()).set_should_end_session(True).response)
    state = {
        "v": 1, "event": packet["event"], "choices": list(packet["choices"]),
        "invalid": 0, "terminal": False, "expires": time.time() + SESSION_SECONDS,
    }
    attrs[SESSION_KEY] = state
    return (handler_input.response_builder
            .speak("Which book? " + speak_list(state["choices"]) + "?")
            .ask("Please say one of the offered book titles.")
            .add_directive(offer_directive(state["choices"])).response)


def dynamic_names(slot):
    """Preserve the existing trusted dynamic-authority/status filter."""
    names = []
    resolutions = getattr(slot.resolutions, "resolutions_per_authority", None) or []
    for resolution in resolutions:
        authority = resolution.authority or ""
        if not (authority == "amzn1.er-authority.echo-sdk.dynamic"
                or authority.startswith("amzn1.er-authority.echo-sdk.dynamic.")):
            continue  # Legacy static streaming resolutions are NOT this offer.
        if not resolution.status or resolution.status.code != StatusCode.ER_SUCCESS_MATCH:
            continue
        for result in resolution.values or []:
            name = getattr(result.value, "name", None)
            names.append(name)
    return names


def selected_title(handler_input, choices):
    """Exact evidence first; only with no exact match use safe offer fragments."""
    slot = ask_utils.get_slot(handler_input, "Selections")
    if slot is None:
        return None
    offered = {normalize(label): label for label in choices}
    if len(offered) != len(choices):
        return None
    values = [slot.value] + dynamic_names(slot)
    candidates = {offered[normalize(value)] for value in values
                  if normalize(value) in offered}
    # Preserve exact raw/dynamic priority and existing exact-conflict rejection.
    if candidates:
        if len(candidates) != 1:
            return None
        for value in values:
            if normalize(value) in offered:
                continue  # An exact name may overlap a longer offered title.
            matches = fragment_candidates(value, choices)
            if matches and matches.isdisjoint(candidates):
                return None  # Never override contradictory meaningful evidence.
        return next(iter(candidates))
    for value in values:
        matches = fragment_candidates(value, choices)
        if len(matches) > 1:
            return None  # An ambiguous fragment cannot be rescued by another.
        candidates.update(matches)
    return next(iter(candidates)) if len(candidates) == 1 else None


def number_slot(handler_input):
    """Read one unambiguous ASK number, preserving its original string."""
    slot = ask_utils.get_slot(handler_input, "Numbers")
    value = getattr(slot, "value", None)
    nested = getattr(slot, "slot_value", None)
    if nested is not None:
        if not isinstance(nested, SimpleSlotValue):
            mark(number="unsupported")
            return None
        if value is not None and nested.value is not None and value != nested.value:
            mark(number="conflict")
            return None
        if value is None:
            value = nested.value
            source = "nested"
        else:
            source = "both" if nested.value is not None else "legacy"
    else:
        source = "legacy"
    if value is None:
        mark(number="missing")
        return None
    if (not isinstance(value, str) or not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value)
            or not math.isfinite(float(value))):
        mark(number="invalid")
        return None
    mark(number=source)
    return value


def ordinal_title(handler_input, offered):
    """Use only an explicit in-range ordinal/number in this immutable offer."""
    if ask_utils.is_intent_name("AMAZON.SelectIntent")(handler_input):
        if (ask_utils.get_slot_value(handler_input, "PositionRelation")
                or ask_utils.get_slot_value(handler_input, "Anaphor")):
            return None
        value = ask_utils.get_slot_value(handler_input, "ListPosition")
    elif ask_utils.is_intent_name("Number")(handler_input):
        value = number_slot(handler_input)
    else:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]?", value):
        return None
    index = int(value) - 1
    return offered[index] if 0 <= index < len(offered) else None


def finish(handler_input, factory, state, status, title=None, session_ended=False):
    """Mark terminal before POST; one attempt only, no helper GET or warm state."""
    builder = handler_input.response_builder
    already_terminal = state.get("terminal") is True
    state["terminal"] = True
    # No v1 correlation is available for malformed session attributes: never guess.
    if not already_terminal and valid_offer(state):
        try:
            client = factory(handler_input, isolated=True, event_id=state["event"])
            client.post_ha_event(
                title if title is not None else "ResponseNone",
                "ResponseSelect" if title is not None else "ResponseNone",
                event_status=status,
            )
            delivered = True  # The client raises on rejection.
        except Exception:
            delivered = False  # No exception text, URL, token or response-body logging.
        if not session_ended:
            if not delivered:
                builder.speak("I couldn't send that response.")
            elif title is not None:
                builder.speak("Selected " + escape(title) + ".")
            else:
                builder.speak("Okay, stopping this book question.")
    if session_ended:
        return builder.response  # SessionEndedRequest must not speak or direct.
    return builder.add_directive(clear_directive()).set_should_end_session(True).response


class ChoicesRequestHandler(AbstractRequestHandler):
    def __init__(self, factory):
        self.factory = factory  # Class only, never a client or request.

    def can_handle(self, handler_input):
        return (not ask_utils.is_request_type("LaunchRequest")(handler_input)
                and SESSION_KEY in handler_input.attributes_manager.session_attributes)

    def handle(self, handler_input):
        state = session_state(handler_input)
        if not isinstance(state, dict):
            state = {"terminal": True}
            handler_input.attributes_manager.session_attributes[SESSION_KEY] = state
        ended = ask_utils.is_request_type("SessionEndedRequest")(handler_input)
        if not valid_session(state) or state["terminal"]:
            return finish(handler_input, self.factory, state, "invalid_session",
                          session_ended=ended)
        if ended:
            reason = handler_input.request_envelope.request.reason
            status = ("timeout" if reason == SessionEndedReason.EXCEEDED_MAX_REPROMPTS
                      else "session_ended")
            return finish(handler_input, self.factory, state, status, session_ended=True)
        if time.time() > state["expires"]:
            return finish(handler_input, self.factory, state, "expired")
        if (ask_utils.is_intent_name("AMAZON.CancelIntent")(handler_input)
                or ask_utils.is_intent_name("AMAZON.StopIntent")(handler_input)):
            return finish(handler_input, self.factory, state, "cancelled")
        if ask_utils.is_intent_name("Select")(handler_input):
            title = selected_title(handler_input, state["choices"])
            if title is not None:
                return finish(handler_input, self.factory, state, "selected", title=title)
        title = ordinal_title(handler_input, state["choices"])
        if title is not None:
            return finish(handler_input, self.factory, state, "selected", title=title)
        state["invalid"] += 1
        if state["invalid"] >= MAX_INVALID:
            return finish(handler_input, self.factory, state, "invalid_answer")
        return (handler_input.response_builder
                .speak("Please say one of these titles: " + speak_list(state["choices"]) + ".")
                .ask("Please say an offered book title.").response)


class ChoicesExceptionHandler(AbstractExceptionHandler):
    def __init__(self, factory):
        self.factory = factory

    def can_handle(self, handler_input, exception):
        return (SESSION_KEY in handler_input.attributes_manager.session_attributes
                or handler_input.attributes_manager.request_attributes.get("_isolated_launch"))

    def handle(self, handler_input, exception):
        state = session_state(handler_input)
        if not isinstance(state, dict):
            state = {"terminal": True}
            handler_input.attributes_manager.session_attributes[SESSION_KEY] = state
        if not valid_session(state):
            state["terminal"] = True
        return finish(handler_input, self.factory, state, "error",
                      session_ended=ask_utils.is_request_type("SessionEndedRequest")(handler_input))
