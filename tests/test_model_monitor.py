"""Offline Amazon, release gate and Home Assistant notification tests."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "alexa/app"))
import model_monitor as mm
from model_monitor import request as original_request
from model_release import validate


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.core = Mock()
        self.options = dict(skill_id="amzn1.ask.skill.test", model_locale="en-GB",
                            invocation_name="my helper")
        self.auto = dict(smapi_client_id="client", smapi_client_secret="private",
                         smapi_refresh_token="fixture")
        self.request = self.enterContext(patch.object(mm, "request"))

    def monitor(self, **options):
        return mm.Monitor({**self.options, **options}, self.core, self.directory)

    def amazon(self, remote, status="SUCCEEDED", tag='"revision"'):
        update = dict(status=status, errors=[dict(code="BAD_SLOT", message="private")])
        info = dict(lastUpdateRequest=update, eTag="revision")
        self.request.side_effect = [({"access_token": "fixture"}, None),
                                    ({"interactionModel": {"en-GB": info}}, None), (remote, tag)]

    def test_match_requires_success_and_revision_and_content(self):
        monitor = self.monitor(**self.auto)
        remote = deepcopy(monitor.model)
        intents = remote["interactionModel"]["languageModel"]["intents"]
        intents.reverse()
        for status, tag, expected in [
            ("IN_PROGRESS", "revision", "building"), ("FAILED", "revision", "failed"),
            ("SUCCEEDED", None, "unverified"), ("SUCCEEDED", "old", "unverified"),
            ("SUCCEEDED", '"revision"', "current")
        ]:
            self.amazon(remote, status, tag)
            monitor.check()
            self.assertEqual(monitor.status, expected)
            self.assertNotIn("private", json.dumps(monitor.snapshot()))
            if status == "FAILED":
                self.assertIn("BAD_SLOT", monitor.detail)
        self.assertTrue(self.request.call_args.args[1].endswith(
            "/stages/development/interactionModel/locales/en-GB"))
        intents.remove(next(i for i in intents if i["name"] == "AMAZON.FallbackIntent"))
        self.amazon(remote)
        monitor.check()
        self.assertEqual(monitor.status, "rebuild")
        self.assertFalse(monitor.acknowledge())
        monitor.notify()
        self.assertTrue(self.core.call_args.args[0].endswith("/create"))
        self.request.side_effect = TimeoutError("private")
        monitor.check()
        self.assertTrue(monitor.pending)
        self.assertEqual(monitor.status, "unverified")
        self.amazon(monitor.model)
        monitor.check()
        monitor.notify()
        self.assertTrue(self.core.call_args.args[0].endswith("/dismiss"))
        self.assertFalse(self.monitor().pending)

    def test_manual_confirmation_survives_app_updates_only(self):
        monitor = self.monitor(model_locale="")
        monitor.check()
        self.assertFalse(monitor.acknowledge())
        monitor = self.monitor()
        monitor.check()
        self.assertFalse(monitor.pending)
        self.assertTrue(monitor.acknowledge())
        self.assertEqual(self.monitor(backend="adventures").confirmed, "manual")
        for change in [dict(skill_id="different"), dict(model_locale="en-US"),
                       dict(invocation_name="new helper")]:
            self.assertTrue(self.monitor(**change).pending)
        releases = json.loads(mm.RELEASES.read_text())
        with patch.object(mm, "RELEASES") as history:
            history.read_text.return_value = json.dumps([dict(releases[-1], version=2)])
            updated = self.monitor()
            updated.check()
            updated.notify()
            updated.notify()
            self.core.assert_called_once()
            self.assertIn("v2", self.core.call_args.args[1]["message"])
            self.assertTrue(self.monitor().pending)
            self.assertTrue(updated.acknowledge())
            updated.notify()
            self.assertFalse(self.monitor().pending)
        self.request.assert_not_called()

    def test_release_gate(self):
        releases = json.loads(mm.RELEASES.read_text())
        model = json.loads(mm.MODEL.read_text())
        validate(model, releases, releases)
        model["interactionModel"]["languageModel"]["invocationName"] += " changed"
        entry = dict(version=len(releases) + 1, sha256=mm.digest(model),
                     notice="Rebuild required: changed invocation name")
        validate(model, releases + [entry], releases)
        for invalid in [releases, releases[:-1] + [entry], releases + [dict(entry, notice="")],
                        releases + [dict(entry, version=1)], releases + [dict(entry, notice="other")]]:
            with self.assertRaises(ValueError):
                validate(model, invalid, releases)

    def test_no_redirects_or_error_body_leaks(self):
        with patch.object(mm, "HTTPSConnection") as https:
            reply = https.return_value.getresponse.return_value
            reply.status = 302
            with self.assertRaises(ValueError):
                original_request("api.amazon.com", "/auth/o2/token", form={})
            reply.read.assert_not_called()
            https.return_value.close.assert_called_once()
