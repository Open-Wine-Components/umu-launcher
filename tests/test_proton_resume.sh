#!/usr/bin/env sh

tmp=$(mktemp)
# The x86_64 archive: releases also carry aarch64 builds, so its position varies
asset=$(curl -L "https://api.github.com/repos/Open-Wine-Components/umu-proton/releases/latest" | jq -c '[.assets[] | select(.name | endswith("-x86_64.tar.gz"))][0]')
name=$(echo "$asset" | jq -r .name)
url=$(echo "$asset" | jq -r .browser_download_url)
# Request the first 100MB of the latest UMU-Proton release
curl -LJO --range 0-104857599 "$url"
# Move the incomplete file to our cache to be picked up
# Note: Must include the *.parts extension
mkdir -p "$HOME"/.cache/umu
mv "$name" "$HOME"/.cache/umu/"$name".parts
UMU_LOG=debug GAMEID=umu-0 "$HOME/.local/bin/umu-run" wineboot -u 2> "$tmp"
grep "resuming" "$tmp" && grep "exited with wait status" "$tmp"
