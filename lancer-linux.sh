#!/usr/bin/env sh
# Lance Veldra Upload (interface bureau, ou fenêtre classique sans PySide6).
cd "$(dirname "$0")" || exit 1
exec python3 veldra_upload.py --gui "$@"
