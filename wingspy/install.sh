#!/bin/sh
# ADS-B decoder for BandWagon: runs readsb on the ADSBexchange dongle (1090 MHz) while the WingSpy app is open (only
# the open app holds a dongle). Safe to run again.
#
#   sudo wingspy/install.sh                     pick the dongle by itself (works when exactly one RTL-SDR is plugged in)
#   sudo wingspy/install.sh --serial 00001090   use the dongle with this serial (see: wingspy/install.sh --list)
#   sudo wingspy/install.sh --lat 37.77 --lon -122.42   your location: better decoding, distance to each plane
#   sudo wingspy/install.sh --gain 42.1         fixed gain in dB (default: auto)
#   wingspy/install.sh --list                   show the RTL-SDR dongles that are plugged in
#   sudo wingspy/install.sh --uninstall
#
# Also installs the nightly auto-update from GitHub releases (wingspy-update; settings in /etc/wingspy/update.conf).
#
# The chosen dongle's serial is written to /etc/bandwagon/reserved-dongles; the SDR Receiver app skips reserved dongles,
# so the two apps never fight over the ADS-B stick. Two dongles with the SAME serial can't be told apart: give the
# ADS-B one its own serial first (unplug the other, then: rtl_eeprom -s 00001090, and replug).
set -e
SRC=$(cd "$(dirname "$0")" && pwd)
RESERVED=/etc/bandwagon/reserved-dongles
CONF=/etc/default/wingspy-readsb
UNIT=/etc/systemd/system/wingspy-readsb.service
SERIAL="" LAT="" LON="" GAIN="auto" ACTION=install

while [ $# -gt 0 ]; do
    case "$1" in
        --serial) SERIAL="$2"; shift ;;
        --lat) LAT="$2"; shift ;;
        --lon) LON="$2"; shift ;;
        --gain) GAIN="$2"; shift ;;
        --list) ACTION=list ;;
        --uninstall) ACTION=uninstall ;;
        -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
        *) echo "unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

# "serial<TAB>model<TAB>usb path" for every RTL-SDR plugged in (same sysfs scan as the SDR app, no root needed)
list_dongles() {
    python3 - "$SRC" <<'PY'
import sys; sys.path.insert(0, sys.argv[1])
import dongle
for d in dongle.scan(reserved=()):
    print("%s\t%s\t%s" % (d.serial or "-", d.model, d.path))
PY
}

if [ "$ACTION" = list ]; then
    out=$(list_dongles)
    [ -n "$out" ] && echo "$out" || echo "no RTL-SDR dongle found"
    exit 0
fi

[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }

# Migrate from the old "adsb" names (before the WingSpy rename): same dongle, settings and paired phones carry over.
if [ "$ACTION" = install ] && { [ -f /etc/default/adsb-readsb ] || [ -d /var/lib/adsb-link ] || [ -d /opt/apps/adsb ]; }; then
    echo "migrating the old adsb install to the WingSpy names..."
    systemctl disable --now adsb-readsb adsb-link adsb-location.path adsb-location.service 2>/dev/null || true
    rm -f /etc/systemd/system/adsb-readsb.service /etc/systemd/system/adsb-link.service \
        /etc/systemd/system/adsb-location.service /etc/systemd/system/adsb-location.path \
        /usr/local/bin/adsb-pair /usr/local/bin/adsb-status /usr/local/sbin/adsb-apply-location
    if [ -f /etc/default/adsb-readsb ] && [ ! -f "$CONF" ]; then
        sed 's/^ADSB_/WINGSPY_/' /etc/default/adsb-readsb > "$CONF"
        sed -i 's#/run/adsb #/run/wingspy #' "$CONF"
    fi
    rm -f /etc/default/adsb-readsb
    [ -d /var/lib/adsb-link ] && [ ! -e /var/lib/wingspy-link ] && mv /var/lib/adsb-link /var/lib/wingspy-link
    [ -f /usr/local/share/adsb-readsb-version ] && mv /usr/local/share/adsb-readsb-version /usr/local/share/wingspy-readsb-version
    if id adsb >/dev/null 2>&1 && ! id wingspy >/dev/null 2>&1; then usermod -l wingspy adsb; fi
    [ -d /var/lib/wingspy-link ] && chown -R wingspy: /var/lib/wingspy-link
    rm -rf /opt/apps/adsb
    systemctl daemon-reload
fi

if [ "$ACTION" = uninstall ]; then
    systemctl disable --now wingspy-readsb wingspy-link wingspy-location.path wingspy-update.timer 2>/dev/null || true
    rm -f "$UNIT" /etc/systemd/system/wingspy-link.service /usr/local/bin/wingspy-pair /usr/local/sbin/wingspy-apply-location \
        /etc/systemd/system/wingspy-location.service /etc/systemd/system/wingspy-location.path \
        /etc/systemd/system/wingspy-update.service /etc/systemd/system/wingspy-update.timer /usr/local/sbin/wingspy-update \
        /etc/sudoers.d/wingspy
    rm -rf /opt/apps/wingspy
    systemctl daemon-reload
    if [ -f "$CONF" ]; then
        old=$(sed -n 's/^WINGSPY_SERIAL="\(.*\)"/\1/p' "$CONF")
        [ -n "$old" ] && [ -f "$RESERVED" ] && sed -i "/^$old\$/d" "$RESERVED"
    fi
    echo "ADS-B decoder removed (settings kept in $CONF, readsb package left installed)."
    exit 0
fi

# 1. readsb: Debian's package is built WITHOUT RTL-SDR support ("SDR type 'rtlsdr' not recognized", seen on Pi OS
#    Trixie arm64), so build wiedehopf's readsb from source with RTLSDR=yes, pinned to a release. About 10 minutes on a
#    Pi Zero 2 W; skipped when that version is already installed.
READSB_TAG=v3.16.22
READSB=/usr/local/bin/readsb
DEBIAN_FRONTEND=noninteractive apt-get update -qq || true
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends rtl-sdr librtlsdr0 python3 curl ca-certificates
if dpkg -s readsb >/dev/null 2>&1; then          # the Debian build can't use the dongle; take it out of the way
    systemctl disable --now readsb 2>/dev/null || true
    DEBIAN_FRONTEND=noninteractive apt-get remove -y -qq readsb || true
fi
if [ -x "$READSB" ] && [ "$(cat /usr/local/share/wingspy-readsb-version 2>/dev/null)" = "$READSB_TAG" ]; then
    echo "readsb $READSB_TAG already built"
else
    echo "building readsb $READSB_TAG with RTL-SDR support (takes a while on a Pi Zero)..."
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends build-essential pkg-config \
        libusb-1.0-0-dev librtlsdr-dev libncurses-dev zlib1g-dev libzstd-dev
    B=$(mktemp -d)
    curl -fsSL "https://github.com/wiedehopf/readsb/archive/refs/tags/$READSB_TAG.tar.gz" | tar xz -C "$B" --strip-components=1
    nice make -C "$B" -j2 RTLSDR=yes readsb >"$B/build.log" 2>&1 || { tail -20 "$B/build.log"; echo "readsb build failed"; exit 1; }
    install -m 755 "$B/readsb" "$READSB"
    install -d /usr/local/share
    echo "$READSB_TAG" > /usr/local/share/wingspy-readsb-version
    rm -rf "$B"
fi

# 2. which dongle
dongles=$(list_dongles)
if [ -z "$SERIAL" ] && [ -f "$CONF" ]; then
    SERIAL=$(sed -n 's/^WINGSPY_SERIAL="\(.*\)"/\1/p' "$CONF")      # keep the one chosen last time
fi
if [ -z "$SERIAL" ]; then
    n=$(printf '%s' "$dongles" | grep -c . || true)
    if [ "$n" = 1 ]; then
        SERIAL=$(printf '%s' "$dongles" | cut -f1)
    elif [ "$n" = 0 ]; then
        echo "No RTL-SDR dongle found. Plug in the ADSBexchange stick and run this again."; exit 1
    else
        echo "Several dongles are plugged in; choose the ADS-B one with --serial:"; echo "$dongles"; exit 1
    fi
fi
if [ "$SERIAL" = "-" ] || [ -z "$SERIAL" ]; then
    echo "That dongle reports no serial number. Give it one: rtl_eeprom -s 00001090 (only it plugged in), replug, run again."
    exit 1
fi
same=$(printf '%s\n' "$dongles" | cut -f1 | grep -cx "$SERIAL" || true)
if [ "$same" -gt 1 ]; then
    echo "Two dongles share serial $SERIAL, so readsb can't tell them apart."
    echo "Unplug the other one, run: rtl_eeprom -s 00001090   then replug both and run: sudo $0 --serial 00001090"
    exit 1
fi
[ "$same" = 0 ] && echo "note: dongle $SERIAL is not plugged in right now; readsb will pick it up when it is."

# 3. settings (edit $CONF and run: sudo systemctl restart wingspy-readsb)
LOC=""
[ -f "$CONF" ] && LOC=$(sed -n 's/^WINGSPY_LOCATION="\(.*\)"/\1/p' "$CONF")    # keep a location set earlier (or from the app)
[ -n "$LAT" ] && [ -n "$LON" ] && LOC="--lat $LAT --lon $LON"
cat > "$CONF" <<CFG
# ADS-B decoder settings (wingspy/install.sh). After editing: sudo systemctl restart wingspy-readsb
WINGSPY_SERIAL="$SERIAL"
WINGSPY_GAIN="$GAIN"
WINGSPY_LOCATION="$LOC"
# planes as JSON for the ADS-B app and the phone link; network ports for other tools (SBS 30003, Beast 30005)
WINGSPY_EXTRA="--write-json /run/wingspy --write-json-every 1 --net --net-sbs-port 30003 --net-bo-port 30005 --max-range 360 --quiet"
CFG

# 4. reserve the dongle so the SDR Receiver leaves it alone
install -d /etc/bandwagon
[ -f /etc/sdrterm/reserved-dongles ] && [ ! -f "$RESERVED" ] && cp /etc/sdrterm/reserved-dongles "$RESERVED"   # old BandWagon/launcher name
touch "$RESERVED"
grep -qx "$SERIAL" "$RESERVED" || echo "$SERIAL" >> "$RESERVED"

# 5. the service: its own user, its own JSON folder in RAM (no SD card writes), small memory cap for the Pi Zero
id wingspy >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin -G plugdev wingspy
cat > "$UNIT" <<UNITEOF
[Unit]
Description=ADS-B decoder (readsb) on the ADSBexchange dongle
After=network.target

[Service]
User=wingspy
SupplementaryGroups=plugdev
EnvironmentFile=$CONF
RuntimeDirectory=wingspy
RuntimeDirectoryMode=0755
ExecStart=/bin/sh -c 'exec $READSB --device-type rtlsdr --device "\$WINGSPY_SERIAL" --gain "\$WINGSPY_GAIN" \$WINGSPY_LOCATION \$WINGSPY_EXTRA'
Restart=always
RestartSec=10
Nice=-5
MemoryMax=96M
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
UNITEOF

# kernel TV drivers grab RTL dongles first (same file the SDR installer writes; applies from the next boot)
[ -f /etc/modprobe.d/blacklist-rtl-sdr.conf ] || cat > /etc/modprobe.d/blacklist-rtl-sdr.conf <<'BL'
# BandWagon: let the apps own the RTL-SDR dongles (applies from the next boot)
blacklist dvb_usb_rtl28xxu
blacklist rtl2832
blacklist rtl2832_sdr
blacklist r820t
BL

install -m 755 "$SRC/wingspy-status" /usr/local/bin/wingspy-status
# the screen app for the BandWagon launcher menu
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends python3-pygame python3-qrcode
APP=/opt/apps/wingspy
install -d "$APP"
install -m 644 "$SRC"/wingspy_data.py "$SRC"/wingspy_main.py "$SRC"/wingspy_link.py "$SRC"/app.json "$APP"/
install -m 755 "$SRC"/wingspy-start "$APP"/
install -m 755 "$SRC/wingspy-pair" /usr/local/bin/wingspy-pair

# the phone link: planes to paired phones on port 8766 (home network or Tailscale); pairing codes only through a
# local socket that the screen app's group (bandwagon) may use
getent group bandwagon >/dev/null && usermod -aG bandwagon wingspy
cat > /etc/systemd/system/wingspy-link.service <<LINKEOF
[Unit]
Description=ADS-B phone link (planes to the iPhone app, port 8766)
After=network.target wingspy-readsb.service

[Service]
User=wingspy
Environment=WINGSPY_LINK_CTL_GROUP=bandwagon
StateDirectory=wingspy-link
StateDirectoryMode=0700
RuntimeDirectory=wingspy-link
RuntimeDirectoryMode=0755
ExecStart=/usr/bin/python3 -u $APP/wingspy_link.py
Restart=always
RestartSec=5
MemoryMax=48M
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
LINKEOF
for L in /opt/bandwagon-launcher /opt/sdrterm-launcher; do [ -f "$L/launcher.py" ] && { python3 "$L/launcher.py" --validate "$APP" || true; break; }; done
systemctl daemon-reload
# the decoder runs only while WingSpy is open (wingspy-start starts and stops it, app.json's "stop" stops it before
# another app starts), so only the open app holds a dongle; the screen app's user may start/stop just this service
systemctl disable wingspy-readsb 2>/dev/null || true
printf 'bandwagon ALL=(root) NOPASSWD: /usr/bin/systemctl start wingspy-readsb, /usr/bin/systemctl stop wingspy-readsb\n' \
    > /etc/sudoers.d/wingspy
chmod 440 /etc/sudoers.d/wingspy
visudo -cf /etc/sudoers.d/wingspy >/dev/null || { rm -f /etc/sudoers.d/wingspy; echo "sudoers check failed"; exit 1; }
if pgrep -f wingspy_main.py >/dev/null; then systemctl restart wingspy-readsb; else systemctl stop wingspy-readsb; fi
# the WingSpy app can set the receiver location: wingspy-link writes it to a file, this root unit applies it
install -m 755 "$SRC/wingspy-apply-location" /usr/local/sbin/wingspy-apply-location
cat > /etc/systemd/system/wingspy-location.service <<LOCEOF
[Unit]
Description=Apply the receiver location sent from the WingSpy app

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/wingspy-apply-location
LOCEOF
cat > /etc/systemd/system/wingspy-location.path <<LOCEOF
[Unit]
Description=Watch for a receiver location sent from the WingSpy app

[Path]
PathChanged=/var/lib/wingspy-link/location.json

[Install]
WantedBy=multi-user.target
LOCEOF
# auto-update: once a night, the newest GitHub release (wingspy-update --check to see, --rollback to go back)
install -m 755 "$SRC/wingspy-update" /usr/local/sbin/wingspy-update
install -d -m 755 /etc/wingspy
[ -f /etc/wingspy/update.conf ] || cat > /etc/wingspy/update.conf <<UPDEOF
# WingSpy auto-update (sudo wingspy-update --check). enabled = no turns it off.
repo = donaldvail-maker/WingSpy
enabled = yes
UPDEOF
cat > /etc/systemd/system/wingspy-update.service <<UPDEOF
[Unit]
Description=Install the newest WingSpy release from GitHub
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/wingspy-update
Nice=10
UPDEOF
cat > /etc/systemd/system/wingspy-update.timer <<UPDEOF
[Unit]
Description=Check for a WingSpy update once a night

[Timer]
OnCalendar=*-*-* 03:30
RandomizedDelaySec=45min
Persistent=true

[Install]
WantedBy=timers.target
UPDEOF
systemctl daemon-reload
systemctl enable --now wingspy-location.path
systemctl enable --now wingspy-update.timer
systemctl enable wingspy-link
systemctl restart wingspy-link
sleep 3
systemctl --no-pager --lines=5 status wingspy-readsb || true   # inactive unless WingSpy is open
echo
echo "ADS-B decoder installed on dongle $SERIAL, screen app in $APP (pick WingSpy in the launcher menu)."
echo "Check the decoder with: wingspy-status"
echo "If it can't open the dongle, reboot once so the kernel TV drivers stay away."
