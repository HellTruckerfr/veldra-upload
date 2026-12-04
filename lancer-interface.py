"""Lance l’interface unifiée depuis les sources (Linux/Windows)."""
import os
import re
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

root = Path(__file__).resolve().parent
node = shutil.which('node')
if not node:
    raise SystemExit('Installez Node.js 22 ou supérieur.')
env = {**os.environ, 'VELDRA_FUSION_PYTHON': sys.executable,
       'VELDRA_PROFILE_DIRECTORY': str(Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'VeldraUploadFusion' / 'Profiles')}
process = subprocess.Popen([node, str(root/'preparation'/'app.mjs'), '--no-open'], env=env, stdout=subprocess.PIPE, text=True)
try:
    address = process.stdout.readline().strip()
    if not re.fullmatch(r'http://127\.0\.0\.1:\d+/#[-a-f0-9]+', address):
        raise SystemExit('Le service local n’a pas démarré.')
    webbrowser.open(address)
    process.wait()
except KeyboardInterrupt:
    pass
finally:
    if process.poll() is None:
        process.terminate(); process.wait()
