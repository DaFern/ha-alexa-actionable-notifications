"""Offline Amazon, release gate and Home Assistant notification tests."""
from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile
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
from model_monitor import profile as original_profile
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
        self.profiler = self.enterContext(patch.object(mm, "profile", return_value=None))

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
            return "current", "stale", "revision"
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

    def test_http_diagnostics_only_expose_known_codes(self):
        monitor = self.monitor(**self.auto)
        with patch.object(mm, "HTTPSConnection") as https:
            reply = https.return_value.getresponse.return_value
            reply.status = 400
            self.request.side_effect = original_request
            for code in ("invalid_grant", "private-code"):
                reply.read.return_value = json.dumps({"error": code, "message": "private detail"})
                monitor.check()
                self.assertIn("Amazon sign-in refresh: HTTP 400", monitor.detail)
                self.assertEqual("invalid_grant" in monitor.detail, code == "invalid_grant")
                self.assertNotIn("private", json.dumps(monitor.snapshot()))
                self.assertFalse(monitor.snapshot()["checking"])

    def test_verification_identifies_failing_step(self):
        monitor = self.monitor(**self.auto)
        auth = (dict(access_token="fixture"), None)
        info = {"lastUpdateRequest": {"status": "SUCCEEDED"}, "eTag": "revision"}
        status = ({"interactionModel": {"en-GB": info}}, None)
        for replies, detail in [
            ([TimeoutError("private")], "Amazon sign-in refresh: Amazon timed out"),
            ([auth, mm.rejection(Mock(status=403)), (monitor.model, "revision")], "Skill access: HTTP 403"),
            ([auth, ({}, None), ({"interactionModel": {"en-US": info, "private": {}}}, None),
              (monitor.model, "revision")], "Reported languages: en-US"),
            ([auth, ({}, None), ({"interactionModel": {"en-GB": {}}}, None),
              (monitor.model, "revision")], "Build status: Unexpected"),
            ([auth, status, mm.rejection(Mock(status=404))], "Model download: HTTP 404"),
            ([auth, status, ({"private": True}, "revision")], "Model download: Unexpected"),
        ]:
            self.request.side_effect = replies
            monitor.check()
            self.assertEqual(monitor.status, "unverified")
            self.assertIn(detail, monitor.detail)
            self.assertNotIn("private", json.dumps(monitor.snapshot()))
            self.assertIsNone(monitor.offer)

    def test_complete_status_fallback_still_requires_matching_revision(self):
        monitor = self.monitor(**self.auto)
        info = {"lastUpdateRequest": {"status": "SUCCEEDED"}, "eTag": "revision"}
        for tag, expected in [("old", "unverified"), ("revision", "current")]:
            self.request.reset_mock()
            self.request.side_effect = [
                (dict(access_token="fixture"), None), ({"manifest": {}}, None),
                ({"interactionModel": {"en-GB": info}}, None), (monitor.model, tag)]
            monitor.check()
            self.assertEqual(monitor.status, expected)
            paths = [call.args[1] for call in self.request.call_args_list]
            self.assertTrue(paths[1].endswith("/status?resource=interactionModel"))
            self.assertTrue(paths[2].endswith("/status"))
            self.assertTrue(paths[3].endswith("/stages/development/interactionModel/locales/en-GB"))

    def test_independent_download_never_authorises_write_or_confirmation(self):
        monitor = self.connect("auto")
        remote = deepcopy(monitor.model)
        monitor.baseline = dict(version=1, digest=mm.digest(mm.normalized(remote["interactionModel"])))
        monitor.release["version"] = 2
        with patch.object(mm.skill_package, "update") as update:
            for expected in (True, False):
                self.request.side_effect = [
                    (dict(access_token="fixture"), None), ({"private-key": "private"}, None),
                    ({"manifest": {"private": True}, "interactionModel": ["private"]}, None),
                    (remote, "revision")]
                monitor.check()
                self.assertIs(monitor.snapshot()["matches"], expected)
                self.assertTrue(monitor.access)
                self.assertEqual(bool(monitor.snapshot()["manual_revision"]), expected)
                self.assertIn("interactionModel:list", monitor.detail)
                self.assertNotIn("private", monitor.detail)
                self.assertEqual(monitor.status, "unverified")
                self.assertIsNone(monitor.offer)
                self.assertIsNone(monitor.confirmed)
                self.assertEqual(monitor.baseline["version"], 1)
                monitor.model["interactionModel"]["languageModel"]["intents"].pop()
            update.assert_not_called()

    def test_profile_transport_only_sends_sample_text(self):
        with patch.object(mm, "HTTPSConnection") as https:
            reply = https.return_value.getresponse.return_value
            reply.status, reply.read.return_value = 200, b'{"selectedIntent":{"name":"Number"}}'
            original_request("api.amazonalexa.com", "/profileNlu", bearer="fixture", utterance="my answer is three")
            method, path, body, headers = https.return_value.request.call_args.args
            self.assertEqual((method, path), ("POST", "/profileNlu"))
            self.assertEqual(json.loads(body), {"utterance": "my answer is three"})
            self.assertEqual(headers["Content-Type"], "application/json")

    def test_silent_probes_check_selected_intent_and_slot_values(self):
        replies = [
            ("AMAZON.YesIntent", {}), ("AMAZON.NoIntent", {}),
            ("Number", {"Numbers": {"value": "0003"}}),
            ("Duration", {"Durations": {"value": "PT10M"}}),
            ("ContinueReading", {}), ("ChooseAnotherBook", {})]
        def run():
            self.request.side_effect = [(dict(selectedIntent=dict(name=n, slots=s)), None)
                                        for n, s in replies]
            return original_profile("skill", "en-GB", "fixture", lambda: True)
        self.assertEqual(run(), dict(passed=6, total=6, failed=[]))
        for call in self.request.call_args_list:
            self.assertEqual(call.args[1], "/v1/skills/skill/stages/development/interactionModel/locales/en-GB/profileNlu")
            self.assertIn("utterance", call.kwargs)
        replies[2] = ("Number", {"Numbers": {"value": "4"}})
        replies[4] = ("AMAZON.FallbackIntent", {})
        self.assertEqual(run()["failed"], ["my answer is three", "continue my book"])
        self.request.side_effect = mm.RequestRejected(403, "private")
        self.assertEqual(original_profile("skill", "en-GB", "fixture", lambda: True),
                         {"error": "Profiler unavailable (HTTP 403)"})

    def test_profile_is_cached_but_cannot_authorise_updates(self):
        monitor = self.connect("auto")
        self.profiler.return_value = dict(passed=6, total=6, failed=[])
        for i in range(3):
            if i == 2:
                monitor.request_check()
            self.request.side_effect = [({"access_token": "fixture"}, None), ({}, None),
                                        ({"manifest": {}}, None), (monitor.model, "rev")]
            monitor.check()
            self.assertEqual(monitor.snapshot()["recognition"]["passed"], 6)
            self.assertIsNone(monitor.baseline)
            self.assertIsNone(monitor.offer)
            self.assertEqual(monitor.status, "unverified")
        self.assertEqual(self.profiler.call_count, 2)
        monitor.connection(dict(action="disconnect"))
        self.assertIsNone(monitor.snapshot()["recognition"])

    def test_manual_revision_and_automatic_confirmation_are_distinct(self):
        monitor = self.connect("auto")

        def without_status(tag):
            self.request.side_effect = [
                (dict(access_token="fixture"), None), ({}, None),
                ({"manifest": {}}, None), (monitor.model, tag)]
            monitor.check()

        without_status("revision")
        key = monitor.snapshot()["manual_revision"]
        self.assertTrue(key)
        self.assertFalse(monitor.acknowledge())
        self.assertFalse(monitor.acknowledge("stale"))
        self.assertTrue(monitor.acknowledge(key))
        monitor = self.monitor()
        without_status("revision")
        self.assertEqual(monitor.confirmed, "manual")
        self.assertIsNone(monitor.baseline)
        self.assertIsNone(monitor.snapshot()["manual_revision"])
        self.amazon(monitor.model)
        monitor.check()
        self.assertEqual(monitor.confirmed, "amazon")
        self.assertTrue(monitor.baseline)
        monitor = self.monitor()
        without_status("revision")
        self.assertEqual(monitor.confirmed, "amazon")
        self.assertEqual(monitor.status, "unverified")
        without_status("new-revision")
        self.assertIsNone(monitor.confirmed)
        self.assertFalse(monitor.acknowledge(key))
        self.assertTrue(monitor.acknowledge(monitor.snapshot()["manual_revision"]))
        self.amazon(monitor.model, "FAILED")
        monitor.check()
        self.assertIsNone(monitor.confirmed)
        self.assertIsNone(monitor.snapshot()["manual_revision"])
        without_status(None)
        self.assertIsNone(monitor.snapshot()["manual_revision"])

    def test_rate_limit_stops_followup_requests(self):
        monitor = self.monitor(**self.auto)
        self.request.side_effect = [(dict(access_token="fixture"), None), mm.rejection(Mock(status=429))]
        monitor.check()
        self.assertEqual(self.request.call_count, 2)
        self.assertIn("HTTP 429", monitor.detail)

    def test_check_progress_and_cooldown(self):
        monitor = self.monitor(**self.auto)
        monitor.request_check()
        self.assertTrue(monitor.snapshot()["queued"])
        observed = []

        def checking(*args):
            monitor.wake.clear()
            monitor.request_check()
            observed.append(monitor.snapshot())
            return "current", "Verified", "revision"

        with patch.object(mm, "verify", checking), patch.object(mm.time, "monotonic") as clock:
            clock.return_value = 100
            monitor.check()
            self.assertTrue(observed[0]["checking"])
            self.assertFalse(observed[0]["queued"])
            self.assertFalse(monitor.wake.is_set())
            self.assertFalse(monitor.snapshot()["checking"])
            self.assertEqual(monitor.snapshot()["cooldown"], 30)
            clock.return_value = 129.9
            self.assertEqual(monitor.snapshot()["cooldown"], 1)
            clock.return_value = 130
            self.assertEqual(monitor.snapshot()["cooldown"], 0)
            monitor.connection({"action": "disconnect"})
            monitor.request_check()
            self.assertFalse(monitor.snapshot()["queued"])

    def connect(self, mode):
        monitor = self.monitor()
        start = monitor.connection(dict(action="begin", client="amzn1.application-oa2-client.test", mode=mode))
        query = parse_qs(urlsplit(start["url"]).query)
        self.assertEqual(query["scope"], ["alexa::ask:skills:readwrite alexa::ask:models:readwrite"])
        self.request.return_value = (dict(access_token="fixture", refresh_token="fixture"), None)
        monitor.connection(dict(action="finish", ticket=start["ticket"], secret="fixture",
                                url=mm.RETURN_URL + "?code=test&state=" + query["state"][0]))
        self.assertEqual(self.monitor().snapshot()["mode"], mode)
        self.assertEqual(self.monitor(model_locale="en-US").snapshot()["mode"], "read")
        return self.monitor()

    def test_initial_starter_requires_fresh_approval_even_without_status(self):
        self.connect("auto")
        monitor = mm.Monitor(self.options, self.core, self.directory, initial=True)
        language = dict(invocationName="hello world", intents=[dict(name="AMAZON.HelpIntent")])
        def check(tag):
            self.request.side_effect = [({"access_token": "fixture"}, None), ({}, None),
                                        ({"manifest": {}}, None),
                                        ({"interactionModel": {"languageModel": language}}, tag)]
            monitor.check()
        with patch.object(mm.skill_package, "update") as update:
            for tag in (None, 'W/"weak"'):
                check(tag)
                self.assertIsNone(monitor.offer)
            language["intents"].append(dict(name="Custom"))
            check("one")
            self.assertIsNone(monitor.offer)
            language["intents"].pop()
            check("one")
            self.assertEqual(monitor.snapshot()["starter"], "hello world")
            self.assertTrue(monitor.approve(monitor.offer))
            check("two")
            update.assert_not_called()
            self.assertTrue(monitor.approve(monitor.offer))
            check("two")
            update.assert_called_once()
            self.assertTrue(update.call_args.args[5]({"languageModel": language}))
            self.assertFalse(update.call_args.args[5]({"languageModel": dict(language, types=["custom"])}))
            self.assertIsNone(monitor.baseline)
            self.amazon(monitor.model)
            monitor.check()
            self.assertTrue(monitor.matches)
            self.assertIsNone(monitor.offer)
            update.assert_called_once()

    def test_approval_bound_to_remote_model_and_disconnect(self):
        monitor = self.connect("ask")
        remote = deepcopy(monitor.model)
        intents = remote["interactionModel"]["languageModel"]["intents"]
        with patch.object(mm.skill_package, "update") as update:
            for _ in range(2):
                intents.pop()
                self.amazon(remote)
                monitor.check()
                update.assert_not_called()
                self.assertFalse(monitor.approve("stale"))
                self.assertTrue(monitor.approve(monitor.offer))
                self.assertFalse(monitor.approve(monitor.offer))
            self.amazon(remote)
            monitor.check()
            update.assert_called_once()
            self.assertEqual(monitor.status, "building")
            monitor.connection(dict(action="disconnect"))
            self.assertFalse(monitor.approve("stale"))

    def test_auto_requires_verified_older_release_and_blocks_replay(self):
        monitor = self.connect("auto")
        old = deepcopy(monitor.model)
        self.amazon(old)
        monitor.check()
        with patch.object(mm, "RELEASES") as history:
            history.read_text.return_value = '[{"version":2,"notice":"test"}]'
            monitor = self.monitor()
            monitor.model["interactionModel"]["languageModel"]["intents"].pop()
            custom = deepcopy(old)
            custom["interactionModel"]["languageModel"]["intents"].append({"name": "Custom"})
            with patch.object(mm.skill_package, "update", side_effect=TimeoutError) as update:
                self.amazon(custom)
                monitor.check()
                self.assertTrue(monitor.offer)
                update.assert_not_called()
                self.amazon(old)
                monitor.check()
                update.assert_called_once()
                resumed = self.monitor()
                resumed.model = monitor.model
                self.amazon(old)
                resumed.check()
                update.assert_called_once()
                self.assertTrue(resumed.offer)

    def test_development_package_backup_and_import(self):
        monitor = self.connect("ask")
        old = deepcopy(monitor.model)
        old["interactionModel"]["languageModel"]["intents"].pop()
        self.amazon(old)
        monitor.check()
        self.assertTrue(monitor.approve(monitor.offer))
        archive = BytesIO()
        with ZipFile(archive, "w") as package:
            package.writestr("skill.json", b'{"manifest":{}}')
            package.writestr("interactionModels/custom/en-US.json", b"untouched")
            package.writestr("interactionModels/custom/en-GB.json", json.dumps(old))
        url = "https://example.s3.amazonaws.com/test?signature=fixture"
        responses = [
            (b"", "/v1/skills/exports/123"),
            (json.dumps(dict(status="SUCCEEDED", skill=dict(location=url, eTag="rev"))), None),
            (archive.getvalue(), None), (json.dumps(dict(uploadUrl=url)), None), (b"", None),
            (b"", "/v1/skills/imports/456")]
        self.amazon(old)
        with patch.object(mm.skill_package, "exchange", side_effect=responses) as exchange:
            monitor.check()
        calls = [call.args for call in exchange.call_args_list]
        self.assertEqual(monitor.status, "building")
        self.assertTrue(calls[0][2].endswith("/stages/development/exports"))
        self.assertEqual(calls[5][2], "/v1/skills/amzn1.ask.skill.test/imports")
        self.assertEqual(calls[5][4]["If-Match"], "rev")
        self.assertEqual(calls[4][4], {})
        with ZipFile(BytesIO(calls[4][5])) as candidate:
            self.assertEqual(candidate.read("skill.json"), b'{"manifest":{}}')
            self.assertEqual(candidate.read("interactionModels/custom/en-US.json"), b"untouched")
            self.assertEqual(json.loads(candidate.read("interactionModels/custom/en-GB.json")), monitor.model)
        self.assertEqual(next(self.directory.glob("*.zip")).read_bytes(), archive.getvalue())
        for reply, expected in [(TimeoutError(), "unknown"), ((b'{"status":"IN_PROGRESS"}', None), "tracking"),
                                ((b'{"status":"SUCCEEDED","skill":{"resources":[{"name":"interactionModels.en_GB","status":"SUCCEEDED"}]}}', None), "imported")]:
            monitor = self.monitor()
            self.assertNotIn("/imports/", json.dumps(monitor.snapshot()))
            self.amazon(monitor.model if expected == "imported" else old)
            with patch.object(mm.skill_package, "exchange", side_effect=[reply]) as poll:
                monitor.check()
                poll.assert_called_once()
                self.assertEqual(poll.call_args.args[1:3], ("GET", "/v1/skills/imports/456"))
            self.assertEqual(monitor.snapshot()["import_result"], expected)
            self.assertIsNone(monitor.offer)
        self.assertIsNone(self.monitor().job)
        self.assertEqual(monitor.status, "current")
        monitor.notify()
        self.assertTrue(self.core.call_args.args[0].endswith("/dismiss"))

    def test_resource_results_are_locale_specific(self):
        for locale, status, expected in [("en-US", "SUCCEEDED", "package_only"),
                                         ("en-GB", "FAILED", "failed"), ("en-GB", "SKIPPED", "failed")]:
            row = dict(name="interactionModels." + locale, status=status)
            response = json.dumps(dict(status="SUCCEEDED", skill=dict(resources=[row])))
            with patch.object(mm.skill_package, "exchange", return_value=(response, None)):
                self.assertEqual(mm.skill_package.import_status("fixture", "/v1/skills/imports/job",
                                                               "skill", "en-GB"), expected)

    def test_unsafe_exports_and_storage_rejected(self):
        with patch.object(mm.skill_package, "exchange") as exchange:
            for url in ("http://s3.amazonaws.com/x", "https://s3.amazonaws.com.invalid/x"):
                with self.assertRaises(ValueError):
                    mm.skill_package.transfer(url)
            exchange.assert_not_called()
        for name in ("../skill.json", "skill.json"):
            buf = BytesIO()
            with ZipFile(buf, "w") as package:
                package.writestr(name, b"{}")
                package.writestr("interactionModels/custom/en-GB.json", b'{"interactionModel":{}}')
            with self.assertRaises(ValueError):
                mm.skill_package.edit(buf.getvalue(), "en-GB", {}, lambda item: False)
