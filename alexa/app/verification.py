"""Verify Alexa web-service requests before passing them to the ASK SDK."""
import base64
import json
import re
import threading
import time
from datetime import datetime

import certifi
import urllib3
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from OpenSSL import crypto

CERT_URL = re.compile(r"(?i:https://s3\.amazonaws\.com)(?::443)?/echo\.api/[A-Za-z0-9_.-]{1,160}\.pem")
MAX_CHAIN = 64 * 1024
WINDOW = 150


def download_chain(url):
    """Fetch only an allowlisted Amazon certificate, never following redirects."""
    if not CERT_URL.fullmatch(url):
        raise ValueError("Unexpected certificate location")
    with urllib3.PoolManager(cert_reqs="CERT_REQUIRED", ca_certs=certifi.where()) as pool:
        with pool.request("GET", url, redirect=False, retries=False, preload_content=False,
                          timeout=urllib3.Timeout(connect=1.5, read=2)) as response:
            if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
                raise ValueError("Certificate fetch failed")
            pem = response.read(MAX_CHAIN + 1, decode_content=False)
            if len(pem) > MAX_CHAIN:
                raise ValueError("Oversized certificate chain")
            return pem


def signing_key(pem):
    """Validate the supplied intermediates against the CA bundle, never as roots."""
    leaf, *intermediates = x509.load_pem_x509_certificates(pem)
    names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    if "echo-api.amazon.com" not in names.get_values_for_type(x509.DNSName):
        raise ValueError("Wrong signing certificate")
    store = crypto.X509Store()
    store.load_locations(certifi.where())
    convert = crypto.X509.from_cryptography
    context = crypto.X509StoreContext(store, convert(leaf), [convert(c) for c in intermediates])
    verified = context.get_verified_chain()
    key = leaf.public_key()
    if not isinstance(key, rsa.RSAPublicKey):
        raise ValueError("Unexpected signing key")
    expiry = min(c.to_cryptography().not_valid_after_utc.timestamp() for c in verified)
    return key, expiry


class Verifier:
    """Bound certificate caching and replay protection across the HTTP worker threads."""

    def __init__(self, skill_id):
        self.skill_id = skill_id
        self.lock = threading.Lock()
        self.cached = None
        self.seen = {}

    def key(self, url):
        if not CERT_URL.fullmatch(url):
            raise ValueError("Unexpected certificate location")
        with self.lock:
            if self.cached and self.cached[0] == url and time.time() < self.cached[2]:
                return self.cached[1]
        key, expiry = signing_key(download_chain(url))
        with self.lock:
            self.cached = (url, key, min(expiry, time.time() + 3600))
        return key

    def verify(self, body, headers):
        signature = base64.b64decode(headers["HTTP_SIGNATURE_256"], validate=True)
        if not 128 <= len(signature) <= 1024:
            raise ValueError("Invalid signature size")
        key = self.key(headers["HTTP_SIGNATURECERTCHAINURL"])
        key.verify(signature, body, padding.PKCS1v15(), hashes.SHA256())
        event = json.loads(body.decode("utf-8"))
        request = event["request"]
        for container in (event["context"]["System"], event["session"]):
            if container["application"]["applicationId"] != self.skill_id:
                raise ValueError("Wrong application")
        timestamp = datetime.fromisoformat(request["timestamp"])
        now = time.time()
        if timestamp.tzinfo is None or abs(now - timestamp.timestamp()) > WINDOW:
            raise ValueError("Stale request")
        request_id = request["requestId"]
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 1024:
            raise ValueError("Missing request ID")
        with self.lock:
            self.seen = {k: end for k, end in self.seen.items() if end >= now}
            if request_id in self.seen or len(self.seen) >= 4096:
                raise ValueError("Repeated request or full queue")
            self.seen[request_id] = timestamp.timestamp() + WINDOW
        return event
