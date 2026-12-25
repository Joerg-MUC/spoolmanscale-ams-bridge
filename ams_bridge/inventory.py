"""Spoolman lookup, read-only.

The bridge books against the same inventory as the scale, so it only needs to
know whether a spool exists and how much of it is left. Nothing is written.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Dict, List, Optional, Set, Tuple

CACHE_S = 30.0
SLOT_FIELD = "slot"       # extra field of a spool: its place inside the location


class Inventory:
    """Spoolman client with a short cache. Reads, and sets a spool's location and slot when asked to."""

    def __init__(self, base: str, timeout: float = 4.0):
        self.base = base.rstrip("/")
        self.timeout = timeout
        self._cache: Dict[int, Tuple[float, Optional[dict]]] = {}
        self._all: Optional[Tuple[float, List[dict]]] = None

    def spool(self, spool_id: int, fresh: bool = False) -> Tuple[str, Optional[dict]]:
        """Returns ('ok', spool), ('missing', None) or ('down', None). `fresh` skips the cache."""
        if not self.base:
            return "down", None
        hit = self._cache.get(spool_id)
        if hit and not fresh and time.time() - hit[0] < CACHE_S:
            return ("ok", hit[1]) if hit[1] else ("missing", None)
        try:
            with urllib.request.urlopen("%s/api/v1/spool/%d" % (self.base, spool_id),
                                        timeout=self.timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
            self._cache[spool_id] = (time.time(), data)
            return "ok", data
        except urllib.error.HTTPError as e:
            if e.code == 404:
                self._cache[spool_id] = (time.time(), None)
                return "missing", None
            return "down", None
        except (urllib.error.URLError, OSError, ValueError):
            return "down", None

    def set_location(self, spool_id: int, location: str) -> bool:
        """Sets the `location` of a spool, nothing else. False when Spoolman does not take it."""
        return self._patch(spool_id, {"location": location}) == 200

    def set_slot(self, spool_id: int, slot: Optional[str]) -> bool:
        """Sets the extra field `slot` of a spool, or removes it with None. Spoolman keeps the other
        extra fields. A missing field is created on the first write."""
        body = {"extra": {SLOT_FIELD: json.dumps(slot) if slot else None}}
        status = self._patch(spool_id, body)
        if status == 400 and slot and self._create_slot_field():
            status = self._patch(spool_id, body)
        return status == 200

    def _patch(self, spool_id: int, body: dict) -> int:
        """The HTTP status of a PATCH on a spool, 0 when Spoolman does not answer."""
        if not self.base:
            return 0
        req = urllib.request.Request("%s/api/v1/spool/%d" % (self.base, spool_id), method="PATCH",
                                     data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout):
                pass
        except urllib.error.HTTPError as e:
            return e.code
        except (urllib.error.URLError, OSError, ValueError):
            return 0
        self._cache.pop(spool_id, None)
        self._all = None
        return 200

    def _create_slot_field(self) -> bool:
        """True when the field was just created. An existing field is left as it is."""
        url = self.base + "/api/v1/field/spool"
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as r:
                if any(f.get("key") == SLOT_FIELD for f in json.loads(r.read().decode("utf-8"))):
                    return False
            req = urllib.request.Request("%s/%s" % (url, SLOT_FIELD), method="POST",
                                         data=json.dumps({"name": "Slot", "field_type": "text"}).encode("utf-8"),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=self.timeout):
                return True
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def card_owners(self, card_uid: str) -> Optional[Set[int]]:
        """Ids of the spools that hold this tag UID, None when the inventory does not answer."""
        if not self.base:
            return None
        if self._all is None or time.time() - self._all[0] > CACHE_S:
            try:
                with urllib.request.urlopen(self.base + "/api/v1/spool?allow_archived=true&limit=2000",
                                            timeout=self.timeout) as r:
                    self._all = (time.time(), json.loads(r.read().decode("utf-8")))
            except (urllib.error.URLError, OSError, ValueError):
                return None
        wanted = card_uid.upper()
        return {s["id"] for s in self._all[1] if wanted in spool_uids(s)}

    def remain_g(self, spool_id: int) -> Optional[int]:
        """Grams left on a spool, None when unknown or the inventory is not answering."""
        status, spool = self.spool(spool_id)
        grams = (spool or {}).get("remaining_weight") if status == "ok" else None
        return int(grams) if isinstance(grams, (int, float)) else None


def spool_uids(spool: dict) -> Set[str]:
    """Every tag UID a Spoolman spool carries: native tags and the extra fields card_uids and rfid_tag.

Reading all three keeps the bridge usable with any tag setup (native tags, SpoolLink in card_uids mode,
Happy Hare via rfid_tag). A missing or empty field adds nothing.
"""
    uids = {str(t.get("uid", "")).upper() for t in spool.get("tags") or []}
    extra = spool.get("extra") or {}
    for key in ("card_uids", "rfid_tag"):
        raw = extra.get(key) or ""
        try:                                   # Spoolman stores extra values as JSON text
            raw = json.loads(raw)
        except ValueError:
            pass
        if isinstance(raw, list):
            uids.update(str(x).upper() for x in raw)
        elif isinstance(raw, str):
            uids.update(x.strip().upper() for x in raw.split(","))
    uids.discard("")
    return uids


def slot_value(spool: dict) -> str:
    """The text of the extra field `slot`, "" when the spool has none."""
    raw = (spool.get("extra") or {}).get(SLOT_FIELD) or ""
    try:                                       # Spoolman stores extra values as JSON text
        raw = json.loads(raw)
    except ValueError:
        pass
    return str(raw or "")
