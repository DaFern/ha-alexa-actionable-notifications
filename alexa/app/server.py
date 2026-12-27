"""Two isolated HTTP listeners: Supervisor ingress and signed ASK callbacks."""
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
from notification_skill import build_handler
from self_config import SelfConfig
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


def settings(options):
    """Only these non-secret options are shown to the ingress UI."""
    return {
        "skill_id": (options.get("skill_id") or "").strip(),
        "ha_url": (options.get("ha_url") or "").strip().lower().rstrip("/"),
        "invocation_name": options.get("invocation_name", "notification helper").strip().lower(),
        "backend": options.get("backend", BACKENDS[0]),
    }


def configured(values):
    return bool(
        re.fullmatch(r"amzn1\.ask\.skill\.[a-zA-Z0-9-]{1,128}", values["skill_id"])
        and ORIGIN.fullmatch(values["ha_url"])
        and re.fullmatch(r"[a-z][a-z0-9 ]{1,59}", values["invocation_name"])
        and "  " not in values["invocation_name"]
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
            return response(start, "400 Bad Request")
        if observe:
            observe("signed")
        try:
            payload = json.dumps(handler(event, None), allow_nan=False).encode()
        except Exception:
            return response(start, "500 Internal Server Error")
        return response(start, "200 OK", payload, "application/json")

    return receive


def ingress_app(values, hostname, public_alive, controller=None, evidence=None):
    # A fresh per-process value both binds forms to this boot and lets the
    # browser distinguish a restart from the old process still responding.
    boot = secrets.token_hex(24)
    assets = {route: (path.read_bytes(), mime)
              for route, (path, mime) in ASSETS.items()}

    def apply(env, start):
        if (env.get("HTTP_X_SETUP_BOOT") != boot
                or env.get("HTTP_SEC_FETCH_SITE", "same-origin") != "same-origin"):
            return response(start, "403 Forbidden")
        try:
            size = int(env["CONTENT_LENGTH"])
            if not 0 < size <= 4096 or env["CONTENT_TYPE"] != "application/json":
                raise ValueError
            raw = json.loads(env["wsgi.input"].read(size))
            if (not isinstance(raw, dict) or raw.keys() != values.keys()
                    or not all(isinstance(v, str) for v in raw.values())
                    or raw != settings(raw) or not configured(raw)):
                raise ValueError
        except (ValueError, KeyError, RecursionError):
            return response(start, "400 Bad Request")
        state = controller.apply(raw) if controller else "unavailable"
        return response(start, "200 OK", json.dumps({"state": state}).encode(), "application/json")

    def serve(env, start):
        # Do not use forwarded addresses. The direct peer must be Supervisor.
        if env.get("REMOTE_ADDR") != SUPERVISOR:
            return response(start, "403 Forbidden")
        path = env["PATH_INFO"]
        if path == "/apply" and env["REQUEST_METHOD"] == "POST":
            return apply(env, start)
        if env["REQUEST_METHOD"] != "GET":
            return response(start, "405 Method Not Allowed")
        if path == "/health":
            return response(start, "200 OK" if public_alive() else "503 Service Unavailable")
        if path == "/settings.json":
            body = json.dumps({
                "options": values, "configured": configured(values),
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
    if os.getuid() == 0:
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    # No access logs, raw request bodies, signed headers or session data.
    logging.disable(logging.WARNING)
    limits = dict(host="0.0.0.0", max_request_body_size=262145,
                  max_request_header_size=16384, channel_timeout=15,
                  connection_limit=64, expose_tracebacks=False)
    evidence = set()  # Only milestone names, scoped to this process.
    public = create_server(public_app(values, evidence.add), port=8590, threads=4, **limits)
    worker = threading.Thread(target=public.run, daemon=True)
    guide = ingress_app(values, socket.gethostname(), worker.is_alive, SelfConfig(initial), evidence)
    admin = create_server(guide, port=8099, threads=2, **limits)
    worker.start()
    print("Notification endpoint configured." if configured(values)
          else "Open the Home Assistant app web UI to finish setup.")
    admin.run()


if __name__ == "__main__":
    main()
