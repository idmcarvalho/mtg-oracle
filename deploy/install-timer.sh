#!/usr/bin/env sh
# Installs and starts the daily collection as a systemd user timer.
# Remove with: systemctl --user disable --now mtg-oracle-daily.timer
set -eu

repo=$(cd "$(dirname "$0")/.." && pwd)
dest="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$dest"

for unit in mtg-oracle-daily.service mtg-oracle-daily.timer; do
    sed "s|@REPO@|$repo|g" "$repo/deploy/systemd/$unit" > "$dest/$unit"
done

systemctl --user daemon-reload
systemctl --user enable --now mtg-oracle-daily.timer
systemctl --user list-timers mtg-oracle-daily.timer --no-pager
