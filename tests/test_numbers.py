"""Exercise ASK's two number representations against the real offer registry."""
import json
import unittest
from unittest.mock import patch

from dialogue import Dialogue, Slot
from ask_sdk_core.serialize import DefaultSerializer
from bridge.actionable_offers import Confirmation


def number(dialogue, **fields):
    slot = DefaultSerializer().deserialize(json.dumps(dict(name="Numbers", **fields)), Slot)
    with patch("dialogue.Slot", return_value=slot):
        return dialogue.turn("Number", Numbers=slot.value)


class Numbers(unittest.TestCase):
    def test_direct_and_confirmed(self):
        nested = {"type": "Simple", "value": "60"}
        for fields in ({"value": "60"}, {"slotValue": nested},
                       {"value": "60", "slotValue": nested}):
            with self.subTest(fields=fields):
                direct = Dialogue()
                direct.open("How much?", whisper=True, silent_acknowledgement=True)
                reply = number(direct, **fields)
                self.assertTrue(reply.should_end_session)
                self.assertIsNone(reply.output_speech)
                event, = direct.events
                self.assertEqual((event["event_response_type"], event["event_response"]),
                                 ("ResponseNumeric", "60"))

                results = []
                flow = Confirmation("Confirm {answer}?", lambda: False, lambda: None, results.append)
                confirmed = Dialogue()
                confirmed.open("How much?", confirmation=flow, ttl=45)
                prompt = number(confirmed, **fields)
                self.assertFalse(prompt.should_end_session)
                self.assertIn("Confirm 60?", prompt.output_speech.ssml)
                self.assertEqual((confirmed.events, results), ([], []))
                confirmed.turn("AMAZON.YesIntent")
                self.assertEqual(results, [{"status": "confirmed", "number": "60"}])

    def test_ambiguous_or_invalid_input_is_not_a_number(self):
        for fields in ({}, {"value": "60", "slotValue": {"type": "Simple", "value": "16"}},
                       {"value": "60", "slotValue": {"type": "List", "values": [
                           {"type": "Simple", "value": "60"}]}},
                       {"slotValue": {"type": "Simple", "value": "NaN"}},
                       {"slotValue": {"type": "Simple", "value": "60 ml"}}):
            with self.subTest(fields=fields):
                d = Dialogue()
                d.open("How much?")
                self.assertTrue(number(d, **fields).should_end_session)
                self.assertEqual(d.events, [])
                results = []
                flow = Confirmation("Confirm {answer}?", lambda: False, lambda: None, results.append)
                d = Dialogue()
                d.open("How much?", confirmation=flow, ttl=45)
                self.assertFalse(number(d, **fields).should_end_session)
                self.assertFalse(d.events)
                d.turn("AMAZON.YesIntent")
                self.assertEqual(results, [{"status": "invalid_answer"}])

    def test_nested_choice_index_stays_within_the_offer(self):
        d = Dialogue()
        d.open("Which?", choices=["Sunrise", "Sunset"])
        self.assertFalse(number(d, slotValue={"type": "Simple", "value": "3"}).should_end_session)
        self.assertFalse(d.events)
        number(d, slotValue={"type": "Simple", "value": "2"})
        self.assertEqual(d.events[0]["event_response"], "Sunset")
