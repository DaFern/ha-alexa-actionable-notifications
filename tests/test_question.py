"""Exercise the question service and real offer lifecycle with an in-memory HA bus."""

import asyncio
import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from dialogue import Dialogue

ECHO = "media_player.mock"
PLAYER = "media_player.music"
SWITCH = "input_boolean.story_time"
ROOT = Path(__file__).resolve().parents[1] / "custom_components/alexa_actionable_notifications"


class Bus:
    def __init__(self):
        self.listeners = {}

    def async_listen(self, name, fn):
        listeners = self.listeners.setdefault(name, [])
        listeners.append(fn)
        return lambda: listeners.remove(fn)

    def async_listen_once(self, name, fn):
        self.on_stop = fn

    def async_fire(self, name, data, **kwargs):
        for fn in list(self.listeners.get(name, [])):
            fn(NS(data=data))


class Questions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bus = Bus()
        self.states = {}
        self.set_state(ECHO, "idle")
        self.set_state(SWITCH, "on")
        self.set_state(PLAYER, "idle")
        self.dialogue = Dialogue()
        self.services = {}
        entry = NS(entry_id="entry", data={"skill_invocation_name": "notification helper"})
        self.record = NS(id="speaker", platform="alexa_media", domain="media_player")
        self.runner = NS(async_run=AsyncMock(), async_unload=AsyncMock())
        self.script = NS(
            async_validate_actions_config=AsyncMock(side_effect=lambda hass, sequence: sequence),
            Script=MagicMock(return_value=self.runner),
        )
        helpers = NS(
            script=self.script,
            config_validation=MagicMock(),
            entity_registry=NS(async_get=lambda hass: NS(async_get=lambda target: self.record)),
            service=NS(
                async_get_config_entry=lambda *args: entry,
                async_register_admin_service=lambda hass, domain, name, fn, **kw:
                    self.services.update({name: fn}),
            ),
        )
        self.enterContext(patch.dict(sys.modules, {
            "_question_test": NS(__path__=[str(ROOT)], __spec__=None),
            "homeassistant": NS(__path__=[]),
            "homeassistant.helpers": helpers,
            "homeassistant.const": NS(ATTR_CONFIG_ENTRY_ID="config_entry_id",
                                      EVENT_HOMEASSISTANT_STOP="stop"),
            "homeassistant.exceptions": NS(ServiceValidationError=ValueError, HomeAssistantError=RuntimeError),
            "homeassistant.core": NS(callback=lambda f: f, SupportsResponse=NS(ONLY=1)),
            "probatio": MagicMock(),
        }))
        self.module = importlib.import_module("_question_test.services_spoken")
        self.transport = importlib.import_module("_question_test.services_transport")
        self.hass = NS(
            bus=self.bus, data={}, services=NS(async_call=self.launch),
            states=NS(get=self.states.get, is_state=lambda key, value: self.states[key].state == value),
        )
        self.module.async_setup_spoken_services(self.hass)
        self.transport.async_setup_transport_services(self.hass)
        self.dialogue.registry = self.module.registry(self.hass)
        self.now = 100.0
        self.dialogue.registry.clock = lambda: self.now
        self.launched = asyncio.Event()

    def set_state(self, key, value, title=None):
        self.states[key] = NS(state=value, attributes={"media_title": title})
        self.bus.async_fire("state_changed", {"entity_id": key, "new_state": self.states[key]})

    async def launch(self, domain, service, data, **kwargs):
        self.token = data["media_content_id"].split()[-1]
        self.dialogue.turn("OpenOffer", OfferToken=self.token)
        self.launched.set()

    def ask(self, **fields):
        data = dict(config_entry_id="entry", alexa_device=ECHO, text="Ready?", timeout=1,
                    require_on=SWITCH, cancel_on_playback=PLAYER,
                    cancel_on_title_change=True, whisper=False)
        data.update(fields)
        return self.services["ask_question"](NS(service="ask_question", context=None, data=data))

    def tearDown(self):
        self.assertFalse(any(self.bus.listeners.values()))
        self.assertFalse(self.hass.data.get(self.module.PENDING))
        self.assertFalse(self.dialogue.registry.offers)
        self.assertFalse(self.dialogue.registry.dispatches)

    def speak(self, **fields):
        data = dict(config_entry_id="entry", alexa_device=ECHO, text="Saved & done.", whisper=True)
        data.update(fields)
        return self.services["speak_follow_up"](NS(context="caller", data=data))

    def visual(self, **fields):
        name = "ask_multiple_choice" if "answers" in fields else "ask_yes_no"
        data = dict(config_entry_id="entry", alexa_device=ECHO, text="Ready?", timeout=1,
                    whisper=False, on_timeout=[{"action": "script.silence"}])
        if name == "ask_yes_no":
            data.update(on_yes=[{"action": "script.accept"}], on_no=[{"action": "script.decline"}])
        data.update(fields)
        return self.services[name](NS(service=name, context="caller", data=data))

    async def start_visual(self, **fields):
        self.now += 5
        self.launched.clear()
        self.dialogue.attrs = {}
        task = asyncio.create_task(self.visual(**fields))
        await asyncio.wait_for(self.launched.wait(), 1)
        return task

    async def test_visual_yes_no_silence_and_explicit_stop(self):
        for intent, action in [("AMAZON.YesIntent", "accept"), ("AMAZON.NoIntent", "decline"),
                               ("timeout", "silence"), ("AMAZON.CancelIntent", None),
                               ("AMAZON.StopIntent", None)]:
            with self.subTest(intent=intent):
                self.script.Script.reset_mock()
                self.runner.async_run.reset_mock()
                self.runner.async_unload.reset_mock()
                task = await self.start_visual()
                self.dialogue.turn(intent)
                self.assertIsNone(await task)
                if not action:
                    self.script.Script.assert_not_called()
                    continue
                self.script.Script.assert_called_once()
                self.assertEqual(self.script.Script.call_args.args[1], [{"action": f"script.{action}"}])
                self.runner.async_run.assert_awaited_once_with(context="caller")
                self.runner.async_unload.assert_awaited_once()

    async def test_visual_choice_runs_only_bound_answer_after_cleanup(self):
        coffee = [{"action": "light.turn_on", "target": {"entity_id": "light.kitchen"}},
                  {"action": "script.coffee"}]
        task = await self.start_visual(
            text="Which drink?", whisper=True, silent_acknowledgement=True,
            answers=[dict(label="Tea", actions=[{"action": "script.tea"}]),
                     dict(label="Coffee", actions=coffee)])
        offer = self.dialogue.registry.offers[self.token]
        self.assertTrue(offer.whisper and offer.silent_acknowledgement)
        self.assertEqual(offer.packet["text"], "Which drink?")
        self.assertEqual(offer.packet["v"], 2)
        self.assertTrue(offer.packet.get("read_options", True))
        self.assertEqual(offer.packet["options"], [
            {"id": "answer_1", "label": "Tea"}, {"id": "answer_2", "label": "Coffee"}])
        self.bus.async_fire("alexa_actionable_notification", dict(
            event_id=offer.packet["event"], offer_id=self.token, event_status="selected",
            event_response_type="ResponseChoice", event_response="answer_1"))

        async def run(**kwargs):
            self.assertFalse(self.dialogue.registry.offers)
            self.assertFalse(self.hass.data[self.module.PENDING])
            self.assertFalse(any(self.bus.listeners.values()))

        self.runner.async_run.side_effect = run
        self.dialogue.turn("Select", Selections="Coffee")
        await task
        self.script.Script.assert_called_once()
        self.assertEqual(self.script.Script.call_args.args[1], coffee)
        self.runner.async_run.assert_awaited_once_with(context="caller")
        self.runner.async_unload.assert_awaited_once()

    async def test_visual_choice_invalid_cancel_empty_and_timeout(self):
        for intent in ["AMAZON.CancelIntent", "invalid", "empty", "timeout"]:
            task = await self.start_visual(answers=[dict(label="Coffee")])
            if intent == "invalid":
                for _ in range(2):
                    self.dialogue.turn("Select", Selections="Milk")
            elif intent == "empty":
                self.dialogue.turn("Select", Selections="Coffee")
            else:
                self.dialogue.turn(intent)
            await task
            if intent != "timeout":
                self.script.Script.assert_not_called()
        self.script.Script.assert_called_once()
        self.assertEqual(self.script.Script.call_args.args[1], [{"action": "script.silence"}])

    async def test_visual_validate_before_speaking(self):
        for labels in [[], [" "], ["Tea", " tea "], ["yes"], ["one"],
                       ["a", "b", "c", "d", "e", "f"]]:
            with self.assertRaises(ValueError):
                await self.visual(answers=[dict(label=label) for label in labels])
        self.script.async_validate_actions_config.side_effect = ValueError("invalid action")
        with self.assertRaisesRegex(ValueError, "invalid action"):
            await self.visual(on_timeout=[], on_no=[])
        self.assertFalse(self.launched.is_set())
        self.script.Script.assert_not_called()

    async def test_visual_only_timeout_when_skill_opened(self):
        self.hass.services.async_call = AsyncMock()
        await self.visual(timeout=1)
        self.script.Script.assert_not_called()
        self.hass.services.async_call = self.launch
        await self.visual(timeout=1)
        self.script.Script.assert_called_once()
        self.assertEqual(self.script.Script.call_args.args[1], [{"action": "script.silence"}])

    async def test_visual_guard_cancel_busy_and_failed_launch_skip_branches(self):
        task = await self.start_visual(answers=[dict(label="Tea", actions=[{"action": "script.tea"}])],
                                       cancel_on_playback=PLAYER)
        with self.assertRaisesRegex(RuntimeError, "busy"):
            await self.visual()
        self.set_state(PLAYER, "playing")
        self.dialogue.turn("Select", Selections="Tea")
        await task
        self.now += 5
        for failure in [RuntimeError(), TimeoutError()]:
            self.hass.services.async_call = AsyncMock(side_effect=failure)
            with self.assertRaisesRegex(RuntimeError, "could not complete"):
                await self.visual()
        self.script.Script.assert_not_called()

    async def test_visual_script_failure_propagates_and_unloads(self):
        self.runner.async_run.side_effect = RuntimeError("branch failed")
        task = await self.start_visual()
        self.dialogue.turn("AMAZON.YesIntent")
        with self.assertRaisesRegex(RuntimeError, "branch failed"):
            await task
        self.script.Script.assert_called_once()
        self.runner.async_unload.assert_awaited_once()

    async def answered(self):
        self.launched.clear()
        task = asyncio.create_task(self.ask(silent_acknowledgement=True))
        await asyncio.wait_for(self.launched.wait(), 1)
        reply = self.dialogue.turn("AMAZON.YesIntent")
        self.assertIsNone(reply.output_speech)
        self.assertEqual((await asyncio.wait_for(task, 1))["status"], "answered")
        self.launched.clear()

    async def test_remaining_delay_shared_by_speech_and_next_question(self):
        await self.answered()
        self.now += 2
        self.hass.services.async_call = AsyncMock()
        waits = []

        async def advance(signals, *, timeout, return_when):
            waits.append(timeout)
            self.now += timeout

        with patch.object(asyncio, "wait", advance):
            await self.speak()
            self.hass.services.async_call.assert_awaited_once_with(
                "notify", "alexa_media", {
                    "target": ECHO, "data": {"method": "speak", "type": "tts"},
                    "message": '<amazon:effect name="whispered">Saved &amp; done.</amazon:effect>',
                }, blocking=True, context="caller")
            self.hass.services.async_call = self.launch
            await self.answered()
        self.assertEqual(waits, [3, 5])

    async def test_event_question_and_reply_guard_the_same_echo(self):
        self.dialogue.registry.protect(ECHO)
        data = dict(config_entry_id="entry", alexa_device=ECHO, event_id="amount",
                    text="How much?", ttl=30, whisper=False, silent_acknowledgement=True)

        async def advance(signals, *, timeout, return_when):
            self.assertFalse(self.dialogue.registry.offers)
            self.assertEqual(timeout, 5)
            self.now += timeout

        with patch.object(asyncio, "wait", advance):
            sent = await self.services["send_actionable_notification"](NS(context=None, data=data))
        self.assertEqual(sent["status"], "submitted")
        self.assertIsNone(self.dialogue.turn("Number", Numbers="80").output_speech)
        self.assertEqual(self.dialogue.events[0]["event_response"], "80")
        self.assertEqual(self.dialogue.registry.cooldowns[ECHO], self.now + 5)
        self.dialogue.registry.shutdown()

    async def test_choice_event_arrives_with_guard_already_active(self):
        name = "ask_spoken_choice"
        data = dict(config_entry_id="entry", alexa_device=ECHO, text="Which drink?", timeout=1,
                    whisper=False, read_options=True, options=[dict(id="tea", label="Tea")])
        task = asyncio.create_task(self.services[name](NS(service=name, context=None, data=data)))
        await asyncio.wait_for(self.launched.wait(), 1)
        observed = []
        unsubscribe = self.bus.async_listen("alexa_actionable_notification", lambda event:
            observed.append((event.data["event_response"], self.dialogue.registry.cooldowns[ECHO])))
        try:
            reply = await self.services["reply_actionable_offer"](NS(context=NS(user_id="owner"), data=dict(
                application="app", user="user", device="echo", session="session", offer_id=self.token,
                response_type="ResponseChoice", response="tea", status="selected", emit=True)))
            self.assertEqual(reply["status"], "delivered")
            self.assertEqual(observed, [("tea", self.now + 5)])
            self.assertEqual((await task)["option_id"], "tea")
        finally:
            unsubscribe()
            self.dialogue.registry.shutdown()

    async def test_failed_launch_and_uncertain_speech_are_not_retried(self):
        submit = AsyncMock(side_effect=RuntimeError("delivery uncertain"))
        self.hass.services.async_call = submit
        self.assertEqual((await self.ask())["status"], "launch_failed")
        submit.assert_awaited_once()
        self.assertFalse(self.dialogue.registry.offers)
        self.assertFalse(self.dialogue.registry.cooldowns)
        submit.reset_mock()
        with self.assertRaises(RuntimeError):
            await self.speak()
        submit.assert_awaited_once()
        self.assertEqual(self.dialogue.registry.cooldowns[ECHO], self.now + 5)

    async def test_other_speaker_runs_during_wait_and_guard_cancels_before_publish(self):
        await self.answered()
        self.set_state("media_player.other", "idle")
        self.hass.services.async_call = AsyncMock()
        waiting = asyncio.create_task(self.ask(timeout=20))
        await asyncio.sleep(0)
        self.assertEqual((await self.ask())["status"], "busy")
        with self.assertRaisesRegex(ValueError, "busy"):
            await self.speak()
        await self.speak(alexa_device="media_player.other", whisper=False)
        self.set_state(SWITCH, "off")
        self.assertEqual((await asyncio.wait_for(waiting, 1))["reason"], "requirement_lost")
        self.hass.services.async_call.assert_awaited_once()
        self.assertEqual(self.hass.services.async_call.call_args.args[2]["target"], "media_player.other")

    async def test_no_speech_over_active_prompt_or_after_replacement(self):
        task = asyncio.create_task(self.ask())
        await asyncio.wait_for(self.launched.wait(), 1)
        with self.assertRaisesRegex(ValueError, "busy"):
            await self.speak()
        self.dialogue.turn("AMAZON.NoIntent")
        await task
        self.hass.services.async_call = AsyncMock()

        async def replace(signals, *, timeout, return_when):
            self.record.id = "another-device"
            self.now += timeout

        with patch.object(asyncio, "wait", replace):
            with self.assertRaisesRegex(ValueError, "changed"):
                await self.speak()
        with self.assertRaisesRegex(ValueError, "plain text"):
            await self.speak(text="<audio/>")
        self.hass.services.async_call.assert_not_awaited()

    async def test_unload_stop_and_caller_timeout_never_launch_late(self):
        await self.answered()
        self.assertEqual((await self.ask(timeout=0.01))["status"], "timeout")
        for stop in (lambda: self.dialogue.registry.revoke_entry("entry"), lambda: self.bus.on_stop(None)):
            waiting = asyncio.create_task(self.speak())
            await asyncio.sleep(0)
            stop()
            with self.assertRaisesRegex(ValueError, "cancelled"):
                await asyncio.wait_for(waiting, 1)
        self.assertFalse(self.launched.is_set())

    async def test_reply_before_launch_returns(self):
        async def instant(*args, **kwargs):
            await self.launch(*args, **kwargs)
            self.dialogue.turn("AMAZON.YesIntent")
        self.hass.services.async_call = instant
        result = await self.ask()
        self.assertEqual(result["event_response"], "ResponseYes")
        self.assertEqual(result["status"], "answered")

    async def test_dialogue_only_accepts_bound_completion(self):
        name = "ask_spoken_choice"
        data = dict(config_entry_id="entry", alexa_device=ECHO, text="Which path?", timeout=1,
                    whisper=False, read_options=False, options=[dict(id="left", label="Left"),
                                                               dict(id="right", label="Right")],
                    dialogue=dict(yes="left", no="right", unsure=None, retry_only=False,
                                  reprompt="Shall we go left?"))
        task = asyncio.create_task(self.services[name](NS(service=name, context=None, data=data)))
        await asyncio.wait_for(self.launched.wait(), 1)
        offer = self.dialogue.registry.offers[self.token]
        event = dict(event_id=offer.packet["event"], offer_id=self.token, target=ECHO,
                     event_response_type="ResponseChoice", event_response="right", event_status="selected")
        self.bus.async_fire("alexa_actionable_notification", event)
        offer.on_reply(dict(event, target="media_player.other"))
        offer.on_reply(dict(event, offer_id="old"))
        self.dialogue.turn("AMAZON.YesIntent")
        self.assertEqual((await task)["option_id"], "left")
        self.assertEqual(self.dialogue.events[0]["target"], ECHO)

    async def test_book_from_offered_titles_only(self):
        task = asyncio.create_task(self.ask(text="Which book?", choices=["Black Beauty", "Treasure Island"]))
        await asyncio.wait_for(self.launched.wait(), 1)
        self.dialogue.turn("Select", Selections="Treasure")
        result = await task
        self.assertEqual((result["status"], result["event_response_type"], result["event_response"],
                          result["choice_index"]), ("answered", "ResponseSelect", "Treasure Island", 1))

    async def test_guards_before_launch(self):
        self.set_state(SWITCH, "off")
        self.assertEqual((await self.ask())["status"], "cancelled")
        self.set_state(SWITCH, "on")
        self.set_state(PLAYER, "playing")
        self.assertEqual((await self.ask())["status"], "cancelled")
        self.assertFalse(self.launched.is_set())

    async def test_interruptions_and_late_answers(self):
        for entity, value, title in [(SWITCH, "off", None), (PLAYER, "playing", None),
                                     (ECHO, "idle", "Other"), (ECHO, "unavailable", None),
                                     (None, None, None)]:
            self.launched.clear()
            self.dialogue.attrs = {}
            task = asyncio.create_task(self.ask())
            await asyncio.wait_for(self.launched.wait(), 1)
            if entity:
                self.set_state(entity, value, title)
            else:
                self.bus.async_fire(self.module.PRIVATE_PUBLISHED, {"target": ECHO, "event_id": "other"})
            self.dialogue.turn("AMAZON.YesIntent")
            self.assertEqual((await task)["status"], "cancelled")
            self.now += 5
            self.assertNotIn(self.token, self.dialogue.registry.offers)
            if entity:
                self.set_state(entity, "on" if entity == SWITCH else "idle")

    async def test_busy_unrelated_event_and_no(self):
        task = asyncio.create_task(self.ask())
        await asyncio.wait_for(self.launched.wait(), 1)
        self.assertEqual((await self.ask())["status"], "busy")
        event_id = self.dialogue.registry.offers[self.token].packet["event"]
        self.bus.async_fire("alexa_actionable_notification", dict(
            event_id=event_id, event_response_type="ResponseYes", event_response="ResponseYes"))
        self.dialogue.turn("AMAZON.NoIntent")
        self.assertEqual((await task)["event_response"], "ResponseNo")

    async def test_terminal_and_invalid_replies(self):
        for intent, slots in [("AMAZON.CancelIntent", {}), ("timeout", {}), ("Number", {"Numbers": "12"})]:
            self.launched.clear()
            self.dialogue.attrs = {}
            task = asyncio.create_task(self.ask())
            await asyncio.wait_for(self.launched.wait(), 1)
            self.dialogue.turn(intent, **slots)
            self.assertEqual((await task)["status"], "cancelled")
            self.now += 5

    async def test_silence(self):
        self.assertEqual((await self.ask())["status"], "timeout")

    async def test_launch_error_after_cancellation_does_not_allow_retry(self):
        async def failed_launch(*args, **kwargs):
            self.set_state(SWITCH, "off")
            raise RuntimeError("delayed delivery error")
        self.hass.services.async_call = failed_launch
        self.assertEqual((await self.ask())["status"], "cancelled")
