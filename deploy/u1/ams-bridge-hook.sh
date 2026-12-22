# Sourced by /etc/init.d/S61moonraker (PAXX extended firmware) at every Moonraker start.
# Starts the bridge when it is not running; a second call changes nothing.
# Stays a plain `.sh` file in /etc/hooks/moonraker.d/ and does not call exit (it is sourced).
if [ "$1" = start ] && [ -x /home/lava/printer_data/ams-bridge/ctl.sh ]; then
    /home/lava/printer_data/ams-bridge/ctl.sh start > /dev/null 2>&1
fi
