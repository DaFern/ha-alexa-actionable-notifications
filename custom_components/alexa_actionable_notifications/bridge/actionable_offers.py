"""Bounded in-memory offers. All mutations are synchronous on HA's event loop."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
import asyncio
from contextlib import asynccontextmanager
import json
import math
import re
import secrets
import time

from .spoken_choice_contract import ChoiceError, make_packet as choice_packet, normalize, plain

ID_PATTERN = re.compile(r"[1-9][0-9]{31}\Z")
CB_PATTERN = re.compile(r"cb[0-9a-f]{16}\Z")
PROBE_ID = "12345678901234567890123456789012"
PRIVATE_PUBLISHED = "alexa_actionable_notifications_offer_published"
CONF_INVOCATION = "skill_invocation_name"
STORE = "alexa_actionable_notifications_offers"
MAX_BYTES = 16384
MAX_ENTRIES = 128
ECHO_COOLDOWN = 5.0


class OfferError(Exception):
    """Messages are fixed, never tokens, prompts, URLs or credentials."""


class EchoBusy(OfferError):
    """Another dispatch already owns this speaker."""


def bounded_string(value, maximum=1024):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= maximum


def invocation_name(value):
    # One global invocation name, not any per-device configuration.
    if (not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9 ]{1,59}", value)
            or "  " in value or value.endswith(" ")):
        raise OfferError("Configure the invocation name from your Alexa interaction model")
    return value


def make_packet(text, event_id, choices=None, *, options=None, read_options=True, dialogue=None):
    if options is not None:
        if choices is not None:
            raise OfferError("Do not combine legacy choices and generic options")
        try:
            return choice_packet(text, event_id, options, read_options=read_options, dialogue=dialogue)
        except ChoiceError as err:
            raise OfferError(str(err)) from None
    if not bounded_string(text, 4096) or not bounded_string(event_id, 255):
        raise OfferError("Invalid notification fields")
    packet = {"text": text, "event": event_id}
    if choices is not None:
        if not CB_PATTERN.fullmatch(event_id):
            raise OfferError("Invalid v1 question correlation ID")
        if (not isinstance(choices, list) or not 1 <= len(choices) <= 5
                or any(not bounded_string(label, 255) or any(ord(c) < 32 for c in label)
                       for label in choices)):
            raise OfferError("Invalid choices")
        if len({normalize(label) for label in choices}) != len(choices):
            raise OfferError("Ambiguous choices")
        packet.update(v=1, choices=list(choices))
    if len(json.dumps(packet, ensure_ascii=False, allow_nan=False).encode()) > MAX_BYTES:
        raise OfferError("Notification exceeds bounded transport size")
    return packet


@dataclass
class Confirmation:
    """Local-only continuation. Never send callbacks or HA entity IDs to Alexa."""
    prompt: str
    quiet: Callable[[], bool]
    restart_timer: Callable[[], None]
    deliver: Callable[[dict], None]


@dataclass
class Offer:
    entry_id: str
    target: str
    packet: dict
    expires: float
    whisper: bool = False
    silent_acknowledgement: bool = False
    phase: str = "pending"
    binding: tuple | None = None
    owner: str | None = None
    confirmation: Confirmation | None = None
    proposal: dict | None = None
    turn_seconds: float = 0
    on_reply: Callable[[dict], None] | None = None


class OfferRegistry:
    def __init__(self, *, clock=time.monotonic, random_below=secrets.randbelow,
                 capacity=MAX_ENTRIES):
        self.clock, self.random_below = clock, random_below
        self.capacity = capacity
        self.offers = {}
        self.cooldowns = {}
        self.dispatches = {}
        self.closed = False

    def _purge(self):
        now = self.clock()
        self.offers = {key: offer for key, offer in self.offers.items() if now < offer.expires}
        self.cooldowns = {key: end for key, end in self.cooldowns.items() if now < end}
        return now

    def _check_capacity(self, target):
        # Reserve room for a deadline even if completion immediately removes the offer.
        targets = self.cooldowns.keys() | self.dispatches.keys()
        targets.update(offer.target for offer in self.offers.values())
        if target not in targets and len(targets) >= self.capacity:
            raise OfferError("Notification capacity reached")

    @asynccontextmanager
    async def dispatch(self, entry_id, target, *, cancelled=None, speech=False):
        """Reserve one outbound slot per Echo. Never wait on the reply path."""
        if self.closed:
            raise OfferError("Notification transport is stopping")
        self._purge()
        self._check_capacity(target)
        if target in self.dispatches or (speech and any(
                o.target == target and o.phase in ("pending", "claimed") for o in self.offers.values())):
            raise EchoBusy("Echo is busy")
        stop = asyncio.get_running_loop().create_future()
        self.dispatches[target] = (entry_id, stop)
        try:
            signals = [stop] if cancelled is None else [stop, cancelled]
            while True:
                if any(signal.done() for signal in signals):
                    raise OfferError("Dispatch cancelled")
                remaining = self.cooldowns.get(target, 0) - self.clock()
                if remaining <= 0:
                    break
                await asyncio.wait(signals, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            yield
        finally:
            self.dispatches.pop(target)
            stop.cancel()

    def protect(self, target):
        if not self.closed:
            self.cooldowns[target] = self.clock() + ECHO_COOLDOWN

    def _finish(self, offer):
        # HA may resume listeners before the skill even returns its terminal speech.
        offer.phase = "completed"
        self.protect(offer.target)

    def publish(self, entry_id, target, text, event_id, choices=None, ttl=90, *,
                options=None, read_options=True, dialogue=None, whisper=False, confirmation=None,
                on_reply=None, silent_acknowledgement=False):
        if self.closed:
            raise OfferError("Notification transport is stopping")
        if type(whisper) is not bool:
            raise OfferError("Whisper must be a boolean")
        if type(silent_acknowledgement) is not bool:
            raise OfferError("Silent acknowledgement must be a boolean")
        packet = make_packet(text, event_id, choices, options=options,
                             read_options=read_options, dialogue=dialogue)
        if confirmation is not None:
            if (choices is not None or dialogue is not None or not plain(text, 1000)
                    or not plain(confirmation.prompt, 1000)
                    or confirmation.prompt.count("{answer}") != 1):
                raise OfferError("Use plain text and one {answer} in the read-back")
            packet["v"] = 4
        if (not bounded_string(entry_id) or not bounded_string(target, 255)
                or not target.startswith("media_player.")
                or isinstance(ttl, bool) or not isinstance(ttl, (int, float))
                or not math.isfinite(ttl) or not 1 <= ttl <= 180):
            raise OfferError("Invalid notification target or lifetime")
        now = self._purge()
        self._check_capacity(target)
        if len(self.offers) >= self.capacity:
            raise OfferError("Notification capacity reached")
        token = None
        for _ in range(16):
            candidate = str(10**31 + self.random_below(9 * 10**31))
            if ID_PATTERN.fullmatch(candidate) and candidate != PROBE_ID and candidate not in self.offers:
                token = candidate
                break
        if token is None:
            raise OfferError("Could not allocate a unique offer")
        # A new notification on the SAME HA Echo target supersedes its old
        # dialogue. Different targets remain fully parallel; no device map.
        for previous in self.offers.values():
            if previous.target == target and previous.phase in ("pending", "claimed"):
                previous.phase = "revoked"
        self.offers[token] = Offer(entry_id, target, packet, now + ttl, whisper=whisper,
                                   silent_acknowledgement=silent_acknowledgement,
                                   confirmation=confirmation, turn_seconds=ttl, on_reply=on_reply)
        return token

    def _get(self, token, phase):
        self._purge()
        offer = self.offers.get(token) if isinstance(token, str) else None
        if offer is None or offer.phase != phase:
            raise OfferError("Offer unavailable")
        return offer

    @staticmethod
    def _identity(owner, application, user, device, session):
        if not all(bounded_string(value) for value in (owner, application, user, device, session)):
            raise OfferError("Authenticated caller and ASK identity required")
        return (application, user, device, session)

    def claim(self, token, *, owner, application, user, device, session, request):
        binding = self._identity(owner, application, user, device, session)
        if not bounded_string(request):
            raise OfferError("ASK request identity required")
        offer = self._get(token, "pending")
        # NO await between pending check and mutation: one-time, even for a
        # replay of the exact same request. Lost claim responses fail closed.
        offer.phase, offer.owner, offer.binding = "claimed", owner, binding
        return {
            "packet": deepcopy(offer.packet),
            "whisper": offer.whisper,
            "silent_acknowledgement": offer.silent_acknowledgement,
            "expires_in": max(0, offer.expires - self.clock()),
        }

    def propose(self, token, *, owner, application, user, device, session,
                response_type, response):
        """Accept one candidate from the claimed session, never a final answer."""
        binding = self._identity(owner, application, user, device, session)
        offer = self._get(token, "claimed")
        flow = offer.confirmation
        if (offer.owner != owner or offer.binding != binding or flow is None
                or offer.proposal is not None or not isinstance(response, str)):
            raise OfferError("Proposal unavailable")
        if "options" in offer.packet:
            labels = {o["id"]: o["label"] for o in offer.packet["options"]}
            if response_type != "ResponseChoice" or response not in labels:
                raise OfferError("Invalid choice")
            display = labels[response]
            proposal = {"option_id": response}
        else:
            if (response_type != "ResponseNumeric"
                    or not re.fullmatch(r"[0-9]{1,4}(?:\.[0-9])?", response)
                    or float(response) <= 0):
                raise OfferError("Invalid number")
            display = format(float(response), "g")
            proposal = {"number": display}
        whisper = flow.quiet()
        flow.restart_timer()
        offer.proposal = proposal
        offer.expires = self.clock() + offer.turn_seconds
        return {"status": "confirming", "text": flow.prompt.replace("{answer}", display),
                "whisper": whisper, "expires_in": offer.turn_seconds}

    def complete(self, token, *, owner, application, user, device, session,
                 response_type, response, status=None, person=None, emit=True):
        binding = self._identity(owner, application, user, device, session)
        offer = self._get(token, "claimed")
        if offer.owner != owner or offer.binding != binding:
            raise OfferError("Reply does not match claimed session")
        if type(emit) is not bool:
            raise OfferError("Invalid reply")
        if offer.confirmation is not None:
            if not emit or response != response_type:
                raise OfferError("Invalid confirmation")
            if response_type == "ResponseNone" and status in (
                    "cancelled", "timeout", "session_ended", "invalid_answer"):
                result = {"status": status}
            elif offer.proposal is not None and status is None and response_type == "ResponseYes":
                result = {"status": "confirmed", **offer.proposal}
            elif offer.proposal is not None and status is None and response_type == "ResponseNo":
                result = {"status": "declined"}
            else:
                raise OfferError("Confirmation unavailable")
            self._finish(offer)
            offer.confirmation.deliver(result)
            return {"event_id": offer.packet["event"], "event_response_type": response_type,
                    "event_response": response, "event_status": result["status"]}
        generic = offer.packet.get("v") in (2, 3)
        if generic:
            if response_type == "ResponseChoice":
                if (not isinstance(response, str) or status != "selected"
                        or response not in {o["id"] for o in offer.packet["options"]}):
                    raise OfferError("Selection ID was not offered")
            elif response_type != "ResponseNone" or response != "ResponseNone":
                raise OfferError("Invalid spoken choice reply")
        elif response_type in ("ResponseYes", "ResponseNo", "ResponseNone"):
            if response != response_type or (offer.packet.get("choices") and response_type != "ResponseNone"):
                raise OfferError("Invalid reply")
        elif response_type == "ResponseSelect":
            if not bounded_string(response, 1024):
                raise OfferError("Invalid selection")
            if "choices" in offer.packet:
                matches = [label for label in offer.packet["choices"]
                            if normalize(label) == normalize(response)]
                if len(matches) != 1:
                    raise OfferError("Selection was not offered")
                response = matches[0]
        elif response_type in ("ResponseNumeric", "ResponseDuration"):
            if offer.packet.get("choices") or isinstance(response, bool):
                raise OfferError("Invalid numeric reply")
            try:
                number = float(response)
            except (ValueError, TypeError, OverflowError):
                raise OfferError("Invalid numeric reply") from None
            if not math.isfinite(number) or (response_type == "ResponseDuration" and number < 0):
                raise OfferError("Invalid numeric reply")
        else:
            raise OfferError("Unsupported response type")
        event = {"event_id": offer.packet["event"],
                 "event_response_type": response_type, "event_response": response}
        if status is not None:
            if status not in ("selected", "cancelled", "timeout", "expired", "error",
                              "invalid_answer", "invalid_session", "session_ended"):
                raise OfferError("Invalid terminal status")
            if ((status == "selected" and response_type not in ("ResponseSelect", "ResponseChoice"))
                    or (status != "selected" and response_type != "ResponseNone")):
                raise OfferError("Invalid status/response pairing")
            event["event_status"] = status
        if generic:
            # Existing event payloads remain unchanged; v2 listeners match both IDs.
            event["offer_id"] = token
            if offer.packet["v"] == 3:
                event["target"] = offer.target
        if person is not None:
            if not bounded_string(person):
                raise OfferError("Invalid person identity")
            event["event_person_id"] = person
        # Retire BEFORE event dispatch. No second completion/event can pass.
        self._finish(offer)
        if offer.on_reply is not None and emit:
            # Only the authenticated completion of this offer can satisfy a waiting question.
            offer.on_reply(event)
        return event if emit else None

    def revoke(self, token):
        offer = self.offers.get(token)
        if offer is not None and (offer.confirmation is not None or offer.on_reply is not None):
            # Release the caller's future and timer immediately on exit.
            del self.offers[token]
            return
        if offer is not None and offer.phase in ("pending", "claimed"):
            offer.phase = "revoked"

    def revoke_entry(self, entry_id):
        for owner, stop in self.dispatches.values():
            if owner == entry_id:
                stop.cancel()
        for offer in self.offers.values():
            if offer.entry_id == entry_id and offer.phase in ("pending", "claimed"):
                offer.phase = "revoked"

    def shutdown(self):
        self.closed = True
        for _, stop in self.dispatches.values():
            stop.cancel()
        self.cooldowns.clear()
        self.offers.clear()
