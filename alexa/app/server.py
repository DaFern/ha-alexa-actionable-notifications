"""Two isolated HTTP listeners: Supervisor ingress and signed ASK callbacks."""
import json
import logging
import os
from pathlib import Path
import re
import socket
import threading

from waitress import create_server

from correlated import LOCALES
from notification_skill import build_handler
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


def public_app(values):
    ready = configured(values)
    if ready:
        verifier = Verifier(values["skill_id"])
        handler = build_handler(values["skill_id"], values["ha_url"], values["backend"])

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
        try:
            payload = json.dumps(handler(event, None), allow_nan=False).encode()
        except Exception:
            return response(start, "500 Internal Server Error")
        return response(start, "200 OK", payload, "application/json")

    return receive


def ingress_app(values, hostname, public_alive):
    assets = {route: (path.read_bytes(), mime)
              for route, (path, mime) in ASSETS.items()}
    assets["/settings.json"] = (json.dumps({
        "options": values, "configured": configured(values),
        "hostname": hostname, "path": PUBLIC_PATH, "locales": LOCALES,
    }).encode(), "application/json")

    def serve(env, start):
        # Do not use forwarded addresses. The direct peer must be Supervisor.
        if env.get("REMOTE_ADDR") != SUPERVISOR:
            return response(start, "403 Forbidden")
        if env["REQUEST_METHOD"] != "GET":
            return response(start, "405 Method Not Allowed")
        path = env["PATH_INFO"]
        if path == "/health":
            return response(start, "200 OK" if public_alive() else "503 Service Unavailable")
        if path not in assets:
            return response(start, "404 Not Found")
        return response(start, "200 OK", *assets[path])

    return serve


def main():
    values = settings(json.loads(Path("/data/options.json").read_text()))
    if os.getuid() == 0:
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    # No access logs, raw request bodies, signed headers or session data.
    logging.disable(logging.WARNING)
    limits = dict(host="0.0.0.0", max_request_body_size=262145,
                  max_request_header_size=16384, channel_timeout=15,
                  connection_limit=64, expose_tracebacks=False)
    public = create_server(public_app(values), port=8590, threads=4, **limits)
    worker = threading.Thread(target=public.run, daemon=True)
    guide = ingress_app(values, socket.gethostname(), worker.is_alive)
    admin = create_server(guide, port=8099, threads=2, **limits)
    worker.start()
    print("Notification endpoint configured." if configured(values)
          else "Open the Home Assistant app web UI to finish setup.")
    admin.run()


if __name__ == "__main__":
    main()
