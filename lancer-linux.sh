#!/usr/bin/env sh
# Lance l'interface de prévisualisation hors-ligne.
cd "$(dirname "$0")" || exit 1
exec python3 veldra_upload_gui.py "$@"
