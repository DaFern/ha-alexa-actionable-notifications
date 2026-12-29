"""Offline Amazon, release gate and Home Assistant notification tests."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import parse_qs, urlsplit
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

    def begin(self, monitor):
        start = monitor.connection(dict(action="begin", client="amzn1.application-oa2-client.test"))
        query = parse_qs(urlsplit(start["url"]).query)
        self.assertEqual(query["scope"], ["alexa::ask:skills:read alexa::ask:models:read"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertNotIn(start["ticket"], start["url"])
        return dict(action="finish", ticket=start["ticket"], secret="fixture-secret",
                    url=mm.RETURN_URL + "?code=fixture-code&state=" + query["state"][0])

    def test_wizard_login_refresh_and_disconnect(self):
        monitor = self.monitor()
        finish = self.begin(monitor)
        self.request.return_value = (dict(access_token="short", refresh_token="fixture-long"), None)
        result = monitor.connection(finish)
        self.assertTrue(result["automatic"])
        self.assertNotIn("fixture", json.dumps(result))
        form = self.request.call_args.kwargs["form"]
        self.assertEqual(form["code"], "fixture-code")
        self.assertEqual(form["grant_type"], "authorization_code")
        self.assertIn("code_verifier", form)
        self.assertEqual(monitor.login.path.stat().st_mode & 0o777, 0o600)
        monitor = self.monitor()
        self.assertTrue(monitor.snapshot()["automatic"])
        self.assertFalse(self.monitor(skill_id="other").snapshot()["automatic"])
        self.request.side_effect = [
            (dict(access_token="fresh", refresh_token="rotated"), None),
            ({"interactionModel": {"en-GB": {"lastUpdateRequest": {"status": "IN_PROGRESS"}}}}, None)]
        monitor.check()
        self.assertTrue(monitor.snapshot()["access"])
        self.assertEqual(self.monitor().credentials["refresh_token"], "rotated")
        monitor.connection({"action": "disconnect"})
        self.assertNotIn("rotated", monitor.login.path.read_text())
        self.assertFalse(self.monitor(**self.auto).snapshot()["automatic"])
        self.assertTrue(monitor.acknowledge())

    def test_reject_wrong_return_or_expired_flow(self):
        monitor = self.monitor()
        for variant in ("wrong-state", "wrong-site", "duplicate", "denied", "expired"):
            data = self.begin(monitor)
            if variant == "wrong-state":
                data["url"] += "X"
            elif variant == "wrong-site":
                data["url"] = data["url"].replace("amazonaws.com", "example.org")
            elif variant == "duplicate":
                data["url"] += "&code=other"
            elif variant == "denied":
                data["url"] += "&error=access_denied"
            else:
                with patch("amazon_login.time.monotonic", return_value=float("inf")):
                    with self.assertRaises(ValueError):
                        monitor.connection(data)
            with self.assertRaises(ValueError):
                monitor.connection(data)
        self.request.assert_not_called()

    def test_disconnect_wins_over_inflight_check(self):
        monitor = self.monitor(**self.auto)
        def checking(*args):
            monitor.connection({"action": "disconnect"})
            args[-1]("stale")
            return "current", "stale"
        with patch.object(mm, "verify", checking):
            monitor.check()
        self.assertEqual(monitor.status, "unverified")
        self.assertFalse(self.monitor(**self.auto).snapshot()["automatic"])

    def test_no_redirects_or_error_body_leaks(self):
        with patch.object(mm, "HTTPSConnection") as https:
            reply = https.return_value.getresponse.return_value
            reply.status = 302
            with self.assertRaises(ValueError):
                original_request("api.amazon.com", "/auth/o2/token", form={})
            reply.read.assert_not_called()
            https.return_value.close.assert_called_once()
