"""The web interface: one page and a small JSON API under /ui/api/.

It is switched on by `ui_password` in the config (plain text, or the hash the interface writes
when the password is changed). Without a password every route answers 403. Reading and writing
use HTTP Basic auth; writing also needs the header `X-Requested-With: ams-bridge-ui`, so a page
on another site cannot trigger a change. The API never returns a secret, see config.py.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple

from . import __version__, config, mqtt
from .adapters.base import AdapterError
from .adapters.moonraker import MoonrakerClient

API = "/ui/api/"
CSRF_HEADER = ("X-Requested-With", "ams-bridge-ui")
MAX_BODY = 65536
AUTH_CACHE_S = 300.0

_verified: Dict[str, float] = {}       # sha256 of a checked Authorization header -> expiry


def handle(bridge: Any, h: Any, method: str, path: str) -> bool:
    """Answers the request when it belongs to the web interface and returns True."""
    path = path.rstrip("/") or "/"
    if path in ("/", "/ui"):
        if method != "GET":
            _text(h, 405, "text/plain", "method not allowed")
            return True
        if not _authorized(bridge, h):
            return True
        _page(h)
        return True
    if not path.startswith(API):
        return False
    if not _authorized(bridge, h):
        return True
    if method != "GET" and h.headers.get(CSRF_HEADER[0], "") != CSRF_HEADER[1]:
        h.send_json(403, {"error": "missing header %s" % CSRF_HEADER[0]})
        return True
    route = path[len(API):]
    try:
        if method == "GET" and route == "state":
            h.send_json(200, state_doc(bridge))
        elif method == "GET" and route == "config":
            h.send_json(200, config_doc(bridge))
        elif method == "PUT" and route == "config":
            _put_config(bridge, h)
        elif method == "POST" and route == "test":
            h.send_json(200, run_test(_body(h) or {}, _base_dir(bridge)))
        elif method == "POST" and route == "auto/clear":
            spool = bridge.auto.clear() if bridge.auto else None
            if spool is not None:
                bridge.events.add("Auto: note for spool %d withdrawn in the web interface" % spool)
            h.send_json(200, {"cleared": spool})
        elif method == "GET" and route == "trace.txt":
            _text(h, 200, "text/plain", bridge.trace.text() or "(the trace is empty)\n")
        elif method == "POST" and route == "trace":
            doc = _body(h) or {}
            if doc.get("clear"):
                bridge.trace.clear()
            if "enabled" in doc:
                bridge.trace.set_enabled(bool(doc["enabled"]))
            h.send_json(200, {"enabled": bridge.trace.enabled})
        elif method == "POST" and route == "restart":
            if bridge.restart is None:
                h.send_json(501, {"error": "restart is not available here"})
            else:
                bridge.events.add("Restart asked for in the web interface")
                bridge.restart()
                h.send_json(200, {"restarting": True})
        else:
            h.send_json(404, {"error": "unknown route"})
    except OSError as e:
        h.send_json(500, {"error": str(e)})
    return True


# -- access ---------------------------------------------------------------------

def _authorized(bridge: Any, h: Any) -> bool:
    stored = getattr(bridge, "ui_password", "")
    if not stored:
        _text(h, 403, "text/plain", "The web interface is off. Set ui_password in the config file "
                                    "and restart the bridge.")
        return False
    header = h.headers.get("Authorization", "")
    token = hashlib.sha256((stored + "\0" + header).encode("utf-8")).hexdigest()
    now = time.time()
    if _verified.get(token, 0.0) > now:
        return True
    ok = False
    if header.startswith("Basic "):
        try:
            _user, _sep, given = base64.b64decode(header[6:]).decode("utf-8").partition(":")
            ok = config.check_password(stored, given)
        except (ValueError, UnicodeDecodeError):
            ok = False
    if ok:
        _verified[token] = now + AUTH_CACHE_S
        return True
    time.sleep(0.5)                                  # a wrong guess costs time
    body = b"login needed"
    h.send_response(401)
    h.send_header("WWW-Authenticate", 'Basic realm="ams-bridge"')
    h.send_header("Content-Type", "text/plain")
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Connection", "close")
    h.end_headers()
    h.wfile.write(body)
    return False


def _text(h: Any, code: int, ctype: str, text: str) -> None:
    body = text.encode("utf-8")
    h.send_response(code)
    h.send_header("Content-Type", ctype + "; charset=utf-8")
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Connection", "close")
    h.end_headers()
    h.wfile.write(body)


def _page(h: Any) -> None:
    body = PAGE.encode("utf-8")
    h.send_response(200)
    h.send_header("Content-Type", "text/html; charset=utf-8")
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Frame-Options", "DENY")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("Content-Security-Policy",
                  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'")
    h.send_header("Connection", "close")
    h.end_headers()
    h.wfile.write(body)


def _body(h: Any) -> Optional[Dict[str, Any]]:
    n = int(h.headers.get("Content-Length") or 0)
    if n <= 0 or n > MAX_BODY:
        return None
    try:
        doc = json.loads(h.rfile.read(n).decode("utf-8"))
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


# -- documents --------------------------------------------------------------------

def _base_dir(bridge: Any) -> str:
    return os.path.dirname(os.path.abspath(bridge.config_path)) if bridge.config_path else "."


MODULE_NAMES = {"ams": "AMS", "n3f": "AMS 2 Pro", "n3s": "AMS HT", "ams_lite": "AMS Lite"}


def detected(snap: Dict[str, Any], kind: str = "", source: str = "") -> str:
    """What the printer reports, in words: units with their trays and the external spool."""
    units = snap.get("ams", []) or []
    parts = []
    if kind in ("u1paxx", "u1stock", "klipper") and units:
        trays = [t for u in units for t in u.get("tray", [])]
        parts.append("%d slot%s, %d loaded%s" % (len(trays), "" if len(trays) == 1 else "s",
                                                 sum(1 for t in trays if t.get("exists")),
                                                 " (from %s)" % source if source else ""))
    else:
        for u in units:
            name = MODULE_NAMES.get(u.get("module_type", ""), "AMS HT" if u.get("is_ams_ht") else "AMS")
            trays = u.get("tray", [])
            parts.append("%s %s: %d tray%s, %d loaded" % (name, u["id"], len(trays), "" if len(trays) == 1 else "s",
                                                          sum(1 for t in trays if t.get("exists"))))
    if snap.get("vt_tray"):
        parts.append("external spool")
    if not parts:
        return "nothing reported yet" if not snap.get("connected") else "no units"
    return "; ".join(parts)


def state_doc(bridge: Any) -> Dict[str, Any]:
    printers = []
    for p in bridge.printers.values():
        snap = p.snapshot()
        trays = []
        for unit in snap.get("ams", []):
            for t in unit.get("tray", []):
                trays.append({"ams": unit["id"], "tray": t["id"], "exists": bool(t.get("exists")),
                              "material": t.get("tray_type", ""), "color": t.get("tray_color", ""),
                              "spool_id": t.get("spool_id")})
        for t in snap.get("vt_tray", []):
            trays.append({"ams": 255, "tray": t["id"], "exists": bool(t.get("exists")),
                          "material": t.get("tray_type", ""), "color": t.get("tray_color", ""),
                          "spool_id": t.get("spool_id")})
        printers.append({"id": p.id, "name": p.full_name, "type": p.kind or "?", "virtual": p.virtual,
                         "auto": p.auto, "connected": bool(snap.get("connected")),
                         "state": snap.get("gcode_state", ""), "trays": trays,
                         "detected": detected(snap, p.kind or "", getattr(p.adapter, "source", ""))})
    auto = None
    if bridge.auto is not None:
        auto = {"spool_id": bridge.auto.current(), "remaining_s": bridge.auto.remaining_s(),
                "window_s": int(bridge.auto.window_s)}
    return {"version": __version__, "uptime_s": int(time.time() - bridge.started), "printers": printers,
            "auto": auto, "events": bridge.events.recent(40),
            "trace": {"enabled": bridge.trace.enabled, "lines": bridge.trace.recent(80)},
            "can_restart": bridge.restart is not None}


def config_doc(bridge: Any) -> Dict[str, Any]:
    cfg = config.load(bridge.config_path)
    doc = config.public_view(cfg, _base_dir(bridge))
    _errors, warnings = config.validate(cfg, _base_dir(bridge))
    doc["warnings"] = warnings
    live = {p.id: p for p in bridge.printers.values()}
    for spec in doc["printers"]:
        p = live.get(spec.get("id"))
        if p is not None and p.kind == spec.get("type") and not p.virtual:
            spec["detected"] = detected(p.snapshot(), p.kind or "", getattr(p.adapter, "source", ""))
    return doc


def _put_config(bridge: Any, h: Any) -> None:
    payload = _body(h)
    if payload is None:
        h.send_json(400, {"errors": ["The request is empty or too large."]})
        return
    base = _base_dir(bridge)
    try:
        new, codes = config.apply_payload(config.load(bridge.config_path), payload)
    except ValueError as e:
        h.send_json(400, {"errors": [str(e)]})
        return
    errors, warnings = config.validate(new, base, codes)
    if errors:
        h.send_json(400, {"errors": errors, "warnings": warnings})
        return
    config.write_access_codes(new, codes, base)
    config.save(bridge.config_path, new)
    bridge.events.add("Config saved in the web interface (applies after a restart)")
    h.send_json(200, {"ok": True, "warnings": warnings})


def run_test(doc: Dict[str, Any], base_dir: str = ".") -> Dict[str, Any]:
    """A quick check of one address. Never touches a printer's settings."""
    kind = doc.get("kind")
    try:
        if kind == "spoolman":
            base = str(doc.get("url", "")).rstrip("/")
            with urllib.request.urlopen(base + "/api/v1/info", timeout=4) as r:
                info = json.loads(r.read().decode("utf-8"))
            return {"ok": True, "message": "Spoolman %s answers." % info.get("version", "")}
        if kind in ("u1paxx", "u1stock", "klipper"):
            raw = MoonrakerClient(str(doc.get("url", "")), api_key=str(doc.get("moonraker_key") or "")).query(
                "print_stats")
            return {"ok": True, "message": "Moonraker answers, state: %s." % (raw.get("print_stats") or {}).get(
                "state", "unknown")}
        if kind == "bambu":
            host = str(doc.get("host", ""))
            with socket.create_connection((host, 8883), timeout=4):
                pass
            # The code typed in the card wins, else the one in the file next to the config. It never leaves this function.
            code = str(doc.get("access_code") or "").strip() or config.read_access_code(base_dir, str(doc.get("access_code_file") or ""))
            if not code:
                return {"ok": True, "message": "Port 8883 is reachable. There is no access code to test yet."}
            result = mqtt.check_login(host, 8883, "bblp", code, "ams-bridge-test-%04x" % random.randrange(0x10000))
            if result == 0:
                return {"ok": True, "message": "The printer answers and accepts the access code."}
            if result in (4, 5):
                return {"ok": False, "message": "The printer refuses the access code."}
            return {"ok": False, "message": "The printer refused the connection (code %d)." % result}
    except AdapterError as e:
        return {"ok": False, "message": e.message}
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"ok": False, "message": "Not reachable: %s" % (getattr(e, "reason", None) or e)}
    return {"ok": False, "message": "Unknown kind of test."}


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AMS bridge</title>
<style>
:root{--bg:#f6f7f9;--fg:#1d2430;--mut:#667085;--card:#fff;--line:#d9dde4;--acc:#2563eb;--ok:#15803d;--bad:#b42318;--warn:#a15c07}
@media(prefers-color-scheme:dark){:root{--bg:#14171c;--fg:#e6e9ee;--mut:#98a2b3;--card:#1c2027;--line:#2e3540;--acc:#6ea0ff;--ok:#4ade80;--bad:#f97066;--warn:#fbbf24}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif}
header{display:flex;flex-wrap:wrap;gap:.5rem 1rem;align-items:center;padding:.8rem 1rem;border-bottom:1px solid var(--line);background:var(--card)}
h1{font-size:1.1rem;margin:0}h2{font-size:1rem;margin:0 0 .6rem}.mut{color:var(--mut)}
nav{margin-left:auto;display:flex;gap:.4rem}main{max-width:62rem;margin:0 auto;padding:1rem}
button,.btn{font:inherit;border:1px solid var(--line);background:var(--card);color:var(--fg);padding:.35rem .8rem;border-radius:.4rem;cursor:pointer}
button.on,button.pri{background:var(--acc);border-color:var(--acc);color:#fff}button.del{color:var(--bad)}
button:disabled{opacity:.5;cursor:default}
.card{background:var(--card);border:1px solid var(--line);border-radius:.6rem;padding:.9rem 1rem;margin-bottom:1rem}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:.35rem .5rem;border-bottom:1px solid var(--line);vertical-align:middle}
th{font-weight:600;color:var(--mut);font-size:.85rem}
.tray{display:inline-block;width:1.1rem;height:1.1rem;border-radius:50%;border:2px solid var(--fg);margin-right:.2rem;vertical-align:middle}
.tray.empty{border-style:dashed;border-color:var(--mut);background:none}
.dot{display:inline-block;width:.65rem;height:.65rem;border-radius:50%;margin-right:.4rem;background:var(--bad)}.dot.on{background:var(--ok)}
.ev{font-family:ui-monospace,monospace;font-size:.85rem;margin:0;padding:0;list-style:none}.ev li{padding:.12rem 0 .12rem 10ch;text-indent:-10ch;white-space:pre-wrap;overflow-wrap:anywhere}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(14rem,1fr));gap:.7rem 1rem}
label{display:block;font-size:.85rem;color:var(--mut)}label input[type=text],label input[type=number],label input[type=password],label select{display:block;width:100%;margin-top:.15rem;font:inherit;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:.35rem;padding:.35rem .5rem}
label.chk{display:flex;gap:.5rem;align-items:center;color:var(--fg)}
label[title]{cursor:help}th[title]{cursor:help;text-decoration:underline dotted}
.hint{font-size:.8rem;color:var(--mut);margin-top:.15rem}
.row{display:flex;flex-wrap:wrap;gap:.5rem;align-items:center;margin-top:.7rem}
.msg{margin-top:.6rem;padding:.5rem .7rem;border-radius:.4rem;border:1px solid var(--line)}.msg.bad{border-color:var(--bad);color:var(--bad)}.msg.ok{border-color:var(--ok);color:var(--ok)}.msg.warn{border-color:var(--warn);color:var(--warn)}
.msg ul{margin:.2rem 0 0 1.1rem;padding:0}
</style></head><body>
<header><h1>AMS bridge</h1><span class="mut" id="ver"></span>
<nav><button class="on" data-tab="status">Status</button><button data-tab="settings">Settings</button></nav></header>
<main>
<section id="status">
 <div class="card"><h2>Printers</h2><div id="printers" class="mut">Loading ...</div></div>
 <div class="card" id="autocard" hidden><h2>Auto</h2><div id="auto"></div></div>
 <div class="card"><h2>Recent events</h2><ul class="ev" id="events"></ul></div>
 <div class="card"><h2>Trace</h2>
  <div class="hint">Records every change of the trays, the printer state and, for Bambu printers, the tray and RFID fields of the MQTT reports, with milliseconds. For finding out how a load looks on the wire. Off by default, nothing secret is written.</div>
  <div class="row"><button id="tracebtn" type="button">Switch on</button><button id="traceclear" type="button">Clear</button>
   <a class="btn" href="/ui/api/trace.txt" target="_blank" rel="noopener">Download all</a><span class="mut" id="tracestate"></span></div>
  <pre class="ev" id="trace" style="max-height:18rem;overflow:auto;margin-top:.6rem;white-space:pre-wrap;overflow-wrap:anywhere"></pre></div>
</section>
<section id="settings" hidden>
 <div id="form" class="mut">Loading ...</div>
</section>
</main>
<script>
"use strict";
const $ = (s, r) => (r || document).querySelector(s);
// How a printer type is named in the status table.
const TYPE_SHORT = {u1paxx: "U1 PAXX", u1stock: "U1 Stock", bambu: "Bambu Lab", klipper: "Klipper"};

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, "");
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) e.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  return e;
}
async function api(method, path, body) {
  const headers = {"X-Requested-With": "ams-bridge-ui"};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  try {
    const r = await fetch(path, {method, headers, credentials: "same-origin",
                                 body: body === undefined ? undefined : JSON.stringify(body)});
    let data = null; try { data = await r.json(); } catch (e) {}
    return {ok: r.ok, status: r.status, data};
  } catch (e) { return {ok: false, status: 0, data: null}; }
}
const dur = s => s < 90 ? s + " s" : s < 5400 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " h";

// ---- tabs
document.querySelectorAll("nav button").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll("nav button").forEach(x => x.classList.toggle("on", x === b));
  for (const id of ["status", "settings"]) $("#" + id).hidden = id !== b.dataset.tab;
  if (b.dataset.tab === "settings" && !draft) loadSettings();
}));

// ---- status
async function refreshStatus() {
  if ($("#status").hidden) return;
  const r = await api("GET", "/ui/api/state");
  if (!r.ok) { $("#printers").textContent = r.status === 0 ? "The bridge does not answer." : "Error " + r.status; return; }
  const s = r.data;
  $("#ver").textContent = "v" + s.version + ", up " + dur(s.uptime_s);
  const rows = s.printers.map(p => el("tr", {},
    el("td", {}, el("span", {class: "dot" + (p.connected ? " on" : "")}), p.name),
    el("td", {}, p.virtual ? "virtual" : (TYPE_SHORT[p.type] || p.type), p.detected && !p.virtual ? el("div", {class: "hint"}, p.detected) : null),
    el("td", {}, p.state || "-"),
    el("td", {}, p.auto ? "yes" : "-"),
    el("td", {}, p.trays.map(t => {
      const c = el("span", {class: "tray" + (t.exists ? "" : " empty"),
        title: (t.ams === 255 ? "external" : "unit " + t.ams + ", tray " + t.tray) + ": " +
               (t.exists ? (t.material || "loaded") + (t.spool_id ? ", spool " + t.spool_id : ", no spool") : "empty")});
      if (t.exists && /^[0-9A-Fa-f]{6}/.test(t.color)) c.style.background = "#" + t.color.slice(0, 6);
      return c;
    }))));
  $("#printers").replaceChildren(el("table", {},
    el("thead", {}, el("tr", {}, [["Printer", "The name the scale shows. The dot is green while the printer answers."], ["Type", "U1 PAXX, U1 Stock, Bambu Lab, Klipper or the virtual Auto printer. Under it: what the printer reports."], ["State", "The state of the printer as the scale sees it."], ["Takes part in Auto", "Whether this printer may receive the spool noted by Auto."], ["Trays", "One square per tray. Colour is the filament colour, grey means empty. Hover a square for details."]].map(([h, tip]) => el("th", {title: tip}, h)))),
    el("tbody", {}, rows)));
  $("#autocard").hidden = !s.auto;
  if (s.auto) {
    $("#auto").replaceChildren(
      s.auto.spool_id
        ? el("div", {}, "Waiting for spool " + s.auto.spool_id + ", " + s.auto.remaining_s + " s left. ",
            el("button", {onclick: async () => { await api("POST", "/ui/api/auto/clear", {}); refreshStatus(); }}, "Withdraw"))
        : el("div", {class: "mut"}, "No spool waiting. Tap the Auto printer on the scale after weighing."));
  }
  $("#events").replaceChildren(...s.events.map(e => el("li", {}, e.time + "  " + e.text)));
  traceOn = s.trace.enabled;
  $("#tracebtn").textContent = traceOn ? "Switch off" : "Switch on";
  $("#tracestate").textContent = traceOn ? "on, " + s.trace.lines.length + " lines shown" : "off";
  $("#trace").textContent = s.trace.lines.map(l => l.time + "  " + l.source + "  " + l.text).join("\n");
}
let traceOn = false;
$("#tracebtn").addEventListener("click", async () => { await api("POST", "/ui/api/trace", {enabled: !traceOn}); refreshStatus(); });
$("#traceclear").addEventListener("click", async () => { await api("POST", "/ui/api/trace", {clear: true}); refreshStatus(); });
setInterval(refreshStatus, 3000);

// ---- settings
let draft = null;      // the config as the form edits it
let nextKey = 0;

async function loadSettings() {
  const r = await api("GET", "/ui/api/config");
  if (!r.ok) { $("#form").textContent = "Could not load the settings (" + r.status + ")."; return; }
  draft = r.data;
  renderSettings(r.data.warnings || []);
}

function field(label, key, value, type, hint, extra) {
  const input = el("input", Object.assign({type: type || "text", "data-k": key, autocomplete: "off"}, extra || {}));
  input.value = value == null ? "" : value;
  return el("label", {}, label, input, hint ? el("div", {class: "hint"}, hint) : null);
}
function check(label, key, value, hint) {
  const input = el("input", {type: "checkbox", "data-k": key, checked: !!value});
  return el("label", {class: "chk"}, input, el("span", {}, label, hint ? el("div", {class: "hint"}, hint) : null));
}
function secret(label, key, isSet, hint) {
  return field(label, key, "", "password", hint, {placeholder: isSet ? "set, leave empty to keep" : "not set", autocomplete: "new-password"});
}

// Short descriptions shown when the pointer rests on a field name (title of the label).
const TIPS_G = {
  host: "The address the bridge listens on. 0.0.0.0 means every network interface of this computer.",
  port: "The port of the bridge. The scale and this page use it. Needs a restart to change.",
  spoolman: "The Spoolman server the scale uses. Spool ids are Spoolman ids. The bridge reads it and, writes the location and the slot of a spool for printers that have those switches on.",
  api_key: "An optional key. If set, the scale has to send it as X-API-Key to use the bridge. Empty means no check. Set it on the scale at the same time.",
  ui_password: "The password of this page (any user name). Leave empty to keep the current one.",
  clearkey: "Removes the key of the scale: the bridge then answers anyone.",
  default_location: "The location a spool gets when it has left every printer. Only used when its location is still the name of the printer it was registered on. Empty: nothing is reset.",
  trace: "Start with the trace switched on: a record of what the printers report. It can be switched on and off on the Status page.",
  auto_enabled: "Adds a virtual printer. After weighing, tap it on the scale: the bridge notes the spool and gives it to the next tray that gets loaded.",
  auto_id: "The id of the virtual printer. It must differ from the ids of the real printers.",
  auto_name: "The name of the virtual printer as the scale shows it.",
  auto_window: "How many seconds a note waits for a spool to be loaded (10 to 600).",
  auto_settle: "How many seconds a loaded spool has to stay before it is assigned. The delay lets a printer that reads tags name the spool itself first.",
};
const TIPS = {
  id: "The id of the printer. It must be unique, the scale lists printers by id.",
  name: "The name of the printer as the scale shows it (cut to 23 bytes). With the location option it is also the location written to Spoolman.",
  type: "The kind of printer: U1 PAXX (a Snapmaker U1 with the PAXX extended firmware), U1 Stock (a U1 with the official firmware), Bambu Lab or Klipper. It can be changed here. The settings of the other types are kept until the printer is removed. A change applies after Save and restart.",
  url: "The Moonraker address of the printer, with http:// and the port (usually 7125).",
  moonraker_key: "Only needed if Moonraker asks for an API key. Empty keeps the current one.",
  afc: "If the printer has the AFC add-on, its lanes are the slots and nothing else is needed.",
  slots: "How many slots the printer has when it does not say (no AFC). 0 means from the printer, else one slot. One slot is Moonraker's active spool, several are kept by the bridge.",
  assignments_file: "A file next to the config in which the bridge keeps which spool sits where. Hand-made assignments live here.",
  host: "The IP address or name of the printer in the network.",
  serial: "The serial number of the printer. It belongs to the MQTT topic of the printer.",
  access_code_file: "The file with the LAN access code, next to the config, readable by the bridge only (mode 600).",
  access_code: "The LAN access code of the printer, shown on its display. It is written to the file above and never shown again.",
  ams_module: "Only used when the printer does not report what a unit is. A newer firmware reports it itself, then this is ignored.",
  auto: "May receive the spool noted by Auto: the first tray that goes from empty to loaded gets it.",
  set_slot: "Keeps the extra field slot of the spool on the tray that holds it (T1, A2, Ext). The field is created in Spoolman on the first write. Off for U1 on PAXX, where SpoolLink keeps it.",
  set_location: "After an assignment, and for every spool in a tray, the location in Spoolman becomes the name of this printer.",
};
function applyTips(root) {
  root.querySelectorAll("[data-k],[data-g]").forEach(i => {
    const tip = i.dataset.g ? TIPS_G[i.dataset.g] : TIPS[i.dataset.k];
    const label = i.closest("label");
    if (tip && label) label.title = tip;
  });
}

// A printer with the defaults of its type. Used by "Add printer" and when the type changes.
function newPrinter(t, keep) {
  const base = Object.assign({id: 0, name: "", auto: false, set_location: false, set_slot: t !== "u1paxx"}, keep, {type: t});
  return t === "u1paxx" ? Object.assign(base, {url: "http://"}) :
    t === "u1stock" ? Object.assign(base, {url: "http://", assignments_file: "u1stock.assignments.json"}) :
    t === "klipper" ? Object.assign(base, {url: "http://", slots: 0, assignments_file: "klipper.assignments.json"}) :
    Object.assign(base, {host: "", serial: "", access_code_file: "printer.code", assignments_file: "printer.assignments.json"});
}

// The printer p (as read from its card, still of the type `from`) as type t: the settings of `from` go to `saved`, the ones saved for the new type come back.
function switchType(p, t, from) {
  const COMMON = ["id", "name", "type", "moonraker_key", "access_code", "saved", "moonraker_key_set", "access_code_set"];
  const saved = Object.assign({}, p.saved || {});
  saved[from] = Object.fromEntries(Object.entries(p).filter(([k]) => !COMMON.includes(k)));
  const q = newPrinter(t, {id: p.id, name: p.name});            // the switches belong to the type: off until set for it
  const own = saved[t] || {};
  delete saved[t];
  Object.assign(q, own);
  const mr = ["u1paxx", "u1stock", "klipper"];
  if (!own.url && mr.includes(t) && mr.includes(from)) q.url = p.url;      // same Moonraker, no need to type it again
  if (mr.includes(t) && p.moonraker_key) q.moonraker_key = p.moonraker_key;
  q.moonraker_key_set = p.moonraker_key_set;
  q.access_code_set = p.access_code_set;
  if (Object.keys(saved).length) q.saved = saved;
  return q;
}

function printerCard(p, idx) {
  const card = el("div", {class: "card", "data-printer": idx});
  card.dataset.keyset = p.moonraker_key_set ? "1" : "";
  card.dataset.codeset = p.access_code_set ? "1" : "";
  const TYPES = {u1paxx: "U1 PAXX: Snapmaker U1 with the PAXX extended firmware (Moonraker)", u1stock: "U1 Stock: Snapmaker U1 with the official firmware (Moonraker)", bambu: "Bambu Lab (LAN mode)", klipper: "Klipper with slots (Moonraker)"};
  // The type can change at any time. The settings of the type left behind stay in `saved` until the printer is removed.
  const typeSel = el("label", {}, "Type", el("select", {"data-k": "type",
      onchange: ev => {
        draft = collect();
        draft.printers[idx] = switchType(draft.printers[idx], ev.target.value, p.type);
        renderSettings();
      }},
    ...Object.keys(TYPES).map(t => el("option", {value: t, selected: t === p.type}, TYPES[t]))),
    el("div", {class: "hint"}, "Changing the type keeps the settings of the other types until the printer is removed."));
  if (p.saved) card.dataset.saved = JSON.stringify(p.saved);
  const fields = [field("Id", "id", p.id, "number", "Unique, the scale lists printers by id"), field("Name", "name", p.name, "text"), typeSel];
  if (p.type === "u1paxx") {
    fields.push(field("Moonraker address", "url", p.url, "text", "e.g. http://u1.local:7125"),
                secret("Moonraker key", "moonraker_key", p.moonraker_key_set, "Only if Moonraker asks for one"));
  } else if (p.type === "u1stock") {
    fields.push(field("Moonraker address", "url", p.url, "text", "e.g. http://u1.local:7125"),
                secret("Moonraker key", "moonraker_key", p.moonraker_key_set, "Only if Moonraker asks for one"),
                field("Assignments file", "assignments_file", p.assignments_file || "", "text", "Where the assignments are kept, next to the config"));
  } else if (p.type === "klipper") {
    fields.push(field("Moonraker address", "url", p.url, "text", "e.g. http://voron.local:7125"),
                secret("Moonraker key", "moonraker_key", p.moonraker_key_set, "Only if Moonraker asks for one"),
                check("Use AFC if the printer has it", "afc", p.afc !== false, "The lanes of the AFC add-on are the slots, nothing else to set"),
                field("Slots", "slots", p.slots === undefined ? 0 : p.slots, "number", "0 = from the printer (AFC), else one slot. 1 to 16 only for a printer without AFC: one slot sets Moonraker's active spool, several are kept by the bridge"),
                field("Assignments file", "assignments_file", p.assignments_file || "", "text", "Only for a printer without AFC and with more than one slot, next to the config"));
  } else {
    const mod = el("label", {}, "AMS type if the printer does not say", el("select", {"data-k": "ams_module"},
      ...[["", "from the printer"], ["ams", "AMS"], ["n3f", "AMS 2 Pro"], ["ams_lite", "AMS Lite (A1, A1 mini)"]].map(
        ([v, n]) => el("option", {value: v, selected: v === (p.ams_module || "")}, n))),
      el("div", {class: "hint"}, "Units, AMS HT and the external spool are taken from the printer's report. This only names the units that come without a type."));
    fields.push(field("Host", "host", p.host, "text", "IP address or name of the printer"), field("Serial number", "serial", p.serial, "text"),
                field("Access code file", "access_code_file", p.access_code_file || "", "text", "A file next to the config, mode 600"),
                secret("Access code", "access_code", p.access_code_set, "Written to the file above, never shown again"),
                field("Assignments file", "assignments_file", p.assignments_file || "", "text", "Where hand-made assignments are kept"), mod,
                check("Write material and colour to the printer", "write_filament", p.write_filament === true,
                      "After an assignment the bridge sends the spool's material and colour to the tray and selects the default pressure advance. Only while the printer is idle, only to a tray that holds a spool without Bambu chip, never to the external spool or an AMS HT. The first time, watch the printer"));
  }
  const found = p.detected ? el("div", {class: "hint"}, "Found: " + p.detected) : null;
  const test = el("button", {type: "button", onclick: async ev => {
    const out = $(".test", card); out.textContent = "Testing ...";
    const d = collectPrinter(card);
    const r = await api("POST", "/ui/api/test", {kind: d.type, url: d.url, host: d.host, moonraker_key: d.moonraker_key, access_code: d.access_code, access_code_file: d.access_code_file});
    out.textContent = r.ok ? r.data.message : "No answer.";
    out.className = "test " + (r.ok && r.data.ok ? "ok" : "bad");
  }}, "Test");
  card.append(el("div", {class: "grid"}, fields), found,
    el("div", {class: "row"}, p.type === "klipper" ? null : check("Takes part in Auto", "auto", p.auto, "May receive the spool noted by Auto"),
      check("Set the spool's location", "set_location", p.set_location, "On assign, Spoolman's location becomes the printer name"),
      check("Set the spool's slot", "set_slot", p.set_slot, "The tray that holds the spool, in the extra field slot")),
    el("div", {class: "row"}, test, el("span", {class: "test mut"}),
      el("button", {type: "button", class: "del", onclick: () => { draft = collect(); draft.printers.splice(idx, 1); renderSettings(); }}, "Remove")));
  return card;
}

function collectPrinter(card) {
  const o = {};
  card.querySelectorAll("[data-k]").forEach(i => {
    o[i.dataset.k] = i.type === "checkbox" ? i.checked : i.type === "number" ? Number(i.value) : i.value;
  });
  if (o.moonraker_key === "") o.moonraker_key = null;
  if (o.access_code === "") delete o.access_code;
  if (card.dataset.saved) o.saved = JSON.parse(card.dataset.saved);
  o.moonraker_key_set = !!card.dataset.keyset;
  o.access_code_set = !!card.dataset.codeset;
  return o;
}

function collect() {
  const g = k => $("#form [data-g='" + k + "']");
  const out = {
    listen: {host: g("host").value, port: Number(g("port").value)},
    spoolman: g("spoolman").value, default_location: g("default_location").value,
    api_key: g("clearkey").checked ? "" : (g("api_key").value || null),
    ui_password: g("ui_password").value || null,
    api_key_set: draft.api_key_set, ui_password_set: draft.ui_password_set, trace: g("trace").checked,
    printers: [...document.querySelectorAll("#form [data-printer]")].map(collectPrinter),
    auto: {enabled: g("auto_enabled").checked, id: Number(g("auto_id").value), name: g("auto_name").value,
           window_s: Number(g("auto_window").value), settle_s: Number(g("auto_settle").value)},
  };
  return out;
}

function gfield(label, g, value, type, hint, extra) {
  const f = field(label, "", value, type, hint, extra);
  const i = $("input", f); i.removeAttribute("data-k"); i.dataset.g = g;
  return f;
}

function renderSettings(warnings) {
  const a = draft.auto;
  const maxId = Math.max(0, ...draft.printers.map(p => p.id));
  const box = (title, ...kids) => el("div", {class: "card"}, el("h2", {}, title), ...kids);
  const clear = el("input", {type: "checkbox", "data-g": "clearkey"});
  const autoEnabled = el("input", {type: "checkbox", "data-g": "auto_enabled", checked: !!a.enabled});
  const form = el("div", {},
    box("General",
      el("div", {class: "grid"},
        gfield("Listen address", "host", draft.listen.host, "text"),
        gfield("Listen port", "port", draft.listen.port, "number"),
        gfield("Spoolman address", "spoolman", draft.spoolman, "text", "The Spoolman the scale uses, e.g. http://spoolman.local:7912"),
        gfield("Location when a spool leaves", "default_location", draft.default_location || "", "text",
               "For printers that set the location: a spool that is on no printer any more gets this location, only if its location is still the name of the printer it was registered on. Empty: not touched"),
        gfield("Key of the scale", "api_key", "", "password", "The scale sends it as X-API-Key. Empty means no check",
               {placeholder: draft.api_key_set ? "set, leave empty to keep" : "not set", autocomplete: "new-password"}),
        gfield("Password of this page", "ui_password", "", "password", "Leave empty to keep the current one",
               {placeholder: draft.ui_password_set ? "set" : "not set", autocomplete: "new-password"})),
      el("div", {class: "row"}, el("label", {class: "chk"}, clear, el("span", {}, "Remove the key of the scale"))),
      el("div", {class: "row"}, el("button", {type: "button", onclick: async ev => {
        const out = $(".sptest"); out.textContent = "Testing ...";
        const r = await api("POST", "/ui/api/test", {kind: "spoolman", url: $("[data-g=spoolman]").value});
        out.textContent = r.ok ? r.data.message : "No answer."; out.className = "sptest " + (r.ok && r.data.ok ? "ok" : "bad");
      }}, "Test Spoolman"), el("span", {class: "sptest mut"}))),
    box("Trace",
      el("div", {class: "hint"}, "Start with the trace switched on. It can be switched on and off on the Status page at any time."),
      el("div", {class: "row"}, el("label", {class: "chk"}, el("input", {type: "checkbox", "data-g": "trace", checked: !!draft.trace}), el("span", {}, "Trace on at start")))),
    box("Auto",
      el("div", {class: "hint"}, "A virtual printer with one tray. After weighing, tap it on the scale: the bridge notes the spool and gives it to the next tray that gets loaded on a printer that takes part."),
      el("div", {class: "row"}, el("label", {class: "chk"}, autoEnabled, el("span", {}, "Switch Auto on"))),
      el("div", {class: "grid"},
        gfield("Id of the virtual printer", "auto_id", a.id || maxId + 1, "number", "Unique among the printers"),
        gfield("Name on the scale", "auto_name", a.name, "text"),
        gfield("Time window (seconds)", "auto_window", a.window_s, "number", "10 to 600. How long the note waits for a tray"),
        gfield("Settle time (seconds)", "auto_settle", a.settle_s, "number", "0 to 60. A printer that reads tags may name the spool first"))),
    el("h2", {}, "Printers"),
    ...draft.printers.map(printerCard),
    el("div", {class: "row"},
      el("button", {type: "button", onclick: () => {
        draft = collect();
        const ids = draft.printers.map(p => p.id).concat([draft.auto.id]);
        draft.printers.push(newPrinter("u1paxx", {id: Math.max(0, ...ids) + 1}));
        renderSettings();
        const cards = document.querySelectorAll("#form [data-printer]");
        cards[cards.length - 1].scrollIntoView({block: "center"});
      }}, "Add printer"), el("span", {class: "mut"}, "Pick the type in the new card.")),
    el("div", {class: "row"},
      el("button", {type: "button", class: "pri", onclick: () => save(false)}, "Save"),
      el("button", {type: "button", class: "pri", onclick: () => save(true)}, "Save and restart"),
      el("span", {class: "mut"}, "Changes apply after a restart.")),
    el("div", {id: "result"}));
  $("#form").className = "";
  $("#form").replaceChildren(form);
  applyTips($("#form"));
  showMessages(null, warnings);
}

function showMessages(errors, warnings, okText) {
  const box = $("#result"); if (!box) return;
  const parts = [];
  const list = (cls, head, items) => el("div", {class: "msg " + cls}, head, el("ul", {}, items.map(i => el("li", {}, i))));
  if (errors && errors.length) parts.push(list("bad", "Not saved:", errors));
  else if (okText) parts.push(el("div", {class: "msg ok"}, okText));
  if (warnings && warnings.length) parts.push(list("warn", "Note:", warnings));
  box.replaceChildren(...parts);
}

async function save(restart) {
  draft = collect();
  const r = await api("PUT", "/ui/api/config", draft);
  if (!r.ok) { showMessages((r.data && r.data.errors) || ["The bridge answered " + r.status], r.data && r.data.warnings); return; }
  const fresh = await api("GET", "/ui/api/config");
  if (fresh.ok) draft = fresh.data;
  renderSettings();
  showMessages(null, r.data.warnings, restart ? "Saved. Restarting ..." : "Saved. The changes apply after a restart.");
  if (restart) {
    await api("POST", "/ui/api/restart", {});
    waitForBridge();
  }
}

function waitForBridge() {
  let tries = 0;
  const t = setInterval(async () => {
    tries++;
    const r = await api("GET", "/ui/api/state");
    if (r.ok && tries > 1) { clearInterval(t); location.reload(); }
    else if (tries > 40) { clearInterval(t); showMessages(["The bridge did not come back within 40 seconds."]); }
  }, 1000);
}

refreshStatus();
</script></body></html>
"""
