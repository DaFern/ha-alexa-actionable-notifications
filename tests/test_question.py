"""Exercise the question service and real offer lifecycle with an in-memory HA bus."""

import asyncio
import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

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
        record = NS(platform="alexa_media", domain="media_player")
        helpers = NS(
            config_validation=MagicMock(),
            entity_registry=NS(async_get=lambda hass: NS(async_get=lambda target: record)),
            service=NS(
                async_get_config_entry=lambda *args: entry,
                async_register_admin_service=lambda hass, domain, name, fn, **kw:
                    self.services.update({name: fn}),
            ),
        )
        with patch.dict(sys.modules, {
            "_question_test": NS(__path__=[str(ROOT)], __spec__=None),
            "homeassistant": NS(__path__=[]),
            "homeassistant.helpers": helpers,
            "homeassistant.const": NS(ATTR_CONFIG_ENTRY_ID="config_entry_id",
                                      EVENT_HOMEASSISTANT_STOP="stop"),
            "homeassistant.exceptions": NS(ServiceValidationError=ValueError, HomeAssistantError=RuntimeError),
            "homeassistant.core": NS(callback=lambda f: f, SupportsResponse=NS(ONLY=1)),
            "probatio": MagicMock(),
        }):
            self.module = importlib.import_module("_question_test.services_spoken")
        self.hass = NS(
            bus=self.bus, data={}, services=NS(async_call=self.launch),
            states=NS(get=self.states.get, is_state=lambda key, value: self.states[key].state == value),
        )
        self.module.async_setup_spoken_services(self.hass)
        self.dialogue.registry = self.module.registry(self.hass)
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
        self.assertFalse(self.hass.data[self.module.PENDING])
        self.assertFalse(self.dialogue.registry.offers)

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

    async def test_silence(self):
        self.assertEqual((await self.ask())["status"], "timeout")

    async def test_launch_error_after_cancellation_does_not_allow_retry(self):
        async def failed_launch(*args, **kwargs):
            self.set_state(SWITCH, "off")
            raise RuntimeError("delayed delivery error")
        self.hass.services.async_call = failed_launch
        self.assertEqual((await self.ask())["status"], "cancelled")
