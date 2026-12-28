"""Generic v2 choices and v3 quiet dialogue over the same Selections slot."""

import math
import re
import time
from xml.sax.saxutils import escape

import ask_sdk_core.utils as utils
from ask_sdk_model import SessionEndedReason, SimpleSlotValue
from ask_sdk_model.dialog import DynamicEntitiesDirective
from ask_sdk_model.er.dynamic import EntityListItem, EntityValueAndSynonyms, UpdateBehavior

import choices_v1 as choices
from spoken_choice_contract import ChoiceError, make_packet, spoken, polarity

KEY = "_alexa_actions_spoken_choices_v2"

def story_reprompt(packet):
    policy = packet.get("dialogue")
    return escape(policy["reprompt"]) if policy else None


def dialogue_input(hi):
    """Keep both ASK representations together, including on a refusal."""
    if not utils.is_intent_name("Select")(hi):
        return "", []
    slot = utils.get_slot(hi, "Selections")
    if slot is None:
        return "", []
    nested = slot.slot_value
    if nested is not None and not isinstance(nested, SimpleSlotValue):
        return "", None
    parts = [slot, nested] if nested is not None else [slot]
    words = {spoken(part.value).replace(", ", " ") for part in parts if part.value is not None}
    if len(words) > 1:
        return "", None
    return words.pop() if words else "", [n for part in parts for n in choices.dynamic_names(part)]


def dialogue_selection(hi, packet, state, text, names):
    """Resolve only the current question's policy; no story IDs or branch targets."""
    policy, options = packet["dialogue"], packet["options"]
    if names is None:
        return None
    intent = polarity(text)
    if utils.is_intent_name("AMAZON.YesIntent")(hi):
        intent = "yes"
    elif utils.is_intent_name("AMAZON.NoIntent")(hi):
        intent = "no"
    if intent:
        if policy["retry_only"] and not state["invalid"] and intent != "unsure":
            return None
        choice = next((o for o in options if o["id"] == policy[intent]), None)
        if choice and any(spoken(n) != spoken(choice["label"]) for n in names):
            return None
        return choice
    if text:
        return resolve(text, names, options, dialogue=True)
    return None


def valid(packet):
    try:
        return (isinstance(packet, dict) and type(packet.get("v")) is int
                and packet["v"] in (2, 3)
                and make_packet(packet["text"], packet["event"], packet["options"],
                                read_options=packet.get("read_options", True),
                                dialogue=packet.get("dialogue")) == packet)
    except (ChoiceError, KeyError, TypeError):
        return False


def launch(hi, packet, expires):
    hi.attributes_manager.session_attributes[KEY] = {"terminal": True}
    if not valid(packet):
        if packet.get("v") != 3:
            hi.response_builder.speak("I couldn't load those choices.")
        return (hi.response_builder.add_directive(choices.clear_directive())
                .set_should_end_session(True).response)
    state = dict(packet, invalid=0, terminal=False,
                 expires=min(expires, time.time() + 90))
    hi.attributes_manager.session_attributes[KEY] = state
    directive = DynamicEntitiesDirective(
        update_behavior=UpdateBehavior.REPLACE,
        types=[EntityListItem(name="Selections", values=[
            choices.Entity(id=o["id"], name=EntityValueAndSynonyms(
                value=o["label"], synonyms=o.get("synonyms") or None))
            for o in packet["options"]
        ])])
    labels = choices.speak_list([o["label"] for o in packet["options"]])
    question = escape(packet["text"])
    if packet.get("read_options", True):
        question += " " + labels + "."
    return (hi.response_builder.speak(question)
            .ask(story_reprompt(packet) or "Which would you like? " + labels + "?")
            .add_directive(directive).response)


UNCERTAIN = re.compile(
    r"\b(?:no|not|never|neither|either|both|none|maybe|perhaps|unsure|instead|except|"
    r"without|anything but|or|but|dont|cant|wont|cannot|\w+n't)\b"
)
PREFIXES = (
    "please", "i want", "i'd like", "i would like", "i choose", "i'd prefer",
    "i prefer", "i'll have", "i'll take", "let's go with", "can we have",
    "can i have", "i want her to", "i want him to", "i want them to",
    "she should", "he should", "they should", "let her", "let him", "let them",
)


def intent_options(options):
    """Only an explicit, paired opt-in permits bare yes/no answers."""
    return len(options) == 2 and {o["id"] for o in options} == {
        "accept_yes_intent", "accept_no_intent"}


def resolve(raw, dynamic, options, *, dialogue=False):
    """Require a whole phrase; a guessed dynamic match can't override speech."""
    phrases = [(spoken(p).replace(", ", " ") if dialogue else spoken(p), o["id"]) for o in options
               for p in [o["label"], *o.get("synonyms", [])]]
    labels = {spoken(o["label"]): o["id"] for o in options}
    if len(labels) != len(options):
        return None
    evidence = {labels.get(spoken(name)) for name in dynamic}
    if None in evidence or (len(evidence) > 1 and dialogue):
        return None
    text = spoken(raw)
    if dialogue or intent_options(options) or any(o["id"] == "accept_polite_refusal" for o in options):
        text = text.replace(", ", " ")
    if text:
        if UNCERTAIN.search(text):
            # Match the whole declared refusal, never invert a negated choice.
            if dialogue:
                return None
            allowed = set()
            if intent_options(options) and text in {
                    "not sure", "i'm not sure", "i don't know", "i dont know", "no i don't"}:
                allowed.add("accept_no_intent")
            if text in {"no thank you", "no thanks"}:
                allowed.add("accept_polite_refusal")
            exact = {key for phrase, key in phrases if phrase == text}
            if not exact or not exact <= allowed or len(exact | evidence) != 1:
                return None
            return next(o for o in options if o["id"] in exact)
        forms = {text}
        for suffix in (" please", " thanks", " thank you"):
            if text.endswith(suffix):
                forms.add(text[:-len(suffix)].rstrip(","))
        forms.update(value[len(prefix)+1:] for value in tuple(forms)
                     for prefix in PREFIXES if value.startswith(prefix + " "))
        hits = {key for phrase, key in phrases if phrase in forms}
        if len(hits) != 1:
            return None
        # Alexa can suggest several options when their phrases overlap. Only
        # the exact spoken phrase can break that tie, never a partial match.
        if len(evidence) > 1 and hits <= evidence and any(p == text for p, _ in phrases):
            return next(o for o in options if o["id"] in hits)
        evidence.update(hits)
    elif raw is not None:
        return None
    if len(evidence) == 1:
        return next(o for o in options if o["id"] in evidence)
    return None


def resolve_slot(slot, options):
    """Read both ASK single-value formats; don't combine contradictory suggestions."""
    nested = getattr(slot, "slot_value", None)
    if nested is None:
        return resolve(slot.value, choices.dynamic_names(slot), options)
    if not isinstance(nested, SimpleSlotValue):
        return None
    if (slot.value is not None and nested.value is not None
            and spoken(slot.value) != spoken(nested.value)):
        return None
    raw = slot.value if slot.value is not None else nested.value
    outer, inner = choices.dynamic_names(slot), choices.dynamic_names(nested)
    result = resolve(raw, outer or inner, options)
    if outer and inner and resolve(raw, inner, options) != result:
        return None
    return result


def selected(hi, options):
    """No fuzzy/title-fragment matching, static resolution or guessing."""
    if intent_options(options):
        for intent, key in (("AMAZON.YesIntent", "accept_yes_intent"),
                            ("AMAZON.NoIntent", "accept_no_intent")):
            if utils.is_intent_name(intent)(hi):
                return next(o for o in options if o["id"] == key)
    if utils.is_intent_name("Select")(hi):
        slot = utils.get_slot(hi, "Selections")
        if slot is None:
            return None
        return resolve_slot(slot, options)
    label = choices.ordinal_title(hi, [o["label"] for o in options])
    return next((o for o in options if o["label"] == label), None)


def session_packet(state):
    return {k: state[k] for k in ("v", "text", "event", "options", "read_options", "dialogue")
            if k in state}


def finish(hi, factory, state, status, option=None, ended=False):
    already = state.get("terminal") is True
    state["terminal"] = True
    packet = session_packet(state)
    if not already and valid(packet):
        try:
            factory(hi).post_ha_event(
                option["id"] if option else "ResponseNone",
                "ResponseChoice" if option else "ResponseNone", event_status=status)
            speech = "Selected " + escape(option["label"]) + "." if option else "Okay, stopping this question."
        except Exception:
            speech = "I couldn't send that response."
        if not ended and not story_reprompt(packet):
            hi.response_builder.speak(speech)
    if ended:
        return hi.response_builder.response
    return (hi.response_builder.add_directive(choices.clear_directive())
            .set_should_end_session(True).response)


def handle(hi, factory):
    state = hi.attributes_manager.session_attributes.get(KEY)
    ended = utils.is_request_type("SessionEndedRequest")(hi)
    if not isinstance(state, dict):
        state = {"terminal": True}
    packet = session_packet(state)
    if (not valid(packet) or state.get("terminal") is not False
            or type(state.get("invalid")) is not int or not 0 <= state["invalid"] < 2
            or type(state.get("expires")) not in (int, float)
            or not math.isfinite(state["expires"])):
        return finish(hi, factory, state, "invalid_session", ended=ended)
    if ended:
        status = ("timeout" if hi.request_envelope.request.reason
                  == SessionEndedReason.EXCEEDED_MAX_REPROMPTS else "session_ended")
        return finish(hi, factory, state, status, ended=True)
    if time.time() >= state["expires"]:
        return finish(hi, factory, state, "expired")
    if any(utils.is_intent_name(n)(hi) for n in ("AMAZON.CancelIntent", "AMAZON.StopIntent")):
        return finish(hi, factory, state, "cancelled")
    if "dialogue" in packet:
        words, names = dialogue_input(hi)
        option = dialogue_selection(hi, packet, state, words, names)
        if option and state.get("refused") and option["id"] == packet["dialogue"]["yes"]:
            return finish(hi, factory, state, "invalid_answer")
    else:
        option = selected(hi, packet["options"])
    if option is not None:
        return finish(hi, factory, state, "selected", option)
    state["invalid"] += 1
    if state["invalid"] >= 2:
        return finish(hi, factory, state, "invalid_answer")
    prompt = story_reprompt(packet)
    if prompt:
        if packet["dialogue"]["retry_only"]:
            state["refused"] = (names is None or utils.is_intent_name("AMAZON.NoIntent")(hi)
                                or polarity(words) == "no"
                                or (polarity(words) != "unsure" and bool(UNCERTAIN.search(words))))
        # Listen once more without scheduling a second spoken clarification.
        return hi.response_builder.speak(prompt).set_should_end_session(False).response
    labels = choices.speak_list([o["label"] for o in state["options"]])
    clarification = "Which would you like? " + labels + "?"
    return hi.response_builder.speak(clarification).ask(clarification).response
