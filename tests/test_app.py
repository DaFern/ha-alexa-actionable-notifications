"""Offline HTTPS-termination boundary tests with a disposable signing authority."""
import base64
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sys
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from OpenSSL import crypto
from waitress import create_server

from dialogue import ROOT, OfferRegistry, correlated

sys.path.insert(0, str(ROOT.parent / "alexa/app"))
import server
import self_config
import verification

SKILL = "amzn1.ask.skill.test"
ORIGIN = "https://home.example.org"
CERT = "https://s3.amazonaws.com/echo.api/echo-api-cert.pem"
VALUES = server.settings(dict(skill_id=SKILL, ha_url=ORIGIN))


def certificate(name, key, ca=None, issuer_key=None, expired=False):
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    now = datetime.now(timezone.utc)
    return (x509.CertificateBuilder().subject_name(subject)
            .issuer_name(ca.subject if ca else subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=2))
            .not_valid_after(now + timedelta(days=-1 if expired else 1))
            .add_extension(x509.BasicConstraints(ca=ca is None, path_length=None), True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False)
            .sign(issuer_key or key, hashes.SHA256()))


def pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM)


class App(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ca_key = rsa.generate_private_key(65537, 2048)
        cls.ca = certificate("Offline CA", cls.ca_key)
        cls.key = rsa.generate_private_key(65537, 2048)
        cls.leaf = certificate("echo-api.amazon.com", cls.key, cls.ca, cls.ca_key)

    def setUp(self):
        def trust(store, path):
            store.add_cert(crypto.X509.from_cryptography(self.ca))

        self.enterContext(patch.object(crypto.X509Store, "load_locations", trust))
        self.download = self.enterContext(patch.object(
            verification, "download_chain", return_value=pem(self.leaf)))
        user = {"userId": "member", "accessToken": "offline-only"}
        self.event = {
            "version": "1.0",
            "session": {"application": {"applicationId": SKILL}, "new": True,
                        "sessionId": "s", "user": user, "attributes": {}},
            "context": {"System": {"application": {"applicationId": SKILL}, "user": user,
                                   "device": {"deviceId": "echo", "supportedInterfaces": {}}}},
            "request": {"type": "IntentRequest", "locale": "en-US", "requestId": "r",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "intent": {"name": "OpenOffer", "slots": {}}},
        }

    def listen(self, app):
        http = create_server(app, host="127.0.0.1", port=0, asyncore_loop_timeout=0.05)
        thread = Thread(target=http.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 1)
        self.addCleanup(http.close)
        # LIFO: finish worker callbacks before closing their wakeup pipe.
        self.addCleanup(http.task_dispatcher.shutdown)
        return http.effective_port

    def send(self, port, method="POST", path=server.PUBLIC_PATH, body=b"", **headers):
        connection = HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            connection.request(method, path, body, {"Content-Type": "application/json", **headers})
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def submit(self, port, suffix=b"", url=CERT):
        body = json.dumps(self.event).encode()
        signature = self.key.sign(body, padding.PKCS1v15(), hashes.SHA256())
        return self.send(port, body=body + suffix, **{
            "SignatureCertChainUrl": url, "Signature-256": base64.b64encode(signature).decode(),
        })

    def test_signed_conversation(self):
        registry = OfferRegistry()
        token = registry.publish("entry", "media_player.mock", "Ready?", "demo", whisper=True)
        self.event["request"]["intent"]["slots"]["OfferToken"] = {"name": "OfferToken", "value": token}
        events = []

        def call(client, action, body):
            self.assertEqual(client.endpoint, ORIGIN + "/api/services/music_assistant_chapters/")
            self.assertEqual(client.token, "offline-only")
            offer = body.pop("offer_id")
            if action == "claim_actionable_offer":
                return registry.claim(offer, owner="owner", **body)
            self.assertEqual(action, "reply_actionable_offer")
            events.append(registry.complete(offer, owner="owner", **body))
            return {"status": "delivered"}

        evidence = set()
        port = self.listen(server.public_app(dict(VALUES, backend="music_assistant_chapters"), evidence.add))
        with patch.object(correlated.Client, "call", call):
            self.assertEqual(self.send(port, body=b"{}")[0], 400)
            self.assertFalse(evidence)
            status, raw = self.submit(port)
            self.assertEqual(evidence, {"signed", "linked"})
            self.assertEqual(status, 200)
            self.assertNotIn(b"offline-only", raw)
            first = json.loads(raw)
            self.assertIn('name="whispered">Ready?', first["response"]["outputSpeech"]["ssml"])
            self.event["session"].update(new=False, attributes=first["sessionAttributes"])
            self.event["request"].update(requestId="reply", intent={"name": "AMAZON.YesIntent"})
            status, raw = self.submit(port)
            self.assertEqual(evidence, {"signed", "linked", "answered"})
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(raw)["response"]["shouldEndSession"])
            self.assertEqual(self.submit(port), (400, b""))
        self.assertEqual([event["event_response"] for event in events], ["ResponseYes"])
        self.download.assert_called_once_with(CERT)

    def test_cancelled_is_not_an_answer(self):
        evidence = set()
        port = self.listen(server.public_app(VALUES, evidence.add))
        registry = OfferRegistry()
        token = registry.publish("entry", "media_player.mock", "Ready?", "demo")
        self.event["request"]["intent"]["slots"]["OfferToken"] = {"name": "OfferToken", "value": token}
        with patch.object(correlated.Client, "call", side_effect=[
                {"packet": {"text": "Ready?", "event": "demo"}, "expires_in": 30},
                {"status": "delivered"}]) as call:
            first = json.loads(self.submit(port)[1])
            self.event["session"].update(new=False, attributes=first["sessionAttributes"])
            self.event["request"].update(requestId="cancel", intent={"name": "AMAZON.CancelIntent"})
            self.assertEqual(self.submit(port)[0], 200)
            self.assertEqual(call.call_count, 2)
            self.assertEqual(evidence, {"signed", "linked"})

    def test_number_diagnostics_across_signed_requests(self):
        port = self.listen(server.public_app(VALUES))
        token = "9" * 32
        claim = {"packet": {"text": "Private question?", "event": "private_event"}, "expires_in": 45}
        number = {"name": "Numbers", "slotValue": {"type": "Simple", "value": "9876.5"}}

        def response(result):
            return SimpleNamespace(status=200, data=json.dumps({"service_response": result}).encode())

        for result, expected in [(response({"status": "delivered"}), "delivered"),
                                 (response({"status": "private_reason"}), "rejected"),
                                 (SimpleNamespace(status=401), "auth_error"),
                                 (OSError("private transport details"), "transport_error")]:
            with self.subTest(expected=expected), redirect_stdout(StringIO()) as output, \
                    patch.object(correlated.urllib3.PoolManager, "request",
                                 side_effect=[response(claim), result]) as http:
                self.event["session"].update(new=True, attributes={})
                self.event["request"].update(requestId="open-" + expected, intent={
                    "name": "OpenOffer", "slots": {"OfferToken": {"name": "OfferToken", "value": token}}})
                first = json.loads(self.submit(port)[1])
                self.event["session"].update(new=False, attributes=first["sessionAttributes"])
                self.event["request"].update(requestId="reply-" + expected, intent={
                    "name": "Number", "slots": {"Numbers": number}})
                status, raw = self.submit(port)
                self.assertEqual(status, 200)
                self.assertTrue(json.loads(raw)["response"]["shouldEndSession"])
                self.assertEqual(http.call_count, 2)
                self.assertEqual(json.loads(http.call_args.kwargs["body"])["response"], "9876.5")
                opened, answered = output.getvalue().splitlines()
                self.assertRegex(opened, r"^notification_skill turn=open number=none action=claim "
                                         r"ha=claimed result=response_ready session=open ms=\d+$")
                outcome = "response_ready" if expected == "delivered" else "handler_error"
                self.assertRegex(answered, r"^notification_skill turn=number number=nested action=reply "
                                           rf"ha={expected} result={outcome} session=close ms=\d+$")

    def test_reject_unverified_requests_before_dispatch(self):
        with patch.object(server, "build_handler") as builder:
            port = self.listen(server.public_app(VALUES))
            self.assertEqual(self.send(port, body=b"{}"), (400, b""))
            for url in ("http://s3.amazonaws.com/echo.api/key.pem", CERT + "?other",
                        "https://example.org/echo.api/key.pem", CERT.replace("echo.api/", "echo.api/../")):
                self.assertEqual(self.submit(port, url=url), (400, b""))
            self.download.assert_not_called()
            self.assertEqual(self.submit(port, suffix=b" "), (400, b""))
            for section in (self.event["context"]["System"], self.event["session"]):
                with patch.dict(section["application"], applicationId="another-skill"):
                    self.assertEqual(self.submit(port), (400, b""))
            for delta in (-180, 180):
                stamp = datetime.now(timezone.utc) + timedelta(seconds=delta)
                self.event["request"]["timestamp"] = stamp.isoformat()
                self.assertEqual(self.submit(port), (400, b""))
            builder.return_value.assert_not_called()

    def test_untrusted_expired_and_wrong_names(self):
        foreign_key = rsa.generate_private_key(65537, 2048)
        foreign = certificate("Foreign", foreign_key)
        untrusted = certificate("echo-api.amazon.com", self.key, foreign, foreign_key)
        with self.assertRaises(crypto.X509StoreContextError):
            verification.signing_key(pem(untrusted) + pem(foreign))
        with self.assertRaises(crypto.X509StoreContextError):
            verification.signing_key(pem(certificate(
                "echo-api.amazon.com", self.key, self.ca, self.ca_key, expired=True)))
        with self.assertRaises(ValueError):
            verification.signing_key(pem(certificate(
                "other.example.org", self.key, self.ca, self.ca_key)))

    def test_setup_is_private(self):
        values = server.settings({"ignored": "private"})
        public = self.listen(server.public_app(values))
        guide = server.ingress_app(values, "test-host", lambda: True)
        admin = self.listen(guide)
        self.assertEqual(self.send(public), (503, b""))
        for route in [*server.ASSETS, "/settings.json", "/health"]:
            self.assertEqual(self.send(public, "GET", route), (404, b""))
            self.assertEqual(self.send(admin, "GET", route,
                                       **{"X-Forwarded-For": server.SUPERVISOR}), (403, b""))
            with patch.object(server, "SUPERVISOR", "127.0.0.1"):
                status, raw = self.send(admin, "GET", route)
                self.assertEqual(status, 200)
                if route == "/settings.json":
                    self.assertNotIn(b"private", raw)
                    settings = json.loads(raw)
                    self.assertFalse(settings["configured"])
                    self.assertEqual(set(settings["locales"]), {"en-GB", "en-US", "en-CA", "en-AU", "en-IN"})
                    self.assertEqual(set(settings["options"]), {"skill_id", "ha_url", "invocation_name", "backend"})
                if route == "/model.json":
                    self.assertIn("languageModel", json.loads(raw)["interactionModel"])

    def test_invalid_settings_keep_endpoint_closed(self):
        for key, value in (("skill_id", ""), ("backend", "unknown"),
                           ("ha_url", "https://example.org/path"), ("ha_url", "http://example.org"),
                           ("ha_url", "https://user@example.org"), ("invocation_name", "not  valid")):
            with self.subTest(key=key):
                self.assertFalse(server.configured({**VALUES, key: value}))


class Wizard(unittest.TestCase):
    listen = App.listen
    send = App.send

    def setUp(self):
        self.initial = server.settings({})
        self.controller = self_config.SelfConfig(self.initial)
        self.port = self.listen(server.ingress_app(self.initial, "app", lambda: True, self.controller))
        self.request = self.enterContext(patch.object(self_config, "_request"))
        self.timer = self.enterContext(patch.object(self_config.threading, "Timer"))
        self.enterContext(patch.object(server, "SUPERVISOR", "127.0.0.1"))
        self.boot = json.loads(self.send(self.port, "GET", "/settings.json")[1])["boot"]

    def test_step_three_bound_to_draft_and_endpoint_stays_closed(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        port = self.listen(server.ingress_app(self.initial, "app", lambda: True, directory=directory))
        def settings():
            return json.loads(self.send(port, "GET", "/settings.json")[1])
        headers = {"X-Setup-Boot": settings()["boot"]}
        draft = dict(skill_id=VALUES["skill_id"], invocation_name="my helper", model_locale="en-GB")
        with patch.object(server.Monitor, "run"):
            for data, expected in [(dict(draft, model_locale="invalid"), 409), (draft, 200)]:
                status, body = self.send(port, path="/prepare-model", body=json.dumps(data).encode(), **headers)
                self.assertEqual(status, expected)
            target = json.loads(body)["setup_target"]
            self.assertFalse(settings()["configured"])
            self.assertEqual(settings()["options"], self.initial)
            login = dict(path="/amazon-login", body=b'{"action":"begin","client":"amzn1.application-oa2-client.test","mode":"auto"}')
            self.assertEqual(self.send(port, **login, **headers)[0], 409)
            headers["X-Model-Target"] = target
            self.assertEqual(self.send(port, **login, **headers)[0], 403)
            self.assertEqual(self.send(port, **login, **headers, Origin=ORIGIN)[0], 200)
            self.request.assert_not_called()

    def apply(self, options=VALUES, **headers):
        return self.send(self.port, path="/apply", body=json.dumps(options).encode(),
                         **{"X-Setup-Boot": self.boot, **headers})

    def test_prerequisites_are_private_before_configuration(self):
        path = "/prerequisites.json"
        public = self.listen(server.public_app(self.initial))
        alternate = self.listen(server.ingress_app(dict(self.initial, backend="adventures"),
                                                  "app", lambda: True))
        with patch.object(server, "core") as core:
            self.assertEqual(self.send(public, "GET", path)[0], 404)
            with patch.object(server, "SUPERVISOR", "192.0.2.1"):
                self.assertEqual(self.send(self.port, "GET", path)[0], 403)
            self.assertEqual(self.send(self.port, "POST", path)[0], 405)
            self.assertEqual(self.send(alternate, "GET", path)[0], 503)
            core.assert_not_called()
            core.side_effect = [["alexa_media"], [], []]
            self.assertEqual(json.loads(self.send(self.port, "GET", path)[1]),
                             {"media": "configure", "companion": "missing", "echoes": None})
            self.assertEqual([c.args for c in core.call_args_list], [
                ("config/config_entries/flow_handlers",),
                ("config/config_entries/entry?domain=alexa_media",),
                ("config/config_entries/entry?domain=alexa_actionable_notifications",)])
        self.request.assert_not_called()

    def test_prerequisites_refresh_with_minimal_data(self):
        media = dict(domain="alexa_media", title="private@example.org", state="loaded")
        companion = dict(EchoTrial.entry, title="My Helper")
        with patch.object(server, "core") as core:
            core.side_effect = [
                ["alexa_media", server.BACKENDS[0]], [media], [], [],
                ["alexa_media", server.BACKENDS[0]], [media], [EchoTrial.speaker], [companion],
            ]
            def read():
                return json.loads(self.send(self.port, "GET", "/prerequisites.json")[1])
            self.assertEqual(read(), {"media": "loaded", "echoes": 0, "companion": "configure"})
            self.assertEqual(read(), {"media": "loaded", "echoes": 1, "companion": "loaded",
                                      "invocation": "my helper"})
            self.assertFalse(any(c.args[0].startswith("services/") for c in core.call_args_list))
        self.request.assert_not_called()

    def test_prerequisites_distinguish_unavailable_from_missing(self):
        media = dict(domain="alexa_media", state="loaded")
        with patch.object(server, "core") as core:
            for responses, expected in [
                ([TimeoutError(), [], TimeoutError()], ("unknown", "unknown")),
                ([[], [dict(media, state="setup_retry")], [dict(EchoTrial.entry, state="not_loaded")]],
                 ("inactive", "inactive")),
                ([[], [media], TimeoutError(), [EchoTrial.entry] * 2], ("loaded", "check_name")),
                ([[], [media], [{"unexpected": "private"}], [dict(EchoTrial.entry, title="!bad")]],
                 ("loaded", "check_name")),
            ]:
                with self.subTest(expected=expected):
                    core.side_effect = responses
                    self.assertEqual(server.prerequisites(), {
                        "media": expected[0], "companion": expected[1], "echoes": None})

    def test_private_boot_bound_writes_only(self):
        public = self.listen(server.public_app(VALUES))
        self.assertEqual(self.send(public, path="/apply", body=b"{}")[0], 404)
        with patch.object(server, "SUPERVISOR", "192.0.2.1"):
            self.assertEqual(self.apply(**{"X-Forwarded-For": "192.0.2.1"})[0], 403)
        self.assertEqual(self.send(self.port, path="/apply", body=b"{}")[0], 403)
        self.assertEqual(self.apply(**{"X-Setup-Boot": "stale"})[0], 403)
        self.assertEqual(self.apply(**{"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.apply(**{"Content-Type": "text/plain"})[0], 400)
        for invalid in [[], {}, dict(VALUES, ha_url="http://example.org"),
                        dict(VALUES, skill_id=None), dict(VALUES, backend="unexpected"),
                        dict(VALUES, extra="unexpected"), dict(VALUES, invocation_name="a" * 5000)]:
            self.assertEqual(self.apply(invalid)[0], 400)
        self.request.assert_not_called()
        self.timer.assert_not_called()

    def test_model_confirmation_requires_current_ingress_session(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        monitor = server.Monitor(dict(VALUES, model_locale="en-GB"), server.core, directory)
        monitor.check()
        port = self.listen(server.ingress_app(VALUES, "app", lambda: True, monitor=monitor))
        boot = json.loads(self.send(port, "GET", "/settings.json")[1])["boot"]
        args = dict(path="/model-action", body=b'{"action":"acknowledge"}')
        public = self.listen(server.public_app(VALUES))
        self.assertEqual(self.send(public, **args)[0], 404)
        self.assertEqual(self.send(port, **args, **{"X-Setup-Boot": self.boot})[0], 403)
        self.assertIsNone(monitor.confirmed)
        status, body = self.send(port, **args, **{"X-Setup-Boot": boot})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["confirmed"], "manual")
        update = dict(path="/model-action", body=b'{"action":"update","revision":"stale"}')
        self.assertEqual(self.send(port, **update, **{"X-Setup-Boot": boot})[0], 403)
        self.assertEqual(self.send(port, **update, **{"X-Setup-Boot": boot, "Origin": ORIGIN})[0], 409)
        self.assertEqual(self.send(public, **update)[0], 404)
        self.request.assert_not_called()

    def test_settings_preserve_private_model_options(self):
        self.controller.initial = dict(self.initial, smapi_refresh_token="private")
        public = dict(VALUES, model_locale="en-GB")
        self.request.side_effect = [self.controller.initial, {}, {**self.controller.initial, **public}]
        self.assertEqual(self.apply(dict(public, smapi_refresh_token="replace"))[0], 400)
        self.assertEqual(self.apply(dict(public, model_locale="unknown"))[0], 400)
        self.assertEqual(json.loads(self.apply(public)[1]), {"state": "restarting"})
        self.assertNotIn(b"private", self.send(self.port, "GET", "/settings.json")[1])

    def test_save_readback_then_single_restart(self):
        self.request.side_effect = [self.initial, {}, VALUES, {}]
        self.assertEqual(json.loads(self.apply()[1]), {"state": "restarting"})
        self.assertEqual(json.loads(self.apply()[1]), {"state": "restarting"})
        self.timer.assert_called_once()
        self.timer.return_value.start.assert_called_once()
        self.timer.call_args.args[1]()
        self.assertEqual([c.args for c in self.request.call_args_list], [
            ("GET", "options/config"), ("POST", "options", {"options": VALUES}),
            ("GET", "options/config"), ("POST", "restart")])
        current = json.loads(self.send(self.port, "GET", "/settings.json")[1])
        self.assertFalse(current["configured"])
        self.assertEqual(current["apply_state"], "restarting")
        new = self.listen(server.ingress_app(VALUES, "app", lambda: True,
                                            self_config.SelfConfig(VALUES), {"signed"}))
        fresh = json.loads(self.send(new, "GET", "/settings.json")[1])
        self.assertNotEqual(fresh["boot"], self.boot)
        self.assertTrue(fresh["configured"] and fresh["running"])
        self.assertEqual(fresh["options"], VALUES)
        self.assertEqual(fresh["evidence"], ["signed"])

    def test_pending_external_edits_preserved(self):
        self.request.return_value = dict(self.initial, invocation_name="other setup")
        self.assertEqual(json.loads(self.apply()[1]), {"state": "conflict"})
        self.request.assert_called_once_with("GET", "options/config")
        self.timer.assert_not_called()

    def test_unconfirmed_save_never_restarted_or_replayed(self):
        for failure in [[self.initial, TimeoutError()], [self.initial, {}, self.initial]]:
            controller = self_config.SelfConfig(self.initial)
            self.request.reset_mock()
            self.request.side_effect = failure
            self.assertEqual(controller.apply(VALUES), "unconfirmed")
            self.assertEqual(controller.apply(VALUES), "unconfirmed")
            self.assertEqual(self.request.call_count, len(failure))
        self.timer.assert_not_called()


class EchoTrial(unittest.TestCase):
    listen = App.listen
    send = App.send
    entry = dict(domain="alexa_actionable_notifications", title="notification helper",
                 state="loaded", entry_id="entry")
    speaker = dict(id="media_player.kitchen", name="Kitchen")

    def setUp(self):
        self.enterContext(patch.object(server, "SUPERVISOR", "127.0.0.1"))
        self.core = self.enterContext(patch.object(server, "core"))
        self.port = self.listen(server.ingress_app(VALUES, "app", lambda: True))
        self.boot = json.loads(self.send(self.port, "GET", "/settings.json")[1])["boot"]

    def submit(self, **fields):
        payload = {"echo": self.speaker["id"], "whisper": False, **fields}
        return self.send(self.port, path="/trial", body=json.dumps(payload).encode(),
                         **{"X-Setup-Boot": self.boot})

    def test_only_private_preset_requests(self):
        public = self.listen(server.public_app(VALUES))
        self.assertEqual(self.send(public, path="/trial")[0], 404)
        self.assertEqual(self.send(public, "GET", "/echoes.json")[0], 404)
        with patch.object(server, "SUPERVISOR", "192.0.2.1"):
            self.assertEqual(self.submit()[0], 403)
            self.assertEqual(self.send(self.port, "GET", "/echoes.json")[0], 403)
        self.assertEqual(self.send(self.port, path="/trial", body=b"{}",
                                   **{"X-Setup-Boot": self.boot, "Sec-Fetch-Site": "cross-site"})[0], 403)
        for fields in [dict(text="different"), dict(config_entry_id="other"),
                       dict(whisper="false"), dict(echo=[self.speaker["id"]])]:
            self.assertEqual(self.submit(**fields)[0], 400)
        self.boot = "previous"
        self.assertEqual(self.submit()[0], 403)
        for values in [server.settings({}), dict(VALUES, backend="adventures")]:
            self.port = self.listen(server.ingress_app(values, "app", lambda: True))
            self.boot = json.loads(self.send(self.port, "GET", "/settings.json")[1])["boot"]
            self.assertEqual(self.submit()[0], 503)
            self.assertEqual(self.send(self.port, "GET", "/echoes.json")[0], 503)
        self.core.assert_not_called()

    def test_discovery_and_answer(self):
        entries = [self.entry, dict(self.entry, title="another skill", entry_id="other")]
        self.core.side_effect = [entries, [self.speaker], entries, [self.speaker],
                                 {"changed_states": ["private"], "service_response": {
                                     "status": "answered", "option_id": "coffee", "event_id": "private"}}]
        self.assertEqual(json.loads(self.send(self.port, "GET", "/echoes.json")[1]),
                         {"status": "ready", "echoes": [self.speaker]})
        self.assertEqual(self.core.call_count, 2)
        self.assertEqual(json.loads(self.submit(whisper=True)[1]),
                         {"status": "answered", "option_id": "coffee"})
        self.core.assert_called_with("services/alexa_actionable_notifications/ask_spoken_choice?return_response", {
            "config_entry_id": "entry", "alexa_device": "media_player.kitchen",
            "text": "Tea or coffee?", "whisper": True, "timeout": 30, "read_options": False,
            "options": [dict(id="tea", label="Tea"), dict(id="coffee", label="Coffee")],
        }, timeout=40)

    def test_no_guessing_or_stale_speakers(self):
        for entries in [[], [self.entry, self.entry], [dict(self.entry, state="not_loaded")],
                        [dict(self.entry, title="another skill")]]:
            self.core.side_effect = [entries]
            self.assertEqual(json.loads(self.submit()[1]), {"status": "integration"})
        self.core.side_effect = [[self.entry], [self.speaker], [self.entry], []]
        self.assertEqual(json.loads(self.send(self.port, "GET", "/echoes.json")[1])["status"], "ready")
        self.assertEqual(json.loads(self.submit()[1]), {"status": "missing"})
        self.assertFalse(any(c.args[0].startswith("services/") for c in self.core.call_args_list))

    def test_failure_is_not_an_answer_or_a_retry(self):
        for outcome, expected in [(TimeoutError("private"), "unconfirmed"),
                                  ({"service_response": {"status": "answered", "option_id": "other"}}, "unconfirmed"),
                                  ({"service_response": {"status": "invalid_answer"}}, "invalid_answer"),
                                  ({"service_response": {"status": "timeout"}}, "timeout")]:
            self.core.reset_mock()
            self.core.side_effect = [[self.entry], [self.speaker], outcome]
            self.assertEqual(json.loads(self.submit()[1]), {"status": expected})
            self.assertEqual(self.core.call_count, 3)


class SupervisorTransport(unittest.TestCase):
    def test_core_proxy(self):
        with patch.dict(server.os.environ, {"SUPERVISOR_TOKEN": "fixture"}, clear=True), \
                patch.object(server, "HTTPConnection") as connection:
            http = connection.return_value
            reply = http.getresponse.return_value
            reply.status = 200
            reply.read.return_value = b"[]"
            self.assertEqual(server.core("template", {"template": server.ECHOES}), [])
            connection.assert_called_once_with("supervisor", timeout=5)
            method, path, body, headers = http.request.call_args.args
            self.assertEqual((method, path), ("POST", "/core/api/template"))
            self.assertEqual(json.loads(body), {"template": server.ECHOES})
            self.assertIn("Authorization", headers)
            reply.status = 302
            with self.assertRaises(ValueError):
                server.core("template", {})
            self.assertEqual(http.request.call_count, 2)

    def test_self_api_transport(self):
        with patch.dict(self_config.os.environ, {"SUPERVISOR_TOKEN": "fixture"}, clear=True), \
                patch.object(self_config, "HTTPConnection") as connection:
            http = connection.return_value
            response = http.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"result":"ok","data":{}}'
            self_config._request("POST", "options", {"options": VALUES})
            connection.assert_called_once_with("supervisor", timeout=8)
            method, path, body, headers = http.request.call_args.args
            self.assertEqual((method, path), ("POST", "/addons/self/options"))
            self.assertEqual(json.loads(body), {"options": VALUES})
            self.assertIn("Authorization", headers)
            response.status = 302
            with self.assertRaises(ValueError):
                self_config._request("POST", "restart")
            self.assertEqual(http.request.call_count, 2)
