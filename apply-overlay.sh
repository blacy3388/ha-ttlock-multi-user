#!/bin/sh
# Re-apply the multi-user overlay onto a fresh upstream checkout.
# Usage: ./apply-overlay.sh /path/to/ha-ttlock-ble-checkout
set -eu
TARGET="${1:?usage: apply-overlay.sh <upstream-checkout>}"
HERE="$(cd "$(dirname "$0")" && pwd)"
cp -r "$HERE/overlay/custom_components/ttlock_ble/." "$TARGET/custom_components/ttlock_ble/"
mkdir -p "$TARGET/www"
cp "$HERE/overlay/www/ttlock-user-manager-card.js" "$TARGET/www/"
echo "Overlay applied. Now: bump manifest version, run tests, review diff vs upstream."
