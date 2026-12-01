#!/bin/sh
set -eu

if command -v chromium >/dev/null 2>&1; then
    browser=chromium
else
    browser=chromium-browser
fi

url=http://127.0.0.1:5000
until curl --noproxy '*' --fail --silent --max-time 2 "$url/api/health" >/dev/null; do
    sleep 1
done

# Desktop autologin leaves the keyring locked. The local kiosk uses no saved credentials.
exec "$browser" --kiosk --incognito --password-store=basic \
    --no-first-run --no-default-browser-check --noerrdialogs \
    --user-data-dir="${XDG_DATA_HOME:-$HOME/.local/share}/fairway-fusion/chromium" "$url/live"
