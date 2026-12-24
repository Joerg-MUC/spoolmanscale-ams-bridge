# Adapters

What each printer type reads, writes and assumes. The keys and an example entry for each type are in [`printers.md`](printers.md).

## U1 PAXX adapter (type `u1paxx`)

- One unit (id 0). The number of trays is what the printer reports: the length of the per-channel lists in `print_task_config` (four on a U1; four if it reports none). Channel n is tray n. Tray colour, material and `spool_id` come from
  `print_task_config`, the progress and state from `print_stats` and `virtual_sdcard`. While printing,
  `tray_now` is the active toolhead; otherwise `255`.
- Assigning runs `SET_SPOOL_ID CHANNEL=n SPOOL_ID=id` (PAXX firmware) and reads the channel back.
  The same spool in another channel is cleared first ([one tray per spool](technical.md#one-tray-per-spool)).
- **The macro links the tag that the reader sees at the channel to the spool and takes it from any
  other spool.** The adapter therefore refuses (HTTP 400) when that tag belongs to a different spool
  in Spoolman, and when Spoolman does not answer (502). A tag nobody holds is linked, as intended.
- Nothing is written while the printer is printing or its state is unknown (503). A paused print counts like an
  idle printer, so a spool can be changed after a filament runout.
- Unassigning empties the channel with `SET_PRINT_FILAMENT_CONFIG ... FILAMENT_SPOOL_ID=0`, which does
  not unlink a tag. The firmware resets the head's pressure advance with this command, so the
  adapter reads the value before and sets it again. A flow calibration value stored on the printer for that head is
  overwritten by the firmware and cannot be restored this way.
- Unassigning does not move the spool in Spoolman: the filament is still in the toolhead. SpoolLink moves it when
  the filament is unloaded or another spool is assigned to the channel, also during a pause.
- Known limit: when new filament reaches a channel, the firmware sets the head's pressure advance to the default of
  the material. After a filament change in a paused print the print goes on with that default, not with the value
  from the g-code. The bridge does not see the load and does not put the value back.
- `auto` depends on the PAXX configuration, see [Auto](technical.md#auto-weigh-take-the-spool-off-load-it).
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

### Connection

- Needs LAN mode. The adapter connects to the printer's own MQTT broker (port 8883, user `bblp`, the
  LAN access code as password), subscribes to `device/<serial>/report` and merges the partial reports
  the printer sends into one state. After subscribing, the printer only sends changes, so the adapter
  asks for a full status (`pushall` on `device/<serial>/request`) right after connecting.
  It repeats the request when the last one is older than two minutes (`PUSHALL_EVERY_S` in
  `adapters/bambu.py`). There is no timer: the check runs whenever the status is read, which the
  bridge does all the time (the location watcher every 5 s, Auto every 1.5 to 5 s, the trace every
  second), so in practice the printer is asked about every two minutes. The repeat is a resync
  safety net for missed partial reports. **Unless `write_filament` is switched on for the printer
  (default off), the adapter publishes nothing else and never changes the printer.**
- MQTT clients on the printer: the adapter is one client (client id starting with `ams-bridge-`),
  pinging on a timer so the broker does not drop it. No client limit is known. An X1C on X1Plus 3.1
  held 16 clients at the same time (Home Assistant, accessory devices, Bambu Studio and eight idle
  test clients, the bridge not among them) while it kept accepting changes made at its display and
  from Bambu Studio.
- Bambu sends numbers as strings; the adapter turns them into the integers the protocol wants.
- Spools without a Bambu chip report `remain` 0; the adapter reports -1 (unknown) for them. An AMS
  without temperature sensor reports -47; the adapter reports `null`.
- **Several AMS** (and AMS HT, AMS 2 Pro, AMS Lite, the external spool) need no setting: the printer reports every
  unit and the bridge lists them, each with its own trays (`module_type` `ams`, `n3f`, `n3s`, `ams_lite`; units
  from id 128 are HT, the external spool is unit 255). Only if a printer reports no `module_type` can `ams_module`
  (`ams`, `n3f`, `ams_lite`) say what the unit is. An AMS Lite has no humidity or temperature sensor and reports none.
- To see what a printer reports, use the probe in step 4 of [Add another printer](printers.md#add-another-printer).

### Finding and assigning the spool

- `spool_id` is found by the tag the AMS read: first `tray_uuid`, then `tag_uid`, looked up in the tags
  of the Spoolman spools, see [Tag UIDs in Spoolman](technical.md#tag-uids-in-spoolman).
- Spools without a readable chip and the external spool holder are assigned by hand through the scale.
  The assignment lives in `assignments_file` and holds as long as the tray keeps the same material,
  colour and tags. A spool assigned to an empty tray is adopted when the next one is loaded. If the printer had no material for the tray yet when the spool was assigned (a spool without chip is reported as loaded before anyone enters what it is), entering the material later does not drop the assignment; a changed tag does.
- A printer keeps the material and colour of the last setting for a spool without chip, so two spools of the same colour cannot be told apart by them. Therefore the assignment of a tray ends when the printer reports the tray as empty (`tray_exist_bits`, debounced for 3 s) and loaded again; an assignment made while the tray was empty stays. The external holder reports no such bits and is not served. An AMS HT follows the same rule as any other AMS, as far as the printer reports `tray_exist_bits` for it (not verified, no AMS HT at hand).
- The report follows changes made on the printer's screen as long as the printer accepts them, so the bridge sees material and colour edits made there.

### Writing material and colour to the printer

Assigning does not write to the printer unless `write_filament` is switched on for it (off by default, "Write material and colour to the printer" in the interface). Then, after the assignment, the bridge sends two messages to the printer, the pair Bambu Studio sends when a tray is edited: `ams_filament_setting` (generic profile of the spool's material such as `GFL99` for PLA, colour, nozzle temperature range, type) and `extrusion_cali_sel` with `cali_idx` -1 (the default pressure advance of the profile; the slicer sets the real one when a print starts). When the new spool has the same maker and material as the one the tray was last set up for, the tray keeps its profile, temperatures and `cali_idx`, only the colour changes. The printer does not keep the spool's name, so the bridge remembers maker and material per tray (in the assignments file); a tray it does not know, or one whose type or colour was changed on the printer, gets the default. It is sent only

- for the trays of an AMS unit 0 to 3 (not the external spool, not an AMS HT),
- while the printer is idle (`gcode_state` IDLE, FINISH or FAILED; anything else, also an unknown state, sends nothing),
- to a tray that holds a spool without Bambu chip (the printer keeps the data of a spool with chip itself), and
- when the material has a generic profile and the filament has one colour in Spoolman.

A tray that already shows the material and colour is left alone. An assignment to an empty tray (the usual order: take the spool out, weigh it, assign, load) books the spool and notes the wish; once the tray reports a spool that has stayed loaded for 8 s, a background watcher writes it (once, the result is an event). A spool the AMS read from a Bambu chip is left alone then too. Auto assigns after the loading and writes at once. The result of every attempt is an entry in the event list. While the printer reports the old values (up to 30 s after a write) the assignment is kept. The capability `sets_printer_filament` is announced when at least one printer has the switch on.

Whether a printer accepts the messages depends on its firmware (from firmware 01.08.05 the printers check signed commands outside Developer Mode). What was tried is in [`tested.md`](tested.md).

### BamBuddy

**Do not connect BamBuddy to the same printer.** Its "Developer mode probe" sends `ams_filament_setting` for the external spool holder with `tray_id` 0, while the holder's address is 254 (`vt_tray.id`, and what Bambu Studio sends). In our tests, an X1C accepted that message with `success` and then refused every change of the AMS trays (`result: fail`, from the screen and from any client) until printer and AMS lost power completely; the same message with `tray_id` 254 did not do that. This bridge does not send it. Addresses: an AMS tray is `ams_id` 0 with `tray_id` and `slot_id` 0 to 3, the external holder `ams_id` 255, `tray_id` 254, `slot_id` 0.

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
- Slots are shown as units of four trays (slot 0 to 3 are unit 0, 4 to 7 unit 1, and so on). How many slots the scale shows: [Slots per printer on the scale](technical.md#slots-per-printer-on-the-scale).
- Nothing is written while the printer is printing or its state is unknown (503). A paused print counts like an
  idle printer, so a spool can be changed after a filament runout.
- Auto does not apply (the bridge cannot see a load): assign by tapping the slot.
- Happy Hare is not read: it is a manual list.
- **A Snapmaker U1 with an extra AMS on a head:** use the type `klipper` for it, not `u1paxx` (U1 PAXX). The `u1paxx` type counts the channels of
  the printer's own lists (four) and checks RFID tags in the channels. The `klipper` type follows the AFC lanes, so more lanes than
  heads are shown. It has no tag check. Whether the firmware reports and accepts lanes beyond the fourth has not been tried:
  its `SET_SPOOL_ID` macro reads the tag reader of the channel, and the reader list has four entries.
- The interface shows where the slots came from ("4 slots, 4 loaded (from AFC)").
