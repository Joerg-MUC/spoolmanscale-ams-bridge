#!/bin/sh
# Installs the bridge on a Snapmaker U1 with the PAXX extended firmware. Run on the U1 as root:
#   sh install.sh <folder with the unpacked bundle>
# Copies the code, creates config.json from the example when there is none, installs the
# Moonraker hook. Does not start the bridge and does not touch an existing config.json.
set -e
SRC="${1:?usage: install.sh <unpacked bundle folder>}"
DEST=/home/lava/printer_data/ams-bridge
HOOK=/etc/hooks/moonraker.d/20-ams-bridge.sh

[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
[ -d "$SRC/app/ams_bridge" ] || { echo "$SRC/app/ams_bridge not found"; exit 1; }
[ -d /etc/hooks/moonraker.d ] || { echo "no /etc/hooks/moonraker.d, this is not the PAXX firmware"; exit 1; }

mkdir -p "$DEST"
rm -rf "$DEST/app"
cp -r "$SRC/app" "$DEST/app"
cp "$SRC/ctl.sh" "$SRC/run.sh" "$DEST/"
chmod 755 "$DEST/ctl.sh" "$DEST/run.sh"
if [ ! -f "$DEST/config.json" ]; then
    cp "$SRC/config.example.json" "$DEST/config.json"
    echo "created $DEST/config.json from the example, edit it before the first start"
fi
chown -R lava:lava "$DEST"
chmod 700 "$DEST"
chmod 600 "$DEST/config.json"

cp "$SRC/ams-bridge-hook.sh" "$HOOK"
chmod 644 "$HOOK"
echo "hook installed: $HOOK"
if [ ! -e /oem/.debug ]; then
    echo "WARNING: /oem/.debug is missing, the hook is lost at the next reboot (touch /oem/.debug)"
fi
echo "done. Start with: $DEST/ctl.sh start"
