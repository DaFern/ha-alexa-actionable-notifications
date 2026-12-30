"""Amazon development model maintenance, independent of the public listener."""
from datetime import datetime, timezone
from contextlib import contextmanager
from http.client import HTTPSConnection
import json
import math
from pathlib import Path
import re
import socket
import ssl
import threading
import time
from urllib.parse import urlencode

from model_release import MODEL, RELEASES, digest
from amazon_login import AmazonLogin, FIELDS, RETURN_URL
import skill_package


class CheckError(ValueError):
    """Only fixed diagnostics and allowlisted codes are safe for ingress."""


class BadFormat(CheckError):
    """A response was received, but the expected structure is absent."""


class ModelOnly(CheckError):
    """A readable development model without usable build status."""

    def __init__(self, matches, revision, detail):
        super().__init__(detail)
        self.matches = matches
        self.revision = revision


class RequestRejected(CheckError):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


def rejection(reply):
    status = reply.status
    code = ""
    if 400 <= status < 500:
        try:
            body = json.loads(reply.read(8192))
            value = body.get("error") or body.get("code")
            if value in ("invalid_grant", "invalid_client", "invalid_scope", "invalid_request",
                         "unauthorized_client", "access_denied", "invalid_token",
                         "INVALID_ACCESS_TOKEN", "ACCESS_DENIED", "SKILL_NOT_FOUND",
                         "INVALID_REQUEST", "NOT_FOUND", "TOO_MANY_REQUESTS"):
                code = " · " + value
        except Exception:
            pass  # Retain the HTTP status even when the body isn't JSON.
    hint = {
        400: "Amazon rejected the request.",
        401: "Amazon rejected authentication or access to this resource.",
        403: "Check developer account permissions for this skill.",
        404: "Check the configured skill ID and development language.",
        429: "Amazon rate limit reached. Wait before checking again.",
    }.get(status, "Amazon service error. Try later." if status >= 500 else "Unexpected response.")
    if code == " · invalid_grant":
        hint = "Amazon rejected the saved grant. Reconnect to Amazon."
    elif code == " · invalid_client":
        hint = "Check the security profile credentials before reconnecting."
    return RequestRejected(status, f"HTTP {status}{code}. {hint}")


@contextmanager
def stage(name):
    try:
        yield
    except RequestRejected as error:
        raise RequestRejected(error.status, f"{name}: {error}") from None
    except CheckError as error:
        raise CheckError(f"{name}: {error}") from None
    except TimeoutError:
        raise CheckError(f"{name}: Amazon timed out. Try again.") from None
    except socket.gaierror:
        raise CheckError(f"{name}: DNS lookup failed. Check app networking.") from None
    except ssl.SSLError:
        raise CheckError(f"{name}: Secure connection failed. Check TLS and system time.") from None
    except OSError:
        raise CheckError(f"{name}: Could not reach Amazon over HTTPS.") from None
    except (ValueError, TypeError, KeyError, AttributeError):
        raise BadFormat(f"{name}: Unexpected Amazon response format.") from None


def request(host, path, *, form=None, bearer=None, utterance=None):
    connection = HTTPSConnection(host, timeout=8)
    try:
        if form is not None:
            connection.request("POST", path, urlencode(form),
                               {"Content-Type": "application/x-www-form-urlencoded"})
        elif utterance is not None:
            connection.request("POST", path, json.dumps({"utterance": utterance}),
                               {"Authorization": "Bearer " + bearer, "Content-Type": "application/json"})
        else:
            connection.request("GET", path, headers={"Authorization": "Bearer " + bearer,
                                                      "Content-Type": "application/json"})
        reply = connection.getresponse()
        if reply.status != 200:
            raise rejection(reply)
        data = reply.read(1048577)
        if len(data) > 1048576:
            raise CheckError("Amazon response exceeded 1 MiB.")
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


def status_shape(status):
    # Never echo arbitrary keys, values, skill IDs or response bodies.
    if not isinstance(status, dict):
        return "expected an object, received " + type(status).__name__
    known = ("manifest", "interactionModel", "interactionModels", "skill", "status",
             "resources", "hostedSkillDeployment", "hostedSkillProvisioning")
    fields = [key + ":" + type(status[key]).__name__ for key in known if key in status]
    return f"{len(status)} fields ({', '.join(fields) or 'none recognised'})"


def build_info(status, locale):
    if not isinstance(status, dict) or not isinstance(status.get("interactionModel"), dict):
        raise CheckError("Skill access: " + status_shape(status) + ".")
    languages = status["interactionModel"]
    if locale not in languages:
        available = sorted(k for k in languages if re.fullmatch("[a-z]{2}-[A-Z]{2}", k))
        raise CheckError(f"Language: Amazon did not list {locale} for this skill. "
                         f"Reported languages: {', '.join(available[:20]) or 'none'}.")
    with stage("Build status"):
        info = languages[locale]
        update = info["lastUpdateRequest"]
        if not isinstance(update["status"], str):
            raise ValueError
        details = update.get("buildDetails", {})
        steps = details.get("steps", [])
        if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
            raise ValueError
        builds = [s for s in steps if s.get("name") == "LANGUAGE_MODEL_FULL_BUILD"]
        if len(builds) > 1:
            raise ValueError
        full = builds[0] if builds else {}
        return info, update, full


class MissingBuild(BadFormat):
    """Both successful status responses omitted model information."""


def read_build(base, locale, token):
    failures = []
    missing = True
    for suffix in ("/status?resource=interactionModel", "/status"):
        try:
            with stage("Skill access"):
                status, _ = request("api.amazonalexa.com", base + suffix, bearer=token)
        except BadFormat as error:
            missing = False
            failures.append(str(error))
            continue
        missing = missing and isinstance(status, dict) and set(status) <= {"manifest"}
        try:
            return build_info(status, locale)
        except CheckError as error:
            failures.append(str(error))
    if missing:
        raise MissingBuild(f"Filtered: {failures[0]} Full: {failures[1]}")
    if failures[0] == failures[1]:
        raise BadFormat("Both status requests: " + failures[0])
    raise BadFormat(f"Filtered: {failures[0]} Full: {failures[1]}")


def read_model(base, locale, token):
    with stage("Model download"):
        remote, tag = request("api.amazonalexa.com", base + "/stages/development/interactionModel/locales/" + locale,
                              bearer=token)
        if not isinstance(remote["interactionModel"]["languageModel"]["intents"], list):
            raise ValueError
        return remote["interactionModel"], (tag or "").strip('"')


PROBES = (
    ("yes", "AMAZON.YesIntent", None, None),
    ("no", "AMAZON.NoIntent", None, None),
    ("my answer is three", "Number", "Numbers", "3"),
    ("give me ten minutes", "Duration", "Durations", "PT10M"),
    ("continue my book", "ContinueReading", None, None),
    ("choose another book", "ChooseAnotherBook", None, None),
)


def profile(skill, locale, token, active):
    path = f"/v1/skills/{skill}/stages/development/interactionModel/locales/{locale}/profileNlu"
    failed = []
    for phrase, name, slot, value in PROBES:
        if not active():
            return None
        try:
            reply, _ = request("api.amazonalexa.com", path, bearer=token, utterance=phrase)
            intent = reply["selectedIntent"]
            actual = intent.get("slots", {}).get(slot, {}).get("value") if slot else None
            if slot == "Numbers" and actual == "0003":
                actual = "3"
            if intent["name"] != name or actual != value:
                failed.append(phrase)
        except RequestRejected as error:
            return dict(error=f"Profiler unavailable (HTTP {error.status})")
        except Exception:
            return dict(error="Profiler unavailable")
    return dict(passed=len(PROBES) - len(failed), total=len(PROBES), failed=failed)


def starter_name(remote, desired):
    """Recognise only an empty Start from Scratch or the stock Hello World sample."""
    language = remote.get("languageModel")
    if set(remote) != {"languageModel"} or not isinstance(language, dict):
        return None
    if set(language) - {"invocationName", "intents", "types"} or language.get("types", []) != []:
        return None
    invocation = language.get("invocationName")
    if invocation not in (desired, "hello world", "change me", "sample invocation name"):
        return None
    defaults = ("AMAZON.CancelIntent", "AMAZON.HelpIntent", "AMAZON.StopIntent",
                "AMAZON.NavigateHomeIntent", "AMAZON.FallbackIntent")
    hello = ["hello", "how are you", "say hi world", "say hi", "hi", "say hello world", "say hello"]
    seen = set()
    for intent in language["intents"]:
        if not isinstance(intent, dict) or set(intent) - {"name", "slots", "samples"}:
            return None
        name = intent.get("name")
        if not isinstance(name, str) or name in seen or intent.get("slots", []) != []:
            return None
        seen.add(name)
        samples = intent.get("samples", [])
        if name == "HelloWorldIntent":
            if not isinstance(samples, list) or normalized(samples) != sorted(hello):
                return None
        elif name not in defaults or samples != []:
            return None
    return invocation


def verify(skill, locale, model, credentials, authenticated, rotate=None, review=None, initial=False):
    with stage("Amazon sign-in refresh"):
        auth, _ = request("api.amazon.com", "/auth/o2/token",
                          form={"grant_type": "refresh_token", **credentials})
        token = auth["access_token"]
        if not isinstance(token, str) or not token:
            raise ValueError
        refresh = auth.get("refresh_token")
    if rotate and isinstance(refresh, str) and refresh and refresh != credentials["refresh_token"]:
        try:
            rotate(refresh)
        except OSError:
            raise CheckError("Could not save renewed Amazon credentials. Check app storage.") from None
    if authenticated(token):
        return "building", "Amazon is importing the development package."
    base = f"/v1/skills/{skill}"
    try:
        info, update, full = read_build(base, locale, token)
    except (BadFormat, RequestRejected) as error:
        if isinstance(error, RequestRejected) and error.status not in (400, 403, 404, 410):
            raise
        # Missing status cannot authorise updates. New setups may separately
        # offer a user-confirmed stock starter installation.
        try:
            remote, revision = read_model(base, locale, token)
        except CheckError as download_error:
            raise CheckError(f"{error} {download_error}") from None
        matches = normalized(remote) == normalized(model["interactionModel"])
        if initial and not matches and review and isinstance(error, MissingBuild):
            review(token, remote, revision)
        raise ModelOnly(matches, revision, str(error)) from None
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
    remote, revision = read_model(base, locale, token)
    with stage("Build status"):
        built = (info.get("eTag") or "").strip('"')
    if not revision or not built:
        return "unverified", "Revision check: Amazon omitted the model or build ETag."
    if revision != built:
        return "unverified", "Revision check: the model and build differ. Check again after the build."
    if normalized(remote) != normalized(model["interactionModel"]):
        if review:
            review(token, remote, revision)
        return "rebuild", "Amazon’s development model differs. Review any custom edits before replacing it."
    return "current", "Amazon confirmed a successful build of the matching model.", revision


class Monitor:
    def __init__(self, options, core, directory, *, initial=False):
        self.initial = initial
        self.setup_options = dict(options) if initial else None
        self.starter = None
        self.retired = False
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
        self.checking = self.queued = False
        self.sent = None
        self.status, self.detail = "unverified", "Waiting for first check."
        self.checked = None
        self.warning = ""
        self.baseline = self.attempt = self.offer = self.approved = None
        self.matches = self.revision = self.confirmed_revision = None
        self.outcome = ""
        self.job = self.import_result = self.recognition = self.profile_cache = None
        self.target = digest([self.skill, self.locale, options.get("invocation_name")])
        try:
            saved = json.loads(self.path.read_text())
            if saved.get("target") == self.target:
                self.job = saved.get("job")
                self.import_result = saved.get("import_result")
                self.baseline = saved.get("baseline")
                self.attempt = saved.get("attempt")
                if self.attempt == self.key:
                    self.outcome = saved.get("outcome", "")
            self.confirmed = saved.get("confirmed") if saved["key"] == self.key else None
            if self.confirmed:
                self.confirmed_revision = saved.get("confirmed_revision")
            self.pending = (saved["pending"] or saved["identity"] != self.identity
                            or bool(saved["locale"] and saved["locale"] != self.locale))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.confirmed = None
            self.pending = self.release["version"] > 1

    def save(self):
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(key=self.key, identity=self.identity, locale=self.locale,
                                            target=self.target, baseline=self.baseline,
                                            attempt=self.attempt, outcome=self.outcome,
                                            job=self.job, import_result=self.import_result,
                                            confirmed=self.confirmed, confirmed_revision=self.confirmed_revision,
                                            pending=self.pending)))
            tmp.replace(self.path)
            self.warning = ""
        except OSError:
            self.warning = "Could not save model status. Check app storage."

    def cooldown(self):
        return 0 if self.last_check is None else max(0, 30 - (time.monotonic() - self.last_check))

    def request_check(self):
        with self.lock:
            if not self.checking and not self.queued and self.locale and all(self.credentials.values()):
                self.queued = True
                self.wake.set()

    def snapshot(self):
        with self.lock:
            return dict(version=self.release["version"], notice=self.release["notice"],
                        checking=self.checking, queued=self.queued, cooldown=math.ceil(self.cooldown()),
                        locale=self.locale, status=self.status, detail=self.detail,
                        pending=self.pending, confirmed=self.confirmed, checked=self.checked,
                        automatic=all(self.credentials.values()), warning=self.warning,
                        mode=self.login.mode, offer=self.offer, outcome=self.outcome,
                        starter=self.starter, setup_target=self.target if self.initial else None,
                        matches=self.matches, manual_revision=self.manual_revision(),
                        recognition=self.recognition, import_result=self.import_result,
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
                mode = "read"
            elif not self.locale or all(self.credentials.values()):
                raise ValueError
            elif data.keys() in ({"action", "client"}, {"action", "client", "mode"}) and data["action"] == "begin":
                return self.login.begin(data["client"], data.get("mode", "read"))
            elif data.keys() == {"action", "ticket", "url", "secret"} and data["action"] == "finish":
                values, mode = self.login.finish(data["ticket"], data["url"], data["secret"], request)
            else:
                raise ValueError
            with self.lock:
                self.login.save(values, mode)
                self.approved = self.offer = self.starter = None
                self.matches = self.revision = None
                self.recognition = self.profile_cache = None
                self.credentials = values
                self.generation += 1
                self.checked = self.access = self.last_check = None
                self.checking, self.queued = False, all(values.values())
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
            self.login.save(values, self.login.mode)
            self.credentials = values

    def manual_revision(self):
        if (self.status == "unverified" and self.matches and self.revision
                and not self.checking and not self.queued and all(self.credentials.values())
                and self.confirmed_revision != self.revision):
            return self.revision
        return None

    def acknowledge(self, revision=None):
        with self.lock:
            if not self.locale or self.status != "unverified":
                return False
            if all(self.credentials.values()):
                if not revision or revision != self.manual_revision():
                    return False
            elif revision is not None:
                return False
            self.confirmed_revision = revision
            self.confirmed, self.pending = "manual", False
            self.save()
            self.wake.set()
            return not self.warning

    def approve(self, revision):
        with self.lock:
            if (not self.offer or revision != self.offer or self.login.mode == "read"
                    or self.status != "rebuild" or not all(self.credentials.values())):
                return False
            self.approved, self.offer = self.offer, None
            self.queued = True
            self.wake.set()
            return True

    def check(self):
        with self.lock:
            if self.retired:
                return
            credentials, generation = self.credentials, self.generation
            job, force, cache = self.job, self.queued, self.profile_cache
            self.checking, self.queued = True, False
            approved, self.approved = self.approved, None
            self.offer = self.starter = None
            mode = self.login.mode
        review = []
        offer = None
        starter = None
        model = self.model["interactionModel"]
        version = self.release["version"]
        access = None
        matches = revision_key = None
        recognition = token = None

        def authenticated(bearer):
            nonlocal token
            token = bearer
            if not job:
                return False
            try:
                progress = skill_package.import_status(token, job, self.skill, self.locale)
            except Exception:
                progress = "unknown"
            with self.lock:
                if generation != self.generation:
                    return True
                self.import_result = progress
                if progress not in ("tracking", "unknown"):
                    self.job = None
                self.save()
            return progress == "tracking"

        if not self.locale:
            result = "unverified", "Select your Echo language in step 2 and save in step 6."
        elif not all(credentials.values()):
            result = "unverified", "Automatic checks are off. You can confirm a build manually."
        else:
            try:
                args = (self.skill, self.locale, self.model, credentials, authenticated,
                        lambda refresh: self.rotate(generation, refresh))
                if mode == "read":
                    result = verify(*args)
                else:
                    result = verify(*args, review=lambda token, remote, tag: review.append((token, remote, tag)),
                                    initial=self.initial)
                access = True
                if result[0] == "current":
                    matches = True
                    revision_key = digest([self.key, result[2]])
                    result = result[:2]
                elif result[0] == "rebuild":
                    matches = False
            except ModelOnly as evidence:
                access, matches = True, evidence.matches
                if matches and evidence.revision and not evidence.revision.startswith("W/"):
                    revision_key = digest([self.key, evidence.revision])
                result = "unverified", str(evidence)
            except CheckError as error:
                access = False
                result = "unverified", str(error)
            except Exception:
                access = False
                result = "unverified", "Unexpected verification error. Check the app version and retry."
        if matches and token and generation == self.generation:
            if not force and revision_key and cache and cache[0] == revision_key and time.monotonic() < cache[1]:
                recognition = cache[2]
            else:
                recognition = profile(self.skill, self.locale, token, lambda: generation == self.generation)
                cache = (revision_key, time.monotonic() + 21600, recognition)
        if review and not self.job:
            token, remote, tag = review[0]
            fingerprint = digest(normalized(remote))
            revision = digest([self.key, fingerprint, tag, generation, self.initial])
            known = (isinstance(self.baseline, dict) and isinstance(self.baseline.get("version"), int)
                     and self.baseline["version"] < version and self.baseline.get("digest") == fingerprint)
            if self.initial and tag and not tag.startswith("W/") and not self.baseline and not self.attempt:
                starter = starter_name(remote, model["languageModel"]["invocationName"])
            if self.initial and not starter:
                result = "rebuild", "No safe starter install found. Review the model in Amazon before using manual setup."
            elif starter and approved != revision:
                offer = revision
                result = "rebuild", "Starter model detected. Confirm to back it up and install the app model."
            elif not starter and remote["languageModel"].get("invocationName") != model["languageModel"]["invocationName"]:
                result = "rebuild", "Invocation names differ. Match the app to Amazon before updating."
            elif approved == revision or (not self.initial and mode == "auto" and known and self.attempt is None
                                          and self.import_result not in ("failed", "unknown", "tracking")):
                def reserve(path=None):
                    with self.lock:
                        if self.generation != generation:
                            raise ValueError
                        self.attempt, self.outcome = self.key, "checking"
                        self.job, self.import_result = path, "tracking" if path else "unknown"
                        self.save()
                        if self.warning:
                            raise OSError

                with self.lock:
                    if generation != self.generation:
                        return
                    self.status, self.detail = "updating", "Backing up and updating the development model…"
                    self.pending, self.confirmed = True, None
                try:
                    skill_package.update(token, self.skill, self.locale, self.model, self.path.parent,
                                         lambda item: digest(normalized(item)) == fingerprint, reserve)
                    result = "building", "Import submitted. Checking progress automatically."
                except Exception:
                    result = "rebuild", "Update not confirmed. Check Amazon Build History before retrying."
                    with self.lock:
                        if generation == self.generation:
                            self.attempt, self.outcome = self.key, "attention"
            else:
                offer = revision
                result = "rebuild", ("Review and approve this model update." if known else
                                     "Possible custom edits or unknown version. Review Amazon before replacing this model.")
        with self.lock:
            if generation != self.generation:
                return
            self.access = access
            self.recognition, self.profile_cache = recognition, cache if matches else None
            self.matches, self.revision = matches, revision_key
            self.checking = False
            self.last_check = time.monotonic()
            self.offer = offer
            self.starter = starter if offer else None
            self.status, self.detail = result
            self.checked = datetime.now(timezone.utc).isoformat()
            if matches is not None and (not revision_key or revision_key != self.confirmed_revision):
                self.confirmed = self.confirmed_revision = None
            if self.status == "current":
                # A later independent verification resolves a past failure,
                # but never mask a failed resource on the poll that reported it.
                if not job and self.import_result in ("failed", "unknown"):
                    self.import_result = None
                self.confirmed_revision = revision_key
                self.baseline = dict(version=version, digest=digest(normalized(model)))
                if self.attempt == self.key:
                    self.outcome = "verified"
                self.attempt = None
                self.confirmed, self.pending = "amazon", False
            elif self.status in ("rebuild", "failed") or (self.status == "unverified" and matches is False):
                self.confirmed_revision = None
                if self.attempt == self.key:
                    self.outcome = "attention"
                else:
                    self.outcome = ""
                self.confirmed, self.pending = None, True
            elif self.status == "building":
                self.confirmed = self.confirmed_revision = None
            self.save()

    def notify(self):
        state = self.snapshot()
        failures = (state["recognition"] or {}).get("failed")
        pending = (state["pending"] and state["status"] not in ("building", "updating")
                   and not (state["matches"] and state["status"] == "unverified"))
        attention = state["automatic"] and (state["import_result"] in ("failed", "unknown") or bool(failures))
        signature = (pending, state["detail"] if pending else None, attention, state["import_result"], failures)
        if self.sent == signature:
            return
        data = {"notification_id": "alexa_notifications_model"}
        action = "dismiss"
        if attention:
            action = "create"
            data.update(title="Alexa Actionable Notifications · Review development skill",
                        message=("Check the latest import in Amazon Build History before retrying."
                                 if state["import_result"] in ("failed", "unknown") else
                                 f"Review the failed {self.locale} recognition checks in the app."))
        elif pending:
            action = "create"
            detail = state["detail"]
            if state["status"] == "unverified" and state["matches"] is not None:
                detail = ("Model matches. Build status unavailable." if state["matches"] else
                          "Development model differs. Build status unavailable.")
            data.update(title="Alexa Actionable Notifications · Check Amazon build",
                        message=f"Model v{state['version']} {self.locale}: {detail} "
                                "Open the app’s web UI for the model download and rebuild steps.")
        self.core("services/persistent_notification/" + action, data)
        self.sent = signature

    def run(self):
        while not self.retired:
            self.wake.clear()
            with self.lock:
                if self.retired:
                    return
                if self.initial and not all(self.credentials.values()):
                    remaining = 900
                else:
                    remaining = self.cooldown()
            if remaining <= 0:
                self.check()
            delay = remaining if remaining > 0 else {"building": 60, "unverified": 900}.get(
                self.status, 21600)
            try:
                if not self.initial:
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
