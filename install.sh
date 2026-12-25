#!/bin/sh
# Reel Recreate by IGR!S, for Mac. Installs everything it needs for this user only, then opens the app.
# In the downloaded folder run:  sh install.sh
main() {
    set -e
    source_url="https://github.com/Igris6-9/Reel-Recreate/archive/refs/heads/main.zip"
    here="$(cd "$(dirname "$0")" 2>/dev/null && pwd)"
    case "$0" in *install.sh) [ -f "$here/pyproject.toml" ] && source_url="$here" ;; esac
    source_url="${REEL_RECREATE_SOURCE:-$source_url}"
    export PATH="$HOME/.local/bin:$PATH"
    if ! command -v uv >/dev/null 2>&1; then
        echo "Getting the installer (uv)..."
        curl -LsSf https://astral.sh/uv/install.sh | sh
    fi
    echo "Installing Reel Recreate..."
    uv tool install --force --upgrade --reinstall-package reel-recreate --refresh-package reel-recreate --python 3.13 "$source_url"
    [ -n "$UV_NO_MODIFY_PATH" ] || uv tool update-shell || true
    app="$(uv tool dir --bin)/reel-recreate"
    "$app" setup
    printf '\nInstalled. Next time, open a new terminal and type: reel-recreate\n\n'
    if [ -z "$REEL_RECREATE_NO_START" ]; then "$app"; fi
}
main
