#!/usr/bin/env sh

python --version

tmp=$(mktemp)
mkdir -p "$HOME/.local/share/Steam/compatibilitytools.d"
mkdir -p "$HOME/Games/umu/umu-config"
curl -LJO "https://github.com/Open-Wine-Components/umu-proton/releases/download/UMU-Proton-9.0-3.2/UMU-Proton-9.0-3.2.tar.gz"
tar xaf UMU-Proton-9.0-3.2.tar.gz
mv UMU-Proton-9.0-3.2 "$HOME/.local/share/Steam/compatibilitytools.d"

# Its own prefix, made by this Proton: a prefix from earlier steps belongs to
# a newer Proton (Proton 9 can't downgrade it) whose files, linked from the
# prefix's system32, are deleted by then. The exe is this Proton's own
# 64-bit wineboot.exe, so it exists before the prefix does.
echo "[umu]
proton = '~/.local/share/Steam/compatibilitytools.d/UMU-Proton-9.0-3.2'
game_id = 'umu-1141086411'
prefix = '~/Games/umu/umu-config'
exe = '~/.local/share/Steam/compatibilitytools.d/UMU-Proton-9.0-3.2/files/lib64/wine/x86_64-windows/wineboot.exe'
launch_args = ['-u']
store = 'gog'
" >> "$tmp"


RUNTIMEPATH=steamrt3 UMU_LOG=debug GAMEID=umu-1141086411 STORE=gog "$PWD/.venv/bin/python" "$HOME/.local/bin/umu-run" --config "$tmp" 2> /tmp/umu-log.txt
status=$?
if [ "$status" -ne 0 ] || ! grep -E "INFO: Non-steam game Silent Hill 4: The Room \(umu-1141086411\)" /tmp/umu-log.txt; then
    echo "umu-run exited with $status; its log:"
    cat /tmp/umu-log.txt
    exit 1
fi
# Run the 'game' using UMU-Proton9.0-3.2 and ensure the protonfixes module finds its fix in umu-database.csv
