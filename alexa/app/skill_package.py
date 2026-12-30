"""Guarded SMAPI development package round trip. Never extract files to disk."""
from http.client import HTTPSConnection
from io import BytesIO
import json
import os
import re
import stat
import tempfile
import time
from urllib.parse import urlsplit
from zipfile import ZipFile, ZIP_DEFLATED

HOST = "api.amazonalexa.com"
LIMIT = 16 * 1024 * 1024


def exchange(host, method, path, expected, headers, body=None):
    connection = HTTPSConnection(host, timeout=15)
    try:
        connection.request(method, path, body, headers)
        reply = connection.getresponse()
        if reply.status != expected:
            raise ValueError("Amazon rejected the request")
        data = reply.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError("Oversized response")
        return data, reply.getheader("Location")
    finally:
        connection.close()


def transfer(url, body=None):
    # Never forward a developer bearer to a presigned storage URL.
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.fragment or not parts.path.startswith("/")
            or not re.fullmatch(r"(?:[a-z0-9.-]+\.)?s3(?:[.-][a-z0-9-]+)*\.amazonaws\.com",
                                parts.netloc)):
        raise ValueError("Expected Amazon S3")
    path = parts.path + ("?" + parts.query if parts.query else "")
    return exchange(parts.netloc, "GET" if body is None else "PUT", path, 200, {}, body)[0]


def edit(package, locale, model, matches):
    target = f"interactionModels/custom/{locale}.json"
    output = BytesIO()
    seen = set()
    with ZipFile(BytesIO(package)) as src, ZipFile(output, "w", ZIP_DEFLATED) as dest:
        entries = src.infolist()
        if len(entries) > 1000 or sum(i.file_size for i in entries) > LIMIT * 2:
            raise ValueError("Oversized package")
        for item in entries:
            name = item.filename
            if (name != item.orig_filename or name.casefold() in seen or "\\" in name
                    or any(p in ("", ".", "..") for p in name.rstrip("/").split("/"))
                    or stat.S_ISLNK(item.external_attr >> 16)):
                raise ValueError("Unsafe package")
            seen.add(name.casefold())
            data = src.read(item)
            if name == target:
                original = json.loads(data)
                if not matches(original["interactionModel"]):
                    raise ValueError("Model changed since review")
                original["interactionModel"] = model["interactionModel"]
                data = json.dumps(original).encode()
            dest.writestr(name, data)
        if target not in src.namelist() or "skill.json" not in src.namelist():
            raise ValueError("Incomplete package")
    return output.getvalue()


def import_status(token, path, skill, locale):
    if not re.fullmatch(r"/v1/skills/imports/[a-zA-Z0-9_:-][a-zA-Z0-9_.:-]*", path):
        raise ValueError("Invalid import location")
    result = json.loads(exchange(HOST, "GET", path, 200, {"Authorization": "Bearer " + token})[0])
    status = result["status"]
    if status == "IN_PROGRESS":
        return "tracking"
    if status in ("FAILED", "ROLLBACK_FAILED", "ROLLBACK_SUCCEEDED", "SKIPPED"):
        return "failed"
    details = result.get("skill", {})
    if status != "SUCCEEDED" or details.get("skillId", skill) != skill:
        raise ValueError("Unexpected import response")
    names = {f"interactionModels.{locale}", f"interactionModels.{locale.replace('-', '_')}",
             f"interactionModels/custom/{locale}.json"}
    rows = [r for r in details.get("resources", []) if r.get("name") in names]
    if not rows:
        return "package_only"
    if len(rows) != 1:
        raise ValueError("Ambiguous locale result")
    if rows[0].get("status") == "IN_PROGRESS":
        return "tracking"
    return "imported" if rows[0].get("status") == "SUCCEEDED" and not rows[0].get("errors") else "failed"


def update(token, skill, locale, model, directory, matches, reserve):
    if not re.fullmatch(r"amzn1\.ask\.skill\.[\w-]+", skill) or not re.fullmatch("en-[A-Z]{2}", locale):
        raise ValueError("Invalid target")
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    base = "/v1/skills/"

    def job(kind, path, extra=None, body=None):
        _, location = exchange(HOST, "POST", base + skill + path, 202,
                               {**headers, **(extra or {})}, body)
        status = location.removeprefix("https://" + HOST)
        if not re.fullmatch(base + kind + r"/[a-zA-Z0-9_.:-]+", status):
            raise ValueError("Invalid job location")
        if kind == "imports":
            reserve(status)
            return
        for _ in range(30):
            result = json.loads(exchange(HOST, "GET", status, 200, headers)[0])
            if result["status"] == "SUCCEEDED":
                return result
            if result["status"] != "IN_PROGRESS":
                raise ValueError("Amazon job failed")
            time.sleep(2)
        raise TimeoutError

    export = job("exports", "/stages/development/exports")["skill"]
    tag = export["eTag"]
    if not re.fullmatch(r'"?[a-zA-Z0-9_.:+/=-]+"?', tag):
        raise ValueError("Missing package revision")
    package = transfer(export["location"])
    candidate = edit(package, locale, model, matches)
    with tempfile.NamedTemporaryFile(dir=directory, prefix=f"before-{locale}-",
                                     suffix=".zip", delete=False) as backup:
        backup.write(package)
        backup.flush()
        os.fsync(backup.fileno())
    upload = json.loads(exchange(HOST, "POST", base + "uploads", 201, headers)[0])["uploadUrl"]
    transfer(upload, candidate)
    reserve()
    job("imports", "/imports", {"If-Match": tag}, json.dumps({"location": upload}))
