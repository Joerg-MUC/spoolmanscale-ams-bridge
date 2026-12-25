# Configuration

The keys of `config.json` that belong to the whole bridge. The entries of `printers` are in
[`printers.md`](printers.md). The web interface edits the same file, the second column names the field there
(see [`web-interface.md`](web-interface.md)).

| Key | Field in the web interface | Meaning |
|---|---|---|
| `listen.host`, `listen.port` | General: Listen address, Listen port | where the bridge listens (default `0.0.0.0:8001`) |
| `spoolman` | General: Spoolman address (**Test Spoolman** checks it) | base URL of the Spoolman the scale uses. Spool ids are Spoolman ids. Read only, except the location below and the slot of the spools ([`set_slot`](printers.md#keys-every-printer-has)) |
| `default_location` | General: Location when a spool leaves | optional: the location a spool gets when it has left every printer, see [Location of the spools](technical.md#location-of-the-spools). Without it nothing is reset |
| `api_key` | General: Key of the scale (a checkbox removes it) | optional, the scale sends it as `X-API-Key`; empty means no check |
| `ui_password` | General: Password of this page | switches the web interface on, see [`web-interface.md`](web-interface.md). Plain text, or the hash the interface writes when the password is changed there |
| `trace` | Trace: Trace on at start | `true` starts with the trace switched on, see [Trace](technical.md#trace) |
| `auto` | Auto | the virtual Auto printer, see [Auto](technical.md#auto-weigh-take-the-spool-off-load-it). Keys: `enabled` (Switch Auto on), `id` (Id of the virtual printer, unique among the printers), `name` (Name on the scale), `window_s` (Time window: how long a note waits, 10 to 600, default 120), `settle_s` (Settle time: how long a printer may name the spool first, 0 to 60, default 8) |
| `printers` | Printers | a list with one entry for each printer, see [`printers.md`](printers.md) |
