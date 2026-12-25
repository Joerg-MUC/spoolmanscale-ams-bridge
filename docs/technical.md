# Technical details

How the bridge decides things, and the limits of the scale it talks to. The behaviour of each printer type is in [`adapters.md`](adapters.md).

## Auto: weigh, take the spool off, load it

The scale can send `assign` for a fixed printer and tray only. It cannot say "this spool was just
weighed". For the workflow *weigh a spool, take it off the scale, load it into any printer* the bridge
therefore offers a **virtual printer "Auto"** with one tray. It is empty, or it shows the spool that is waiting.

1. Weigh the spool. Taking it off the scale opens the tray question (setting "Into the AMS after weighing").
2. Tap the tray of the printer "Auto". The scale sends `assign`, the bridge notes the spool for `window_s`
   seconds. A newer note replaces the old one.
3. Load the spool. The first tray of a printer with `auto: true` that goes from empty to loaded (or whose
   material, colour or tags change) is the candidate. After `settle_s` seconds the spool is assigned to it, like
   a manual assignment (and with `set_location` the location is set).

Rules: a load that the printer reports without a spool id (a Bambu spool without chip, a U1 tray without a known tag) takes the note. A printer that names the spool itself (U1 with a tag, Bambu AMS with chip) is not overridden: if it
reports the same spool the note is used up, if it reports another spool the note keeps waiting. Printers that
are printing or not reachable are skipped (a paused print takes part). If two trays change in the same moment, nothing is guessed.
The state of the trays is read when the note is made, so a spool loaded *before* the tap does not count.
Tapping a real tray still assigns directly, Auto does not change that.

On `u1paxx` it depends on the configuration of PAXX: where SpoolLink assigns spools itself, it and Auto get in each
other's way, leave `auto` off for that printer then.

While the note waits, the Auto tray shows the spool with its material, colour and remaining weight. It is empty
again once the spool is assigned, the note is withdrawn or `window_s` has passed.

## One tray per spool

A spool sits in one tray only, across all printers. After an assignment the bridge releases the spool from the
tray of any other printer, the same way `unassign` does there. While that other printer is printing, the new
assignment is refused (503) and nothing is written. A printer that cannot be reached does not block the
assignment: the old tray may still list the spool, the event list says so. The Auto note alone releases nothing.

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

For printers with `set_location` the bridge keeps the `location` of the spools in Spoolman in line with the trays, and
for printers with `set_slot` the tray inside the printer in the extra field `slot` (see below). Both follow the same timing
(a check every few seconds, a change counts after it has been stable for 15 seconds):

- A spool in a tray gets the printer's name as its location when it does not have it. That includes a spool the printer
  names by itself (a Bambu chip) and one assigned on the scale. The check is repeated every ten minutes.
- A spool that was on such a printer and sits in **no tray of any printer** any more gets `default_location`, but only when
  its location is still the name of the printer it was registered on. Any other location stays (put there by hand, or the
  name of another printer). Trays of printers without `set_location` count as "still on a printer", but are never changed.
- A spool is "gone" only when the printer it was registered on answers. A printer that cannot be reached keeps its
  spools, and it does not hold up the other printers. Its last known trays still count as "on a printer".
- What was written is kept in `places.json` next to the config, so a spool that left while the bridge was down is dealt
  with after the restart.

## Slot of the spools

The location says which printer, the slot says which tray: one location per printer stays enough. With `set_slot` the
bridge keeps the extra field `slot` of the spool. It creates the field (`Slot`, text) on the first write, and it changes
no other extra field.

| Printer | Slot |
|---|---|
| Snapmaker U1 | `T1` to `T4`, counted like the tool heads on the printer |
| Bambu Lab | `A1` to `A4` (second AMS `B1` ...), `HT1` for an AMS HT, `Ext` for the external holder |
| Klipper | `1` to `16` |

- The slot is written right after an assignment on the scale, and for a spool the printer names by itself once it has
  been in the tray for 15 seconds.
- It is removed when the spool has left that printer, but only while it still reads as the bridge wrote it.
- A slot put there by hand, for example a shelf position, is replaced only when the spool is loaded into a printer.
- A printer with a single tray has no slot. A spool loaded there loses the slot it had.
- `set_slot` is on unless the entry says otherwise, except for `u1paxx`: there SpoolLink on the printer is the one to
  keep it, and two writers would get in each other's way. The stock SpoolLink of PAXX does not keep a slot. Switch
  `set_slot` on for such a printer if the bridge should.

## Trace

For finding out how a load looks on the wire. Off by default; switch it on on the Status page of the web
interface, or start with it on (`"trace": true` in the config). While it is on, the bridge writes with
milliseconds (and also to its own output):

- every change of a printer's connection, state and trays as the scale would see them (read once a second),
- for Bambu printers every change of the tray and RFID fields of the MQTT report, in the order it arrives
  (`tray_exist_bits`, `tray_read_done_bits`, `tray_reading_bits`, `tray_type`, `tray_color`, `tray_uuid`, ...).

The last 800 lines are kept in memory (`Download all` on the page), switching off stops the recording.
Nothing secret is written: no serial number, no access code, tag ids are cut to eight characters.

## Slots per printer on the scale

How many slots the scale can show for one printer depends on its firmware build. The view holds one printer at a
time, so the limit applies to a single printer and not to all printers together.

- On the `dev` build `v0.9.4-beta.9` a dummy printer with up to 108 slots (12 units of 9 trays, the caps of the
  firmware), all of them filled, was shown and assigned on a WT32-SC01 Plus without a memory error (tested on
  2026-12-23, with a scanned tag once at 108 slots). Tiles that no longer fit the internal heap come from PSRAM there.
- **v0.9.0 and older** build the tiles in internal RAM only (the last official release without the change is `v0.9.0`,
  its AMS view has the same code as the pre-release `v0.9.0-beta.1`, on which this was measured). They built 10 to 12
  slots while a spool was being assigned and showed "Not enough memory for every bay" above that. With such a
  firmware keep a printer at **8 slots or fewer**.
- **v0.9.1 and later** contain the change (checked in the source of the tags, `v0.9.1` to `v0.9.3`, not measured on
  those releases).
- The bridge cannot know the firmware of the scale. It warns about a Klipper printer with more than 8 slots and
  names the versions concerned.
