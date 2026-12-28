"""Version-2 generic options: bounded labels, caller-owned IDs, no actions."""

import json
import re
import unicodedata

EVENT = re.compile(r"cb[0-9a-f]{16}\Z")
OPTION_ID = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
ORDINAL_LABEL = re.compile(
    r"(?:(?:option|number|the)\s+)?"
    r"(?:one|two|three|four|five|first|second|third|fourth|fifth|"
    r"[0-9]+(?:st|nd|rd|th)?)(?:\s+one)?\Z"
)
TERMINAL = frozenset({
    "cancelled", "timeout", "expired", "error", "invalid_answer",
    "invalid_session", "session_ended",
})


class ChoiceError(ValueError):
    """Only fixed safe messages, never user content."""


def normalize(value):
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value)
                    .replace("’", "'").replace("‘", "'").casefold().split())


def plain(value, maximum):
    return (isinstance(value, str) and bool(normalize(value)) and len(value) <= maximum
            and not any(ord(c) < 32 or c in "<>" for c in value))


def spoken(value):
    return normalize(value).strip(" .!?,")


def validate_options(options):
    if not isinstance(options, list) or not 1 <= len(options) <= 5:
        raise ChoiceError("Supply one to five options")
    ids, labels, copied = set(), set(), []
    for option in options:
        if not isinstance(option, dict) or set(option) - {"synonyms"} != {"id", "label"}:
            raise ChoiceError("Supply id, label and optional synonyms")
        key, label = option["id"], option["label"]
        if not isinstance(key, str) or not OPTION_ID.fullmatch(key):
            raise ChoiceError("Invalid option ID")
        if (not plain(label, 255) or normalize(label) in {"stop", "cancel", "yes", "no"}
                or ORDINAL_LABEL.fullmatch(normalize(label))):
            raise ChoiceError("Invalid or reserved option label")
        aliases = option.get("synonyms", [])
        if not isinstance(aliases, list) or len(aliases) > 20:
            raise ChoiceError("Supply at most twenty synonyms per option")
        if key in ids:
            raise ChoiceError("Option IDs and normalized labels must be unique")
        ids.add(key)
        if normalize(label) in labels:
            raise ChoiceError("Duplicate label")
        labels.add(normalize(label))
        for phrase in aliases:
            word = spoken(phrase)
            if (not plain(phrase, 255) or not word or normalize(phrase) in labels
                    or word in {"stop", "cancel", "yes", "no", "both", "neither", "either"}
                    or ORDINAL_LABEL.fullmatch(word)):
                raise ChoiceError("Invalid, reserved or duplicate spoken phrase")
            labels.add(normalize(phrase))
        copied.append({"id": key, "label": label})
        if "synonyms" in option:
            copied[-1]["synonyms"] = list(aliases)
    if any(o.get("synonyms") for o in copied):
        phrases = [spoken(p) for o in copied for p in [o["label"], *o.get("synonyms", [])]]
        if len(set(phrases)) != len(phrases):
            raise ChoiceError("Ambiguous spoken phrase")
    return copied


def make_packet(text, event_id, options, *, read_options=True, dialogue=None):
    if not plain(text, 4096) or not isinstance(event_id, str) or not EVENT.fullmatch(event_id):
        raise ChoiceError("Invalid spoken choice question")
    packet = {"v": 2, "text": text, "event": event_id,
              "options": validate_options(options)}
    if type(read_options) is not bool:
        raise ChoiceError("read_options must be a boolean")
    if not read_options:
        packet["read_options"] = False
    if dialogue is not None:
        if (read_options or not isinstance(dialogue, dict)
                or set(dialogue) != {"reprompt", "yes", "no", "unsure", "retry_only"}
                or not plain(dialogue["reprompt"], 400)
                or type(dialogue["retry_only"]) is not bool):
            raise ChoiceError("Invalid dialogue settings")
        ids = {o["id"] for o in packet["options"]}
        for key in ("yes", "no", "unsure"):
            value = dialogue[key]
            if value is not None and (not isinstance(value, str) or value not in ids):
                raise ChoiceError("Unknown answer mapping")
        if dialogue["yes"] and dialogue["yes"] == dialogue["no"]:
            raise ChoiceError("Conflicting binary answers")
        seen = set()
        for opt in packet["options"]:
            for phrase in [opt["label"], *opt.get("synonyms", [])]:
                word = spoken(phrase).replace(", ", " ")
                intent = polarity(word)
                if (not word or word in seen or word in {"cancel", "stop", "both", "either", "neither"}
                        or ORDINAL_LABEL.fullmatch(word)
                        or (intent and dialogue[intent] != opt["id"])):
                    raise ChoiceError("Ambiguous dialogue phrase")
                seen.add(word)
        packet.update(v=3, dialogue=dict(dialogue))
    if len(json.dumps(packet, ensure_ascii=False, allow_nan=False).encode()) > 16384:
        raise ChoiceError("Choice packet exceeds transport bound")
    return packet


def polarity(word):
    if word in {"yes", "yeah", "yep", "yes please", "yeah please", "yep please"}:
        return "yes"
    if word in {"no", "nope", "no thanks", "no thank you"}:
        return "no"
    if word in {"not sure", "i'm not sure", "i don't know", "i dont know", "no i don't",
                "maybe", "perhaps", "unsure", "i am not sure", "i'm unsure"}:
        return "unsure"
    return None


def match_event(data, event_id, offer_id, options):
    """Never return an option ID on any non-answer outcome."""
    if (not isinstance(data, dict) or data.get("event_id") != event_id
            or data.get("offer_id") != offer_id):
        return None
    kind, value, status = (data.get(k) for k in
                           ("event_response_type", "event_response", "event_status"))
    if kind == "ResponseChoice" and status == "selected":
        matches = [o for o in options if o["id"] == value]
        if len(matches) == 1:
            return {"status": "answered", "event_id": event_id,
                    "option_id": value, "option_label": matches[0]["label"],
                    "event_response_type": kind}
    if kind == "ResponseNone" and value == "ResponseNone" and status in TERMINAL:
        if status in {"timeout", "expired"}:
            result = "timeout"
        elif status == "invalid_answer":
            result = "invalid_answer"
        elif status == "error":
            result = "error"
        else:
            result = "cancelled"
        return {"status": result, "reason": status, "event_id": event_id}
    return None
