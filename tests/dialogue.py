"""In-memory ASK turns against the staged offer registry. No network client."""
from pathlib import Path
import sys
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT.parent / "alexa/lambda"),
                str(ROOT.parent / "custom_components/alexa_actionable_notifications")]

from ask_sdk_core.response_helper import ResponseFactory
from ask_sdk_model import IntentRequest, Intent, Slot, SessionEndedRequest, SessionEndedReason
from bridge.actionable_offers import OfferRegistry
import correlated

EVENT = "cb0123456789abcdef"


class Dialogue:
    def __init__(self, locale="en-GB"):
        self.locale = locale
        self.registry = OfferRegistry()
        self.attrs = {}
        self.events = []
        self.session = "session"

    def open(self, text, event_id=EVENT, **kwargs):
        self.offer = self.registry.publish("entry", "media_player.mock", text, event_id, **kwargs)
        return self.turn("OpenOffer", OfferToken=self.offer)

    def turn(self, name, **values):
        if name == "timeout":
            request = SessionEndedRequest(locale=self.locale,
                reason=SessionEndedReason.EXCEEDED_MAX_REPROMPTS)
        else:
            slots = {k: Slot(name=k, value=v) for k, v in values.items()}
            request = IntentRequest(locale=self.locale, intent=Intent(name=name, slots=slots))
        system = NS(application=NS(application_id="app"), user=NS(user_id="user"),
                    device=NS(device_id="echo"), person=None)
        hi = NS(request_envelope=NS(context=NS(system=system), request=request,
                                    session=NS(session_id=self.session)),
                attributes_manager=NS(session_attributes=self.attrs,
                                      request_attributes={}),
                response_builder=ResponseFactory())
        binding = dict(owner="owner", **correlated.identity(hi))

        def post(response, response_type, event_status=None):
            state = self.attrs[correlated.KEY]
            state["terminal"] = True
            self.events.append(self.registry.complete(state["offer_id"], **binding,
                response=response, response_type=response_type, status=event_status))
            return "Okay"

        def propose(action, body):
            assert action == "reply_actionable_offer"
            assert body.pop("status") == "proposed"
            return self.registry.propose(body.pop("offer_id"), owner="owner", **body)

        client = NS(claim=lambda token: self.registry.claim(token, request="request", **binding),
                    post_ha_event=post, call=propose)
        return correlated.RequestHandler(lambda _: client).handle(hi)
