"""Single-session read-back with the real ASK SDK and in-memory HA registry."""
import json
import unittest

from dialogue import Dialogue, EVENT
from bridge.actionable_offers import Confirmation, OfferError, OfferRegistry


OPTIONS = [
    dict(id="wet", label="wet"), dict(id="dirty", label="dirty"),
    dict(id="both", label="mixed", synonyms=["wet and dirty", "dirty and wet"]),
]
WHO = dict(owner="owner", application="app", user="user", device="echo", session="session")
WHISPER = '<amazon:effect name="whispered">'


class Confirmed(unittest.TestCase):
    def start(self, *, quiet=False, options=None, locale="en-GB", silent=False):
        self.results = []
        self.resets = []
        self.quiet = quiet
        flow = Confirmation("You said {answer}. Is that correct?", lambda: self.quiet,
                            lambda: self.resets.append(True), self.results.append)
        d = Dialogue(locale)
        first = d.open("Which one?" if options else "How much?", confirmation=flow,
                       options=options, read_options=False, whisper=quiet, ttl=45,
                       silent_acknowledgement=silent)
        self.assertFalse(first.should_end_session)
        self.assertEqual(quiet, WHISPER in first.output_speech.ssml)
        d.attrs = json.loads(json.dumps(d.attrs))
        return d

    def test_silent_confirmation_keeps_readback_and_guards_only_terminal_turn(self):
        d = self.start(quiet=True, silent=True)
        self.assertIn("You said 50", d.turn("Number", Numbers="50").output_speech.ssml)
        self.assertFalse(d.registry.cooldowns)
        answer = d.turn("AMAZON.YesIntent")
        self.assertTrue(answer.should_end_session)
        self.assertIsNone(answer.output_speech)
        self.assertEqual(self.results, [{"status": "confirmed", "number": "50"}])
        self.assertIn("media_player.mock", d.registry.cooldowns)

    def test_number_yes_same_session(self):
        for locale in ("en-GB", "en-US", "en-CA", "en-AU", "en-IN"):
            d = self.start(locale=locale)
            self.quiet = True
            second = d.turn("Number", Numbers="30.0")
            self.assertFalse(second.should_end_session)
            for part in (second, second.reprompt):
                self.assertIn(WHISPER + "You said 30. Is that correct?", part.output_speech.ssml)
            self.assertEqual(self.resets, [True])
            self.assertEqual((d.events, self.results), ([], []))
            d.attrs = json.loads(json.dumps(d.attrs))
            self.assertTrue(d.turn("AMAZON.YesIntent").should_end_session)
            self.assertEqual(self.results, [{"status": "confirmed", "number": "30"}])
            self.assertEqual(len(d.events), 1)

    def test_choices(self):
        for phrase in ("mixed", "wet and dirty", "dirty and wet", "wet", "dirty"):
            d = self.start(quiet=True, options=OPTIONS)
            self.quiet = False
            second = d.turn("Select", Selections=phrase)
            self.assertFalse(second.should_end_session)
            self.assertNotIn(WHISPER, second.output_speech.ssml)
            label = phrase if phrase in ("wet", "dirty") else "mixed"
            self.assertIn(f"You said {label}.", second.output_speech.ssml)
            self.assertEqual(self.results, [])
            d.turn("AMAZON.YesIntent")
            self.assertEqual(self.results, [{"status": "confirmed",
                                            "option_id": "both" if label == "mixed" else label}])

    def test_non_answers_never_return_candidate(self):
        for intent, status in (("AMAZON.NoIntent", "declined"), ("timeout", "timeout"),
                               ("AMAZON.CancelIntent", "cancelled"), ("AMAZON.StopIntent", "cancelled"),
                               ("AMAZON.ResumeIntent", "invalid_answer"), ("Select", "invalid_answer")):
            for options in (None, OPTIONS):
                d = self.start(options=options)
                if options:
                    d.turn("Select", Selections="mixed")
                else:
                    d.turn("Number", Numbers="30.5")
                d.turn(intent)
                self.assertEqual(self.results, [{"status": status}])

    def test_invalid_then_yes_cannot_confirm(self):
        for raw in ("0", "-1", "10.23", "10000", "nan", "", "both", "wet or dirty"):
            d = self.start(options=OPTIONS if "t" in raw else None)
            if "t" in raw:
                d.turn("Select", Selections=raw)
            else:
                d.turn("Number", Numbers=raw)
            d.turn("AMAZON.YesIntent")
            self.assertEqual(self.results, [{"status": "invalid_answer"}])
            self.assertEqual(self.resets, [])

    def test_binding_expiry_and_replay(self):
        for finish in ("yes", "supersede", "expire"):
            now = [0]
            results = []
            store = OfferRegistry(clock=lambda: now[0])
            flow = Confirmation("{answer}?", lambda: False, lambda: None, results.append)
            token = store.publish("entry", "media_player.mock", "Amount?", EVENT,
                                  confirmation=flow, ttl=45)
            store.claim(token, **WHO, request="r")
            yes = dict(response_type="ResponseYes", response="ResponseYes")
            number = dict(response_type="ResponseNumeric", response="0.5")
            with self.assertRaises(OfferError):
                store.complete(token, **WHO, **yes)
            for key in WHO:
                with self.assertRaises(OfferError):
                    store.propose(token, **dict(WHO, **{key: "other"}), **number)
            now[0] = 44
            store.propose(token, **WHO, **number)
            with self.assertRaises(OfferError):
                store.propose(token, **WHO, **dict(number, response="8"))
            for key in WHO:
                with self.assertRaises(OfferError):
                    store.complete(token, **dict(WHO, **{key: "other"}), **yes)
            now[0] = 88
            if finish == "yes":
                store.complete(token, **WHO, **yes)
            elif finish == "supersede":
                store.publish("entry", "media_player.mock", "Another?", EVENT)
            else:
                now[0] = 89
            with self.assertRaises(OfferError):
                store.complete(token, **WHO, **yes)
            self.assertEqual(results, [{"status": "confirmed", "number": "0.5"}]
                             if finish == "yes" else [])

    def test_unoffered_and_wrong_type_rejected(self):
        d = self.start(options=OPTIONS)
        for kind, value in (("ResponseChoice", "other"), ("ResponseNumeric", "1")):
            with self.assertRaises(OfferError):
                d.registry.propose(d.offer, **WHO, response_type=kind, response=value)
        self.assertEqual(self.resets, [])
        self.assertEqual(self.results, [])
