"""Offline HTTPS-termination boundary tests with a disposable signing authority."""
import base64
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import json
import sys
from threading import Thread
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
        self.addCleanup(http.task_dispatcher.shutdown)
        self.addCleanup(http.close)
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

        port = self.listen(server.public_app(dict(VALUES, backend="music_assistant_chapters")))
        with patch.object(correlated.Client, "call", call):
            status, raw = self.submit(port)
            self.assertEqual(status, 200)
            self.assertNotIn(b"offline-only", raw)
            first = json.loads(raw)
            self.assertIn('name="whispered">Ready?', first["response"]["outputSpeech"]["ssml"])
            self.event["session"].update(new=False, attributes=first["sessionAttributes"])
            self.event["request"].update(requestId="reply", intent={"name": "AMAZON.YesIntent"})
            status, raw = self.submit(port)
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(raw)["response"]["shouldEndSession"])
            self.assertEqual(self.submit(port), (400, b""))
        self.assertEqual([event["event_response"] for event in events], ["ResponseYes"])
        self.download.assert_called_once_with(CERT)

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
