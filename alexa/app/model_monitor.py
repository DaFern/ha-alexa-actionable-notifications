"""Read-only Amazon model checks, independent of the public skill listener."""
from datetime import datetime, timezone
from http.client import HTTPSConnection
import json
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlencode

from model_release import MODEL, RELEASES, digest
from amazon_login import AmazonLogin, FIELDS, RETURN_URL


def request(host, path, *, form=None, bearer=None):
    connection = HTTPSConnection(host, timeout=8)
    try:
        if form is not None:
            connection.request("POST", path, urlencode(form),
                               {"Content-Type": "application/x-www-form-urlencoded"})
        else:
            connection.request("GET", path, headers={"Authorization": "Bearer " + bearer})
        reply = connection.getresponse()
        if reply.status != 200:
            raise ValueError("Request rejected")
        data = reply.read(1048577)
        if len(data) > 1048576:
            raise ValueError("Response too large")
        return json.loads(data), reply.getheader("ETag")
    finally:
        connection.close()


def normalized(value):
    # The shared English model contains unordered intent, sample, slot and
    # synonym collections. Amazon may reorder them or supply empty lists.
    if isinstance(value, dict):
        return {k: normalized(v) for k, v in value.items() if v != []}
    if isinstance(value, list):
        return sorted(map(normalized, value), key=lambda v: json.dumps(v, sort_keys=True))
    return value


def verify(skill, locale, model, credentials, rotate=None):
    auth, _ = request("api.amazon.com", "/auth/o2/token",
                      form={"grant_type": "refresh_token", **credentials})
    token = auth["access_token"]
    refresh = auth.get("refresh_token")
    if rotate and isinstance(refresh, str) and refresh and refresh != credentials["refresh_token"]:
        rotate(refresh)
    host = "api.amazonalexa.com"
    base = f"/v1/skills/{skill}"
    status, _ = request(host, base + "/status?resource=interactionModel", bearer=token)
    info = status["interactionModel"][locale]
    update = info["lastUpdateRequest"]
    steps = update.get("buildDetails", {}).get("steps", [])
    full = next((s for s in steps if s.get("name") == "LANGUAGE_MODEL_FULL_BUILD"), {})
    if update["status"] == "IN_PROGRESS" or (
            update["status"] == "SUCCEEDED" and full.get("status") == "IN_PROGRESS"):
        return "building", "Amazon is building this locale."
    if update["status"] == "FAILED" or full.get("status") == "FAILED":
        errors = update.get("errors") or []
        code = errors[0].get("code", "") if errors else ""
        prefix = f"{code}. " if re.fullmatch(r"[A-Z0-9_.-]{1,80}", str(code)) else ""
        return "failed", prefix + "Open Build History for error details."
    if update["status"] != "SUCCEEDED" or (full and full.get("status") != "SUCCEEDED"):
        return "unverified", "Amazon has not confirmed a successful build."
    remote, tag = request(host, base + "/stages/development/interactionModel/locales/" + locale,
                          bearer=token)
    revision = (tag or "").strip('"')
    if not revision or revision != (info.get("eTag") or "").strip('"'):
        return "unverified", "Cannot match the build to the current Amazon revision. Check again."
    if not isinstance(remote["interactionModel"]["languageModel"]["intents"], list):
        raise ValueError("Invalid model")
    if normalized(remote["interactionModel"]) != normalized(model["interactionModel"]):
        return "rebuild", "Amazon’s development model differs. Review any custom edits before replacing it."
    return "current", "Amazon confirmed a successful build of the matching model."


class Monitor:
    def __init__(self, options, core, directory):
        self.core = core
        self.path = directory / "state.json"
        self.skill = options["skill_id"].strip()
        self.locale = options.get("model_locale") or ""
        self.login = AmazonLogin(directory, self.skill, options)
        self.credentials = self.login.load()
        self.generation = 0
        self.access = None
        self.model = json.loads(MODEL.read_text())
        self.model["interactionModel"]["languageModel"]["invocationName"] = (
            options.get("invocation_name", "notification helper").strip().lower())
        self.release = json.loads(RELEASES.read_text())[-1]
        self.identity = digest([self.skill, self.model, self.release["version"]])
        self.key = digest([self.identity, self.locale])
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.last_check = None
        self.sent = None
        self.status, self.detail = "unverified", "Waiting for first check."
        self.checked = None
        self.warning = ""
        try:
            saved = json.loads(self.path.read_text())
            self.confirmed = saved.get("confirmed") if saved["key"] == self.key else None
            self.pending = (saved["pending"] or saved["identity"] != self.identity
                            or bool(saved["locale"] and saved["locale"] != self.locale))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.confirmed = None
            self.pending = self.release["version"] > 1

    def save(self):
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(key=self.key, identity=self.identity, locale=self.locale,
                                            confirmed=self.confirmed,
                                            pending=self.pending)))
            tmp.replace(self.path)
            self.warning = ""
        except OSError:
            self.warning = "Could not save model status. Check app storage."

    def snapshot(self):
        with self.lock:
            return dict(version=self.release["version"], notice=self.release["notice"],
                        locale=self.locale, status=self.status, detail=self.detail,
                        pending=self.pending, confirmed=self.confirmed, checked=self.checked,
                        automatic=all(self.credentials.values()), warning=self.warning,
                        access=self.access, return_url=RETURN_URL,
                        legacy=any(self.login.legacy.values()))

    def connection(self, data):
        if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
            raise ValueError
        if not self.login.lock.acquire(blocking=False):
            raise ValueError
        try:
            if data == {"action": "disconnect"}:
                self.login.flow = None
                values = dict.fromkeys(FIELDS, "")
            elif not self.locale or all(self.credentials.values()):
                raise ValueError
            elif data.keys() == {"action", "client"} and data["action"] == "begin":
                return self.login.begin(data["client"])
            elif data.keys() == {"action", "ticket", "url", "secret"} and data["action"] == "finish":
                values = self.login.finish(data["ticket"], data["url"], data["secret"], request)
            else:
                raise ValueError
            with self.lock:
                self.login.save(values)
                self.credentials = values
                self.generation += 1
                self.checked = self.access = self.last_check = None
                self.status = "unverified"
                self.detail = "Checking Amazon…" if all(values.values()) else "Automatic checks are off."
                self.wake.set()
            return self.snapshot()
        finally:
            self.login.lock.release()

    def rotate(self, generation, refresh):
        with self.lock:
            if generation != self.generation:
                return
            values = dict(self.credentials, refresh_token=refresh)
            self.login.save(values)
            self.credentials = values

    def acknowledge(self):
        with self.lock:
            if not self.locale or self.status != "unverified" or all(self.credentials.values()):
                return False
            self.confirmed, self.pending = "manual", False
            self.save()
            self.wake.set()
            return not self.warning

    def check(self):
        with self.lock:
            credentials, generation = self.credentials, self.generation
        access = None
        if not self.locale:
            result = "unverified", "Select your Echo language in step 2 and save in step 6."
        elif not all(credentials.values()):
            result = "unverified", "Automatic checks are off. You can confirm a build manually."
        else:
            try:
                result = verify(self.skill, self.locale, self.model, credentials,
                                lambda refresh: self.rotate(generation, refresh))
                access = True
            except Exception:
                access = False
                result = "unverified", "Check Amazon developer access, locale and connectivity."
        with self.lock:
            if generation != self.generation:
                return
            self.access = access
            self.status, self.detail = result
            self.checked = datetime.now(timezone.utc).isoformat()
            if self.status == "current":
                self.confirmed, self.pending = "amazon", False
            elif self.status in ("rebuild", "failed"):
                self.confirmed, self.pending = None, True
            self.save()

    def notify(self):
        state = self.snapshot()
        pending = state["pending"]
        if self.sent == (pending, state["status"] if pending else None):
            return
        data = {"notification_id": "alexa_notifications_model"}
        action = "dismiss"
        if pending:
            action = "create"
            data.update(title="Alexa Actionable Notifications · Check Amazon build",
                        message=f"Model v{state['version']} {self.locale}: {state['detail']} "
                                "Open the app’s web UI for the model download and rebuild steps.")
        self.core("services/persistent_notification/" + action, data)
        self.sent = (pending, state["status"] if pending else None)

    def run(self):
        while True:
            self.wake.clear()
            now = time.monotonic()
            remaining = 0 if self.last_check is None else 30 - (now - self.last_check)
            if remaining <= 0:
                self.check()
                self.last_check = time.monotonic()
            delay = remaining if remaining > 0 else {"building": 60, "unverified": 900}.get(
                self.status, 21600)
            try:
                self.notify()
            except Exception:
                delay = min(delay, 60)  # Core may not be ready on startup.
            self.wake.wait(delay)


def storage():
    directory = Path("/data/model-monitor")
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        raise OSError("Invalid model storage")
    return directory
