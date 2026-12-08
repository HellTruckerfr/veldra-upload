# -*- mode: python ; coding: utf-8 -*-
"""
Construction de l'exécutable autonome (PyInstaller), Windows et Linux.

    pyinstaller --noconfirm packaging/veldra-upload.spec

Qt WebEngine (le navigateur intégré) est lourd. PySide6 embarque par défaut
tout l'écosystème QML (Quick 3D, graphiques, contrôles…) dont Veldra Upload
ne se sert pas : on ne garde que les bibliothèques dont WebEngine dépend
réellement, et les langues français et anglais de Chromium.
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - fourni par PyInstaller

webview2 = ROOT / "build" / "webview2"
webview2_files = [(str(path), "webview2") for path in webview2.iterdir()] if sys.platform == "win32" and webview2.is_dir() else []

# Dépendances crypto de paramiko : leurs extensions natives (.pyd) doivent être
# embarquées comme BINAIRES (pas dans le PYZ), sinon « DLL load failed » au
# lancement de l'exe. collect_all embarque aussi les DLL externes (bcryptprimitives…).
from PyInstaller.utils.hooks import collect_all
crypto_datas, crypto_binaries, crypto_hidden = [], [], []
for pkg in ("paramiko", "cryptography", "bcrypt", "nacl"):
    d, b, h = collect_all(pkg)
    crypto_datas += d
    crypto_binaries += b
    crypto_hidden += h
# DLL système requise par _rust.pyd/_bcrypt.pyd : PyInstaller ne la détecte pas
# toujours -> on l'ajoute explicitement sous Windows.
if sys.platform == "win32":
    sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "bcryptprimitives.dll"
    if sys32.is_file():
        crypto_binaries.append((str(sys32), "."))
# python3t.dll : nom sous lequel _rust.pyd (cryptography) importe l'ABI Python.
# En dev, Windows résout cet alias tout seul ; dans l'exe gelé il faut le fournir.
# Sur un Python standard (non free-threaded), python3t.dll = python3.dll : on
# embarque donc python3.dll une seconde fois sous le nom attendu.
if sys.platform == "win32":
    import sysconfig
    bindir = Path(sysconfig.get_config_var("BINDIR") or sys.prefix)
    py3 = bindir / "python3.dll"
    if py3.is_file():
        # PyInstaller déduplique par nom de fichier : un 2e tuple (src, '.') avec le
        # même basename est ignoré. On copie donc python3.dll sous python3t.dll dans
        # un temp et on embarque CETTE copie (basename différent = entrée différente).
        import shutil
        alias_dir = ROOT / "build" / "py-alias"
        alias_dir.mkdir(parents=True, exist_ok=True)
        alias = alias_dir / "python3t.dll"
        shutil.copyfile(py3, alias)
        crypto_binaries.append((str(alias), "."))

a = Analysis(  # noqa: F821
    [str(ROOT / "veldra_upload.py")],
    pathex=[str(ROOT)],
    # Outils Node de préparation (envoi aux clients BitTorrent, NFO FFmpeg) :
    # lancés avec le Node.js du système, embarqués avec leurs dépendances.
    datas=[(str(ROOT / "veldra_ui"), "veldra_ui"), (str(ROOT / "preparation"), "preparation")] + webview2_files + crypto_datas,
    binaries=crypto_binaries,
    hiddenimports=[
        "veldra_upload_gui", "veldra_update", "veldra_desktop", "veldra_system", "veldra_applogin",
        "veldra_sftp", "veldra_sftp_gui", "veldra_rutorrent", "veldra_profiles", "veldra_outils", "fusion_engine",
        # Importés seulement à l'ouverture de la fenêtre de renommage.
        "veldra_rename", "veldra_tmdb",
        # Nouveau module local : fiches de présentation depuis le .nfo embarqué.
        "veldra_meta",
        # SFTP et toutes ses dépendances cryptographiques
        "paramiko", "paramiko.transport", "paramiko.client", "paramiko.sftp_client",
        "cryptography", "cryptography.hazmat", "cryptography.hazmat.backends", "cryptography.hazmat.backends.openssl",
        "cryptography.hazmat.primitives", "cryptography.hazmat.bindings", "cryptography.hazmat.bindings._rust",
        "bcrypt", "bcrypt._bcrypt", "nacl", "nacl._sodium",
    ] + crypto_hidden,
    excludes=[
        "PySide6.QtQuick3D", "PySide6.Qt3DCore", "PySide6.QtCharts", "PySide6.QtGraphs",
        "PySide6.QtMultimedia", "PySide6.QtPdf", "PySide6.QtSql", "PySide6.QtTest",
        "PySide6.QtDesigner", "PySide6.QtBluetooth", "PySide6.QtSerialPort",
    ],
    noarchive=False,
)

# Bibliothèques Qt nécessaires à WebEngine (ldd de libQt6WebEngineCore /
# WebEngineWidgets) et à l'interface. Toute autre bibliothèque Qt est écartée.
KEEP_QT = {
    "Core", "Gui", "Widgets", "Network", "DBus", "OpenGL", "OpenGLWidgets", "Positioning", "PrintSupport",
    "Qml", "QmlMeta", "QmlModels", "QmlWorkerScript", "Quick", "QuickWidgets", "WebChannel",
    "WebEngineCore", "WebEngineWidgets", "XcbQpa", "WaylandClient", "EglFSDeviceIntegration", "Svg",
}
QT_LIB = re.compile(r"(?:lib)?Qt6([A-Za-z0-9]+)(?:\.so|\.dll|d?\.dll)", re.I)


def keep(entry) -> bool:
    name = entry[0].replace("\\", "/")
    if "/qml/" in name or name.startswith("PySide6/qml/") or "/Qt/qml/" in name:
        return False
    if "qtwebengine_locales/" in name:
        return Path(name).name in ("fr.pak", "en-US.pak")
    if "/translations/" in name:
        return Path(name).name.startswith(("qtbase_fr", "qtwebengine_fr"))
    if "platformthemes/" in name and "gtk3" in name:
        return False  # entraînerait GTK 3 et ses dépendances
    if Path(name).name.startswith(("libgtk-3", "libgdk-3")):
        return False  # tiré par ce même greffon GTK
    if not sys.platform.startswith("win") and Path(name).name.startswith(
        ("libstdc++.so", "libgcc_s.so", "libgbm.so", "libdrm.so")
    ):
        # Toujours présentes sur le système, et liées à ses pilotes graphiques.
        # Embarquer celles de la machine de construction (Ubuntu 22.04) casse
        # un système plus récent : libstdc++ empêche les pilotes OpenGL de se
        # charger (« Could not initialize GLX ») ; libgbm/libdrm empêchent le
        # partage d'images entre Chromium et Qt (fenêtre toute noire).
        return False
    if name.endswith("qtwebengine_devtools_resources.pak"):
        return False  # outils de développement de Chromium, jamais ouverts
    match = QT_LIB.search(Path(name).name)
    if match and ("/lib/" in name or name.startswith("PySide6/") ) and "plugins" not in name:
        return match.group(1) in KEEP_QT
    return True


a.binaries = [b for b in a.binaries if keep(b)]
a.datas = [d for d in a.datas if keep(d)]

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="veldra-upload",
    icon=str(ROOT / "veldra_ui" / "icone.ico") if sys.platform.startswith("win") else None,
    console=False if sys.platform.startswith("win") else True,
    upx=False,
    strip=not sys.platform.startswith("win"),
    runtime_tmpdir=None,
)
