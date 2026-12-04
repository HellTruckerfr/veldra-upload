#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Interface graphique de Veldra Upload.

Sans connexion, la fenêtre est **hors-ligne** : elle lit les .torrent sur le
disque et montre ce qui serait publié, sans aucune requête réseau.

Une fois l'utilisateur identifié (adresse du site + jeton personnel avec la
portée « upload »), elle lit les catégories et attributs du site et peut
publier les fichiers analysés. Chaque publication demande une confirmation
explicite. Le jeton reste en mémoire : il n'est ni affiché, ni journalisé, ni
écrit sur disque.

Compatible Windows et Linux : Tkinter est fourni avec Python (sous Linux,
installer `python3-tk` si nécessaire).
"""

from __future__ import annotations

import csv
import base64
import hashlib
import json
import os
import posixpath
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Optional

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# Permet de lancer le fichier depuis n'importe quel dossier (double-clic,
# raccourci Windows, etc.) sans dépendre du répertoire courant.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import veldra_profiles as profiles
import veldra_upload as core  # noqa: E402
import veldra_update as updater  # noqa: E402
import veldra_sftp_gui as sftp_gui  # noqa: E402
import veldra_rutorrent as rutorrent

APP_TITLE = "Veldra Upload"
BANNER_OFFLINE = (
    "NON CONNECTÉ  ·  simulation uniquement  ·  rien n'est envoyé  ·  identifiez-vous pour publier"
)


class UploadPreviewApp:
    def __init__(
        self,
        root: tk.Tk,
        initial_dir: Optional[Path],
        visibility: Optional[str] = None,
    ) -> None:
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1180x840")
        self.root.minsize(900, 760)

        self.config = self._load_gui_config()
        if visibility:
            try:
                self.config.visibility = core.normalize_visibility(visibility)
            except ValueError:
                pass
        self.queue: "queue.Queue[tuple]" = queue.Queue()
        self.rows: list[core.PreviewItem] = []
        self.media_only: list[tuple[str, int]] = []
        self.item_by_iid: dict[str, core.PreviewItem] = {}
        self.folder: Optional[Path] = None
        self.scanning = False
        self._pending_rows: list[core.PreviewItem] = []

        self.categories = core.OFFLINE_CATEGORY_IDS
        self.catalog = core.Catalog.offline_catalog()
        self.connected = False
        self.username = ""
        self.upload_blocked: Optional[str] = None
        self.account = None
        self.publishing = False
        self.client_sending = False
        self.client_profile = profiles.load("client")
        self.saved_account = profiles.load("account")
        self.auto_connect = profiles.load("startup")
        self.saved_preferences = profiles.load("scan-preferences")
        self.stop_requested = threading.Event()
        self.scan_cancel = threading.Event()
        self.close_after_scan = False
        self.iid_by_item: dict[int, str] = {}
        self.seeding = core.seed.SeedSettings()
        self.seed_scan_signature = None
        self.scan_overrides = {}
        self.scan_category = None
        self.scan_config = self.config
        self.scan_pack_kind = None
        self.sftp_session = None
        self.sftp_last_folder = ""
        self.sftp_stage = None
        self.sftp_scan = False
        self.base_dir = self._base_dir()
        self.state_path = self.base_dir / "state-offline.json"

        self.dark_theme = profiles.load("appearance").get("theme", "dark") != "classic"
        self._build_style()
        self._build_menu()
        self._build_widgets()
        self._apply_theme()
        self.root.bind_all("<Map>", self._theme_mapped, add="+")
        for variable in (self.folder_var, self.data_var, self.seed_var, self.csv_var, self.category_var, self.pack_kind_var):
            variable.trace_add("write", self._invalidate_scan)
        self.root.bind_all("<Button-3>", self._edit_context_menu, add="+")
        self.root.protocol("WM_DELETE_WINDOW", self.close_app)

        default_folder = (
            str(initial_dir)
            if initial_dir and Path(initial_dir).is_dir()
            else os.environ.get("VELDRA_UPLOAD_DIR", "") or self.saved_preferences.get("torrents", "")
        )
        self.folder_var.set(default_folder)

        self.root.after(100, self._pump)
        self.root.after(200, self._connect_at_startup)
        self.updating = False
        if self.config.check_updates:
            self.root.after(1500, lambda: self.check_update(manual=False))

    # ------------------------------------------------------------------ UI

    def _build_style(self) -> None:
        style = ttk.Style(self.root)
        self.classic_theme = "clam" if "clam" in style.theme_names() else style.theme_use()
        style.theme_use(self.classic_theme)
        font = ("Segoe UI" if sys.platform == "win32" else "DejaVu Sans", 10)
        style.configure(".", font=font)
        style.configure("Title.TLabel", font=(font[0], 17, "bold"))
        style.configure("Detail.TLabel", font=(font[0], 10, "bold"))
        style.configure("Banner.TLabel", background="#23324a", foreground="#eaf2ff", padding=10)
        style.configure("Live.TLabel", background="#7a2e0e", foreground="#fff4ed", padding=10)
        style.configure("Primary.TButton", font=(font[0], 10, "bold"))
        style.configure("Danger.TButton", font=font)
        style.configure("Treeview", rowheight=24)
        style.configure("Treeview.Heading", font=(font[0], 10, "bold"))
        # Independent theme derived from ttk: no new UI runtime, no changes
        # to publication, connections, SFTP, data model or saved credentials.
        if "veldra-night" not in style.theme_names():
            bg, panel, raised, line = "#0b111e", "#121c2c", "#1c2a40", "#30415a"
            text, muted, accent = "#e8eef8", "#a7b5c9", "#4f7cff"
            settings = {
                ".": {"configure": {"font": font, "background": bg, "foreground": text,
                                      "bordercolor": line, "lightcolor": line, "darkcolor": line,
                                      "troughcolor": panel, "selectbackground": accent,
                                      "selectforeground": "#ffffff", "focuscolor": accent}},
                "TFrame": {"configure": {"background": bg}},
                "TLabel": {"configure": {"background": bg, "foreground": text}},
                "TLabelframe": {"configure": {"background": bg, "bordercolor": line, "relief": "solid"}},
                "TLabelframe.Label": {"configure": {"background": bg, "foreground": "#b9c9e1", "font": (font[0], 10, "bold")}},
                "Title.TLabel": {"configure": {"foreground": "#f2f6ff", "font": (font[0], 17, "bold")}},
                "Detail.TLabel": {"configure": {"foreground": "#b8d4ff", "font": (font[0], 10, "bold")}},
                "Banner.TLabel": {"configure": {"background": panel, "foreground": muted, "padding": 7}},
                "Live.TLabel": {"configure": {"background": "#123831", "foreground": "#a4f2d8", "padding": 7}},
                "TEntry": {"configure": {"fieldbackground": panel, "foreground": text, "insertcolor": text, "padding": 3},
                           "map": {"fieldbackground": [("disabled", bg), ("readonly", panel)], "foreground": [("disabled", muted)]}},
                "TCombobox": {"configure": {"fieldbackground": panel, "background": raised, "foreground": text, "arrowcolor": text, "padding": 3},
                              "map": {"fieldbackground": [("readonly", panel), ("disabled", bg)], "foreground": [("disabled", muted)], "background": [("active", line)]}},
                "TSpinbox": {"configure": {"fieldbackground": panel, "background": raised, "foreground": text, "arrowcolor": text, "padding": 2}},
                "TCheckbutton": {"configure": {"background": bg, "foreground": text, "indicatorbackground": panel, "indicatorforeground": "#a4f2d8"},
                                 "map": {"background": [("active", bg)], "foreground": [("disabled", muted)], "indicatorbackground": [("selected", accent)]}},
                "TButton": {"configure": {"background": raised, "foreground": text, "bordercolor": line, "padding": (8, 3)},
                            "map": {"background": [("disabled", panel), ("pressed", line), ("active", "#293b55")], "foreground": [("disabled", "#718198")]}},
                "Primary.TButton": {"configure": {"background": "#315fcb", "foreground": "#ffffff", "bordercolor": "#507bdf", "font": (font[0], 10, "bold")},
                                    "map": {"background": [("disabled", panel), ("pressed", "#25499d"), ("active", accent)], "foreground": [("disabled", "#718198")]}},
                "Danger.TButton": {"configure": {"background": "#682b37", "foreground": "#ffe3e6"},
                                   "map": {"background": [("disabled", panel), ("active", "#96394b")], "foreground": [("disabled", "#718198")]}},
                "TMenubutton": {"configure": {"background": raised, "foreground": text, "arrowcolor": text, "padding": (7, 3)},
                                "map": {"background": [("active", line)]}},
                "Treeview": {"configure": {"background": panel, "fieldbackground": panel, "foreground": text, "rowheight": 26, "bordercolor": line},
                             "map": {"background": [("selected", "#254c88")], "foreground": [("selected", "#ffffff")]}},
                "Treeview.Heading": {"configure": {"background": raised, "foreground": "#c9d9ef", "font": (font[0], 10, "bold"), "padding": 4},
                                     "map": {"background": [("active", line)]}},
                "TScrollbar": {"configure": {"background": raised, "troughcolor": panel, "arrowcolor": muted, "bordercolor": panel},
                               "map": {"background": [("active", line)]}},
                "Horizontal.TProgressbar": {"configure": {"background": "#00baa5", "troughcolor": panel, "bordercolor": line, "lightcolor": "#00baa5", "darkcolor": "#00baa5"}},
                "TPanedwindow": {"configure": {"background": line}},
            }
            style.theme_create("veldra-night", parent=self.classic_theme, settings=settings)
        style.theme_use("veldra-night" if self.dark_theme else self.classic_theme)

    def _theme_widget(self, widget) -> None:
        """Classic Tk text/list controls are not covered by ttk themes."""
        dark = self.dark_theme
        bg = "#121c2c" if dark else "#ffffff"
        fg = "#e8eef8" if dark else "#202020"
        try:
            if isinstance(widget, (tk.Text, tk.Listbox, tk.Entry)):
                widget.configure(background=bg, foreground=fg, selectbackground="#254c88" if dark else "#4a6984",
                                 selectforeground="#ffffff", highlightbackground="#30415a" if dark else "#b0b0b0",
                                 highlightcolor="#4f7cff" if dark else "#4a6984")
                if isinstance(widget, (tk.Text, tk.Entry)):
                    widget.configure(insertbackground=fg)
            elif isinstance(widget, (tk.Tk, tk.Toplevel)):
                widget.configure(background="#0b111e" if dark else "#d9d9d9")
            elif isinstance(widget, tk.Menu):
                widget.configure(background=bg, foreground=fg, activebackground="#254c88" if dark else "#4a6984",
                                 activeforeground="#ffffff")
        except tk.TclError:
            pass

    def _theme_mapped(self, event):
        self._theme_widget(event.widget)

    def _apply_theme(self):
        style = ttk.Style(self.root)
        style.theme_use("veldra-night" if self.dark_theme else self.classic_theme)
        dark = self.dark_theme
        self.root.option_add("*TCombobox*Listbox.background", "#121c2c" if dark else "#ffffff")
        self.root.option_add("*TCombobox*Listbox.foreground", "#e8eef8" if dark else "#202020")
        self.root.option_add("*TCombobox*Listbox.selectBackground", "#254c88")
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        def visit(widget):
            self._theme_widget(widget)
            for child in widget.winfo_children():
                visit(child)
        visit(self.root)
        if hasattr(self, "tree"):
            tags = {
                "error": ("#ff9aa6", "#121c2c"), "invalid": ("#ffb5bf", "#361f2a"),
                "public": ("#9ec4ff", "#121c2c"), "sent": ("#a4f2d8", "#12352d"),
                "failed": ("#ffb5bf", "#361f2a"),
            } if dark else {
                "error": ("#b42318", "#ffffff"), "invalid": ("#b42318", "#fee4e2"),
                "public": ("#1d4ed8", "#ffffff"), "sent": ("#067647", "#ecfdf3"),
                "failed": ("#b42318", "#fef3f2"),
            }
            for tag, (fg, bg) in tags.items():
                self.tree.tag_configure(tag, foreground=fg, background=bg)
        if hasattr(self, "theme_button"):
            self.theme_button.configure(text="Thème clair" if dark else "Thème sombre")

    def toggle_theme(self):
        self.dark_theme = not self.dark_theme
        self._apply_theme()
        if profiles.profile_path("appearance") is not None:
            self._save_profile("appearance", {"theme": "dark" if self.dark_theme else "classic"})

    def _build_menu(self) -> None:
        menubar = tk.Menu(self.root)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Voir la fiche et les captures sur Veldra…", command=self.open_published_torrent)
        file_menu.add_command(label="Choisir un dossier…", accelerator="Ctrl+O", command=self.choose_folder)
        file_menu.add_command(label="Analyser", accelerator="F5", command=self.start_scan)
        file_menu.add_command(label="Publier…", command=self.start_publish)
        file_menu.add_command(label="Exporter le CSV…", accelerator="Ctrl+S", command=self.export_csv)
        file_menu.add_separator()
        file_menu.add_command(label="Quitter", accelerator="Ctrl+Q", command=self.close_app)
        menubar.add_cascade(label="Fichier", menu=file_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="Mode d'emploi", command=self.show_help)
        help_menu.add_command(label="Rechercher une mise à jour…", command=lambda: self.check_update(manual=True))
        help_menu.add_command(label="À propos", command=self.show_about)
        menubar.add_cascade(label="Aide", menu=help_menu)
        view_menu = tk.Menu(menubar, tearoff=0)
        view_menu.add_command(label="Basculer thème sombre / clair", command=self.toggle_theme)
        menubar.add_cascade(label="Affichage", menu=view_menu)

        self.root.config(menu=menubar)

        self.root.bind("<Control-o>", lambda _e: self.choose_folder())
        self.root.bind("<F5>", lambda _e: self.start_scan())
        self.root.bind("<Control-s>", lambda _e: self.export_csv())
        self.root.bind("<Control-q>", lambda _e: self.close_app())

    def _edit_context_menu(self, event: tk.Event) -> Optional[str]:
        widget = event.widget
        entry = isinstance(widget, (tk.Entry, ttk.Entry, ttk.Combobox, ttk.Spinbox, tk.Spinbox))
        if not entry and not isinstance(widget, tk.Text):
            return None
        options = widget.keys()
        state = str(widget.cget("state")) if "state" in options else "normal"
        masked = "show" in options and bool(widget.cget("show"))
        writable = state not in {"disabled", "readonly"}
        selected = bool(widget.tag_ranges("sel")) if isinstance(widget, tk.Text) else widget.selection_present()
        menu = tk.Menu(widget, tearoff=False)
        for label, action, enabled in (
            ("Couper", "<<Cut>>", writable and selected and not masked),
            ("Copier", "<<Copy>>", selected and not masked),
            ("Coller", "<<Paste>>", writable),
        ):
            menu.add_command(label=label, state="normal" if enabled else "disabled",
                             command=lambda action=action: widget.event_generate(action))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        menu.bind("<Unmap>", lambda _event: menu.after_idle(menu.destroy))
        return "break"

    def _build_widgets(self) -> None:
        outer = ttk.Frame(self.root, padding=(14, 10, 14, 10))
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x")
        self.theme_button = ttk.Button(header, text="Thème clair", command=self.toggle_theme)
        self.theme_button.pack(side="right", anchor="n")
        ttk.Button(header, text="Journal…", command=self.show_journal).pack(side="right", anchor="n", padx=6)
        ttk.Label(header, text=f"Veldra Upload  ·  {core.__version__}  ·  Outils avancés", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Publication en masse de fichiers .torrent sur Veldra.",
        ).pack(anchor="w", pady=(2, 4))

        self.banner_var = tk.StringVar(value=BANNER_OFFLINE)
        self.banner = ttk.Label(outer, textvariable=self.banner_var, style="Banner.TLabel", anchor="center")
        self.banner.pack(fill="x", pady=(0, 5))
        self.status_var = tk.StringVar(value="Prêt. Choisissez un dossier puis lancez l'analyse.")
        ttk.Label(outer, textvariable=self.status_var, anchor="w").pack(fill="x")
        self.scan_progress = ttk.Progressbar(outer, maximum=100)
        self.scan_progress.pack(fill="x", pady=(3, 8))

        settings_bar = ttk.Frame(outer)
        settings_bar.pack(fill="x", pady=(0, 4))
        settings_panel = ttk.Frame(outer)

        def toggle_settings():
            if settings_panel.winfo_manager():
                settings_panel.pack_forget()
                settings_button.configure(text="Afficher les réglages")
            else:
                settings_panel.pack(fill="x", after=settings_bar)
                settings_button.configure(text="Masquer les réglages")

        settings_button = ttk.Button(settings_bar, text="Afficher les réglages", command=toggle_settings)
        settings_button.pack(side="left")
        if not self.saved_account and not self.config.token:
            toggle_settings()

        # Identification : adresse du site et jeton personnel (masqué).
        account = ttk.Labelframe(settings_panel, text="Compte Veldra", padding=(8, 4))
        account.pack(fill="x", pady=(0, 4))
        ttk.Label(account, text="Site :").pack(side="left")
        self.site_var = tk.StringVar(value=self.saved_account.get("site") or self.config.base_url)
        self.site_entry = ttk.Entry(account, textvariable=self.site_var, width=28)
        self.site_entry.pack(side="left", padx=(6, 14))
        ttk.Label(account, text="Jeton API :").pack(side="left")
        # Prérempli depuis VELDRA_API_TOKEN ou config.json, toujours masqué.
        self.token_var = tk.StringVar(value=self.saved_account.get("token") or self.config.token)
        self.token_remember = tk.BooleanVar(value=bool(self.saved_account))
        self.site_var.trace_add("write", self._clear_token_on_site_change)
        self.token_entry = ttk.Entry(account, textvariable=self.token_var, show="•", width=34)
        self.token_entry.pack(side="left", padx=(6, 10))
        self.connect_button = ttk.Button(
            account, text="Se connecter", style="Primary.TButton", command=self.toggle_connection
        )
        self.connect_button.pack(side="left")
        ttk.Checkbutton(account, text="Mémoriser le jeton", variable=self.token_remember,
                        command=self._remember_account_changed).pack(side="left", padx=6)
        self.account_var = tk.StringVar(
            value="Jeton : Réglages → Accès et API, portée « Publier des torrents »."
        )
        ttk.Label(account, textvariable=self.account_var).pack(side="left", padx=(12, 0))
        self.token_entry.bind("<Return>", lambda _e: self.toggle_connection())

        # Dossier.
        folder_row = ttk.Frame(outer)
        folder_row.pack(fill="x", pady=(0, 4))
        ttk.Label(folder_row, text="Torrents (.torrent) :", width=20).pack(side="left")
        self.folder_var = tk.StringVar()
        self.folder_entry = ttk.Entry(folder_row, textvariable=self.folder_var)
        self.folder_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(folder_row, text="Parcourir…", command=self.choose_folder).pack(side="left")
        self.sftp_torrents_button = ttk.Button(folder_row, text="Seedbox…", command=lambda: self.choose_sftp(self.folder_var))
        self.sftp_torrents_button.pack(side="left", padx=(5, 0))

        # Données téléchargées : vérification du seed avant l'envoi.
        data_row = ttk.Frame(outer)
        data_row.pack(fill="x", pady=(0, 4))
        ttk.Label(data_row, text="Données à seeder :", width=20).pack(side="left")
        self.data_var = tk.StringVar(value=self.saved_preferences.get("data", self.config.data_dir or ""))
        ttk.Entry(data_row, textvariable=self.data_var).pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(data_row, text="Choisir…", command=self.choose_data_dir).pack(side="left")
        self.sftp_data_button = ttk.Button(data_row, text="Seedbox…", command=lambda: self.choose_sftp(self.data_var))
        self.sftp_data_button.pack(side="left", padx=(5, 0))
        ttk.Label(data_row, text="Vérif. seed :").pack(side="left", padx=(10, 4))
        self.seed_labels = {
            "Rapide (échantillon)": "rapide",
            "Complète (toutes les pièces)": "complet",
            "Tailles seulement": "fichiers",
            "Aucune": "off",
        }
        default_seed = next(
            (label for label, mode in self.seed_labels.items() if mode == self.saved_preferences.get("seed", self.config.seed_check)),
            "Rapide (échantillon)",
        )
        self.seed_var = tk.StringVar(value=default_seed)
        ttk.Combobox(
            data_row, textvariable=self.seed_var, state="readonly", width=26,
            values=list(self.seed_labels),
        ).pack(side="left")
        self.sftp_disconnect_button = ttk.Button(outer, text="Déconnecter la seedbox SFTP",
                                                 command=self.disconnect_sftp, state="disabled")
        self.sftp_disconnect_button.pack(anchor="e", pady=(0, 3))
        startup = ttk.Frame(settings_panel)
        startup.pack(fill="x", pady=(0, 3))
        self.auto_seedbox_var = tk.BooleanVar(value=bool(self.auto_connect.get("sftp")))
        self.auto_account_var = tk.BooleanVar(value=bool(self.auto_connect.get("account")))
        ttk.Checkbutton(startup, text="Connecter la seedbox au démarrage",
                        variable=self.auto_seedbox_var, command=self._save_startup_choices).pack(side="left")
        ttk.Checkbutton(startup, text="Connecter Veldra au démarrage",
                        variable=self.auto_account_var, command=self._save_startup_choices).pack(side="left", padx=12)

        # Fiches TMDB : aucune, clé personnelle, ou recherche faite par le site.
        tmdb_row = ttk.Frame(settings_panel)
        tmdb_row.pack(fill="x", pady=(0, 4))
        ttk.Label(tmdb_row, text="TMDB :", width=10).pack(side="left")
        self.tmdb_mode_var = tk.StringVar(value=core.tmdb.MODE_LABELS.get(self.config.tmdb_mode, "Pas de fiche TMDB"))
        self.tmdb_box = ttk.Combobox(
            tmdb_row, textvariable=self.tmdb_mode_var, state="readonly", width=24,
            values=list(core.tmdb.MODE_LABELS.values()),
        )
        self.tmdb_box.pack(side="left", padx=(0, 12))
        self.tmdb_box.bind("<<ComboboxSelected>>", self._on_tmdb_mode)
        ttk.Label(tmdb_row, text="Ma clé TMDB :").pack(side="left")
        self.tmdb_key_var = tk.StringVar(value=self.config.tmdb_key or core.tmdb.load_key(self._base_dir()))
        ttk.Entry(tmdb_row, textvariable=self.tmdb_key_var, show="•", width=30).pack(side="left", padx=(6, 8))
        self.tmdb_remember_var = tk.BooleanVar(value=core.tmdb.has_saved_key(self._base_dir()))
        ttk.Checkbutton(tmdb_row, text="Mémoriser sur cet ordinateur", variable=self.tmdb_remember_var).pack(
            side="left"
        )
        self.tmdb_hint_var = tk.StringVar(value="")
        ttk.Label(tmdb_row, textvariable=self.tmdb_hint_var).pack(side="left", padx=(10, 0))

        # CSV facultatif : titres, catégories, descriptions, attributs.
        csv_row = ttk.Frame(settings_panel)
        csv_row.pack(fill="x", pady=(0, 4))
        ttk.Label(csv_row, text="Lot :", width=10).pack(side="left")
        self.csv_var = tk.StringVar()
        ttk.Entry(csv_row, textvariable=self.csv_var).pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(csv_row, text="Choisir…", command=self.choose_csv).pack(side="left")
        ttk.Label(csv_row, text="CSV ou lot JSON des outils de préparation").pack(
            side="left", padx=(8, 0)
        )

        # Options.
        options = ttk.Frame(settings_panel)
        options.pack(fill="x", pady=(0, 5))

        ttk.Label(options, text="Type :").pack(side="left")
        default_visibility = {
            "all": "Tous",
            "private": "Privés uniquement",
            "public": "Publics uniquement",
        }.get(self.config.visibility, "Tous")
        self.visibility_var = tk.StringVar(value=default_visibility)
        self.visibility_box = ttk.Combobox(
            options,
            textvariable=self.visibility_var,
            state="readonly",
            width=20,
            values=["Tous", "Privés uniquement", "Publics uniquement"],
        )
        self.visibility_box.pack(side="left", padx=(6, 18))

        ttk.Label(options, text="Catégorie :").pack(side="left")
        self.category_var = tk.StringVar(value="Auto (règles)")
        self.category_box = ttk.Combobox(
            options,
            textvariable=self.category_var,
            state="readonly",
            width=22,
            values=["Auto (règles)"] + sorted(self.categories),
        )
        self.category_box.pack(side="left", padx=(6, 18))
        ttk.Label(options, text="Pack :").pack(side="left")
        self.pack_kind_var = tk.StringVar(value="Auto")
        ttk.Combobox(
            options, textvariable=self.pack_kind_var, state="readonly", width=16,
            values=("Auto", "Série complète", "Saison complète", "Plusieurs saisons", "Pack en cours", "Épisode"),
        ).pack(side="left", padx=(6, 12))

        self.recursive_var = tk.BooleanVar(value=self.saved_preferences.get("recursive", True))
        ttk.Checkbutton(options, text="Sous-dossiers", variable=self.recursive_var).pack(side="left", padx=(0, 18))

        ttk.Label(options, text="Limite :").pack(side="left")
        self.limit_var = tk.IntVar(value=500)
        ttk.Spinbox(options, from_=0, to=100000, increment=100, width=8, textvariable=self.limit_var).pack(
            side="left", padx=(6, 6)
        )
        ttk.Label(options, text="(0 = tous)").pack(side="left", padx=(0, 18))

        # Actions, sur leur propre ligne pour rester visibles.
        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(0, 5))
        options = actions

        self.scan_button = ttk.Button(
            options, text="Analyser", style="Primary.TButton", command=self.start_scan
        )
        self.scan_button.pack(side="left", padx=(0, 8))

        self.publish_button = ttk.Button(
            actions, text="Publier…", style="Primary.TButton", command=self.start_publish, state="disabled"
        )
        self.publish_button.pack(side="left", padx=(0, 8))

        self.stop_button = ttk.Button(actions, text="Arrêter", style="Danger.TButton", command=self.stop_publish, state="disabled")
        self.stop_button.pack(side="left", padx=(0, 8))

        self.export_button = ttk.Button(options, text="Exporter le CSV…", command=self.export_csv)
        self.export_button.pack(side="left")

        self.client_send_button = ttk.Button(actions, text="Envoyer au client…", command=self.send_client_dialog)
        self.client_send_button.pack(side="left", padx=8)
        media_menu = tk.Menu(actions, tearoff=False)
        media_menu.add_command(label="Créer des torrents…", command=self.choose_torrent_creation)
        media_menu.add_command(label="Créer un NFO…", command=self.create_local_nfo)
        media_menu.add_command(label="Renommer les médias…", command=self.rename_local_media)
        media_menu.add_separator()
        media_menu.add_command(label="Oublier l’URL d’annonce", command=lambda: self._save_profile("announce", {}))
        media_menu.add_command(label="Oublier la connexion Seedbox", command=lambda: self._save_profile("sftp", {}))
        ttk.Menubutton(actions, text="Outils médias", menu=media_menu).pack(side="left", padx=4)
        # Tableau + panneau de détail.
        split = ttk.Panedwindow(outer, orient="horizontal")
        split.pack(fill="both", expand=True)

        table_frame = ttk.Frame(split)
        split.add(table_frame, weight=3)

        columns = ("file", "title", "category", "size", "files", "kind", "hash", "warning")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings")
        headings = {
            "file": ("Fichier", 260),
            "title": ("Titre proposé", 240),
            "category": ("Catégorie", 110),
            "size": ("Taille", 90),
            "files": ("Fichiers", 65),
            "kind": ("Type", 90),
            "hash": ("Info hash", 130),
            "warning": ("État / avertissement", 300),
        }
        for key, (label, width) in headings.items():
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, minwidth=55, stretch=(key in ("file", "title", "warning")))

        self.tree.tag_configure("error", foreground="#b42318")
        self.tree.tag_configure("invalid", foreground="#b42318", background="#fee4e2")
        self.tree.tag_configure("public", foreground="#1d4ed8")
        self.tree.tag_configure("sent", foreground="#067647", background="#ecfdf3")
        self.tree.tag_configure("failed", foreground="#b42318", background="#fef3f2")

        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(table_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        details = ttk.Labelframe(split, text="Détails du fichier sélectionné", padding=8)
        split.add(details, weight=2)

        self.detail_title_var = tk.StringVar(value="Sélectionnez une ligne…")
        self.detail_meta_var = tk.StringVar(value="")
        self.detail_hash_var = tk.StringVar(value="")

        ttk.Label(details, textvariable=self.detail_title_var, style="Detail.TLabel", wraplength=360).pack(
            anchor="w", fill="x"
        )
        ttk.Label(details, textvariable=self.detail_meta_var, wraplength=360).pack(
            anchor="w", fill="x", pady=(4, 2)
        )
        ttk.Label(details, textvariable=self.detail_hash_var, font=("DejaVu Sans Mono", 8)).pack(
            anchor="w", fill="x", pady=(0, 3)
        )

        ttk.Label(details, text="Description qui serait envoyée :").pack(anchor="w")
        # Keep the controls visible even on smaller screens.
        detail_tools = ttk.Frame(details)
        detail_tools.pack(side="bottom", fill="x", pady=(4, 0))
        for index, (label, command) in enumerate((
            ("Titre Veldra…", self.edit_selected_title), ("Attributs…", self.edit_selected_attributes),
            ("Description complète…", self.show_full_description), ("Données NFO…", self.show_selected_nfo),
        )):
            ttk.Button(detail_tools, text=label, command=command).grid(row=index // 2, column=index % 2, sticky="ew", padx=2, pady=2)
        detail_tools.columnconfigure(0, weight=1)
        detail_tools.columnconfigure(1, weight=1)
        self.detail_files_var = tk.StringVar(value="")
        extra_frame = ttk.Frame(details)
        extra_frame.pack(side="bottom", fill="x", pady=(4, 0))
        self.detail_extras = tk.Text(extra_frame, height=3, wrap="word", state="disabled", font=("DejaVu Sans", 9))
        extra_scroll = ttk.Scrollbar(extra_frame, orient="vertical", command=self.detail_extras.yview)
        self.detail_extras.configure(yscrollcommand=extra_scroll.set)
        self.detail_extras.pack(side="left", fill="both", expand=True)
        extra_scroll.pack(side="right", fill="y")
        def update_extras(*_args):
            self.detail_extras.configure(state="normal")
            self.detail_extras.delete("1.0", "end")
            self.detail_extras.insert("1.0", self.detail_files_var.get())
            self.detail_extras.configure(state="disabled")
        self.detail_files_var.trace_add("write", update_extras)
        desc_frame = ttk.Frame(details)
        desc_frame.pack(fill="both", expand=True, pady=(4, 8))
        self.detail_description = tk.Text(
            desc_frame, height=4, wrap="word", state="disabled", font=("DejaVu Sans", 9)
        )
        desc_scroll = ttk.Scrollbar(desc_frame, orient="vertical", command=self.detail_description.yview)
        self.detail_description.configure(yscrollcommand=desc_scroll.set)
        self.detail_description.pack(side="left", fill="both", expand=True)
        desc_scroll.pack(side="right", fill="y")

        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        # Journal.
        log_frame = ttk.Labelframe(outer, text="Journal", padding=6)
        self.log_frame = log_frame
        log_frame.pack(fill="x", pady=(5, 0))
        self.log = tk.Text(log_frame, height=3, wrap="word", state="disabled", font=("DejaVu Sans Mono", 9))
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=log_scroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

        # Barre d'état.

    def show_journal(self):
        previous = getattr(self, "_journal_window", None)
        if previous is not None and previous.winfo_exists():
            previous.lift()
            return
        window = tk.Toplevel(self.root)
        self._journal_window = window
        window.title("Journal — Veldra Upload")
        window.geometry("800x440")
        body = ttk.Frame(window, padding=10)
        body.pack(fill="both", expand=True)
        content = tk.Text(body, wrap="word", font=("DejaVu Sans Mono", 10))
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=content.yview)
        content.configure(yscrollcommand=scrollbar.set)
        content.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        timer = None
        def refresh():
            nonlocal timer
            if not window.winfo_exists():
                return
            current = self.log.get("1.0", "end-1c")
            if content.get("1.0", "end-1c") != current:
                content.configure(state="normal")
                content.delete("1.0", "end")
                content.insert("1.0", current)
                content.configure(state="disabled")
                content.see("end")
            timer = window.after(500, refresh)
        def close():
            if timer is not None:
                window.after_cancel(timer)
            self._journal_window = None
            window.destroy()
        window.protocol("WM_DELETE_WINDOW", close)
        refresh()

    def rename_local_media(self) -> None:
        if self.scanning or self.publishing or self.client_sending:
            return
        if sys.platform != "win32":
            messagebox.showinfo("Renommage", "Le script original nécessite Windows.")
            return
        script = self._base_dir() / "preparation" / "Renommer-Medias.ps1"
        folder = filedialog.askdirectory(parent=self.root, title="Dossier des médias à renommer")
        if not folder:
            return
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        env = dict(os.environ)
        env["VELDRA_RENAME_TMDB_KEY"] = self.tmdb_key_var.get().strip()
        try:
            subprocess.Popen([str(powershell), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                              "-Dossier", folder], env=env, creationflags=subprocess.CREATE_NEW_CONSOLE)
        except OSError:
            messagebox.showerror("Renommage", "Impossible d’ouvrir le script original.")

    def create_local_nfo(self) -> None:
        if self.scanning or self.publishing or self.client_sending:
            return
        source = filedialog.askopenfilename(parent=self.root, title="Vidéo à analyser")
        if not source:
            return
        target = filedialog.asksaveasfilename(parent=self.root, title="Enregistrer le NFO",
                                            initialdir=str(Path(source).parent),
                                            initialfile=Path(source).name + ".nfo",
                                            defaultextension=".nfo", filetypes=[("NFO", "*.nfo")])
        if not target:
            return
        self.client_sending = True
        self._refresh_buttons()
        self.status_var.set("Analyse du fichier et génération du NFO…")

        def worker() -> None:
            message = "La création du NFO a échoué."
            try:
                response = self._media_report(source)
                Path(target).write_text(response["description"], encoding="utf-8")
                message = "NFO enregistré."
            except ValueError as exc:
                message = str(exc)
            except OSError:
                pass
            finally:
                self.queue.put(("client_done", message))
        threading.Thread(target=worker, daemon=True).start()

    def _media_report(self, source: str, sftp: Optional[dict] = None) -> dict:
        folder = self._base_dir() / "preparation"
        bundled = folder / "runtime" / "node.exe"
        node = str(bundled) if sys.platform == "win32" and bundled.is_file() else shutil.which("node")
        if not node:
            raise ValueError("Node.js 22 ou supérieur est requis.")
        try:
            with subprocess.Popen([node, str(folder / "media-local.mjs")],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, encoding="utf-8",
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
                deadline = time.monotonic() + 60
                payload = json.dumps({"file": source, "sftp": sftp})
                try:
                    while True:
                        if self.scanning:
                            self._check_scan_cancel()
                        if time.monotonic() >= deadline:
                            raise subprocess.TimeoutExpired(process.args, 60)
                        try:
                            stdout, _ = process.communicate(input=payload, timeout=0.25)
                            break
                        except subprocess.TimeoutExpired:
                            payload = None
                    result = subprocess.CompletedProcess(process.args, process.returncode, stdout)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.communicate()
            response = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise ValueError("Impossible d’obtenir les données techniques.") from None
        if result.returncode or not isinstance(response, dict) or not response.get("description"):
            raise ValueError("Analyse impossible. Vérifiez le fichier, la connexion et la disponibilité de FFmpeg.")
        return response

    def _probe_torrent_video(self, item: core.PreviewItem, index: int, data_folder: str) -> dict:
        meta = item.meta
        if index in meta.padding_indexes:
            raise ValueError("Ce fichier de remplissage ne contient pas de vidéo.")
        parts, size = meta.files[index]
        remote = self.remote_path(data_folder)
        if remote:
            session = self.sftp_session
            if not session:
                raise ValueError("Reconnectez la seedbox pour analyser la vidéo.")
            profile = profiles.load("sftp")
            fingerprint = "SHA256:" + base64.b64encode(
                hashlib.sha256(session.transport.get_remote_server_key().asbytes()).digest()
            ).decode("ascii").rstrip("=")
            if (not profile.get("password") or profile.get("fingerprint") != fingerprint
                    or profile.get("user") != session.transport.get_username()):
                raise ValueError("Pour analyser via SFTP, utilisez la connexion mémorisée de cette seedbox.")
            root, prefix = session.data_root(meta, remote)
            path = session.checked_path(root, prefix + parts if meta.multi_file else prefix, expected_size=size)
            return self._media_report(path, {
                "host": profile.get("host"), "port": int(profile.get("port", 22)),
                "username": profile.get("user"), "password": profile["password"], "fingerprint": fingerprint,
            })
        root = Path(data_folder).resolve() if data_folder else item.path.parent.resolve()
        path, _ = core.seed._file_paths(meta, root)[index]
        path.resolve().relative_to(root)
        if not path.is_file() or path.stat().st_size != size:
            raise ValueError("Vidéo introuvable. Vérifiez le champ Données.")
        return self._media_report(str(path))

    def _ask_torrent_announce(self) -> Optional[str]:
        from tkinter import simpledialog
        saved_announce = profiles.load("announce").get("url", "")
        announce = simpledialog.askstring("Créer des torrents privés", "URL d’annonce du tracker",
                                          initialvalue=saved_announce, show="•", parent=self.root)
        if not announce:
            return None
        if announce != saved_announce and messagebox.askyesno(
            "Mémoriser le tracker", "Mémoriser cette URL d’annonce pour la prochaine fois ?", parent=self.root
        ):
            self._save_profile("announce", {"url": announce})
        return announce

    def choose_torrent_creation(self) -> None:
        if self.scanning or self.publishing or self.client_sending:
            return
        window = tk.Toplevel(self.root)
        window.title("Créer des torrents")
        window.transient(self.root)
        frame = ttk.Frame(window, padding=12)
        frame.pack(fill="both", expand=True)
        methods = {
            "Ce PC": ("Fichier(s)", "Saison ou intégrale"),
            "Seedbox (SFTP)": ("Un fichier", "Saison ou intégrale"),
            "ruTorrent": ("Saison ou intégrale",),
        }
        ttk.Label(frame, text="Méthode de création").pack(anchor="w")
        method = ttk.Combobox(frame, values=list(methods), state="readonly", width=34)
        method.pack(fill="x", pady=(2, 8))
        method.current(0)
        ttk.Label(frame, text="Contenu").pack(anchor="w")
        content = ttk.Combobox(frame, state="readonly")
        content.pack(fill="x", pady=(2, 8))

        def update_content(_event=None):
            content.configure(values=methods[method.get()])
            content.current(0)

        def proceed():
            selected = method.get()
            pack = content.get() == "Saison ou intégrale"
            window.destroy()
            if selected == "Ce PC":
                self.create_local_torrents(pack=pack)
            else:
                self.create_sftp_torrent(pack=pack, via_rutorrent=selected == "ruTorrent")

        method.bind("<<ComboboxSelected>>", update_content)
        update_content()
        ttk.Button(frame, text="Continuer", command=proceed).pack(side="right")
        ttk.Button(frame, text="Annuler", command=window.destroy).pack(side="right", padx=6)
        window.bind("<Escape>", lambda _event: window.destroy())
        window.grab_set()
        method.focus_set()

    def create_sftp_torrent(self, *, pack: bool, via_rutorrent: bool = False) -> None:
        if self.scanning or self.publishing or self.client_sending:
            return
        profile = profiles.load("client") if via_rutorrent else {}
        if via_rutorrent and profile.get("type") != "rutorrent":
            messagebox.showwarning("Créer via ruTorrent",
                                   "Mémorisez d’abord votre connexion ruTorrent dans « Envoyer au client… ».")
            return
        initial = self.remote_path(self.data_var.get().strip()) or self.sftp_last_folder
        session, source = sftp_gui.choose_directory(
            self.root, self.sftp_session, initial, file_mode=not pack,
            title="1/2 — Données à partager sur la seedbox",
            hint="Sélectionnez le dossier complet de la série." if pack else "Sélectionnez la vidéo à partager.",
        )
        self.sftp_session = session
        self._refresh_buttons()
        if not session or not source:
            return
        parent = posixpath.dirname(source)
        _, destination = sftp_gui.choose_directory(
            self.root, session, source if pack else parent,
            title="2/2 — Enregistrer le fichier .torrent",
            hint="Choisissez où enregistrer le petit fichier .torrent. Le dossier des données à seeder sera renseigné automatiquement.",
        )
        if not destination:
            return
        client_source = self.client_data_path("sftp:" + source, profile)
        if via_rutorrent and not messagebox.askyesno(
            "Créer via ruTorrent",
            f"ruTorrent va inclure tout le contenu de ce dossier :\n{client_source}\n\n"
            "Vérifiez aussi les fichiers annexes. Créer le torrent privé sur la seedbox ?",
            parent=self.root,
        ):
            return
        announce = self._ask_torrent_announce()
        if not announce:
            return
        self.client_sending = True
        self._refresh_buttons()
        self.status_var.set("Préparation dans ruTorrent…" if via_rutorrent else "Création du torrent via SFTP…")

        def worker() -> None:
            message = "La création du torrent via SFTP a échoué."
            previous = -1

            def report(done: int, total: int) -> None:
                nonlocal previous
                percent = done * 100 // total
                if percent != previous:
                    previous = percent
                    self.queue.put(("sftp_creation_progress", percent))

            try:
                if via_rutorrent:
                    data = rutorrent.create_pack(
                        profile, client_source, announce,
                        lambda: self.queue.put(("scan_phase", "Création sur la seedbox… Suivi dans ruTorrent")),
                    )
                    target = session.save_created_torrent(destination, posixpath.basename(source), data)
                else:
                    target = session.create_torrent(source, destination, announce, pack=pack, progress=report)
                self.queue.put(("created_folder", ("sftp:" + destination, "sftp:" + parent)))
                message = f"Torrent enregistré sur la seedbox : {posixpath.basename(target)}"
            except ValueError as exc:
                message = str(exc)
            except (OSError, EOFError):
                message = "La seedbox a interrompu la lecture ou refusé l’écriture du torrent."
            finally:
                self.queue.put(("client_result", message))
                self.queue.put(("client_done", message))

        threading.Thread(target=worker, daemon=True).start()

    def create_local_torrents(self, *, pack: bool = False) -> None:
        if self.scanning or self.publishing or self.client_sending:
            return
        if pack:
            selected = filedialog.askdirectory(parent=self.root, title="Dossier de la saison ou de l’intégrale")
            files = (selected,) if selected else ()
        else:
            files = filedialog.askopenfilenames(parent=self.root, title="Fichiers à partager")
        if not files:
            return
        announce = self._ask_torrent_announce()
        if not announce:
            return
        destination = filedialog.askdirectory(parent=self.root, title="Enregistrer les torrents dans")
        if not destination:
            return
        folder = self._base_dir() / "preparation"
        bundled = folder / "runtime" / "node.exe"
        node = str(bundled) if sys.platform == "win32" and bundled.is_file() else shutil.which("node")
        if not node:
            messagebox.showerror("Créer des torrents", "Node.js 22 ou supérieur est requis.")
            return
        self.client_sending = True
        self._refresh_buttons()
        self.status_var.set("Création des torrents…")

        def worker() -> None:
            message = "La création des torrents a échoué."
            try:
                payload = json.dumps({"files": files, "destination": destination, "announce": announce, "pack": pack})
                result = subprocess.run([node, str(folder / "create-local.mjs")], input=payload, text=True,
                                        encoding="utf-8", capture_output=True,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                response = json.loads(result.stdout)
                message = response.get("message", message)
                if response.get("created"):
                    self.queue.put(("created_folder", (destination, str(Path(files[0]).parent) if pack else None)))
            except (OSError, ValueError):
                pass
            finally:
                self.queue.put(("client_done", message))

        threading.Thread(target=worker, daemon=True).start()

    def send_client_dialog(self) -> None:
        if self.scanning or self.publishing or self.client_sending:
            return
        rows = [self.item_by_iid[iid] for iid in self.tree.selection() if iid in self.item_by_iid]
        rows = [row for row in rows if row.meta and not row.invalid_format]
        if not rows:
            messagebox.showinfo("Client BitTorrent", "Sélectionnez une ou plusieurs lignes du tableau.")
            return
        folder = self._base_dir() / "preparation"
        node = folder / "runtime" / "node.exe"
        executable = str(node) if node.is_file() and sys.platform == "win32" else shutil.which("node")
        if not executable or not (folder / "send-client.mjs").is_file():
            messagebox.showerror("Client BitTorrent", "Module de connexion indisponible. Installez Node.js 22 ou supérieur.")
            return
        window = tk.Toplevel(self.root)
        window.title("Envoyer au client BitTorrent")
        window.transient(self.root)
        window.grab_set()
        fields = {}
        for i, (key, label, default) in enumerate((
            ("type", "Client", "rutorrent"), ("address", "Adresse du client BitTorrent", ""),
            ("username", "Identifiant", ""), ("password", "Mot de passe", ""),
            ("folder", "Dossier des données vu par le client", ""),
        )):
            ttk.Label(window, text=label).grid(row=i, column=0, sticky="w", padx=8, pady=5)
            value = self.client_profile.get(key, default)
            if key == "folder" and self.data_var.get().strip():
                value = self.client_data_path(self.data_var.get(), self.client_profile)
            variable = tk.StringVar(value=value)
            fields[key] = variable
            widget = (ttk.Combobox(window, values=("rutorrent", "qbittorrent", "transmission"), textvariable=variable, state="readonly")
                      if key == "type" else ttk.Entry(window, textvariable=variable, width=55, show="•" if key == "password" else ""))
            widget.grid(row=i, column=1, sticky="ew", padx=8, pady=5)
        ttk.Label(
            window,
            text="Adresse : copiez l’URL de ruTorrent depuis votre navigateur.\n"
            "Le dossier proposé vient du champ Données. Il reste modifiable.\n"
            "Le torrent est ajouté à l’arrêt, puis peut démarrer après vérification complète.",
            justify="left",
        ).grid(row=5, column=0, columnspan=2, sticky="w", padx=8, pady=8)
        remember_client = tk.BooleanVar(value=bool(profiles.load("client")))
        ttk.Checkbutton(window, text="Mémoriser cette connexion", variable=remember_client).grid(row=6, column=0, padx=8)
        def forget_client():
            if self._save_profile("client", {}):
                self.client_profile = {}
                fields["password"].set("")
                remember_client.set(False)
        ttk.Button(window, text="Oublier la connexion", command=forget_client).grid(row=6, column=1, sticky="w")
        def send():
            values = {key: variable.get() for key, variable in fields.items()}
            values["address"] = values["address"].strip()
            path = values["folder"].strip()
            values["folder"] = self.remote_path(path) or path
            if not values['address'].strip() or not values['folder'].strip():
                messagebox.showwarning("Client BitTorrent", "Adresse et dossier obligatoires.", parent=window)
                return
            if not messagebox.askyesno("Confirmer", f"Envoyer {len(rows)} torrent(s) au client sélectionné ?", parent=window):
                return
            self.client_profile = {key: val for key, val in values.items() if key != "password"}
            if remember_client.get() and self._save_profile("client", values):
                self.client_profile = dict(values)
            elif not remember_client.get() and profiles.load("client"):
                self._save_profile("client", {})
            window.destroy()
            self.client_sending = True
            self._refresh_buttons()
            self.status_var.set("Envoi au client en cours…")
            threading.Thread(target=self._client_send_worker, args=(executable, folder, rows, values), daemon=True).start()
        ttk.Button(window, text="Envoyer la sélection", command=send).grid(row=7, column=1, sticky="e", padx=8, pady=8)

    def _client_send_worker(self, executable, folder, rows, values) -> None:
        success = 0
        try:
            destination = values.pop("folder")
            for row in rows:
                try:
                    raw = core.read_regular_file(row.path, 2 * 1024 * 1024)
                    if hashlib.sha256(raw).hexdigest() != row.meta.file_digest:
                        raise ValueError("Torrent modifié depuis l’analyse.")
                    payload = json.dumps({"profile": values, "folder": destination, "torrent": base64.b64encode(raw).decode(),
                                          "hash": row.meta.info_hash, "digest": row.meta.file_digest})
                    result = subprocess.run([executable, str(folder / "send-client.mjs")], input=payload, text=True,
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=720,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    response = json.loads(result.stdout)
                    if result.returncode or response.get("error"):
                        reason = response.get("error") or "Ajout non confirmé. Vérifiez le client avant de réessayer."
                        self.queue.put(("client_result", f"{row.path.name} : {reason}"))
                        break
                    status = "déjà présent" if response.get("duplicate") else "ajout confirmé"
                    verification = response.get("verification")
                    if verification == "started": status += ", vérifié et démarré"
                    elif verification: status += ", vérification à terminer dans le client"
                    elif not response.get("duplicate"): status += " à l’arrêt : vérifier avant de démarrer"
                    success += 1
                    self.queue.put(("client_result", f"{row.path.name} : {status}"))
                except (OSError, ValueError, subprocess.SubprocessError):
                    self.queue.put(("client_result", f"{row.path.name} : ajout non confirmé ; lot arrêté, vérifiez le client."))
                    break
        finally:
            self.queue.put(("client_done", f"Client BitTorrent : {success}/{len(rows)} confirmé(s)."))

    @staticmethod
    def _base_dir() -> Path:
        # Exécutable autonome : la configuration et l'état se trouvent à côté
        # du .exe, pas dans le dossier temporaire où il se décompresse.
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
        return Path(__file__).resolve().parent

    def _load_gui_config(self) -> core.Config:
        base = self._base_dir()
        for name in ("config.json", "config.example.json"):
            candidate = base / name
            if candidate.exists():
                try:
                    return core.load_config(candidate)
                except SystemExit:
                    continue
        return core.Config()

    # -------------------------------------------------------------- actions

    def log_line(self, message: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", message + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def choose_folder(self) -> None:
        chosen = filedialog.askdirectory(
            title="Dossier contenant les fichiers .torrent",
            initialdir=self.folder_var.get() or os.path.expanduser("~"),
        )
        if chosen:
            self.folder_var.set(chosen)
            self.start_scan()

    def _tmdb_mode(self) -> str:
        label = self.tmdb_mode_var.get()
        return next((mode for mode, text in core.tmdb.MODE_LABELS.items() if text == label), "off")

    def _on_tmdb_mode(self, _event: object = None) -> None:
        mode = self._tmdb_mode()
        if mode == "own":
            self.tmdb_hint_var.set("Clé gratuite : themoviedb.org → Paramètres → API.")
        elif mode == "site":
            self.tmdb_hint_var.set("Plus lent : une recherche par torrent.")
            messagebox.showinfo(
                "Le site interroge TMDB",
                "Le site va chercher la fiche TMDB de chaque torrent avec sa propre clé\n"
                "(vous ne la voyez jamais) et remplir l'affiche, la description, etc.\n\n"
                "L'envoi sera plus long : chaque torrent est interrogé un par un.",
            )
        else:
            self.tmdb_hint_var.set("")

    def _tmdb_client_for_scan(self) -> "tuple[bool, Optional[core.tmdb.TmdbClient]]":
        """Prépare le client TMDB du mode « ma clé ». (False, None) si annulé."""
        mode = self._tmdb_mode()
        self.config.tmdb_mode = mode
        if mode != "own":
            return True, None
        key = self.tmdb_key_var.get().strip()
        if not key:
            messagebox.showerror("Clé TMDB manquante", "Collez votre clé TMDB, ou choisissez un autre mode.")
            return False, None
        try:
            if self.tmdb_remember_var.get():
                core.tmdb.save_key(self._base_dir(), key)
            else:
                core.tmdb.forget_key(self._base_dir())
        except OSError as exc:
            self.log_line(f"Clé TMDB non mémorisée : {exc.__class__.__name__}")
        return True, core.tmdb.TmdbClient(key, self.config.tmdb_language)

    def choose_data_dir(self) -> None:
        chosen = filedialog.askdirectory(
            title="Dossier des données téléchargées (celui de votre client BitTorrent)",
            initialdir=self.data_var.get() or os.path.expanduser("~"),
        )
        if chosen:
            self.data_var.set(chosen)

    @staticmethod
    def remote_path(text: str) -> Optional[str]:
        return text[5:] if text.startswith("sftp:/") else None

    @staticmethod
    def client_data_path(value: str, profile: dict) -> str:
        value = value.strip()
        remote = UploadPreviewApp.remote_path(value)
        if remote is None:
            return value
        account = profile.get("username", "").strip()
        saved = profile.get("folder", "").split("/")
        match = re.fullmatch(r"/home[0-9]+/([^/]+)(/.*)?", remote)
        if (profile.get("type") == "rutorrent" and account and match
                and match[1] == account and saved[:3] == ["", "home", account]):
            return f"/home/{account}{match[2] or ''}"
        return remote

    def choose_sftp(self, field: tk.StringVar) -> None:
        if self.scanning or self.publishing or self.client_sending:
            return
        if self.sftp_session and not self.sftp_session.transport.is_active():
            self.sftp_session.close()
            self.sftp_session = None
        initial = self.remote_path(field.get().strip())
        is_data = field is self.data_var
        session, selected = sftp_gui.choose_directory(
            self.root, self.sftp_session, initial or self.sftp_last_folder,
            title="Seedbox — Dossier des données à seeder" if is_data else "Seedbox — Dossier des fichiers .torrent",
            hint=("Choisissez le dossier contenant les vidéos, ou le dossier parent de la série. Vous pouvez coller le chemin ci-dessous."
                  if is_data else "Choisissez le dossier où sont enregistrés les fichiers .torrent à analyser."),
        )
        self.sftp_session = session
        if selected:
            self.sftp_last_folder = selected
            field.set("sftp:" + selected)
        self._refresh_buttons()
        if selected and field is self.folder_var:
            self.start_scan()

    def clear_stage(self) -> None:
        if self.sftp_stage is not None:
            core._DIR_LISTING_CACHE.clear()
            self.sftp_stage.cleanup()
            self.sftp_stage = None

    def disconnect_sftp(self) -> None:
        if self.scanning or self.publishing or self.client_sending:
            return
        if self.sftp_session:
            self.sftp_session.close()
            self.sftp_session = None
        self.sftp_last_folder = ""
        for field in (self.folder_var, self.data_var):
            if self.remote_path(field.get()):
                field.set("")
        if self.sftp_scan:
            self.rows.clear()
            self.tree.delete(*self.tree.get_children())
            self.item_by_iid.clear()
            self.iid_by_item.clear()
            self.clear_stage()
            self.folder = None
            self.sftp_scan = False
            self.status_var.set("Seedbox déconnectée. Analysez à nouveau les fichiers.")
        self._refresh_buttons()

    def close_app(self) -> None:
        if self.scanning:
            self.close_after_scan = True
            self.stop_publish()
            return
        if self.publishing or self.client_sending:
            messagebox.showinfo("Opération en cours", "Arrêtez la publication ou attendez la fin de l’envoi au client.")
            return
        if profiles.profile_path("scan-preferences") is not None:
            self._save_profile("scan-preferences", {
                "torrents": self.folder_var.get().strip(),
                "data": self.data_var.get().strip(),
                "seed": self.seed_labels.get(self.seed_var.get(), "rapide"),
                "recursive": self.recursive_var.get(),
            })
        self.disconnect_sftp()
        self.clear_stage()
        self.root.destroy()

    def choose_csv(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Importer un lot de préparation ou CSV",
            filetypes=[("Lots et CSV", "*.json *.csv"), ("JSON", "*.json"), ("CSV", "*.csv"), ("Tous les fichiers", "*.*")],
        )
        if chosen:
            self.csv_var.set(chosen)

    # ------------------------------------------------------- identification

    def _save_profile(self, name: str, values: dict) -> bool:
        try:
            profiles.save(name, values)
            return True
        except OSError:
            messagebox.showwarning("Mémorisation", "Impossible de modifier les préférences chiffrées.")
            return False

    def _save_startup_choices(self):
        values = {"sftp": self.auto_seedbox_var.get(), "account": self.auto_account_var.get()}
        if self._save_profile("startup", values):
            self.auto_connect = values

    def _connect_at_startup(self):
        if not self.auto_seedbox_var.get() or self.sftp_session:
            self._connect_account_at_startup()
            return
        profile = profiles.load("sftp")
        if not all(profile.get(key) for key in ("host", "port", "user", "password", "fingerprint")):
            self.log_line("Connexion automatique seedbox : mémorisez d’abord la connexion SFTP.")
            self._connect_account_at_startup()
            return
        self.client_sending = True
        self._refresh_buttons()
        self.status_var.set("Connexion automatique à la seedbox…")

        def worker():
            try:
                session = sftp_gui.connect(profile["host"], int(profile["port"]), profile["user"],
                                           profile["password"], profile["fingerprint"])
                self.queue.put(("startup_sftp", session))
            except Exception:
                self.queue.put(("startup_sftp", None))
        threading.Thread(target=worker, daemon=True).start()

    def _connect_account_at_startup(self):
        if self.auto_account_var.get() and self.saved_account.get("token") and not self.connected:
            self.toggle_connection()

    def _clear_token_on_site_change(self, *_args) -> None:
        if self.saved_account and self.site_var.get().strip().rstrip("/") != self.saved_account["site"]:
            if self.token_var.get() == self.saved_account.get("token"):
                self.token_var.set("")

    def _remember_account_changed(self) -> None:
        if not self.token_remember.get():
            if self._save_profile("account", {}):
                self.saved_account = {}
        elif self.connected and self.account and self.account.username:
            self._store_account(self.config.base_url, self.config.token)

    def _store_account(self, site: str, token: str) -> None:
        values = {"site": site, "token": token}
        if self._save_profile("account", values):
            self.saved_account = values

    def toggle_connection(self) -> None:
        if self.publishing or self.scanning:
            return
        if self.connected:
            self._disconnect()
            return

        site = self.site_var.get().strip()
        token = self.token_var.get().strip()
        if not token:
            messagebox.showerror(
                "Jeton manquant",
                "Collez votre jeton API (Réglages → Accès et API, portée « Publier des torrents »).",
            )
            return
        try:
            site = core.validate_base_url(site)
        except SystemExit as exc:
            messagebox.showerror("Adresse refusée", str(exc))
            return

        self.connect_button.configure(state="disabled")
        self.account_var.set("Connexion…")
        threading.Thread(target=self._connect_worker, args=(site, token), daemon=True).start()

    def _connect_worker(self, site: str, token: str) -> None:
        config = core.Config(**{**self.config.__dict__})
        config.base_url = site
        config.token = token
        try:
            catalog = core.fetch_catalog(config)
        except SystemExit as exc:
            # Les messages d'erreur ne contiennent jamais le jeton.
            self.queue.put(("connect_failed", str(exc)))
            return
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("connect_failed", f"Erreur inattendue : {exc.__class__.__name__}"))
            return
        account = core.fetch_account(config)
        self.queue.put(("connected", (site, token, catalog, account)))

    def _on_connected(self, site: str, token: str, catalog: core.Catalog, account: "core.AccountStatus") -> None:
        username = account.username
        if username and self.token_remember.get():
            self._store_account(site, token)
        self.account = account
        self.upload_blocked = account.blocking_reason()
        self.config.base_url = site
        self.config.token = token
        self.catalog = catalog
        self.connected = True
        self.username = username
        self.state_path = core.scoped_state_path(self.base_dir / "state.json", site, username)
        who = f" ({username})" if username else ""
        role = f" — {account.role_label}" if account.role_label else ""
        if self.upload_blocked and account.reason == "nouveau_membre":
            wait = core.format_wait(account.wait_seconds)
            status_text = f"Connecté{who}{role} — publication possible dans {wait}." if wait else f"Connecté{who}{role} — publication pas encore ouverte."
        elif self.upload_blocked:
            status_text = f"Connecté{who}{role} — publication impossible."
        else:
            status_text = f"Connecté{who}{role} — {len(catalog.categories)} catégorie(s)."
        self.account_var.set(status_text)
        self.banner_var.set(
            f"CONNECTÉ à {site}{who}  ·  « Publier… » envoie réellement, après confirmation"
        )
        self.banner.configure(style="Live.TLabel")
        self.connect_button.configure(text="Se déconnecter", state="normal")
        self.site_entry.configure(state="disabled")
        self.token_entry.configure(state="disabled")
        slugs = sorted(c.slug for c in catalog.categories.values() if c.slug and c.can_upload)
        self.category_box.configure(values=["Auto (règles)"] + slugs)
        if self.category_var.get() not in slugs:
            self.category_var.set("Auto (règles)")
        self.log_line(f"Connecté à {site}{who}{role}.")
        if self.upload_blocked:
            self.log_line("⚠ " + self.upload_blocked.replace("\n", " "))
            messagebox.showwarning("Publication impossible pour l'instant", self.upload_blocked)
        if self.rows and self.folder and not self.scanning:
            previous = tuple(self.rows)
            self.scan_cancel.clear()
            self.scanning = True
            self.tree.delete(*self.tree.get_children())
            self.rows.clear()
            self.item_by_iid.clear()
            self.iid_by_item.clear()
            self.status_var.set("Revalidation du lot déjà analysé…")
            self.log_line("Revalidation des catégories et attributs avec les règles du site.")
            threading.Thread(target=self._revalidate_rows, args=(previous, self.folder), daemon=True).start()
        self._refresh_buttons()

    def _disconnect(self) -> None:
        self.connected = False
        self.username = ""
        self.state_path = self.base_dir / "state-offline.json"
        self.upload_blocked = None
        self.config.token = ""
        self.token_var.set("")
        self.catalog = core.Catalog.offline_catalog()
        self.account_var.set("Déconnecté. Le jeton a été effacé de la fenêtre.")
        self.banner_var.set(BANNER_OFFLINE)
        self.banner.configure(style="Banner.TLabel")
        self.connect_button.configure(text="Se connecter")
        self.site_entry.configure(state="normal")
        self.token_entry.configure(state="normal")
        self.category_box.configure(values=["Auto (règles)"] + sorted(self.categories))
        self.log_line("Déconnecté.")
        self._refresh_buttons()

    # --------------------------------------------------------- mise à jour

    def check_update(self, manual: bool) -> None:
        if self.updating:
            return
        if manual:
            self.status_var.set("Recherche d'une mise à jour…")
        threading.Thread(target=self._check_update_worker, args=(manual,), daemon=True).start()

    def _check_update_worker(self, manual: bool) -> None:
        try:
            release = updater.check_for_update(core.__version__)
        except updater.UpdateError as exc:
            if manual:
                self.queue.put(("update_error", f"Vérification impossible : {exc}"))
            return
        except Exception as exc:  # noqa: BLE001
            if manual:
                self.queue.put(("update_error", f"Vérification impossible : {exc.__class__.__name__}"))
            return
        self.queue.put(("update_result", (release, manual)))

    def _on_update_result(self, release: Optional["updater.ReleaseInfo"], manual: bool) -> None:
        if release is None:
            if manual:
                self.status_var.set(f"Veldra Upload {core.__version__} est à jour.")
                messagebox.showinfo("Mise à jour", f"Vous avez la dernière version ({core.__version__}).")
            return

        self.log_line(f"Nouvelle version disponible : {release.version} — {release.page_url}")
        if not updater.is_frozen():
            messagebox.showinfo(
                "Nouvelle version",
                f"La version {release.version} est disponible (vous avez {core.__version__}).\n\n"
                f"Version officielle : {release.page_url}\n\nLa copie expérimentale ne sera pas remplacée automatiquement.",
            )
            return
        if self.publishing:
            self.log_line("Mise à jour reportée : une publication est en cours.")
            return

        accepted = messagebox.askyesno(
            "Nouvelle version",
            f"La version {release.version} de Veldra Upload est disponible "
            f"(vous avez {core.__version__}).\n\n"
            "La télécharger depuis GitHub et l'installer maintenant ?\n"
            "Son empreinte SHA-256 sera vérifiée avant remplacement.",
        )
        if not accepted:
            self.log_line("Mise à jour refusée.")
            return

        self.updating = True
        self.status_var.set("Téléchargement de la mise à jour…")
        threading.Thread(target=self._update_worker, args=(release,), daemon=True).start()

    def _update_worker(self, release: "updater.ReleaseInfo") -> None:
        def progress(received: int, total: int) -> None:
            if total:
                self.queue.put(("update_progress", f"Téléchargement… {received * 100 // total} %"))

        try:
            target = updater.update_executable(release, progress)
        except (updater.UpdateError, OSError) as exc:
            self.queue.put(("update_error", f"Mise à jour impossible : {exc}"))
            return
        self.queue.put(("update_installed", (release, target)))

    def _on_update_installed(self, release: "updater.ReleaseInfo", target: Path) -> None:
        self.updating = False
        self.log_line(f"Version {release.version} installée (empreinte vérifiée).")
        self.status_var.set(f"Version {release.version} installée.")
        if messagebox.askyesno(
            "Mise à jour installée",
            f"La version {release.version} est installée.\nRedémarrer Veldra Upload maintenant ?",
        ):
            self.root.destroy()
            updater.restart(target, [])

    def _refresh_buttons(self) -> None:
        busy = self.scanning or self.publishing or self.client_sending
        self.client_send_button.configure(state="disabled" if busy else "normal")
        self.scan_button.configure(state="disabled" if busy else "normal")
        self.export_button.configure(state="disabled" if busy else "normal")
        can_publish = self.connected and not busy and not self.upload_blocked and self.seed_scan_signature == self._scan_signature() and any(self._sendable(row) for row in self.rows)
        self.publish_button.configure(state="normal" if can_publish else "disabled")
        self.stop_button.configure(state="normal" if (self.publishing or self.scanning) and not (self.scanning and self.scan_cancel.is_set()) else "disabled",
                                   text="Annuler l’analyse" if self.scanning else "Arrêter")
        self.connect_button.configure(state="disabled" if busy else "normal")
        for widget in (self.sftp_torrents_button, self.sftp_data_button):
            widget.configure(state="disabled" if busy else "normal")
        self.sftp_disconnect_button.configure(state="normal" if self.sftp_session and not busy else "disabled")

    # ----------------------------------------------------------- publication

    def _sendable(self, item: core.PreviewItem) -> bool:
        return item.meta is not None and item.error is None and item.category_id is not None

    def _scan_signature(self):
        return tuple(v.get() for v in (self.folder_var, self.data_var, self.seed_var, self.csv_var, self.category_var, self.pack_kind_var))

    def _invalidate_scan(self, *_args):
        if self.seed_scan_signature is not None and self.seed_scan_signature != self._scan_signature():
            self.seed_scan_signature = None
            if not self.scanning:
                self.status_var.set("Paramètres modifiés. Relancez Analyser avant publication.")
            self._refresh_buttons()

    def start_publish(self) -> None:
        if not self.connected or self.publishing or self.scanning or self.client_sending:
            return
        if self.seed_scan_signature != self._scan_signature():
            messagebox.showwarning("Analyse requise", "Les paramètres ont changé. Relancez Analyser.")
            return
        if self.upload_blocked:
            messagebox.showwarning("Publication impossible pour l'instant", self.upload_blocked)
            return
        try:
            state = core.load_state(self.state_path)
        except SystemExit as exc:
            messagebox.showerror("État de reprise illisible", str(exc))
            return
        uploads = state["uploads"]

        selected = {id(self.item_by_iid[iid]) for iid in self.tree.selection() if iid in self.item_by_iid}
        candidates = [row for row in self.rows if self._sendable(row) and (not selected or id(row) in selected)]
        already = [row for row in candidates if row.meta.info_hash in uploads]  # type: ignore[union-attr]
        to_send = [row for row in candidates if row.meta.info_hash not in uploads]  # type: ignore[union-attr]
        if not to_send:
            messagebox.showinfo(
                "Rien à publier",
                "Aucun fichier valide à publier"
                + (f" ({len(already)} déjà traité(s) d'après state.json)." if already else "."),
            )
            return

        blocked = sum(not self._sendable(row) for row in self.rows if not selected or id(row) in selected)
        who = f" avec le compte {self.username}" if self.username else ""
        minutes = len(to_send) * max(self.config.delay_seconds, 0) / 60
        drafts = self.preview_publication(
            to_send,
            f"Publier {len(to_send)} torrent(s) sur {self.config.base_url}{who} ?\n\n"
            "Les torrents seront visibles sur le site (ou envoyés en validation).\n"
            + (f"{len(already)} fichier(s) déjà traité(s) seront ignorés.\n" if already else "")
            + (f"{blocked} fichier(s) en erreur ne seront pas envoyés.\n" if blocked else "")
            + (
                ""
                if self.seeding.enabled
                else "\n⚠ Seed NON vérifié : indiquez le dossier des données pour\n"
                "écarter les torrents que vous ne partagez pas.\n"
            )
            + (
                "\nFiches TMDB cherchées par le site : l'envoi est plus long,\n"
                "chaque torrent est interrogé un par un.\n"
                if self.config.tmdb_mode == "site"
                else ""
            )
            + f"Durée estimée : {minutes:.0f} min environ.",
        )
        if drafts is None:
            self.log_line("Publication annulée : rien n'a été envoyé.")
            return

        for item, (title, description) in zip(to_send, drafts):
            item.title = title
            item.description = description
            iid = self.iid_by_item.get(id(item))
            if iid:
                self.tree.set(iid, "title", title)
        self._on_select()
        report_path = self.base_dir / f"upload-report-{datetime.now():%Y%m%d-%H%M%S}.csv"
        self.publishing = True
        self.stop_requested.clear()
        self._refresh_buttons()
        self.log_line(f"Publication de {len(to_send)} fichier(s)… rapport : {report_path}")
        threading.Thread(
            target=self._publish_worker, args=(to_send, state, report_path), daemon=True
        ).start()

    @staticmethod
    def fill_report_source(report: str, item: core.PreviewItem) -> str:
        source = next((label.removeprefix("Source : ").strip()
                       for label in item.attribute_labels if label.startswith("Source : ")), "")
        if not source or not source.isprintable():
            return report
        return re.sub(r"(?m)^(Source[ \t]*:[ \t]*)à renseigner[ \t]*(?=\r?$)",
                      lambda match: match[1] + source, report)

    def preview_publication(self, items: list[core.PreviewItem], summary: str) -> Optional[list[tuple[str, str]]]:
        window = tk.Toplevel(self.root)
        window.title("Aperçu avant publication")
        window.transient(self.root)
        window.minsize(630, 400)
        window.geometry(f"760x{min(700, max(400, window.winfo_screenheight() - 150))}")
        frame = ttk.Frame(window, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=summary, justify="left", wraplength=680).pack(anchor="w", pady=(0, 8))

        buttons = ttk.Frame(frame)
        buttons.pack(side="bottom", fill="x")
        list_frame = ttk.Frame(frame)
        list_frame.pack(fill="both", expand=True)
        table = ttk.Treeview(list_frame, columns=("file", "title"), show="headings", selectmode="browse",
                             height=min(6, len(items)))
        table.heading("file", text="Fichier .torrent")
        table.heading("title", text="Titre sur Veldra")
        table.column("file", width=265)
        table.column("title", width=395)
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        table.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        drafts = [
            (core.suggest_veldra_title(item) or item.title)
            if item.title in (item.meta.name, item.path.stem) else item.title
            for item in items
        ]
        descriptions = [item.description for item in items]
        previous_reports = {}
        for i, item in enumerate(items):
            table.insert("", "end", iid=str(i), values=(item.path.name, drafts[i]))

        current = None
        draft = tk.StringVar()
        content = tk.StringVar()
        count = tk.StringVar()
        result = None
        probe_running = False
        video_files = []

        ttk.Label(frame, textvariable=content, wraplength=680).pack(anchor="w", pady=(8, 2))
        title_tools = ttk.Frame(frame)
        title_tools.pack(fill="x")
        ttk.Label(title_tools, text="Titre de publication sur Veldra").pack(side="left")
        entry = ttk.Entry(frame, textvariable=draft)
        entry.pack(fill="x")
        ttk.Label(frame, textvariable=count).pack(anchor="e", pady=(0, 4))
        description_tools = ttk.Frame(frame)
        description_tools.pack(fill="x")
        ttk.Label(description_tools, text="Description sur Veldra").pack(side="left")
        probe_row = ttk.Frame(frame)
        probe_row.pack(fill="x", pady=(3, 0))
        video_picker = ttk.Combobox(probe_row, state="readonly")
        video_picker.pack(side="left", fill="x", expand=True)
        description_frame = ttk.Frame(frame)
        description_frame.pack(fill="both", expand=True, pady=(4, 8))
        description_editor = tk.Text(description_frame, width=76, height=8, wrap="word", undo=True)
        desc_scroll = ttk.Scrollbar(description_frame, orient="vertical", command=description_editor.yview)
        description_editor.configure(yscrollcommand=desc_scroll.set)
        description_editor.pack(side="left", fill="both", expand=True)
        desc_scroll.pack(side="right", fill="y")

        def remember_title(*_args):
            if current is not None:
                drafts[current] = draft.get()
                table.set(str(current), "title", drafts[current])
                count.set(f"{len(drafts[current].strip())} / 255 caractères")

        def show_item(_event=None):
            nonlocal current
            selection = table.selection()
            if selection:
                if current is not None:
                    descriptions[current] = description_editor.get("1.0", "end-1c")
                current = int(selection[0])
                item = items[current]
                content.set("Nom dans le torrent : " + item.meta.root_name)
                draft.set(drafts[current])
                description_editor.delete("1.0", "end")
                description_editor.insert("1.0", descriptions[current])
                description_editor.edit_reset()
                video_files.clear()
                video_files.extend(
                    (index, "/".join(parts) if parts else item.meta.root_name)
                    for index, (parts, _) in enumerate(item.meta.files)
                    if Path(parts[-1] if parts else item.meta.root_name).suffix.lower() in core.PACK_VIDEO_EXTENSIONS
                )
                video_picker.configure(values=[label for index, label in video_files])
                if video_files:
                    video_picker.current(0)
                else:
                    video_picker.set("Aucune vidéo dans ce torrent")
                probe_button.configure(state="normal" if video_files and not probe_running else "disabled")

        def suggest_title():
            if current is None:
                return
            suggestion = core.suggest_veldra_title(items[current])
            if suggestion:
                draft.set(suggestion)
                entry.focus_set()
            else:
                messagebox.showinfo("Titre Veldra", "Saisissez le titre souhaité dans le champ.", parent=window)

        def insert_technical_report():
            if current is None:
                return
            path = items[current].nfo
            if path is None:
                selected = filedialog.askopenfilename(
                    parent=window, title="Ouvrir un rapport technique",
                    filetypes=[("Rapports techniques", "*.nfo *.txt")],
                )
                if not selected:
                    return
                path = Path(selected)
            try:
                report = self._read_nfo(path).strip()
            except (OSError, ValueError):
                messagebox.showerror("Données techniques", "Impossible de lire ce rapport.", parent=window)
                return
            append_report(current, report)

        def append_report(index, report, detected=None):
            report = self.fill_report_source(report, items[index])
            description = (description_editor.get("1.0", "end-1c") if index == current else descriptions[index]).rstrip()
            if not report or report in description:
                return
            heading = "" if report.startswith("## Données techniques") else "## Données techniques\n"
            block = heading + report
            previous = previous_reports.get(index)
            if previous and description.endswith(previous):
                description = description[:-len(previous)].rstrip()
            item = items[index]
            if detected is not None and not item.meta.multi_file and "VOSTFR" in detected.get("langue-audio", ()):
                intro = "Version originale sous-titrée en français (VOSTFR)."
                if not description.startswith(intro):
                    description = "\n\n".join(filter(None, (intro, description)))
            tmdb_id = str(item.extra.get("tmdb_id", ""))
            tmdb_type = item.extra.get("tmdb_type")
            if tmdb_id.isascii() and tmdb_id.isdecimal() and tmdb_type in {"movie", "tv"} and "themoviedb.org/" not in description:
                description = "\n\n".join(filter(None, (description, f"Source : TMDB — https://www.themoviedb.org/{tmdb_type}/{tmdb_id}")))
            updated = "\n\n".join(filter(None, (description, block)))
            if len(updated) > core.DESCRIPTION_MAX_LENGTH:
                messagebox.showwarning(
                    "Description trop longue", "Le rapport dépasserait la limite de 20 000 caractères.", parent=window
                )
                return
            descriptions[index] = updated
            previous_reports[index] = block
            if index == current:
                description_editor.delete("1.0", "end")
                description_editor.insert("1.0", updated)
                description_editor.see("end")

        def probe_selected_video():
            nonlocal probe_running
            selection = video_picker.current()
            if current is None or selection < 0 or probe_running:
                return
            row_index = current
            file_index = video_files[selection][0]
            data_folder = self.data_var.get().strip()
            responses = queue.Queue()
            probe_running = True
            probe_button.configure(state="disabled", text="Analyse en cours…")
            publish_button.configure(state="disabled")

            def worker():
                try:
                    responses.put((self._probe_torrent_video(items[row_index], file_index, data_folder), ""))
                except (OSError, ValueError, core.seed.SeedError) as exc:
                    responses.put((None, str(exc)))

            def finish():
                nonlocal probe_running
                try:
                    report, error = responses.get_nowait()
                except queue.Empty:
                    window.after(100, finish)
                    return
                probe_running = False
                probe_button.configure(state="normal" if video_files else "disabled", text="Analyser la vidéo")
                publish_button.configure(state="normal")
                if report:
                    append_report(row_index, report["description"], report.get("detected", {}))
                else:
                    messagebox.showwarning("Données techniques", error, parent=window)

            threading.Thread(target=worker, daemon=True).start()
            window.after(100, finish)

        def confirm():
            nonlocal result
            if current is not None:
                descriptions[current] = description_editor.get("1.0", "end-1c")
            titles = [value.strip() for value in drafts]
            texts = []
            for item, value in zip(items, descriptions):
                intro, heading, report = value.strip().partition("## Données techniques\n")
                texts.append(intro + heading + self.fill_report_source(report, item))
            for i, title in enumerate(titles):
                if not 1 <= len(title) <= 255 or any(ord(char) < 32 or ord(char) == 127 for char in title):
                    table.selection_set(str(i))
                    table.see(str(i))
                    show_item()
                    messagebox.showwarning(
                        "Titre invalide", "Saisissez un titre de 1 à 255 caractères sur une seule ligne.",
                        parent=window,
                    )
                    entry.focus_set()
                    return
                allow_empty = bool(items[i].extra.get("_fallback_description"))
                if ((texts[i] or not allow_empty)
                        and not core.DESCRIPTION_MIN_LENGTH <= len(texts[i]) <= core.DESCRIPTION_MAX_LENGTH):
                    table.selection_set(str(i))
                    table.see(str(i))
                    show_item()
                    messagebox.showwarning(
                        "Description invalide", "La description doit contenir de 20 à 20 000 caractères.",
                        parent=window,
                    )
                    description_editor.focus_set()
                    return
            result = list(zip(titles, texts))
            window.destroy()

        ttk.Button(title_tools, text="Proposer le titre Veldra", command=suggest_title).pack(side="right")
        ttk.Button(description_tools, text="Ajouter les données techniques…",
                   command=insert_technical_report).pack(side="right")
        probe_button = ttk.Button(probe_row, text="Analyser la vidéo", command=probe_selected_video)
        probe_button.pack(side="right", padx=(6, 0))
        draft.trace_add("write", remember_title)
        table.bind("<<TreeviewSelect>>", show_item)
        table.selection_set("0")
        show_item()
        publish_button = ttk.Button(buttons, text="Publier sur Veldra", command=confirm)
        publish_button.pack(side="right")
        ttk.Button(buttons, text="Annuler", command=window.destroy).pack(side="right", padx=8)
        window.bind("<Escape>", lambda _event: window.destroy())
        window.grab_set()
        entry.focus_set()
        window.wait_window()
        return result

    def stop_publish(self) -> None:
        if self.scanning:
            self.scan_cancel.set()
            self.seed_scan_signature = None
            self.status_var.set("Annulation de l’analyse en cours…")
            self.log_line("Annulation demandée. Aucun torrent ne sera publié.")
            self._refresh_buttons()
            # Fermer le transport débloque les lectures SFTP en attente.
            if self.sftp_scan and self.sftp_session:
                session = self.sftp_session
                self.sftp_session = None
                threading.Thread(target=session.transport.close, daemon=True).start()
            return
        if self.publishing:
            self.stop_requested.set()
            self.log_line("Arrêt demandé : le fichier en cours se termine, puis la publication s'arrête.")

    def _publish_worker(self, items: list[core.PreviewItem], state: dict, report_path: Path) -> None:
        counters: dict[str, int] = {}
        self._published_ids: list = []
        report = core.Report(report_path)
        try:
            blocked = core.fetch_account(self.config).blocking_reason()
            if blocked:
                self.queue.put(("publish_blocked", blocked))
                self.stop_requested.set()
            for index, item in enumerate(items, start=1):
                if self.stop_requested.is_set():
                    break
                self.queue.put(("publish_progress", (index, len(items), item.path.name)))
                result = core.send_item(self.config, item, state["uploads"], state, self.state_path)
                counters[result.counter] = counters.get(result.counter, 0) + 1
                if result.counter in ("sent", "pending") and result.torrent_id not in (None, ""):
                    self._published_ids.append(result.torrent_id)
                meta = item.meta
                report.add(file=item.path, info_hash=meta.info_hash if meta else "", title=item.title,
                           category=item.category_slug, status=result.report_status,
                           http_status=result.http_status, id=result.torrent_id,
                           message=result.message[:300])
                self.queue.put(("published", (item, result)))
                if result.fatal:
                    self.queue.put(("publish_blocked", result.message))
                    self.stop_requested.set()
                    break
                if result.paused and index < len(items):
                    # Pause découpée pour réagir vite au bouton « Arrêter ».
                    deadline = time.monotonic() + self.config.delay_seconds
                    while time.monotonic() < deadline and not self.stop_requested.is_set():
                        time.sleep(0.2)
            published = [ids for ids in self._published_ids]
            if published and self.config.seeders_check_after_upload and not self.stop_requested.is_set():
                self.queue.put(("info", "Seeders vus par le tracker :"))
                for torrent_id, seeders in core.check_seeders_after_upload(self.config, published).items():
                    if seeders is None:
                        text = "inconnu"
                    elif seeders == 0:
                        text = "0 — ajoutez le .torrent du site à votre client et laissez-le en seed"
                    else:
                        text = f"{seeders} seeder(s)"
                    self.queue.put(("info", f"  id {torrent_id} : {text}"))
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("info", f"Erreur pendant la publication : {exc.__class__.__name__} : {exc}"))
        finally:
            report.close()
            self.queue.put(("publish_done", (counters, report_path, self.stop_requested.is_set())))

    def start_scan(self) -> None:
        if self.scanning or self.publishing or self.client_sending:
            return

        folder_text = self.folder_var.get().strip()
        remote_folder = self.remote_path(folder_text)
        remote_data = self.remote_path(self.data_var.get().strip())
        if (remote_folder or remote_data) and not self.sftp_session:
            messagebox.showerror("Seedbox déconnectée", "Choisissez un dossier avec le bouton Seedbox…")
            return
        folder = Path(folder_text) if not remote_folder else None
        if folder is not None and (not folder_text or not folder.is_dir()):
            messagebox.showerror("Dossier introuvable", f"Le dossier n'existe pas :\n{folder}")
            return

        self.clear_stage()
        if remote_folder:
            self.sftp_stage = tempfile.TemporaryDirectory(prefix="veldra-sftp-")
            folder = Path(self.sftp_stage.name)
        self.folder = folder
        self.sftp_scan = bool(remote_folder or remote_data)
        self.scan_cancel.clear()
        self.scanning = True
        self._refresh_buttons()
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        self.media_only.clear()
        self.item_by_iid.clear()
        self.iid_by_item.clear()
        self._pending_rows.clear()
        self.detail_title_var.set("Analyse en cours…")
        self.detail_meta_var.set("")
        self.detail_hash_var.set("")
        self.detail_files_var.set("")
        self.detail_description.configure(state="normal")
        self.detail_description.delete("1.0", "end")
        self.detail_description.configure(state="disabled")
        self.log_line(f"Analyse de {folder_text} …")

        category = self.category_var.get()
        forced = None if category.startswith("Auto") else category
        visibility = {
            "Tous": "all",
            "Privés uniquement": "private",
            "Publics uniquement": "public",
        }.get(self.visibility_var.get(), "all")
        try:
            limit = max(0, int(self.limit_var.get()))
        except (TypeError, ValueError, tk.TclError):
            limit = 0
        recursive = bool(self.recursive_var.get())

        overrides: dict = {}
        csv_text = self.csv_var.get().strip()
        if csv_text:
            try:
                overrides = core.load_csv_overrides(Path(csv_text))
            except (SystemExit, OSError, UnicodeDecodeError) as exc:
                messagebox.showerror("CSV illisible", str(exc))
                self.scanning = False
                self._refresh_buttons()
                return

        data_text = self.data_var.get().strip()
        seed_config = core.Config(**{**self.config.__dict__})
        seed_config.data_dir = None if remote_data else data_text or None
        seed_config.seed_check = self.seed_labels.get(self.seed_var.get(), "rapide")
        try:
            seeding = core.seed_settings(seed_config)
        except core.seed.SeedError as exc:
            messagebox.showerror("qBittorrent", str(exc))
            self.scanning = False
            self._refresh_buttons()
            return
        if data_text and not remote_data and not Path(data_text).is_dir():
            messagebox.showerror("Dossier des données introuvable", data_text)
            self.scanning = False
            self._refresh_buttons()
            return
        session = self.sftp_session
        if remote_data and session:
            seeding.remote_verify = lambda meta, mode: session.verify_data(meta, remote_data, mode, cancel=self.scan_cancel.is_set)
        seeding.cancel = self.scan_cancel.is_set
        self.seeding = seeding
        ok, tmdb_client = self._tmdb_client_for_scan()
        if not ok:
            self.scanning = False
            self._refresh_buttons()
            return

        self.scan_overrides = overrides
        self.scan_category = forced
        self.scan_config = core.Config(**self.config.__dict__)
        self.scan_config.timeout_seconds = min(10, self.scan_config.timeout_seconds)
        if not forced:
            directories = {core._slug(part) for part in (remote_folder or folder_text).replace("\\", "/").split("/")}
            if directories & {"tv-shows", "series", "animes", "anime"}:
                self.scan_config.category_context = "series"
            elif directories & {"movies", "films"}:
                self.scan_config.category_context = "films"
        self.scan_pack_kind = self.pack_kind_var.get() if self.pack_kind_var.get() != "Auto" else None
        self.seed_scan_signature = self._scan_signature()
        worker = threading.Thread(
            target=self._scan_worker,
            args=(folder, recursive, limit, forced, visibility, overrides, seeding, tmdb_client, remote_folder, data_text),
            daemon=True,
        )
        self.status_var.set("Analyse en cours… Recherche des torrents")
        self.scan_progress.configure(mode="indeterminate", value=0)
        self.scan_progress.start(12)
        worker.start()

    def _create_automatic_lot(self, folder, files, forced, visibility, metadata=None) -> dict:
        entries = []
        for path in files:
            self._check_scan_cancel()
            try:
                meta = core.read_torrent(path) if metadata is None else metadata[path]
                if not core.matches_visibility(meta, visibility):
                    continue
                category_id = core.resolve_category_id(self.scan_config, None, forced, meta.name, self.catalog, meta)
            except (OSError, ValueError):
                continue
            category = self.catalog.categories.get(category_id)
            if category is None:
                continue
            name = meta.name
            if meta.multi_file:
                entries.append((path.relative_to(folder).as_posix(), category.slug, ""))
                continue
            options = {}
            patterns = (
                ("decoupage", r"\bS[0-9]{1,2}E[0-9]{1,3}\b", "Épisode"),
                ("source", r"\bWEB[._ -]?DL\b", "WEB-DL"),
                ("source", r"\bWEB[._ -]?RIP\b", "WEBRip"),
                ("source", core.BLURAY_SOURCE_PATTERN, "BluRay"),
                ("langue-audio", r"\bMULTI\b", "MULTi"),
            )
            for group, pattern, value in patterns:
                if re.search(pattern, name, re.IGNORECASE):
                    options.setdefault(group, value)
            resolutions = set(re.findall(r"\b(?:480|576|720|1080|1440|2160)p\b", name, re.IGNORECASE))
            if len(resolutions) == 1:
                options["resolution"] = next(iter(resolutions)).lower()
            attributes = []
            for group in category.groups:
                label = options.get(group.slug)
                if not label:
                    continue
                for _, value in group.values.values():
                    if core._slug(value) == core._slug(label) or (
                        label == "2160p" and core._slug(value) == "4k-2160p"
                    ):
                        attributes.append(f"{group.slug}:{value}")
                        break
            entries.append((path.relative_to(folder).as_posix(), category.slug, ",".join(attributes)))
        if entries:
            self.queue.put(("info", f"Lot automatique chargé ({len(entries)} fiche(s))."))
        return {
            filename: {"file": filename, "category": category, "attributes": attributes}
            for filename, category, attributes in entries
        }

    def _revalidate_rows(self, previous, folder) -> None:
        try:
            overrides = self.scan_overrides
            if not overrides and self.catalog.has_attribute_info:
                metadata = {row.path: row.meta for row in previous if row.meta is not None}
                overrides = self._create_automatic_lot(
                    folder, metadata, self.scan_category, "all", metadata
                )
            for index, row in enumerate(previous):
                self._check_scan_cancel()
                self.queue.put(("progress", (index, len(previous))))
                if row.meta is not None:
                    override = overrides.get("hash:" + row.meta.info_hash.lower()) or core.find_override(
                        row.path.relative_to(folder), overrides
                    )
                    core.validate_preview_category(
                        row, self.scan_config, override, self.scan_category, self.catalog,
                        pack_kind=None if overrides.get("hash:" + row.meta.info_hash.lower()) else self.scan_pack_kind,
                    )
                    if not row.seed_note:
                        core.apply_seed_check(row, self.seeding)
                self.queue.put(("row", row))
            self._check_scan_cancel()
            self.queue.put(("done", (len(previous), len(previous), 0)))
        except Exception as exc:
            self.queue.put(("cancelled", None) if self.scan_cancel.is_set() else ("fatal", str(exc)))

    def _detect_missing_media_attributes(self, item, data_folder):
        if not data_folder or not item.meta or item.category_id is None or (item.error and item.error != item.category_error):
            return
        category = self.catalog.categories.get(item.category_id)
        if not category or not category.can_upload:
            return
        missing = [group for group in category.groups if group.slug in ("resolution", "langue-audio")
                   and group.required and not any(value in group.values for value in item.attribute_ids)]
        codec_in_title = re.search(r"\b(?:[xh][._ -]?26[45]|HEVC|AV1)\b", item.title, re.IGNORECASE)
        if not missing and (codec_in_title or item.detected_video_codec):
            return
        indexes = [index for index, (parts, _) in enumerate(item.meta.files)
                   if Path(parts[-1] if parts else item.meta.root_name).suffix.lower() in core.PACK_VIDEO_EXTENSIONS]
        if not indexes or len(indexes) > 32:
            return
        reports = []
        try:
            for number, index in enumerate(indexes, 1):
                self._check_scan_cancel()
                self.queue.put(("scan_phase", f"Analyse technique {number}/{len(indexes)} — {item.title}"))
                reports.append(self._probe_torrent_video(item, index, data_folder).get("detected", {}))
        except (OSError, ValueError):
            return
        codecs = [tuple(report.get("codec-video", ())) for report in reports]
        if codecs and all(codec == codecs[0] for codec in codecs):
            item.detected_video_codec = {
                ("x264 / H.264",): "H264",
                ("x265 / HEVC",): "H265",
                ("AV1",): "AV1",
            }.get(codecs[0], "")
        tokens = list(item.attribute_ids)
        for group in missing:
            observations = [set(report.get(group.slug, ())) for report in reports]
            if not observations or not observations[0] or any(values != observations[0] for values in observations):
                continue
            labels = {core._slug(value).replace("-", "") for value in observations[0]}
            matching = [value for value, (slug, label) in group.values.items()
                        if labels.intersection((core._slug(slug).replace("-", ""), core._slug(label).replace("-", "")))]
            if matching and (group.multiple or len(matching) == 1):
                tokens.extend(matching)
        if tokens != item.attribute_ids:
            override = {"category": str(category.id), "attributes": ",".join(map(str, tokens))}
            core.validate_preview_category(item, self.scan_config, override, str(category.id), self.catalog)
            item.attribute_input = override["attributes"]
            self.scan_overrides["hash:" + item.meta.info_hash.lower()] = override

    def _check_scan_cancel(self):
        core.seed.check_cancel(self.scan_cancel.is_set)

    def _scan_worker(
        self,
        folder: Path,
        recursive: bool,
        limit: int,
        forced: Optional[str],
        visibility: str,
        overrides: dict,
        seeding: "core.seed.SeedSettings",
        tmdb_client: "Optional[core.tmdb.TmdbClient]" = None,
        remote_folder: Optional[str] = None,
        data_folder: str = "",
    ) -> None:
        try:
            if remote_folder:
                if self.sftp_session is None:
                    raise ValueError("Seedbox déconnectée.")
                files = self.sftp_session.stage_torrents(remote_folder, folder, recursive, limit, cancel=self.scan_cancel.is_set)
            else:
                files = core.discover_torrents(folder, recursive, cancel=self.scan_cancel.is_set)
            self._check_scan_cancel()
            total = len(files)
            if not total:
                self.queue.put(("scan_phase", "Aucun .torrent trouvé. Recherche des vidéos du dossier…"))
                media = []
                preview_limit = min(limit or 500, 500)
                if remote_folder:
                    media = self.sftp_session.list_media(remote_folder, core.PACK_VIDEO_EXTENSIONS, preview_limit, cancel=self.scan_cancel.is_set)
                else:
                    for path in folder.rglob("*"):
                        self._check_scan_cancel()
                        if path.suffix.lower() not in core.PACK_VIDEO_EXTENSIONS or path.is_symlink() or not path.is_file():
                            continue
                        media.append((path.relative_to(folder).as_posix(), path.stat().st_size))
                        if len(media) >= preview_limit:
                            break
                    media.sort(key=lambda item: item[0].casefold())
                self._check_scan_cancel()
                self.queue.put(("media_only", media))
                return
            if limit > 0:
                files = files[:limit]

            self.queue.put(("info", f"{total} fichier(s) .torrent trouvé(s) ; analyse de {len(files)}."))
            self.queue.put(("info", f"Filtre : {core.VISIBILITY_LABELS[visibility]}."))
            self.queue.put(("info", f"Seed : {core._seed_label(seeding)}."))

            if self.catalog.has_attribute_info:
                self.queue.put(("scan_phase", "Analyse en cours… Préparation des attributs"))
                automatic = self._create_automatic_lot(folder, files, forced, visibility)
                overrides = dict(overrides)
                for filename, defaults in automatic.items():
                    manual = core.find_override(Path(filename), overrides)
                    if manual:
                        # Keep explicit choices. Name-based guesses for single fields
                        # are also validated by the main category/attribute resolver.
                        continue
                    overrides[filename] = defaults
                self.scan_overrides = dict(overrides)

            filtered = 0
            for index, torrent_path in enumerate(files, start=1):
                self._check_scan_cancel()
                self.queue.put(("progress", (index - 1, len(files))))
                try:
                    relative = torrent_path.relative_to(folder)
                except ValueError:
                    relative = torrent_path

                item = core.build_preview(
                    self.scan_config,
                    torrent_path,
                    relative,
                    overrides,
                    forced,
                    self.catalog,
                    pack_kind=self.scan_pack_kind,
                )

                if item.meta is not None and not core.matches_visibility(item.meta, visibility):
                    filtered += 1
                else:
                    core.apply_tmdb(item, self.scan_config, tmdb_client, overrides, relative)
                    self._check_scan_cancel()
                    if item.tmdb_season_counts:
                        override = overrides.get("hash:" + item.meta.info_hash.lower()) or core.find_override(relative, overrides)
                        core.validate_preview_category(item, self.scan_config, override, forced, self.catalog,
                                                       pack_kind=self.scan_pack_kind)
                    core.apply_site_tmdb(item, self.scan_config)
                    self._check_scan_cancel()
                    self._detect_missing_media_attributes(item, data_folder)
                    self._check_scan_cancel()
                    core.apply_seed_check(item, seeding)
                    self._check_scan_cancel()
                    self.queue.put(("row", item))

            self._check_scan_cancel()
            self.queue.put(("done", (len(files), total, filtered)))
        except Exception as exc:  # noqa: BLE001 - on veut remonter l'erreur à l'UI
            self.queue.put(("cancelled", None) if self.scan_cancel.is_set() else ("fatal", str(exc)))

    def _pump(self) -> None:
        try:
            while True:
                kind, payload = self.queue.get_nowait()
                if self.scanning and self.scan_cancel.is_set():
                    if kind in ("done", "fatal", "media_only"):
                        kind = "cancelled"
                    elif kind in ("row", "progress", "scan_phase"):
                        continue
                if kind == "cancelled":
                    self.scan_progress.stop()
                    self.scan_progress.configure(mode="determinate", value=0)
                    self.scanning = False
                    self.seed_scan_signature = None
                    note = "Analyse annulée. Relancez Analyser avant publication."
                    if self.sftp_scan and not self.sftp_session:
                        note += " Reconnectez la seedbox si nécessaire."
                    self.status_var.set(note)
                    self.detail_title_var.set("Analyse annulée")
                    self.log_line(note)
                    self._refresh_buttons()
                    if self.close_after_scan:
                        self.close_app()
                        return
                elif kind == "row":
                    self._insert_row(payload)
                elif kind == "media_only":
                    self.media_only = list(payload)
                    self.scan_progress.stop()
                    self.scan_progress.configure(mode="determinate", value=0)
                    for name, size in payload:
                        self.tree.insert("", "end", values=(name, "", "", core.human_size(size), 1, "", "", "Torrent à créer"))
                    hint = (
                        f"{len(payload)} vidéo(s) affichée(s). Aucun .torrent trouvé. Créez-le dans Outils médias."
                        if payload else "Aucun .torrent ni aucune vidéo trouvée dans le dossier sélectionné."
                    )
                    self.detail_title_var.set("Vidéos trouvées — créez ou récupérez le fichier .torrent")
                    self.detail_description.configure(state="normal")
                    self.detail_description.delete("1.0", "end")
                    self.detail_description.insert("1.0", "Le dossier contient des vidéos mais aucun torrent. Si ruTorrent a terminé sa création, enregistrez le .torrent dans ce dossier, puis relancez Analyser. Vous pouvez aussi exporter la liste des vidéos en CSV dès maintenant.")
                    self.detail_description.configure(state="disabled")
                    self.status_var.set(hint)
                    self.log_line(hint)
                    self.scanning = False
                    self._refresh_buttons()
                elif kind == "client_result":
                    self.log_line(str(payload))
                elif kind == "sftp_creation_progress":
                    self.status_var.set(f"{payload} % — Création du torrent via SFTP")
                elif kind == "created_folder":
                    destination, data_folder = payload
                    self.folder_var.set(destination)
                    if data_folder:
                        self.data_var.set(data_folder)
                elif kind == "client_done":
                    self.client_sending = False
                    self.status_var.set(str(payload))
                    self._refresh_buttons()
                elif kind == "info":
                    self.log_line(str(payload))
                elif kind == "scan_phase":
                    self.status_var.set(str(payload))
                elif kind == "progress":
                    done, total = payload
                    if str(self.scan_progress.cget("mode")) == "indeterminate":
                        self.scan_progress.stop()
                    percent = 100 * done // total
                    self.scan_progress.configure(mode="determinate", value=percent)
                    self.status_var.set(f"{percent} % — Analyse en cours, torrent {done + 1}/{total}")
                elif kind == "done":
                    done, total, filtered = payload
                    self.scan_progress.stop()
                    self.scan_progress.configure(mode="determinate", value=100 if done else 0)
                    invalid = sum(1 for row in self.rows if row.invalid_format)
                    errors = sum(1 for row in self.rows if row.error and not row.invalid_format)
                    self.log_line(
                        f"Terminé : {done} inspecté(s), {filtered} filtré(s), "
                        f"{invalid} format(s) invalide(s), {errors} erreur(s)."
                    )
                    if self.seeding.enabled:
                        verified = sum(bool(row.seed_note) for row in self.rows)
                        self.log_line(f"Seed : {verified} fiche(s) vérifiée(s). Sélectionnez une ligne pour le détail.")
                    ready = sum(1 for row in self.rows if self._sendable(row))
                    hint = (
                        f"{ready} prêt(s) à publier : cliquez sur « Publier… »."
                        if self.connected
                        else "aucun envoi effectué (identifiez-vous pour publier)."
                    )
                    self.status_var.set(
                        f"{done} inspecté(s) — {filtered} filtré(s) — "
                        f"{invalid} format(s) invalide(s) — {errors} erreur(s) — {hint}"
                    )
                    self.scanning = False
                    if not self.tree.selection():
                        if len(self.rows) == 1:
                            iid = self.iid_by_item[id(self.rows[0])]
                            self.tree.selection_set(iid)
                            self._on_select()
                        else:
                            self.detail_title_var.set("Sélectionnez une ligne…")
                    self._refresh_buttons()
                elif kind == "fatal":
                    self.scan_progress.stop()
                    self.scan_progress.configure(mode="determinate", value=0)
                    self.log_line(f"Erreur : {payload}")
                    self.status_var.set("Erreur pendant l'analyse.")
                    self.seed_scan_signature = None
                    self.scanning = False
                    self._refresh_buttons()
                elif kind == "connect_failed":
                    self.account_var.set("Échec de la connexion.")
                    self.connect_button.configure(state="normal")
                    self.log_line(f"Connexion refusée : {payload}")
                    messagebox.showerror("Connexion impossible", str(payload))
                elif kind == "update_result":
                    self._on_update_result(*payload)
                elif kind == "update_progress":
                    self.status_var.set(str(payload))
                elif kind == "update_error":
                    self.updating = False
                    self.log_line(str(payload))
                    self.status_var.set(str(payload))
                elif kind == "update_installed":
                    self._on_update_installed(*payload)
                elif kind == "connected":
                    self._on_connected(*payload)
                elif kind == "startup_sftp":
                    self.client_sending = False
                    self.sftp_session = payload
                    self.status_var.set("Seedbox connectée automatiquement." if payload else "Connexion automatique seedbox impossible. Utilisez Seedbox…")
                    self._refresh_buttons()
                    self._connect_account_at_startup()
                elif kind == "publish_progress":
                    index, total, name = payload
                    self.status_var.set(f"Publication {index}/{total} : {name}…")
                elif kind == "published":
                    item, result = payload
                    self.log_line(f"  {item.path.name} : {result.label}")
                    iid = self.iid_by_item.get(id(item))
                    if iid and self.tree.exists(iid):
                        self.tree.set(iid, "warning", result.label)
                        ok = result.counter in ("sent", "pending", "probable")
                        self.tree.item(iid, tags=("sent",) if ok else ("failed",))
                elif kind == "publish_blocked":
                    self.upload_blocked = str(payload)
                    self.log_line(f"Lot arrêté : {payload}")
                    messagebox.showwarning("Publication refusée par le site", str(payload))
                elif kind == "publish_done":
                    counters, report_path, stopped = payload
                    labels = {"sent": "en ligne", "pending": "en attente de validation",
                              "probable": "probablement publiés", "duplicate": "doublons", "failed": "échecs"}
                    summary = ", ".join(
                        f"{labels.get(key, key)} : {value}" for key, value in sorted(counters.items())
                    ) or "aucun envoi"
                    self.log_line(("Publication arrêtée" if stopped else "Publication terminée") + f" — {summary}.")
                    self.log_line(f"Rapport : {report_path}")
                    self.status_var.set(("Arrêté" if stopped else "Terminé") + f" — {summary}.")
                    self.publishing = False
                    self._refresh_buttons()
        except queue.Empty:
            pass

        try:
            self.root.after(80, self._pump)
        except tk.TclError:
            pass

    def _insert_row(self, item: core.PreviewItem) -> None:
        self.rows.append(item)
        meta = item.meta

        if item.invalid_format:
            values = (
                item.path.name,
                "",
                "⚠ format invalide",
                "",
                "",
                "",
                "",
                item.error or "",
            )
            iid = self.tree.insert("", "end", values=values, tags=("invalid",))
            self.item_by_iid[iid] = item
            self.iid_by_item[id(item)] = iid
            self.log_line(f"  ⚠ {item.path.name} : {item.error}")
            return

        if item.error or meta is None:
            values = (
                item.path.name,
                item.title,
                "⚠ " + (item.category_slug or "erreur"),
                core.human_size(meta.size) if meta else "",
                meta.file_count if meta else "",
                meta.kind if meta else "",
                meta.info_hash[:16] + "…" if meta else "",
                item.error or "",
            )
            iid = self.tree.insert("", "end", values=values, tags=("error",))
            self.item_by_iid[iid] = item
            self.iid_by_item[id(item)] = iid
            self.log_line(f"  ✗ {item.path.name} : {item.error}")
            return

        values = (
            item.path.name,
            item.title,
            item.category_slug,
            core.human_size(meta.size),
            meta.file_count,
            meta.kind,
            meta.info_hash[:16] + "…",
            "",
        )
        tags = () if meta.private else ("public",)
        iid = self.tree.insert("", "end", values=values, tags=tags)
        self.item_by_iid[iid] = item
        self.iid_by_item[id(item)] = iid

    def edit_selected_title(self) -> None:
        if self.scanning or self.publishing or self.client_sending:
            return
        selected = self.tree.selection()
        item = self.item_by_iid.get(selected[0]) if selected else None
        if item is None or item.meta is None:
            messagebox.showinfo("Titre Veldra", "Sélectionnez un torrent analysé.")
            return
        window = tk.Toplevel(self.root)
        window.title("Titre Veldra")
        window.transient(self.root)
        frame = ttk.Frame(window, padding=12)
        frame.pack(fill="both", expand=True)
        draft = tk.StringVar(value=item.title)
        entry = ttk.Entry(frame, textvariable=draft, width=70)
        entry.pack(fill="x")
        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=(8, 0))

        def propose():
            draft.set(core.suggest_veldra_title(item) or item.title)
            entry.focus_set()

        def apply(_event=None):
            title = draft.get().strip()
            if not 1 <= len(title) <= 255 or any(ord(char) < 32 or ord(char) == 127 for char in title):
                messagebox.showwarning("Titre invalide", "Saisissez un titre de 1 à 255 caractères sur une seule ligne.", parent=window)
                return
            item.title = title
            self.tree.set(selected[0], "title", title)
            self._on_select()
            window.destroy()

        ttk.Button(controls, text="Reprendre le titre proposé", command=propose).pack(side="left")
        ttk.Button(controls, text="Valider le titre", command=apply).pack(side="right")
        window.bind("<Return>", apply)
        window.bind("<Escape>", lambda _event: window.destroy())
        window.grab_set()
        entry.focus_set()

    def edit_selected_attributes(self) -> None:
        if self.scanning or self.publishing or self.client_sending:
            return
        selected = self.tree.selection()
        item = self.item_by_iid.get(selected[0]) if selected else None
        if item is None or item.meta is None or item.category_id is None:
            messagebox.showinfo("Attributs", "Sélectionnez un torrent analysé.")
            return
        category = self.catalog.categories.get(item.category_id)
        if not self.connected or category is None or not category.can_upload or not category.groups:
            messagebox.showwarning("Attributs", "Connectez Veldra et choisissez une catégorie autorisée.")
            return
        if item.error and item.error != item.category_error:
            messagebox.showwarning("Attributs", item.error)
            return
        window = tk.Toplevel(self.root)
        window.title("Corriger les attributs — " + item.title)
        window.transient(self.root)
        frame = ttk.Frame(window, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=item.error or "Vérifiez les attributs avant publication.",
                  wraplength=500, justify="left").pack(anchor="w", pady=(0, 10))
        body = ttk.Frame(frame)
        body.pack(fill="both", expand=True)
        choices = []
        for group in category.groups:
            if not group.values:
                continue
            ttk.Label(body, text=group.label + (" *" if group.required else "")).pack(anchor="w")
            ids = list(group.values)
            labels = [group.values[value][1] for value in ids]
            if group.multiple:
                chooser = tk.Listbox(body, selectmode="multiple", exportselection=False, height=min(4, len(ids)))
                for index, (value, label) in enumerate(zip(ids, labels)):
                    chooser.insert("end", label)
                    if value in item.attribute_ids:
                        chooser.selection_set(index)
                chooser.pack(fill="x", pady=(0, 5))
            else:
                chooser = ttk.Combobox(body, values=["— Choisir —"] + labels, state="readonly")
                chooser.current(next((i+1 for i, value in enumerate(ids) if value in item.attribute_ids), 0))
                chooser.pack(fill="x", pady=(0, 5))
            choices.append((group, ids, chooser))
        common_source = tk.BooleanVar(value=False)
        ttk.Checkbutton(frame, text="Appliquer cette source aux autres torrents de même catégorie qui en manquent", variable=common_source).pack(anchor="w", pady=4)
        def apply():
            tokens = []
            for group, ids, chooser in choices:
                indexes = chooser.curselection() if group.multiple else (() if chooser.current() <= 0 else (chooser.current()-1,))
                tokens.extend(str(ids[i]) for i in indexes)
            override = {"category": str(category.id), "attributes": ",".join(tokens)}
            try:
                core.resolve_attributes(self.scan_config, override, item.title, category.id,
                                        self.catalog, item.meta)
            except ValueError as exc:
                messagebox.showwarning("Attributs à compléter", str(exc), parent=window)
                return
            key = "hash:" + item.meta.info_hash.lower()
            self.scan_overrides[key] = override
            item.attribute_input = override["attributes"]
            core.validate_preview_category(item, self.scan_config, override, str(category.id), self.catalog)
            if item.error:
                messagebox.showwarning("Attributs", item.error, parent=window)
                return
            if common_source.get():
                source_group = next((group for group in category.groups if group.slug == "source"), None)
                source_ids = [int(token) for token in tokens if source_group and int(token) in source_group.values]
                if source_ids:
                    for other in self.rows:
                        if other is item or not other.meta or other.category_id != category.id or not other.category_error:
                            continue
                        if any(value in source_group.values for value in other.attribute_ids):
                            continue
                        merged = list(other.attribute_ids) + source_ids
                        other_override = {"category": str(category.id), "attributes": ",".join(map(str, merged))}
                        other.attribute_input = other_override["attributes"]
                        self.scan_overrides["hash:" + other.meta.info_hash.lower()] = other_override
            window.destroy()
            # Revalidate the existing lot and any seed check that was skipped due to missing attributes.
            previous = tuple(self.rows)
            self.scan_cancel.clear()
            self.scanning = True
            self.tree.delete(*self.tree.get_children())
            self.rows.clear()
            self.item_by_iid.clear()
            self.iid_by_item.clear()
            self.status_var.set("Vérification des attributs et du seed…")
            self._refresh_buttons()
            threading.Thread(target=self._revalidate_rows, args=(previous, self.folder), daemon=True).start()
        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=(10, 0))
        ttk.Button(controls, text="Valider les attributs", command=apply).pack(side="right")
        ttk.Button(controls, text="Annuler", command=window.destroy).pack(side="right", padx=6)
        window.grab_set()

    def show_full_description(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("Description – Veldra")
        window.transient(self.root)
        window.geometry("720x480")
        window.minsize(360, 240)
        frame = ttk.Frame(window, padding=10)
        frame.pack(fill="both", expand=True)
        ttk.Button(frame, text="Fermer", command=window.destroy).pack(side="bottom", anchor="e", pady=5)
        body = ttk.Frame(frame)
        body.pack(fill="both", expand=True)
        text = tk.Text(body, wrap="word", font=("DejaVu Sans", 10))
        scroll = ttk.Scrollbar(body, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        text.insert("1.0", self.detail_description.get("1.0", "end-1c"))
        text.configure(state="disabled")
        window.bind("<Escape>", lambda _event: window.destroy())

    def show_selected_nfo(self) -> None:
        selection = self.tree.selection()
        if not selection and len(self.rows) == 1:
            iid = self.iid_by_item[id(self.rows[0])]
            self.tree.selection_set(iid)
            selection = (iid,)
        item = self.item_by_iid.get(selection[0]) if selection else None
        if not item or not item.nfo:
            messagebox.showinfo("Données techniques", "Sélectionnez une ligne avec un NFO détecté. Si vous venez de le créer, relancez l’analyse.")
            return
        try:
            report = self._read_nfo(item.nfo)
        except (OSError, ValueError):
            messagebox.showerror("Données techniques", "Impossible de relire ce NFO. Relancez l’analyse.")
            return
        window = tk.Toplevel(self.root)
        window.title("Données techniques — " + item.nfo.name)
        window.transient(self.root)
        frame = ttk.Frame(window, padding=10)
        frame.pack(fill="both", expand=True)
        text = tk.Text(frame, width=92, height=26, wrap="word")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        text.insert("1.0", report)
        text.configure(state="disabled")

    @staticmethod
    def _read_nfo(path: Path) -> str:
        content = core.read_regular_file(path, core.MAX_NFO_BYTES)
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("cp437")
        return text.replace("\r\n", "\n").replace("\r", "\n")

    def open_published_torrent(self) -> None:
        selected = self.tree.selection()
        item = self.item_by_iid.get(selected[0]) if selected else None
        if not self.connected or not item or not item.meta:
            messagebox.showinfo("Fiche Veldra", "Connectez Veldra et sélectionnez un torrent publié.")
            return
        try:
            state = core.load_state(self.state_path)
        except (SystemExit, OSError) as exc:
            messagebox.showerror("Fiche Veldra", str(exc))
            return
        entry = state["uploads"].get(item.meta.info_hash, {})
        torrent_id = core._int_or_none(entry.get("id")) if isinstance(entry, dict) else None
        if not torrent_id or torrent_id < 1:
            messagebox.showinfo("Fiche Veldra", "Aucun numéro de fiche dans l’historique local.")
            return
        webbrowser.open(f"{self.config.base_url}/torrents/{torrent_id}")

    def _on_select(self, _event: object = None) -> None:
        selection = self.tree.selection()
        if not selection:
            return

        item = self.item_by_iid.get(selection[0])
        if item is None:
            return

        meta = item.meta
        self.detail_title_var.set(("⚠ " if item.error else "") + (item.title or item.path.name))
        if item.error:
            self.status_var.set(item.error)
        self.detail_hash_var.set(f"info_hash : {meta.info_hash}" if meta else "")

        if item.invalid_format:
            self.detail_title_var.set("⚠ Format torrent invalide")
            self.detail_meta_var.set(
                "Ce fichier ne respecte pas le format torrent demandé.\n"
                + (item.error or "")
                + "\n\nCorrigez le .torrent avant de le publier."
            )
            self.detail_hash_var.set("")
            self.detail_files_var.set(f"fichier : {item.path}")
        elif meta is None:
            self.detail_meta_var.set(item.error or "Fichier illisible.")
            self.detail_files_var.set(f"fichier : {item.path}")
        else:
            self.detail_meta_var.set(
                f"{core.human_size(meta.size)} · {meta.file_count} fichier(s) · "
                f"{meta.kind} · catégorie {item.category_slug}\n"
                f"{meta.piece_count} pièce(s) de {core.human_size(meta.piece_length)}"
            )
            extras: list[str] = []
            if item.error:
                extras.append("Erreur : " + item.error)
            extras.append(f"NFO : {item.nfo.name}" if item.nfo else "NFO : aucun")
            extras.append(
                f"captures locales : {', '.join(p.name for p in item.screenshots)}"
                if item.screenshots
                else "captures locales : aucune (voir la fiche pour celles du site)"
            )
            if item.tmdb_note:
                extras.append(item.tmdb_note)
            if item.seed_note:
                extras.append(f"seed : {item.seed_note}")
            if item.attribute_labels:
                extras.append(f"attributs : {', '.join(item.attribute_labels)}")
            if meta.announce:
                extras.append(f"annonce : {core.mask_announce(meta.announce)}")
            extras.append(f"fichier : {item.path}")
            self.detail_files_var.set("\n".join(extras))

        self.detail_description.configure(state="normal")
        self.detail_description.delete("1.0", "end")
        if not item.description and item.extra.get("tmdb_lookup"):
            shown = "(remplie par le site à partir de la fiche TMDB)"
        else:
            shown = item.description or "(aucune description)"
        self.detail_description.insert("1.0", shown)
        self.detail_description.configure(state="disabled")

    def export_csv(self) -> None:
        if not self.rows and not self.media_only:
            messagebox.showinfo("Rien à exporter", "Sélectionnez un dossier, puis lancez Analyser.")
            return

        suggested = f"apercu-veldra-{datetime.now():%Y%m%d-%H%M%S}.csv"
        chosen = filedialog.asksaveasfilename(
            title="Exporter le lot en CSV",
            defaultextension=".csv",
            initialfile=suggested,
            filetypes=[("CSV", "*.csv")],
        )
        if not chosen:
            return

        folder = self.folder
        with open(chosen, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                [
                    "file",
                    "status",
                    "title",
                    "category",
                    "description",
                    "attributes",
                    "tmdb_id",
                    "tmdb_type",
                    "imdb_id",
                    "tvdb_id",
                    "size_bytes",
                    "files",
                    "private",
                    "info_hash",
                    "error",
                ]
            )
            if not self.rows:
                source = self.folder_var.get().strip()
                for name, size in self.media_only:
                    title = Path(name).stem
                    try:
                        category = self.catalog.slug_for(core.resolve_category_id(
                            self.scan_config, None, self.scan_category, title, self.catalog))
                    except ValueError:
                        category = ""
                    writer.writerow(core.csv_safe_row([
                        name + ".torrent", "torrent_a_creer", title, category, "", "", "", "", "", "",
                        size, 1, "", "", "Aucun .torrent trouvé ; métadonnées et seed non vérifiés."
                    ]))
            for item in self.rows:
                meta = item.meta
                try:
                    relative = item.path.relative_to(folder) if folder else item.path
                except ValueError:
                    relative = item.path
                if item.invalid_format:
                    status = "invalid"
                elif item.error or meta is None:
                    status = "erreur"
                else:
                    status = "valide"
                writer.writerow(core.csv_safe_row(
                    [
                        relative.as_posix(),
                        status,
                        item.title,
                        item.category_slug,
                        item.description,
                        (",".join(map(str, item.attribute_ids)) if self.catalog.has_attribute_info else "")
                        or item.attribute_input or ",".join(map(str, item.attribute_ids)),
                        item.extra.get("tmdb_id", ""),
                        item.extra.get("tmdb_type", ""),
                        item.extra.get("imdb_id", ""),
                        item.extra.get("tvdb_id", ""),
                        meta.size if meta else "",
                        meta.file_count if meta else "",
                        "oui" if meta and meta.private else "non",
                        meta.info_hash if meta else "",
                        item.error or "",
                    ]
                ))

        self.log_line(f"CSV exporté : {chosen}")
        self.status_var.set(f"CSV exporté : {chosen}")

    # ---------------------------------------------------------------- aide

    def show_help(self) -> None:
        messagebox.showinfo(
            "Mode d'emploi",
            "1. Choisissez le dossier qui contient vos .torrent.\n"
            "2. Choisissez le type (tous, privés, publics), puis laissez\n"
            "   « Auto (règles) » ou imposez une catégorie.\n"
            "3. Cliquez sur « Analyser » : rien n'est envoyé.\n\n"
            "Pour publier :\n"
            "4. Collez votre jeton API (Réglages → Accès et API, portée\n"
            "   « Publier des torrents ») et cliquez sur « Se connecter ».\n"
            "   L'analyse est relancée avec les catégories du site.\n"
            "5. Cliquez sur « Publier… » et confirmez.\n\n"
            "Les lignes rouges ne sont jamais publiées : format invalide,\n"
            "catégorie, attribut obligatoire ou description manquants.\n"
            "Un CSV facultatif permet de régler titre, catégorie,\n"
            "description et attributs fichier par fichier.\n\n"
            "Le jeton n'est ni affiché, ni enregistré. Les fichiers déjà\n"
            "publiés sont notés dans state.json et ne sont pas renvoyés.",
        )

    def show_about(self) -> None:
        messagebox.showinfo(
            "À propos",
            f"Veldra Upload {core.__version__}\n\n"
            "Client d'upload en masse pour Veldra (API v1).\n"
            "Sans connexion, la fenêtre ne fait aucune requête réseau.\n"
            "Connectée, elle publie après confirmation explicite.\n\n"
            "Compatible Windows, Linux et macOS (Python 3.9+ et Tkinter).",
        )


def launch_gui(
    initial_dir: Optional[Path] = None,
    autoscan: bool = False,
    limit: Optional[int] = None,
    visibility: Optional[str] = None,
) -> None:
    core.configure_stdout()
    root = tk.Tk()
    app = UploadPreviewApp(root, initial_dir, visibility=visibility)
    if limit is not None:
        app.limit_var.set(max(0, int(limit)))
    if autoscan:
        root.after(600, app.start_scan)
    root.mainloop()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Interface de prévisualisation Veldra (hors-ligne).")
    parser.add_argument("folder", nargs="?", type=Path, help="Dossier de .torrent à préremplir.")
    parser.add_argument("--autoscan", action="store_true", help="Lance l'analyse dès l'ouverture.")
    parser.add_argument("--limit", type=int, default=None, help="Nombre de fichiers à analyser (0 = tous).")
    parser.add_argument(
        "--visibility",
        choices=core.VISIBILITIES,
        default=None,
        help="Filtre par défaut : all, private ou public.",
    )
    ns = parser.parse_args()

    launch_gui(ns.folder, autoscan=ns.autoscan, limit=ns.limit, visibility=ns.visibility)
