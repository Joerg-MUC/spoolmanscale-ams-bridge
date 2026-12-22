"""A small Moonraker HTTP client, standard library only."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from .base import AdapterError


class MoonrakerClient:
    """GET and POST against Moonraker. Network failures become AdapterError(503)."""

    def __init__(self, base: str, timeout: float = 4.0, api_key: str = ""):
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.api_key = api_key

    def _request(self, method: str, path: str, doc: Optional[dict] = None) -> Dict[str, Any]:
        data = json.dumps(doc).encode("utf-8") if doc is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.api_key:
            req.add_header("X-Api-Key", self.api_key)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise AdapterError(502, "Moonraker answered HTTP %d" % e.code)
        except (urllib.error.URLError, OSError):
            raise AdapterError(503, "Moonraker not reachable")
        except ValueError:
            raise AdapterError(502, "Moonraker sent something that is not JSON")

    def query(self, objects: str) -> Dict[str, Any]:
        """`objects` is the raw query string, e.g. 'print_stats&toolhead'. Returns result.status."""
        doc = self._request("GET", "/printer/objects/query?" + objects)
        try:
            return doc["result"]["status"]
        except (KeyError, TypeError):
            raise AdapterError(502, "unexpected Moonraker answer")

    def get(self, path: str) -> Dict[str, Any]:
        return self._request("GET", path)

    def post(self, path: str, doc: dict) -> Dict[str, Any]:
        return self._request("POST", path, doc)

    def gcode(self, script: str) -> None:
        self._request("POST", "/printer/gcode/script", {"script": script})
