import json
import unittest
from unittest.mock import patch
from dialogue import Dialogue, ROOT, EVENT
from ask_sdk_core.serialize import DefaultSerializer
from ask_sdk_model import Slot
from bridge.actionable_offers import OfferError
from bridge.spoken_choice_contract import match_event
import spoken_choices as skill

DRINKS = [dict(id="tea", label="Tea", synonyms=["a cuppa", "a cup of tea"]),
          dict(id="coffee", label="Coffee", synonyms=["a coffee"])]
STORY = [dict(id="ride", label="Fly with Santa", synonyms=["fly", "go with Father Christmas"]),
         dict(id="cuddle", label="Stay with me", synonyms=["stay here", "stay"])]
NAPPY = [dict(id="wet", label="wet"), dict(id="dirty", label="dirty"),
         dict(id="both", label="mixed", synonyms=["wet and dirty", "dirty and wet"])]


def suggestions(*names):
    return {"resolutionsPerAuthority": [{
        "authority": "amzn1.er-authority.echo-sdk.dynamic.Selections",
        "status": {"code": "ER_SUCCESS_MATCH"},
        "values": [{"value": {"name": name}} for name in names],
    }]}


class Regression(unittest.TestCase):
    def setUp(self):
        self.d = Dialogue()

    def test_contract_and_model(self):
        root = ROOT.parent
        self.assertEqual((root/'custom_components/alexa_actionable_notifications/bridge/spoken_choice_contract.py').read_text(),
                         (root/'alexa/lambda/spoken_choice_contract.py').read_text())
        model = json.loads((root/'alexa/interactionModels/custom/en-GB.json').read_text())
        samples = next(i for i in model['interactionModel']['languageModel']['intents'] if i['name']=='Select')['samples']
        self.assertIn('I want {Selections}', samples)
        self.assertIn("AMAZON.FallbackIntent", [i["name"] for i in model["interactionModel"]["languageModel"]["intents"]])

    def test_adventure_slot_formats(self):
        rules = dict(yes="ride", no="cuddle", unsure=None, retry_only=True,
                     reprompt="Shall we fly?")
        for raw, nested, names, expected in [
            (None, "stay here", ["Stay with me"], "cuddle"),
            ("fly", "stay", [], None),
            ("fly", "fly", ["Stay with me"], "ride"),  # Only after a fresh Yes.
            (None, "no thanks", [], None),
            (None, "maybe", [], "ride"),
        ]:
            with self.subTest(raw=raw, nested=nested, names=names):
                d = Dialogue()
                d.open("What shall we do?", options=STORY, read_options=False, dialogue=rules)
                fields = dict(name="Selections", value=raw, slotValue=dict(type="Simple", value=nested))
                if names:
                    fields["slotValue"]["resolutions"] = suggestions(*names)
                slot = DefaultSerializer().deserialize(json.dumps(fields), Slot)
                with patch("dialogue.Slot", return_value=slot):
                    reply = d.turn("Select", Selections=raw)
                if expected != "cuddle":
                    self.assertIn(rules["reprompt"], reply.output_speech.ssml)
                    self.assertFalse(d.events)
                    reply = d.turn("AMAZON.YesIntent")
                self.assertIsNone(reply.output_speech)
                event, = d.events
                self.assertEqual(event["event_response"], expected or "ResponseNone")

    def test_prompt(self):
        r = self.d.open("Tea or coffee?", options=DRINKS, read_options=False)
        self.assertEqual(r.output_speech.ssml, "<speak>Tea or coffee?</speak>")
        self.assertEqual(r.directives[0].types[0].values[0].name.synonyms, DRINKS[0]["synonyms"])

    def test_conversation(self):
        for options, raw, expected in [(DRINKS, "I’d like a cuppa, please", "tea"),
                                       (STORY, "she should go with Father Christmas", "ride"),
                                       (STORY, "I want her to stay here", "cuddle"),
                                       ([dict(id="bus", label="Bus")], "Let's go with bus", "bus")]:
            with self.subTest(raw=raw):
                d = Dialogue()
                d.open("Which?", options=options)
                d.turn("Select", Selections=raw)
                event, = d.events
                self.assertEqual(match_event(event, EVENT, d.offer, options)["option_id"], expected)
                self.assertIsNone(match_event(event, EVENT, "stale", options))
                d.turn("Select", Selections=raw)
                self.assertEqual(len(d.events), 1)

    def test_conflicts(self):
        for raw in ["not tea", "coffee or tea", "neither", "both", "I don't want coffee",
                    "tea and coffee", "maybe tea", "tea tomorrow", "water", "tea but coffee"]:
            self.assertIsNone(skill.resolve(raw, ["Tea"], DRINKS))
        self.assertIsNone(skill.resolve("tea", ["Coffee"], DRINKS))
        self.assertIsNone(skill.resolve("tea", ["Old label"], DRINKS))
        self.assertEqual(skill.resolve(None, ["Tea"], DRINKS)["id"], "tea")

    def nappy_turn(self, **fields):
        slot = DefaultSerializer().deserialize(json.dumps(dict(name="Selections", **fields)), Slot)
        d = Dialogue()
        d.open("Was the nappy wet, dirty or mixed?", options=NAPPY, read_options=False)
        with patch("dialogue.Slot", return_value=slot):
            reply = d.turn("Select", Selections=slot.value)
        return d, reply

    def test_wet_exact_answer(self):
        for fields in [
            {"value": "wet", "resolutions": suggestions("mixed", "wet")},
            {"slotValue": {"type": "Simple", "value": "wet"}},
            {"value": "Wet.", "slotValue": {"type": "Simple", "value": "wet",
                                             "resolutions": suggestions("wet", "mixed")}},
        ]:
            with self.subTest(fields=fields):
                d, reply = self.nappy_turn(**fields)
                self.assertTrue(reply.should_end_session)
                event, = d.events
                self.assertEqual(match_event(event, EVENT, d.offer, NAPPY)["option_id"], "wet")

    def test_wet_requires_unambiguous_evidence(self):
        for fields in [
            {"value": "wet", "resolutions": suggestions("dirty", "mixed")},
            {"value": "wet", "resolutions": suggestions("wet", "stale")},
            {"value": "wet", "slotValue": {"type": "Simple", "value": "dirty"}},
            {"value": "wet", "resolutions": suggestions("wet"),
             "slotValue": {"type": "Simple", "value": "wet", "resolutions": suggestions("dirty")}},
            {"value": "wet", "slotValue": {"type": "List", "values": [
                {"type": "Simple", "value": "wet"}, {"type": "Simple", "value": "dirty"}]}},
            {"value": "not wet", "resolutions": suggestions("wet", "mixed")},
            {"value": "wet or dirty", "resolutions": suggestions("wet", "dirty")},
            {"value": "wet please", "resolutions": suggestions("wet", "mixed")},
            {"resolutions": suggestions("wet", "mixed")},
        ]:
            with self.subTest(fields=fields):
                d, reply = self.nappy_turn(**fields)
                self.assertFalse(reply.should_end_session)
                self.assertFalse(d.events)

    def test_clarification(self):
        self.d.open("Which?", options=DRINKS)
        reply = self.d.turn("Select", Selections="not tea")
        self.assertIn("Coffee", reply.output_speech.ssml)
        self.assertFalse(self.d.events)
        self.d.turn("Number", Numbers="2")
        self.assertEqual(self.d.events[0]["event_response"], "coffee")

    def test_invalid(self):
        self.d.open("Which?", options=DRINKS)
        self.d.turn("AMAZON.YesIntent")
        self.d.turn("Number", Numbers="7")
        self.assertEqual(self.d.events[0]["event_status"], "invalid_answer")

    def test_terminal(self):
        for intent, status in [("AMAZON.CancelIntent", "cancelled"), ("AMAZON.StopIntent", "cancelled"),
                               ("timeout", "timeout"), ("Select", "expired")]:
            d = Dialogue()
            d.open("Which?", options=DRINKS)
            if status == "expired":
                d.attrs[skill.KEY]["expires"] = 1
            r = d.turn(intent)
            self.assertEqual(d.events[0]["event_status"], status)
            self.assertEqual(d.events[0]["event_response"], "ResponseNone")
            if intent == "timeout":
                self.assertIsNone(r.output_speech)

    def test_bad_aliases(self):
        for aliases in [["TEA"], ["a cuppa!"], ["two"], ["no"], ["<tag>"], "cup", [""]]:
            with self.assertRaises(OfferError):
                self.d.open("Which?", options=[DRINKS[0], dict(DRINKS[1], synonyms=aliases)])

    def test_superseded(self):
        self.d.open("Which?", options=DRINKS)
        self.d.registry.publish("entry", "media_player.mock", "New?", EVENT, options=STORY)
        self.d.turn("Select", Selections="tea")
        self.assertFalse(self.d.events)

    def test_wrong_session(self):
        self.d.open("Which?", options=DRINKS)
        self.d.session = "different"
        self.d.turn("Select", Selections="tea")
        self.assertFalse(self.d.events)

    def test_legacy(self):
        for name, expected in [("AMAZON.YesIntent", "ResponseYes"), ("AMAZON.NoIntent", "ResponseNo")]:
            d = Dialogue()
            d.open("Ready?")
            d.turn(name)
            self.assertEqual(d.events[0]["event_response"], expected)

    def test_bedtime(self):
        for name, expected in [("ContinueReading", "ResponseYes"), ("ChooseAnotherBook", "ResponseNo")]:
            d = Dialogue()
            d.open("Would you like to continue Treasure Island, or choose another book?")
            d.turn("AMAZON.YesIntent")
            self.assertFalse(d.events)
            d.turn(name)
            self.assertEqual(d.events[0]["event_response"], expected)

    def test_book(self):
        self.d.open("Which book?", choices=["Treasure Island", "Black Beauty"])
        self.d.turn("Select", Selections="Treasure")
        self.assertEqual(self.d.events[0]["event_response"], "Treasure Island")


if __name__ == "__main__":
    unittest.main()
