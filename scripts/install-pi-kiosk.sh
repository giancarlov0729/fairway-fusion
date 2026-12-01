#!/bin/sh
set -eu

if [ "$(id -u)" -ne 0 ] || [ -z "${SUDO_USER:-}" ] || [ "$SUDO_USER" = root ]; then
    echo 'Run sudo sh scripts/install-pi-kiosk.sh from the Pi desktop account.' >&2
    exit 1
fi

app_dir=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd -P)
account=$SUDO_USER
account_home=$(getent passwd "$account" | cut -d: -f6)
bench_python=${FAIRWAY_BENCH_PYTHON:-"$app_dir/.venv-bench/bin/python"}

if ! command -v curl >/dev/null ||
   ! { command -v chromium >/dev/null || command -v chromium-browser >/dev/null; }; then
    echo 'Install Chromium and curl in Raspberry Pi OS Desktop before running this installer.' >&2
    exit 1
fi
runuser -u "$account" -- "$bench_python" -c 'import cv2, flask, picamera2, serial'

write_setting() {
    value=$(printf '%s' "$2" | sed 's/[\\"]/\\&/g')
    printf '%s="%s"\n' "$1" "$value"
}

install -d -m 0755 /etc/fairway-fusion
{
    write_setting FAIRWAY_START_LIVE "$app_dir/start-live.sh"
    write_setting FAIRWAY_BENCH_PYTHON "$bench_python"
    write_setting FAIRWAY_DB "${FAIRWAY_DB:-}"
    write_setting FAIRWAY_PICO_PORT "${FAIRWAY_PICO_PORT:-}"
    write_setting FAIRWAY_STEREO_PROFILE "${FAIRWAY_STEREO_PROFILE:-}"
    write_setting FAIRWAY_BALL_TYPE "${FAIRWAY_BALL_TYPE:-golf}"
} > "/etc/fairway-fusion/$account.env"

install -m 0644 "$app_dir/deploy/fairway-fusion@.service" /etc/systemd/system/
install -m 0755 "$app_dir/scripts/pi-kiosk-browser.sh" /usr/local/bin/fairway-fusion-kiosk
runuser -u "$account" -- install -d "$account_home/.config/autostart"
runuser -u "$account" -- install -m 0644 "$app_dir/deploy/fairway-fusion-kiosk.desktop" \
    "$account_home/.config/autostart/"

systemctl daemon-reload
systemctl enable "fairway-fusion@$account.service"
systemctl restart "fairway-fusion@$account.service"
printf '%s\n' 'Fairway Fusion starts on boot. Chromium opens Live Capture at the next desktop login.'
