"""Supervisor operations for this app only, invoked via admin ingress."""
from http.client import HTTPConnection
import json
import os
import socket
import threading


class _LocalConnection(HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(os.environ["SUPERVISOR_SOCKET"])


def _request(method, path, payload=None):
    # Fixed internal host and paths. Never follow redirects or retry mutations.
    # The app drops root before serving; some Supervisors mount a root-only
    # socket. Select the transport before sending anything, never replay.
    path_to_socket = os.environ.get("SUPERVISOR_SOCKET")
    local = path_to_socket and os.access(path_to_socket, os.W_OK)
    connection = (_LocalConnection if local else HTTPConnection)("supervisor", timeout=8)
    try:
        headers = {} if local else {"Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"]}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode()
        connection.request(method, "/addons/self/" + path, body, headers)
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Supervisor rejected request")
        reply = json.loads(response.read(65536))
        if reply["result"] != "ok":
            raise ValueError("Supervisor reported failure")
        return reply.get("data")
    finally:
        connection.close()


class SelfConfig:
    """Serialize submissions. Never restart on an unverified save."""

    def __init__(self, initial):
        self.initial = initial
        self.lock = threading.Lock()
        self.state = "idle"

    def apply(self, options):
        if not self.lock.acquire(blocking=False):
            return "busy"
        try:
            if self.state != "idle":
                return self.state
            # Supervisor doesn't provide atomic compare-and-set. Check for
            # pending edits in the Configuration tab just before the write.
            if _request("GET", "options/config") != self.initial:
                self.state = "conflict"
                return self.state
            # The guide only submits public settings. Retain private SMAPI options.
            options = {**self.initial, **options}
            if options == self.initial:
                return "unchanged"
            self.state = "unconfirmed"
            _request("POST", "options", {"options": options})
            if _request("GET", "options/config") != options:
                return self.state
            self.state = "restarting"
            # Allow ingress to return before Supervisor stops this process.
            timer = threading.Timer(1, self._restart)
            timer.daemon = True
            timer.start()
            return self.state
        except Exception:
            # No raw Supervisor responses or exceptions in the UI or logs.
            return "unavailable" if self.state == "idle" else self.state
        finally:
            self.lock.release()

    def _restart(self):
        try:
            _request("POST", "restart")
        except Exception:
            self.state = "restart_unconfirmed"
