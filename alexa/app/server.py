"""Two isolated HTTP listeners: Supervisor ingress and signed ASK callbacks."""
from http.client import HTTPConnection, HTTPException
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socket
import threading

from waitress import create_server

from correlated import LOCALES
from model_monitor import Monitor, storage
from notification_skill import build_handler
from self_config import SelfConfig
from skill_diagnostics import verification_failed
from verification import Verifier

HERE = Path(__file__).resolve().parent
SUPERVISOR = "172.30.32.2"
PUBLIC_PATH = "/alexa-notifications"
BACKENDS = ("alexa_actionable_notifications", "music_assistant_chapters", "adventures")
ORIGIN = re.compile(r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(?::443)?")
ASSETS = {
    "/": (HERE / "index.html", "text/html; charset=utf-8"),
    "/setup.js": (HERE / "setup.js", "text/javascript; charset=utf-8"),
    "/style.css": (HERE / "style.css", "text/css"),
    "/model.json": (HERE.parent / "interactionModels/custom/en-GB.json", "application/json"),
}
ECHOES = """
{% set ns = namespace(players=[]) %}
{% for player in expand(integration_entities('alexa_media'))
   if player.domain == 'media_player' and has_value(player.entity_id)
   and player.attributes.get('available', true) %}
  {% set model = device_attr(player.entity_id, 'model') or '' %}
  {% if model | regex_search('(?i)(^| )echo( |$)')
        and not (model | regex_search('(?i)group|multi.room|fire.tv')) %}
    {% set ns.players = ns.players + [{'id': player.entity_id, 'name': player.name}] %}
  {% endif %}
{% endfor %}
{{ ns.players | sort(attribute='name') | to_json }}
"""


def core(path, payload=None, timeout=5):
    """Fixed Supervisor proxy only. Never follow redirects or replay a POST."""
    connection = HTTPConnection("supervisor", timeout=timeout)
    try:
        headers = {"Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"],
                   "Content-Type": "application/json"}
        body = None if payload is None else json.dumps(payload).encode()
        connection.request("GET" if body is None else "POST", "/core/api/" + path, body, headers)
        reply = connection.getresponse()
        if reply.status != 200:
            raise ValueError("Home Assistant rejected request")
        # Service responses can include unrelated changed states during the wait.
        return json.loads(reply.read(4 * 1024 * 1024))
    finally:
        connection.close()


def available_echoes():
    """Use the same speaker criteria before setup and when sending a test."""
    echoes = core("template", {"template": ECHOES})
    if not isinstance(echoes, list) or not all(
            e.keys() == {"id", "name"} and isinstance(e["name"], str)
            and re.fullmatch(r"media_player\.[a-z0-9_]+", e["id"]) for e in echoes):
        raise ValueError("Invalid speaker list")
    return echoes


def prerequisites():
    """Read only setup readiness. Never expose account titles or entry IDs."""
    result = {"media": "unknown", "companion": "unknown", "echoes": None}
    errors = (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, RecursionError)
    try:
        handlers = core("config/config_entries/flow_handlers")
        if not isinstance(handlers, list) or not all(isinstance(h, str) for h in handlers):
            handlers = None
    except errors:
        handlers = None
    for key, domain in (("media", "alexa_media"), ("companion", BACKENDS[0])):
        try:
            entries = core("config/config_entries/entry?domain=" + domain)
            if not isinstance(entries, list):
                continue
            entries = [e for e in entries if e["domain"] == domain and e.get("source") != "ignore"]
            loaded = [e for e in entries if e["state"] == "loaded"]
            if not entries:
                if handlers is not None:
                    result[key] = "configure" if domain in handlers else "missing"
            elif not loaded:
                result[key] = "inactive"
            elif key == "media":
                result[key] = "loaded"
                result["echoes"] = len(available_echoes())
            else:
                # The companion config flow uses the invocation as its entry title.
                name = loaded[0]["title"].strip().lower()
                if len(loaded) != 1 or not valid_invocation(name):
                    result[key] = "check_name"
                else:
                    result[key] = "loaded"
                    result["invocation"] = name
        except errors:
            continue  # Preserve other checks while Core is restarting or unavailable.
    return result


def trial(invocation, request=None):
    """Discover targets afresh, including on send. Never take a service or question from ingress."""
    failure = "unavailable"
    try:
        entries = core("config/config_entries/entry?domain=alexa_actionable_notifications")
        matches = [e["entry_id"] for e in entries
                   if e["domain"] == BACKENDS[0] and e["state"] == "loaded"
                   and e["title"].strip().lower() == invocation]
        if len(matches) != 1:
            return {"status": "integration"}
        echoes = available_echoes()
        if request is None:
            return {"status": "ready", "echoes": echoes}
        if not any(e["id"] == request["echo"] for e in echoes):
            return {"status": "missing"}
        failure = "unconfirmed"
        result = core("services/alexa_actionable_notifications/ask_spoken_choice?return_response", {
            "config_entry_id": matches[0], "alexa_device": request["echo"],
            "text": "Tea or coffee?", "whisper": request["whisper"],
            "options": [{"id": "tea", "label": "Tea"}, {"id": "coffee", "label": "Coffee"}],
            "read_options": False, "timeout": 30,
        }, timeout=40)["service_response"]
        status = result["status"]
        if status == "answered" and result["option_id"] in ("tea", "coffee"):
            return {"status": status, "option_id": result["option_id"]}
        if status in ("timeout", "busy", "cancelled", "launch_failed", "invalid_answer", "error"):
            return {"status": status}
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass  # Never send Core errors, changed states or credentials to the guide.
    return {"status": failure}


def settings(options):
    """Only these non-secret options are shown to the ingress UI."""
    return {
        "skill_id": (options.get("skill_id") or "").strip(),
        "ha_url": (options.get("ha_url") or "").strip().lower().rstrip("/"),
        "invocation_name": options.get("invocation_name", "notification helper").strip().lower(),
        "backend": options.get("backend", BACKENDS[0]),
    }


def valid_invocation(name):
    return bool(re.fullmatch(r"[a-z][a-z0-9 ]{1,59}", name) and "  " not in name)


def configured(values):
    return bool(
        re.fullmatch(r"amzn1\.ask\.skill\.[a-zA-Z0-9-]{1,128}", values["skill_id"])
        and ORIGIN.fullmatch(values["ha_url"])
        and valid_invocation(values["invocation_name"])
        and values["backend"] in BACKENDS
    )


def response(start, status, body=b"", mime="text/plain"):
    start(status, [
        ("Content-Type", mime), ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),
        ("Content-Security-Policy", "default-src 'self'; base-uri 'none'; form-action 'none'; object-src 'none'"),
    ])
    return [body]


def public_app(values, observe=None):
    ready = configured(values)
    if ready:
        verifier = Verifier(values["skill_id"])
        handler = build_handler(values["skill_id"], values["ha_url"], values["backend"], observe)

    def receive(env, start):
        if env["PATH_INFO"] != PUBLIC_PATH or env["REQUEST_METHOD"] != "POST":
            return response(start, "404 Not Found")
        if not ready:
            return response(start, "503 Service Unavailable")
        try:
            size = int(env["CONTENT_LENGTH"])
            if not 0 < size <= 256 * 1024:
                raise ValueError("Invalid body size")
            if env["CONTENT_TYPE"].partition(";")[0].strip().lower() != "application/json":
                raise ValueError("Expected JSON")
            body = env["wsgi.input"].read(size)
            if len(body) != size:
                raise ValueError("Incomplete body")
            event = verifier.verify(body, env)
        except Exception:
            verification_failed()
            return response(start, "400 Bad Request")
        if observe:
            observe("signed")
        try:
            payload = json.dumps(handler(event, None), allow_nan=False).encode()
        except Exception:
            return response(start, "500 Internal Server Error")
        return response(start, "200 OK", payload, "application/json")

    return receive


def ingress_app(values, hostname, public_alive, controller=None, evidence=None, monitor=None, directory=None):
    # A fresh per-process value both binds forms to this boot and lets the
    # browser distinguish a restart from the old process still responding.
    boot = secrets.token_hex(24)
    testing = threading.Lock()
    setup_lock = threading.Lock()
    assets = {route: (path.read_bytes(), mime)
              for route, (path, mime) in ASSETS.items()}

    def prepare_model(data):
        nonlocal monitor
        if (configured(values) or directory is None or not isinstance(data, dict)
                or data.keys() != {"skill_id", "model_locale", "invocation_name"}
                or not all(isinstance(v, str) for v in data.values())
                or not re.fullmatch(r"amzn1\.ask\.skill\.[a-zA-Z0-9-]{1,128}", data["skill_id"])
                or data["model_locale"] not in LOCALES or not valid_invocation(data["invocation_name"])):
            raise ValueError
        if monitor and monitor.setup_options == data:
            return monitor.snapshot()
        candidate = Monitor(data, core, directory, initial=True)
        if candidate.login.path.exists():
            saved = json.loads(candidate.login.path.read_text())
            if any(saved["credentials"].values()) and (
                    saved["skill"] != candidate.skill or saved["locale"] != candidate.locale):
                raise ValueError
        if monitor:
            with monitor.lock:
                if monitor.checking or monitor.queued or monitor.job or all(monitor.credentials.values()):
                    raise ValueError
                monitor.retired = True
                monitor.wake.set()
        monitor = candidate
        threading.Thread(target=monitor.run, daemon=True).start()
        return monitor.snapshot()

    def submit(env, start):
        if (env.get("HTTP_X_SETUP_BOOT") != boot
                or env.get("HTTP_SEC_FETCH_SITE", "same-origin") != "same-origin"):
            return response(start, "403 Forbidden")
        try:
            size = int(env["CONTENT_LENGTH"])
            if not 0 < size <= 4096 or env["CONTENT_TYPE"] != "application/json":
                raise ValueError
            raw = json.loads(env["wsgi.input"].read(size))
            if (not configured(values) and controller and controller.state != "idle"
                    and env["PATH_INFO"] != "/apply"):
                return response(start, "409 Conflict")
            if env["PATH_INFO"] == "/prepare-model":
                try:
                    state = prepare_model(raw)
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    return response(start, "409 Conflict")
                return response(start, "200 OK", json.dumps(state).encode(), "application/json")
            if monitor and monitor.initial and env["PATH_INFO"] in ("/amazon-login", "/model-action"):
                if env.get("HTTP_X_MODEL_TARGET") != monitor.target:
                    return response(start, "409 Conflict")
            if env["PATH_INFO"] == "/amazon-login":
                if not monitor:
                    raise ValueError
                if raw != {"action": "disconnect"} and not env.get("HTTP_ORIGIN", "").startswith("https://"):
                    return response(start, "403 Forbidden")
                try:
                    result = monitor.connection(raw)
                except Exception:
                    # Never return Amazon errors, credentials or the pasted URL.
                    return response(start, "400 Bad Request")
                return response(start, "200 OK", json.dumps(result).encode(), "application/json")
            if env["PATH_INFO"] == "/model-action":
                if (monitor and isinstance(raw, dict) and raw.keys() == {"action", "revision"}
                        and raw["action"] == "acknowledge" and isinstance(raw["revision"], str)):
                    if not monitor.acknowledge(raw["revision"]):
                        return response(start, "409 Conflict")
                    return response(start, "200 OK", json.dumps(monitor.snapshot()).encode(),
                                    "application/json")
                if (monitor and isinstance(raw, dict) and raw.keys() == {"action", "revision"}
                        and raw["action"] == "update"):
                    if not env.get("HTTP_ORIGIN", "").startswith("https://"):
                        return response(start, "403 Forbidden")
                    if not monitor.approve(raw["revision"]):
                        return response(start, "409 Conflict")
                    return response(start, "200 OK", json.dumps(monitor.snapshot()).encode(),
                                    "application/json")
                if not monitor or raw not in ({"action": "check"}, {"action": "acknowledge"}):
                    raise ValueError
                if raw["action"] == "acknowledge":
                    if not monitor.acknowledge():
                        return response(start, "409 Conflict")
                else:
                    monitor.request_check()
                return response(start, "200 OK", json.dumps(monitor.snapshot()).encode(),
                                "application/json")
            if env["PATH_INFO"] == "/trial":
                if (not isinstance(raw, dict) or raw.keys() != {"echo", "whisper"}
                        or not isinstance(raw["echo"], str) or not isinstance(raw["whisper"], bool)):
                    raise ValueError
            else:
                if not isinstance(raw, dict) or not all(isinstance(v, str) for v in raw.values()):
                    raise ValueError
                locale = raw.pop("model_locale", None)
                if raw != settings(raw) or not configured(raw):
                    raise ValueError
                if locale is not None:
                    if locale not in LOCALES:
                        raise ValueError
                    raw["model_locale"] = locale
                if monitor and monitor.initial:
                    with monitor.lock:
                        if monitor.approved or monitor.checking or (
                                (all(monitor.credentials.values()) or monitor.job) and
                                any(raw.get(k) != v for k, v in monitor.setup_options.items())):
                            return response(start, "409 Conflict")
        except (ValueError, KeyError, RecursionError):
            return response(start, "400 Bad Request")
        if env["PATH_INFO"] == "/trial":
            return run_trial(start, raw)
        state = controller.apply(raw) if controller else "unavailable"
        return response(start, "200 OK", json.dumps({"state": state}).encode(), "application/json")

    def run_trial(start, request=None, *, preflight=False):
        if values["backend"] != BACKENDS[0] or (
                not preflight and (not configured(values) or not public_alive())):
            return response(start, "503 Service Unavailable")
        # Leave the other ingress worker free for the watchdog and status reads.
        if not testing.acquire(blocking=False):
            result = {"status": "busy"}
        else:
            try:
                result = prerequisites() if preflight else trial(values["invocation_name"], request)
            finally:
                testing.release()
        return response(start, "200 OK", json.dumps(result).encode(), "application/json")

    def serve(env, start):
        # Do not use forwarded addresses. The direct peer must be Supervisor.
        if env.get("REMOTE_ADDR") != SUPERVISOR:
            return response(start, "403 Forbidden")
        path = env["PATH_INFO"]
        if path in ("/apply", "/trial", "/model-action", "/amazon-login", "/prepare-model") and env["REQUEST_METHOD"] == "POST":
            if configured(values) or path == "/trial":
                return submit(env, start)
            with setup_lock:
                return submit(env, start)
        if env["REQUEST_METHOD"] != "GET":
            return response(start, "405 Method Not Allowed")
        if path == "/health":
            return response(start, "200 OK" if public_alive() else "503 Service Unavailable")
        if path == "/prerequisites.json":
            return run_trial(start, preflight=True)
        if path == "/echoes.json":
            return run_trial(start)
        if path == "/settings.json":
            body = json.dumps({
                "options": values, "configured": configured(values),
                "model_status": monitor.snapshot() if monitor else None,
                "hostname": hostname, "path": PUBLIC_PATH, "locales": LOCALES,
                "boot": boot, "running": public_alive(),
                "apply_state": controller.state if controller else "unavailable",
                "evidence": sorted(evidence.copy()) if evidence else [],
            }).encode()
            return response(start, "200 OK", body, "application/json")
        if path not in assets:
            return response(start, "404 Not Found")
        return response(start, "200 OK", *assets[path])

    return serve


def main():
    initial = json.loads(Path("/data/options.json").read_text())
    values = settings(initial)
    monitor = None
    directory = None
    try:
        directory = storage()
        if os.getuid() == 0:
            os.chown(directory, 65534, 65534, follow_symlinks=False)
    except (OSError, ValueError, KeyError):
        directory = None
        print("Model monitoring unavailable. Check model files and app storage.")
    if os.getuid() == 0:
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    if directory is not None and configured(values):
        try:
            monitor = Monitor(initial, core, directory)
        except (OSError, ValueError, KeyError):
            print("Could not load model monitoring data.")
    # No access logs, raw request bodies, signed headers or session data.
    logging.disable(logging.WARNING)
    limits = dict(host="0.0.0.0", max_request_body_size=262145,
                  max_request_header_size=16384, channel_timeout=15,
                  connection_limit=64, expose_tracebacks=False)
    evidence = set()  # Only milestone names, scoped to this process.
    public = create_server(public_app(values, evidence.add), port=8590, threads=4, **limits)
    worker = threading.Thread(target=public.run, daemon=True)
    guide = ingress_app(values, socket.gethostname(), worker.is_alive, SelfConfig(initial), evidence, monitor, directory)
    admin = create_server(guide, port=8099, threads=2, **limits)
    worker.start()
    if monitor:
        threading.Thread(target=monitor.run, daemon=True).start()
    print("Notification endpoint configured." if configured(values)
          else "Open the Home Assistant app web UI to finish setup.")
    admin.run()


if __name__ == "__main__":
    main()
