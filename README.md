# AMS source bridge for the SpoolmanScale

The SpoolmanScale can show a printer's filament slots and assign the spool on the
scale to a slot, if a server answers its **AMS source** protocol (Part 2 of the
[SpoolmanScale integration spec](https://github.com/Niko11111/SpoolmanScale-Integration),
a draft). This bridge is such a server. It talks HTTP to the scale and uses an adapter
per printer type to talk to the printer. The scale firmware stays unchanged.

> **Status: in testing.** The bridge has run since 2026-12-19 on one small home setup: one Bambu Lab X1C,
> one Snapmaker U1 with the PAXX extended firmware and one scale. What was tried against real hardware and what was not is listed under
> [Status](#status). Expect rough edges, and do not rely on it yet, writing to a printer included.
>
> **Unofficial.** This is an independent project. It is not part of SpoolmanScale or SpoolmanScale Pro and
> not affiliated with their authors.

```
printer ──(Moonraker or MQTT)──► bridge ──(HTTP, /api/v1/ams-source)──► SpoolmanScale
                           └────► Spoolman (same inventory as the scale; written only for the spool's location, if switched on)
```

Besides the protocol the bridge has:

- **Auto**: weigh a spool, take it off the scale, load it into any printer, one tap on the scale per spool,
- a **web interface** for status and configuration,
- a switchable **trace** of what the printers report,
- the **location** of the spools in Spoolman kept in line with the trays,
- slots and AMS units **taken from the printer** where it says what it has (Bambu report, AFC lanes, U1 channels).

Python 3.9 or newer, standard library only.

## Status

| Printer | Adapter | State |
|---|---|---|
| U1 PAXX: Snapmaker U1 with the PAXX extended firmware (SpoolLink) | `u1paxx` | status and assign, tested against a U1: read-only run with the Part 2 checker (0 MUST failed) and one assign of the spool that already sat in the channel (macro ran, nothing changed). Assigning a different spool is not tested yet |
| U1 Stock: Snapmaker U1 with the official (stock) firmware | `u1stock` | status and assignment kept by the bridge (like Bambu), nothing is written to the printer. Read against a U1 on stock 2.2.0; the assignment path is covered by tests with a simulated Moonraker |
| Klipper in general | `klipper` | slots from the AFC lanes where the printer has them, else a single spool (Moonraker's active spool) or a list of slots kept by the bridge. Tested against a simulated Moonraker, and read-only against a Snapmaker U1 with the PAXX extended firmware (four AFC lanes). Writing to a real AFC printer and Happy Hare are not tested |
| Bambu Lab (X1, P1, A1 series) in LAN mode, built-in MQTT broker | `bambu` | status and manual assignment, optionally writing material and colour to the tray (`write_filament`). Tested against an X1C (read-only run and write run of the Part 2 checker: 0 MUST failed; four writes to AMS trays, each answered with `success`) and a simulated broker. Spool detection by tag is not tested against a Bambu spool with chip yet, nor is a print running while the bridge writes |

## Ways to run it

| Way | Fits | Where | Tried |
|---|---|---|---|
| By hand, `python3 -m ams_bridge` | a first look | [Run](#run) | yes, on a Mac |
| systemd service | any Linux host, for example the Raspberry Pi of SpoolmanScale Pro | [As a service](#as-a-service-systemd) | yes, on a Pi running SpoolmanScale Pro |
| Docker, `compose.yaml` | any host with Docker, for example next to Spoolman on a NAS | [With Docker](#with-docker) | yes, on Unraid |
| On the printer, Snapmaker U1 with the PAXX extended firmware | no extra host | [On a Snapmaker U1](#on-a-snapmaker-u1-paxx-extended-firmware) | partly: ran on a real U1, but the start hook was never run by a real Moonraker start and the U1 was not rebooted |

[SpoolmanScale Pro](https://github.com/Niko11111/SpoolmanScalePro-Pi) ([documentation](https://niko11111.github.io/SpoolmanScale-Docs/pro/))
turns a Raspberry Pi into the server for the scale, with Spoolman, FilaMan or BamBuddy. The bridge is not part of
it and Pro does not install it. It was run on a Pi with Pro as a separate systemd service, with `spoolman` set to
the Spoolman of Pro. With Spoolman on another host, the bridge can run anywhere that reaches the printers, Spoolman
and the scale.

## Run

```
cp config.example.json config.json      # edit printers, Spoolman address, key
python3 -m ams_bridge --config config.json
```

On the scale (Spoolman mode) enter `<host>:<port>` under "AMS source" on the Backend page of the web
interface. Check the server with the checker of the spec repository:

```
python3 check/check_ams_source.py http://<host>:<port>                                  # read-only
python3 check/check_ams_source.py http://<host>:<port> --write --printer 1 --spool A --spool-b B
```

`--write` assigns spools to a real printer. Read the U1 notes below first.

### As a service (systemd)

```
# /etc/systemd/system/ams-bridge.service
[Unit]
Description=SpoolmanScale AMS source bridge
After=network-online.target
Wants=network-online.target

[Service]
User=<user>
WorkingDirectory=<folder with ams_bridge/ and config.json>
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 -m ams_bridge --config config.json
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

`sudo systemctl enable --now ams-bridge`. The log goes to the journal (`journalctl -u ams-bridge`). "Save and restart" in the
web interface works under systemd, the process replaces itself.

### With Docker

The image is built from this repository and holds only the package. Config, access code files and
assignments files live in a folder that is mounted at `/data`.

```
mkdir data
docker build -t spoolmanscale-ams-bridge .
docker run --rm spoolmanscale-ams-bridge cat /app/config.example.json > data/config.json   # edit it
chmod 600 data/config.json                                                                  # and the *.code files
sudo chown -R 10001 data && docker compose up -d      # or: docker run -d -p 8001:8001 -v "$PWD/data:/data" spoolmanscale-ams-bridge
```

The container runs as an unprivileged user (uid 10001), so the folder must be readable and writable
for that uid. Paths in the config (`access_code_file`, `assignments_file`) are relative to `/data`.
`compose.yaml` publishes port 8001 on the host, the scale uses the address of the host. The bridge
only opens connections to the printers and to Spoolman, so no host networking is needed, but the
printers see the address of the host, and Spoolman has to be reachable from the container by the
address in `spoolman`. The health check is a TCP connect to
port 8001, adjust it when `listen.port` differs. "Save and restart" in the web interface works, the
process replaces itself.

Tested: build, start with one printer that cannot be reached, answer on the published port,
health check `healthy`. Run on an Unraid host (Docker 29, x86_64) against an X1C and a Snapmaker U1 with the PAXX extended firmware:
the scale read the AMS view from it, and one spool assigned on the scale was written to an AMS tray
(the printer answered `success`, the tray showed the change, the assignment stayed).

### On a Snapmaker U1 (PAXX extended firmware)

The U1 has Python 3.11, BusyBox init and no Docker. The bridge needs only the standard library, so it
runs there as a plain process next to Moonraker. A hook in `/etc/hooks/moonraker.d/` starts it with
Moonraker and does nothing when it already runs.

```
deploy/u1/pack.sh                        # builds ams-bridge-u1.tar.gz
scp ams-bridge-u1.tar.gz root@<u1>:/tmp/   # unpack it there: tar xzf /tmp/ams-bridge-u1.tar.gz -C /tmp
sh /tmp/ams-bridge-u1/install.sh /tmp/ams-bridge-u1     # as root, does not start the bridge
```

`install.sh` copies the package to `/home/lava/printer_data/ams-bridge/`, creates `config.json` from the
example when there is none (an existing one is kept) and installs the hook. Edit `config.json` there
(for this U1 use `"url": "http://localhost:7125"`), put the access code files next to it, then:

```
/home/lava/printer_data/ams-bridge/ctl.sh start     # stop, restart, status work the same
```

The log is `bridge.log` in that folder (one old file `bridge.log.1` is kept, size limit 1 MB at start).
Things to know:

- Code, config and assignments lie under `printer_data`, which survives a firmware flash. The hook lies in
  the overlay: without `/etc` persistence (`/oem/.debug`) it is lost at the next boot, and after a firmware
  flash or a change of the system slot `install.sh` has to be run again (it keeps `config.json`).
- The scale and the printers on the same network reach the bridge at the address of the U1, port 8001.

Tested: `install.sh`, `ctl.sh start|stop|restart|status` and that a second start changes nothing, in
a Debian container that imitates the paths, and on a real U1 (PAXX, BusyBox): install, start, restart,
stop and three spool assignments written to an X1C (the printer's answer to the first one never showed
up in the log, the tray changed later and the bridge dropped the assignment; the two after it and one
after a restart worked, the cause is unknown). The hook was never run by a real Moonraker start, and a
reboot of the U1 was not tried.

## Config

| Key | Meaning |
|---|---|
| `listen.host`, `listen.port` | where the bridge listens (default `0.0.0.0:8001`) |
| `api_key` | optional, the scale sends it as `X-API-Key`; empty means no check |
| `spoolman` | base URL of the Spoolman the scale uses. Spool ids are Spoolman ids. Read only, except the location below |
| `printers[]` | `id` (unique, from 1), `name` (cut to 23 bytes), `type` (`u1paxx` for U1 PAXX, `u1stock` for U1 Stock, `bambu` or `klipper`; the name `u1`, which older configs carry, is still read as `u1paxx` and written as `u1paxx` the next time the config is saved) and the keys of the type: `u1paxx` needs `url` (Moonraker); `u1stock` needs `url` and `assignments_file` and may have `moonraker_key`; `bambu` needs `host`, `serial`, `access_code_file` and may have `assignments_file` and `ams_module`; `klipper` needs `url` and may have `slots` (0 = from the printer, else 1 to 16), `afc` (`false` switches AFC off), `moonraker_key` and, from two slots on without AFC, `assignments_file`. Any printer may have `set_location` (`true`): after an assignment the bridge sets the spool's Spoolman `location` to the printer's name, nothing else is written. Useful when the scale's own location writing (`Printer name + unit`, e.g. `X1C AMS 1`) is switched off. Any printer may have `auto` (`true`): it may receive the spool noted by Auto (see below; has no effect on `klipper`). A `bambu` printer may have `write_filament` (`true`, off by default, see the Bambu adapter). `saved` is written by the web interface when the type of a printer is changed: for each type left behind it keeps that type's keys, including its `auto` and `set_location` and a `moonraker_key`, until the printer is removed, so changing back restores them. It is read only by the interface; there is no need to write it by hand |
| `auto` | the virtual Auto printer, see below: `enabled`, `id` (unique among the printers), `name`, `window_s` (how long a note waits, 10 to 600, default 120) and `settle_s` (0 to 60, default 8) |
| `default_location` | optional: the location a spool gets when it has left every printer (see Location below). Without it nothing is reset |
| `trace` | `true` starts with the trace switched on, see below |
| `ui_password` | switches the web interface on, see below. Plain text, or the hash the interface writes when the password is changed there |

A relative file name (`access_code_file`, `assignments_file`) is relative to the folder of the config file.

**Adding a printer:** append an entry to `printers` with a new `id`, a `name` and a `type`, then restart the bridge.
The scale shows it the next time it asks (when the AMS view is opened, or within five minutes). The web interface
does the same with "Add printer". The keys of each type, an example entry for each and the steps with a check are in
[`docs/printers.md`](docs/printers.md).

Keep the number of slots per printer at **8 or fewer**. The scale builds its slot view in internal
RAM and shows 10 to 12 slots at best while a spool is being assigned.

## Auto: weigh, take the spool off, load it

The scale can send `assign` for a fixed printer and tray only. It cannot say "this spool was just
weighed". For the workflow *weigh a spool, take it off the scale, load it into any printer* the bridge
therefore offers a **virtual printer "Auto"** with one tray that is always reported empty.

1. Weigh the spool. Taking it off the scale opens the tray question (setting "Into the AMS after weighing").
2. Tap the tray of the printer "Auto". The scale sends `assign`, the bridge notes the spool for `window_s`
   seconds. A newer note replaces the old one.
3. Load the spool. The first tray of a printer with `auto: true` that goes from empty to loaded (or whose
   material, colour or tags change) is the candidate. After `settle_s` seconds the spool is assigned to it, like
   a manual assignment (and with `set_location` the location is set).

Rules: a load that the printer reports without a spool id (a Bambu spool without chip, a U1 tray without a known tag) takes the note. A printer that names the spool itself (U1 with a tag, Bambu AMS with chip) is not overridden: if it
reports the same spool the note is used up, if it reports another spool the note keeps waiting. Printers that
are printing, paused or not reachable are skipped. If two trays change in the same moment, nothing is guessed.
The state of the trays is read when the note is made, so a spool loaded *before* the tap does not count.
Tapping a real tray still assigns directly, Auto does not change that.

## Tag UIDs in Spoolman

The bridge finds a spool by the tag UIDs it carries and reads them from every place a setup may keep
them, so it works with the native tags and with the older extra fields alike:

| Where | Spoolman field | Written by |
|---|---|---|
| Native tags (preferred, Spoolman 0.27 or newer) | `tags[].uid` | the scale (primary source "Spoolman NFC (native)"), SpoolLink with `tag_store: native` |
| `card_uids` | extra field, comma separated | SpoolLink with `tag_store: card_uids` (its default) |
| `rfid_tag` | extra field, comma separated | the scale with "Also write the chip UID" (for Happy Hare) |

The result is the union of all three, upper case. A field that does not exist (or is empty) adds nothing, so
deleting an extra field is safe. A UID that belongs to more than one spool is not guessed.

The bridge only reads these fields. It never writes a tag. Keep a Bambu spool's two chips as two native
tags of the same spool, otherwise the spool is found from one side only.

## Location of the spools

For printers with `set_location` the bridge keeps the `location` of the spools in Spoolman in line with the trays
(a check every few seconds, a change counts after it has been stable for 15 seconds):

- A spool in a tray gets the printer's name as its location when it does not have it. That includes a spool the printer
  names by itself (a Bambu chip) and one assigned on the scale. The check is repeated every ten minutes.
- A spool that was on such a printer and sits in **no tray of any printer** any more gets `default_location`, but only when
  its location is still the name of the printer it was registered on. Any other location stays (put there by hand, or the
  name of another printer). Trays of printers without `set_location` count as "still on a printer", but are never changed.
- Nothing is decided while a printer cannot be reached: a spool is "gone" only when every printer answered.
- A spool that leaves while the bridge is down is not reset afterwards.

## Web interface

Set `ui_password` in the config and open `http://<host>:<port>/` (any user name, the password). It shows the
printers with their trays, the note of Auto and the last events, and it edits the whole config: listen address,
Spoolman, the key of the scale, printers (add, remove, test the address, access code), Auto. Each printer shows what it reports ("Found: AMS 0: 4 trays, 2 loaded; external spool"), so nothing about the units has to be configured. Changes are written
to the config file (the old one stays as `config.json.bak`, mode 600) and apply after a restart, which the
interface can do (`Save and restart`; the process replaces itself with a fresh one).

- Resting the pointer on a field name or a table heading shows a short description.
- **Test** on a Bambu card checks the port and then logs in to the printer's broker with the access code (the one typed in the card, else the stored one), reads the answer and disconnects. It subscribes to nothing and sends nothing, and the code is never shown. It uses a client id of its own, so the connection of the running bridge is not affected, but the printer allows only a few MQTT clients at the same time, so do not click it in a loop. It says "accepts the access code" or "refuses the access code". It does not tell whether the printer accepts commands.
- **Add printer** adds a card; the type (U1 PAXX, U1 Stock, Bambu Lab, Klipper) is picked in the card. The type of a printer can be changed at any time, for example a U1 from Stock to PAXX. The settings of the type left behind (address, assignments file, host, serial, ..., and the switches "Takes part in Auto" and "Set the spool's location", which belong to the type: a U1 Stock sets the location, one on PAXX leaves it to SpoolLink) stay in the entry under `saved` until the printer is removed, so changing back restores them. The Moonraker key stays as well and is never shown. Access codes stay in their file. A type that was never used starts with its defaults (both switches off); the Moonraker address is taken over between Moonraker types.
- Without `ui_password` every route of the interface answers 403. To set the password without typing it into a file, run `python3 -m ams_bridge --config config.json --set-ui-password` (asks twice, not echoed, stores a hash, at least 8 characters) and restart the bridge.
- The interface never shows a secret. A key or an access code that is left empty stays as it was. Access codes
  go into their file (mode 600) and nowhere else, and only into the folder of the config.
- Changes need Basic auth plus the header `X-Requested-With: ams-bridge-ui`.
- The interface speaks plain HTTP: use it in a network you trust, or behind a reverse proxy.

## Trace

For finding out how a load looks on the wire. Off by default; switch it on on the Status page of the web
interface, or start with it on (`"trace": true` in the config). While it is on, the bridge writes with
milliseconds (and also to its own output):

- every change of a printer's connection, state and trays as the scale would see them (read once a second),
- for Bambu printers every change of the tray and RFID fields of the MQTT report, in the order it arrives
  (`tray_exist_bits`, `tray_read_done_bits`, `tray_reading_bits`, `tray_type`, `tray_color`, `tray_uuid`, ...).

The last 800 lines are kept in memory (`Download all` on the page), switching off stops the recording.
Nothing secret is written: no serial number, no access code, tag ids are cut to eight characters.

## U1 PAXX adapter (type `u1paxx`)

- One unit (id 0). The number of trays is what the printer reports: the length of the per-channel lists in `print_task_config` (four on a U1; four if it reports none). Channel n is tray n. Tray colour, material and `spool_id` come from
  `print_task_config`, the progress and state from `print_stats` and `virtual_sdcard`. While printing,
  `tray_now` is the active toolhead; otherwise `255`.
- Assigning runs `SET_SPOOL_ID CHANNEL=n SPOOL_ID=id` (PAXX firmware) and reads the channel back.
  The same spool in another channel is cleared first (one tray per spool).
- **The macro links the tag that the reader sees at the channel to the spool and takes it from any
  other spool.** The adapter therefore refuses (HTTP 400) when that tag belongs to a different spool
  in Spoolman, and when Spoolman does not answer (502). A tag nobody holds is linked, as intended.
- Nothing is written while the printer is printing or paused (503).
- Unassigning empties the channel with `SET_PRINT_FILAMENT_CONFIG ... FILAMENT_SPOOL_ID=0`, which does
  not unlink a tag.
- A printer that cannot be reached is listed with `connected: false`, its last known state is kept and
  writes answer 503.

## U1 Stock adapter (type `u1stock`)

The official firmware has no spool id and no Spoolman link (no `SET_SPOOL_ID`, no `[spoolman]` section), so the
type `u1stock` works like the Bambu adapter and uses Moonraker only to read.

- Same unit and trays as the `u1paxx` type (U1 PAXX). Material, vendor, colour and "channel holds filament" (`filament_exist`)
  come from `print_task_config`; `NONE` (what the printer writes for "no material") is shown as no material.
- The assignment is kept in `assignments_file` (a small JSON file next to the config). **Nothing is written to the
  printer**, not even while it prints. Material, colour and tags of the channel are not sent to it.
- `filament_spool_id`, if the status still carries it, is **ignored**: it is a leftover of an earlier PAXX firmware
  and the stock firmware never updates it.
- An assignment ends when the channel is reported empty for more than three seconds and loaded again (the next
  spool must not inherit the old one), or when the spool of an official (tagged) channel changes (vendor, material,
  colour or SKU). Entering the material of a chipless spool on the display, or correcting it later, keeps it.
  A background reading every second notices a short unload.
- Consumption is not measured: weigh the spool on the scale.
- Auto works like on a Bambu: a chipless spool appears as "loaded" first and gets its material later.

## Bambu Lab adapter

- Needs LAN mode. The adapter connects to the printer's own MQTT broker (port 8883, user `bblp`, the
  LAN access code as password), subscribes to `device/<serial>/report` and merges the partial reports
  the printer sends into one state. After subscribing, the printer only sends changes, so the adapter
  asks for a full status (`pushall` on `device/<serial>/request`) right after connecting.
  It repeats the request when the last one is older than two minutes (`PUSHALL_EVERY_S` in
  `adapters/bambu.py`). There is no timer: the check runs whenever the status is read, which the
  bridge does all the time (the location watcher every 5 s, Auto every 1.5 to 5 s, the trace every
  second), so in practice the printer is asked about every two minutes. The repeat is a resync
  safety net for missed partial reports. **Unless `write_filament` is switched on for the printer
  (default off), the adapter publishes nothing else and never changes the printer.** The access
  code is read from the file named by `access_code_file` (keep it readable for the bridge only,
  `chmod 600`).
- MQTT clients on the printer: the adapter is one client (client id starting with `ams-bridge-`),
  pinging on a timer so the broker does not drop it. No client limit is known. An X1C on X1Plus 3.1
  held 16 clients at the same time (Home Assistant, accessory devices, Bambu Studio and eight idle
  test clients, the bridge not among them) while it kept accepting changes made at its display and
  from Bambu Studio.
- Bambu sends numbers as strings; the adapter turns them into the integers the protocol wants.
- Spools without a Bambu chip report `remain` 0; the adapter reports -1 (unknown) for them. An AMS
  without temperature sensor reports -47; the adapter reports `null`.
- `spool_id` is found by the tag the AMS read: first `tray_uuid`, then `tag_uid`, looked up in the tags
  of the Spoolman spools. A tag that belongs to more than one spool is not guessed.
- Spools without a readable chip and the external spool holder are assigned by hand through the scale.
  The assignment lives in `assignments_file` and holds as long as the tray keeps the same material,
  colour and tags. A spool assigned to an empty tray is adopted when the next one is loaded. If the printer had no material for the tray yet when the spool was assigned (a spool without chip is reported as loaded before anyone enters what it is), entering the material later does not drop the assignment; a changed tag does.
  A printer keeps the material and colour of the last setting for a spool without chip, so two spools of the same colour cannot be told apart by them. Therefore the assignment of a tray ends when the printer reports the tray as empty (`tray_exist_bits`, debounced for 3 s) and loaded again; an assignment made while the tray was empty stays. The external holder reports no such bits and is not served. An AMS HT follows the same rule as any other AMS, as far as the printer reports `tray_exist_bits` for it (not verified, no AMS HT at hand).
  Assigning does not write to the printer unless `write_filament` is switched on for it (off by default, "Write material and colour to the printer" in the interface). Then, after the assignment, the bridge sends two messages to the printer, the pair Bambu Studio sends when a tray is edited: `ams_filament_setting` (generic profile of the spool's material such as `GFL99` for PLA, colour, nozzle temperature range, type) and `extrusion_cali_sel` with `cali_idx` -1 (the default pressure advance of the profile; the slicer sets the real one when a print starts). It is sent only
  - for the trays of an AMS unit 0 to 3 (not the external spool, not an AMS HT),
  - while the printer is idle (`gcode_state` IDLE, FINISH or FAILED; anything else, also an unknown state, sends nothing),
  - to a tray that holds a spool without Bambu chip (the printer keeps the data of a spool with chip itself), and
  - when the material has a generic profile and the filament has one colour in Spoolman.
  A tray that already shows the material and colour is left alone. An assignment to an empty tray (the usual order: take the spool out, weigh it, assign, load) books the spool and notes the wish; once the tray reports a spool that has stayed loaded for 8 s, a background watcher writes it (once, the result is an event). A spool the AMS read from a Bambu chip is left alone then too. Auto assigns after the loading and writes at once. The result of every attempt is an entry in the event list. While the printer reports the old values (up to 30 s after a write) the assignment is kept. The capability `sets_printer_filament` is announced when at least one printer has the switch on. Tested against a fake broker and against an X1C (X1Plus 3.1, base firmware 01.08.02.00, AMS 00.01.06.62): the printer answers both messages with `success` and the report shows the new values. Four writes were sent, and changes made on the printer's screen up to 18 minutes after the first write were accepted too (no `"result":"fail"`). Whether a printer accepts the messages depends on its firmware (from firmware 01.08.05 the printers check signed commands outside Developer Mode).

  **Do not connect BamBuddy to the same printer.** Its "Developer mode probe" sends `ams_filament_setting` for the external spool holder with `tray_id` 0, while the holder's address is 254 (`vt_tray.id`, and what Bambu Studio sends). In our tests, an X1C accepted that message with `success` and then refused every change of the AMS trays (`result: fail`, from the screen and from any client) until printer and AMS lost power completely; the same message with `tray_id` 254 did not do that. This bridge does not send it. Addresses: an AMS tray is `ams_id` 0 with `tray_id` and `slot_id` 0 to 3, the external holder `ams_id` 255, `tray_id` 254, `slot_id` 0.

  The report follows changes made on the printer's screen as long as the printer accepts them, so the bridge sees material and colour edits made there.
- **Several AMS** (and AMS HT, AMS 2 Pro, AMS Lite, the external spool) need no setting: the printer reports every
  unit and the bridge lists them, each with its own trays (`module_type` `ams`, `n3f`, `n3s`, `ams_lite`; units
  from id 128 are HT, the external spool is unit 255). Only if a printer reports no `module_type` can `ams_module`
  (`ams`, `n3f`, `ams_lite`) say what the unit is. An AMS Lite has no humidity or temperature sensor and reports none.
- Check what a printer reports, without printing secrets:
  `python3 -m ams_bridge.probe --host <ip> --serial <serial> --access-code-file <file>`

## Klipper adapter

For any Klipper printer with Moonraker. The slots come from the printer where it says what it has,
otherwise from `slots`.

- **AFC (nothing to set):** If the printer has the lane objects of the AFC add-on (Armored Turtle's
  Automated Filament Control, which the Snapmaker U1 firmware also offers), the lanes in `AFC.lanes` are the
  slots, in that order. A lane gives material, colour and the spool id, a lane counts as loaded when its prep or load
  sensor says so. Assigning runs `SET_SPOOL_ID LANE=<lane> SPOOL_ID=<id>`, unassigning the same with an empty id (the add-on
  does the rest). The number of extruders does not matter: several lanes may feed one extruder. While printing, `tray_now`
  is the lane in `AFC.current_lane`. Set `afc` to `false` to ignore AFC.
- **One slot** (`slots` 0 or 1, no AFC): the slot is Moonraker's active spool (`/server/spoolman/spool_id`).
  Assigning sets it, unassigning clears it.
- **Several slots** (`slots` 2 to 16, no AFC: a toolchanger, a rack): Klipper has no notion of slots, so the bridge keeps
  the assignments in `assignments_file`. A spool sits in one slot only. Material and colour come from the Spoolman spool.
- Slots are shown as units of four trays (slot 0 to 3 are unit 0, 4 to 7 unit 1, and so on). Keep the total at 8 or fewer, see above.
- Nothing is written while the printer is printing or paused (503). Unassigning on a real AFC printer has not been tried
  against one; the U1 firmware accepts the empty id.
- Auto does not apply (the bridge cannot see a load): assign by tapping the slot.
- Happy Hare is not read: it is a manual list.
- **A Snapmaker U1 with an extra AMS on a head:** use the type `klipper` for it, not `u1paxx` (U1 PAXX). The `u1paxx` type counts the channels of
  the printer's own lists (four) and checks RFID tags in the channels. The `klipper` type follows the AFC lanes, so more lanes than
  heads are shown. It has no tag check. Whether the firmware reports and accepts lanes beyond the fourth has not been tried:
  its `SET_SPOOL_ID` macro reads the tag reader of the channel, and the reader list has four entries.
- The interface shows where the slots came from ("4 slots, 4 loaded (from AFC)").

## Tests

```
python3 -m unittest discover -s tests -t .
```

The tests use a simulated Moonraker built from a real U1 query and a simulated MQTT broker, and need no network.

## License

GNU General Public License v3.0, see [`LICENSE`](LICENSE).

## AI assistance

This project is developed with the help of an AI coding agent (Claude Code). The author reviews the changes. What is tested against real hardware is stated under Status. Rules for agents: [`AGENTS.md`](AGENTS.md).
