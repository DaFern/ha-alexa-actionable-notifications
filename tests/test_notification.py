"""Exercise the standalone offer protocol with real ASK response objects."""

import importlib
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from dialogue import Dialogue, EVENT
from bridge.actionable_offers import OfferError, OfferRegistry
import correlated

BEACONS = [
    dict(id="blue", label="Blue", synonyms=["ocean light"]),
    dict(id="gold", label="Gold", synonyms=["sunlight"]),
]
RULES = dict(yes="gold", no="blue", unsure=None, retry_only=True,
             reprompt="Should we light the golden one?")
WHISPER = '<amazon:effect name="whispered">'


class Conversations(unittest.TestCase):
    def test_silent_acknowledgement_only_after_successful_delivery(self):
        for settings, intent, slots in [
            ({}, "AMAZON.YesIntent", {}), ({}, "AMAZON.NoIntent", {}),
            ({}, "Duration", {"Durations": "PT5M"}), ({}, "Number", {"Numbers": "90"}),
            (dict(choices=["Sunrise", "Sunset"]), "Number", {"Numbers": "1"}),
            (dict(options=BEACONS), "Select", {"Selections": "gold"}),
        ]:
            with self.subTest(settings=settings, intent=intent):
                d = Dialogue()
                first = d.open("Ready?", whisper=True, silent_acknowledgement=True, **settings)
                self.assertIn(WHISPER, first.output_speech.ssml)
                d.attrs = json.loads(json.dumps(d.attrs))
                reply = d.turn(intent, **slots)
                self.assertTrue(reply.should_end_session)
                self.assertIsNone(reply.output_speech)
                self.assertEqual(len(d.events), 1)
                if settings:
                    self.assertEqual(reply.directives[0].update_behavior.value, "CLEAR")
                d.open("Next?")
                self.assertIsNotNone(d.turn("AMAZON.YesIntent").output_speech)

        d = Dialogue()
        d.open("Ready?", silent_acknowledgement=True)
        self.assertIsNotNone(d.turn("AMAZON.HelpIntent").reprompt)
        self.assertIsNotNone(d.turn("AMAZON.CancelIntent").output_speech)
        d.open("Pick", silent_acknowledgement=True, options=BEACONS)
        d.registry.revoke(d.offer)
        self.assertIn("couldn't send", d.turn("Select", Selections="gold").output_speech.ssml)

    def test_two_stories_share_one_handler(self):
        d = Dialogue()
        d.open("Which beacon?", options=BEACONS, read_options=False, dialogue=RULES)
        self.assertIn(RULES["reprompt"], d.turn("AMAZON.FallbackIntent").output_speech.ssml)
        self.assertIsNone(d.turn("AMAZON.YesIntent").output_speech)
        routes = [dict(id="river", label="River", synonyms=["the stream"]),
                  dict(id="forest", label="Forest", synonyms=["the woods"])]
        rules = dict(yes="river", no="forest", unsure="forest", retry_only=False,
                     reprompt="Shall we take the boat?")
        for answer, expected in [("AMAZON.YesIntent", "river"), ("AMAZON.NoIntent", "forest"),
                                 ("perhaps", "forest"), ("the stream", "river")]:
            prompt = d.open("Which way?", options=routes, read_options=False, dialogue=rules)
            self.assertEqual(prompt.output_speech.ssml, "<speak>Which way?</speak>")
            self.assertEqual([v.id for v in prompt.directives[0].types[0].values], ["river", "forest"])
            if answer.startswith("AMAZON."):
                result = d.turn(answer)
            else:
                result = d.turn("Select", Selections=answer)
            self.assertIsNone(result.output_speech)
            self.assertEqual(result.directives[0].update_behavior.value, "CLEAR")
            self.assertEqual(d.events[-1]["event_response"], expected)
        self.assertEqual(d.events[0]["event_response"], "gold")

    def test_quiet_non_answers_and_replays(self):
        for intent in ("timeout", "AMAZON.StopIntent", "AMAZON.CancelIntent", "AMAZON.FallbackIntent"):
            d = Dialogue()
            d.open("Which beacon?", options=BEACONS, read_options=False, dialogue=RULES)
            if intent == "AMAZON.FallbackIntent":
                d.turn(intent)
            self.assertIsNone(d.turn(intent).output_speech)
            self.assertIsNone(d.turn("AMAZON.YesIntent").output_speech)
            self.assertEqual([e["event_response"] for e in d.events], ["ResponseNone"])

    def test_quiet_wrong_session(self):
        d = Dialogue()
        d.open("Which beacon?", options=BEACONS, read_options=False, dialogue=RULES)
        d.session = "other"
        self.assertIsNone(d.turn("Select", Selections="Gold").output_speech)
        self.assertFalse(d.events)

    def test_english_locales(self):
        for locale in ("en-AU", "en-CA", "en-IN", "en-GB", "en-US"):
            with self.subTest(locale=locale):
                d = Dialogue(locale)
                prompt = d.open("Which beacon?", options=BEACONS, dialogue=RULES,
                                read_options=False, whisper=True)
                self.assertIn(WHISPER, prompt.output_speech.ssml)
                retry = d.turn("Select", Selections="I'm not sure")
                self.assertIn(WHISPER + RULES["reprompt"], retry.output_speech.ssml)
                d.turn("AMAZON.YesIntent")
                self.assertEqual([e["event_response"] for e in d.events], ["gold"])

    def test_unsupported_locale_leaves_offer_unclaimed(self):
        for locale in ("de-DE", "en", "en-ZZ", None):
            with self.subTest(locale=locale):
                d = Dialogue(locale)
                self.assertTrue(d.open("Ready?").should_end_session)
                self.assertFalse(d.attrs)
                self.assertFalse(d.events)
                d.locale = "en-CA"
                retry = d.turn("OpenOffer", OfferToken=d.offer)
                self.assertIn("Ready?", retry.output_speech.ssml)

    def test_dialogue(self):
        for saying, expected in [("ocean light", "blue"), ("sunlight", "gold"),
                                 ("AMAZON.YesIntent", "gold"), ("AMAZON.NoIntent", "blue")]:
            with self.subTest(saying=saying):
                d = Dialogue()
                reply = d.open("Which beacon?", options=BEACONS, read_options=False,
                               dialogue=RULES, whisper=True)
                self.assertEqual(reply.output_speech.ssml,
                                 f"<speak>{WHISPER}Which beacon?</amazon:effect></speak>")
                self.assertIn(WHISPER, reply.reprompt.output_speech.ssml)
                if saying.startswith("AMAZON."):
                    retry = d.turn("Select", Selections="I'm not sure")
                    self.assertIn(WHISPER + RULES["reprompt"], retry.output_speech.ssml)
                    self.assertFalse(d.events)
                    result = d.turn(saying)
                else:
                    result = d.turn("Select", Selections=saying)
                self.assertIsNone(result.output_speech)
                event, = d.events
                self.assertEqual(event["target"], "media_player.mock")
                self.assertEqual(event["event_response"], expected)
                self.assertEqual(event["event_status"], "selected")

    def test_refusal_cannot_turn_into_acceptance(self):
        d = Dialogue()
        d.open("Which?", options=BEACONS, dialogue=RULES, read_options=False)
        d.turn("AMAZON.NoIntent")
        self.assertFalse(d.events)
        d.turn("AMAZON.YesIntent")
        self.assertEqual(d.events[0]["event_status"], "invalid_answer")

    def test_whisper_only_one_session(self):
        d = Dialogue()
        r = d.open("Tea & <break/>?", whisper=True)
        self.assertIn(WHISPER + "Tea &amp; &lt;break/&gt;?", r.output_speech.ssml)
        self.assertIn(WHISPER, d.turn("AMAZON.HelpIntent").reprompt.output_speech.ssml)
        self.assertIn(WHISPER, d.turn("AMAZON.CancelIntent").output_speech.ssml)
        self.assertEqual(d.events[0]["event_status"], "cancelled")
        self.assertNotIn(WHISPER, d.open("Next?").output_speech.ssml)
        self.assertNotIn(WHISPER, d.turn("AMAZON.NoIntent").output_speech.ssml)

    def test_legacy_hints(self):
        packet = {"event": "any_whisper_question", "text": "Ready?"}
        self.assertTrue(correlated.voice_settings({}, packet))
        self.assertFalse(correlated.voice_settings({"whisper": False}, packet))
        d = Dialogue()
        r = d.open("<amazon:effect name='whispered'>A & B?</amazon:effect>")
        self.assertIn(WHISPER + "A &amp; B?", r.output_speech.ssml)
        self.assertIn(WHISPER, d.turn("AMAZON.YesIntent").output_speech.ssml)

    def test_all_choice_formats(self):
        for options in (dict(choices=["Sunrise", "Sunset"]), dict(options=BEACONS)):
            d = Dialogue()
            self.assertIn(WHISPER, d.open("Pick", whisper=True, **options).output_speech.ssml)
            self.assertIn(WHISPER, d.turn("Number", Numbers="1").output_speech.ssml)
            self.assertEqual(d.events[0]["event_status"], "selected")

    def test_numbers_and_durations(self):
        for name, slots, expected in [("Number", {"Numbers": "120"}, "120"),
                                      ("Duration", {"Durations": "PT5M"}, 300)]:
            d = Dialogue()
            d.open("How much?", whisper=True)
            self.assertIn(WHISPER, d.turn(name, **slots).output_speech.ssml)
            self.assertEqual(d.events[0]["event_response"], expected)

    def test_one_time_and_binding(self):
        now = [0]
        store = OfferRegistry(clock=lambda: now[0])
        who = dict(owner="owner", application="app", user="user", device="speaker", session="s")
        answer = dict(response="ResponseYes", response_type="ResponseYes")
        first, second = [store.publish("entry", "media_player." + name, "Ready?", EVENT)
                         for name in ("one", "two")]
        store.claim(first, request="r", **who)
        with self.assertRaises(OfferError):
            store.claim(first, request="r", **who)
        for field in who:
            with self.assertRaises(OfferError):
                store.complete(first, **dict(who, **{field: "changed"}), **answer)
        self.assertFalse(store.cooldowns)
        store.complete(first, **who, **answer)
        now[0] = 2
        with self.assertRaises(OfferError):
            store.complete(first, **who, **answer)
        self.assertEqual(store.cooldowns, {"media_player.one": 5})
        now[0] = 91
        with self.assertRaises(OfferError):
            store.claim(second, request="r", **who)
        self.assertFalse(store.cooldowns)

    def test_lambda_round_trip(self):
        """Call the deployed entry point shape; replace just the HTTP boundary."""
        application = {"applicationId": "test"}
        user = {"userId": "member", "accessToken": "offline-only"}
        envelope = {
            "version": "1.0",
            "session": {"application": application, "new": True, "sessionId": "s",
                        "user": user, "attributes": {}},
            "context": {"System": {"application": application, "user": user,
                                   "device": {"deviceId": "speaker", "supportedInterfaces": {}}}},
            "request": {"type": "IntentRequest", "locale": "en-GB", "requestId": "r",
                        "intent": {"name": "OpenOffer", "slots": {}}},
        }
        registry = OfferRegistry()
        offer = registry.publish("entry", "media_player.mock", "Ready?", "demo", whisper=True)
        envelope["request"]["intent"]["slots"]["OfferToken"] = {"name": "OfferToken", "value": offer}
        events = []

        def http(method, url, **kwargs):
            self.assertEqual(method, "POST")
            self.assertFalse(kwargs["redirect"])
            self.assertFalse(kwargs["retries"])
            base = "https://example.invalid/api/services/alexa_actionable_notifications/"
            body = json.loads(kwargs["body"])
            token = body.pop("offer_id")
            if url == base + "claim_actionable_offer?return_response":
                result = registry.claim(token, owner="owner", **body)
            else:
                self.assertEqual(url, base + "reply_actionable_offer?return_response")
                events.append(registry.complete(token, owner="owner", **body))
                result = {"status": "delivered"}
            return SimpleNamespace(status=200, data=json.dumps({"service_response": result}).encode())

        with patch.dict(os.environ, ASK_SKILL_ID="test", HA_URL="https://example.invalid",
                        HA_DOMAIN="alexa_actionable_notifications"), \
                patch.object(correlated.urllib3.PoolManager, "request", side_effect=http):
            handler = importlib.import_module("lambda_function").lambda_handler
            first = handler(envelope, None)
            self.assertIn(WHISPER, first["response"]["outputSpeech"]["ssml"])
            self.assertNotIn(user["accessToken"], json.dumps(first))
            envelope["session"].update(new=False, attributes=first["sessionAttributes"])
            envelope["request"].update(requestId="reply", intent={"name": "AMAZON.YesIntent"})
            second = handler(envelope, None)
            self.assertIn(WHISPER, second["response"]["outputSpeech"]["ssml"])
            self.assertTrue(second["response"]["shouldEndSession"])
            self.assertEqual(events, [{"event_id": "demo", "event_response_type": "ResponseYes",
                                       "event_response": "ResponseYes"}])
