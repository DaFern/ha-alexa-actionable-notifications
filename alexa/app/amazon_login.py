"""Admin-only Login with Amazon code grant. No public callback listener."""
import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode

RETURN_URL = "https://ask-cli-static-content.s3-us-west-2.amazonaws.com/html/ask-cli-no-browser.html"
SCOPE = "alexa::ask:skills:read alexa::ask:models:read"
WRITE_SCOPE = "alexa::ask:skills:readwrite alexa::ask:models:readwrite"
MODES = ("read", "ask", "auto")
FIELDS = ("client_id", "client_secret", "refresh_token")


class AmazonLogin:
    def __init__(self, directory, skill, options):
        self.path = directory / "amazon.json"
        self.skill = skill
        self.lock = threading.Lock()
        self.flow = None
        self.mode = "read"
        self.locale = options.get("model_locale") or ""
        self.legacy = {k: options.get("smapi_" + k) or "" for k in FIELDS}

    def load(self):
        try:
            saved = json.loads(self.path.read_text())
            if saved["skill"] == self.skill:
                values = saved["credentials"]
                if set(values) == set(FIELDS) and all(isinstance(v, str) for v in values.values()):
                    if saved.get("locale") == self.locale and saved.get("mode") in MODES:
                        self.mode = saved["mode"]
                    return values
        except FileNotFoundError:
            return self.legacy
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return dict.fromkeys(FIELDS, "")

    def save(self, values, mode):
        # Private app data, never included in the setup guide or its YAML.
        with tempfile.NamedTemporaryFile(dir=self.path.parent, mode="w", delete=False) as tmp:
            try:
                json.dump({"skill": self.skill, "credentials": values,
                           "locale": self.locale, "mode": mode}, tmp)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, self.path)
                self.mode = mode
            finally:
                if os.path.exists(tmp.name):
                    os.unlink(tmp.name)

    def begin(self, client, mode="read"):
        if mode not in MODES:
            raise ValueError
        if not re.fullmatch(r"amzn1\.application-oa2-client\.[A-Za-z0-9_-]{1,200}", client):
            raise ValueError
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        state = secrets.token_urlsafe(32)
        ticket = secrets.token_urlsafe(32)
        self.flow = (time.monotonic() + 600, ticket, state, verifier, client, mode)
        params = dict(response_type="code", scope=SCOPE if mode == "read" else WRITE_SCOPE, client_id=client,
                      redirect_uri=RETURN_URL, state=state, code_challenge_method="S256",
                      code_challenge=challenge.decode().rstrip("="))
        return {"url": "https://www.amazon.com/ap/oa?" + urlencode(params), "ticket": ticket}

    def finish(self, ticket, url, secret, request):
        if not self.flow or not secrets.compare_digest(self.flow[1], ticket):
            raise ValueError
        expires, _, state, verifier, client, mode = self.flow
        self.flow = None
        if (time.monotonic() >= expires or not url.startswith(RETURN_URL + "?")
                or "#" in url or not 1 <= len(secret) <= 1024):
            raise ValueError
        params = parse_qs(url.split("?", 1)[1], keep_blank_values=True, max_num_fields=16)
        if ("error" in params or params.get("state") != [state]
                or len(params.get("code", [])) != 1 or not params["code"][0]):
            raise ValueError
        credentials = dict(client_id=client, client_secret=secret)
        reply, _ = request("api.amazon.com", "/auth/o2/token", form={
            **credentials, "grant_type": "authorization_code", "code": params["code"][0],
            "redirect_uri": RETURN_URL, "code_verifier": verifier})
        refresh = reply["refresh_token"]
        if not isinstance(refresh, str) or not refresh or not reply.get("access_token"):
            raise ValueError
        return {**credentials, "refresh_token": refresh}, mode
