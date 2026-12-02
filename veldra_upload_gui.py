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
import os
import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# Permet de lancer le fichier depuis n'importe quel dossier (double-clic,
# raccourci Windows, etc.) sans dépendre du répertoire courant.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import veldra_upload as core  # noqa: E402
import veldra_update as updater  # noqa: E402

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
        self.root.minsize(900, 560)

        self.config = self._load_gui_config()
        if visibility:
            try:
                self.config.visibility = core.normalize_visibility(visibility)
            except ValueError:
                pass
        self.queue: "queue.Queue[tuple]" = queue.Queue()
        self.rows: list[core.PreviewItem] = []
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
        self.stop_requested = threading.Event()
        self.iid_by_item: dict[int, str] = {}
        self.seeding = core.seed.SeedSettings()
        self.base_dir = self._base_dir()
        self.state_path = self.base_dir / "state.json"

        self._build_style()
        self._build_menu()
        self._build_widgets()

        default_folder = (
            str(initial_dir)
            if initial_dir and Path(initial_dir).is_dir()
            else os.environ.get("VELDRA_UPLOAD_DIR", "")
        )
        self.folder_var.set(default_folder)
        if default_folder:
            self.folder = Path(default_folder)

        self.root.after(100, self._pump)
        self.updating = False
        if self.config.check_updates:
            self.root.after(1500, lambda: self.check_update(manual=False))

    # ------------------------------------------------------------------ UI

    def _build_style(self) -> None:
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        style.configure(".", font=("DejaVu Sans", 10))
        style.configure("Title.TLabel", font=("DejaVu Sans", 15, "bold"))
        style.configure("Detail.TLabel", font=("DejaVu Sans", 10, "bold"))
        style.configure("Banner.TLabel", background="#23324a", foreground="#eaf2ff", padding=10)
        style.configure("Live.TLabel", background="#7a2e0e", foreground="#fff4ed", padding=10)
        style.configure("Primary.TButton", font=("DejaVu Sans", 10, "bold"))
        style.configure("Treeview", rowheight=24)
        style.configure("Treeview.Heading", font=("DejaVu Sans", 10, "bold"))

    def _build_menu(self) -> None:
        menubar = tk.Menu(self.root)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Choisir un dossier…", accelerator="Ctrl+O", command=self.choose_folder)
        file_menu.add_command(label="Analyser", accelerator="F5", command=self.start_scan)
        file_menu.add_command(label="Publier…", command=self.start_publish)
        file_menu.add_command(label="Exporter le CSV…", accelerator="Ctrl+S", command=self.export_csv)
        file_menu.add_separator()
        file_menu.add_command(label="Quitter", accelerator="Ctrl+Q", command=self.root.destroy)
        menubar.add_cascade(label="Fichier", menu=file_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="Mode d'emploi", command=self.show_help)
        help_menu.add_command(label="Rechercher une mise à jour…", command=lambda: self.check_update(manual=True))
        help_menu.add_command(label="À propos", command=self.show_about)
        menubar.add_cascade(label="Aide", menu=help_menu)

        self.root.config(menu=menubar)

        self.root.bind("<Control-o>", lambda _e: self.choose_folder())
        self.root.bind("<F5>", lambda _e: self.start_scan())
        self.root.bind("<Control-s>", lambda _e: self.export_csv())
        self.root.bind("<Control-q>", lambda _e: self.root.destroy())

    def _build_widgets(self) -> None:
        outer = ttk.Frame(self.root, padding=(14, 10, 14, 10))
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x")
        ttk.Label(header, text="Veldra Upload", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Publication en masse de fichiers .torrent sur Veldra.",
        ).pack(anchor="w", pady=(2, 8))

        self.banner_var = tk.StringVar(value=BANNER_OFFLINE)
        self.banner = ttk.Label(outer, textvariable=self.banner_var, style="Banner.TLabel", anchor="center")
        self.banner.pack(fill="x", pady=(0, 10))

        # Identification : adresse du site et jeton personnel (masqué).
        account = ttk.Labelframe(outer, text="Compte Veldra", padding=(8, 6))
        account.pack(fill="x", pady=(0, 8))
        ttk.Label(account, text="Site :").pack(side="left")
        self.site_var = tk.StringVar(value=self.config.base_url)
        self.site_entry = ttk.Entry(account, textvariable=self.site_var, width=28)
        self.site_entry.pack(side="left", padx=(6, 14))
        ttk.Label(account, text="Jeton API :").pack(side="left")
        # Prérempli depuis VELDRA_API_TOKEN ou config.json, toujours masqué.
        self.token_var = tk.StringVar(value=self.config.token)
        self.token_entry = ttk.Entry(account, textvariable=self.token_var, show="•", width=34)
        self.token_entry.pack(side="left", padx=(6, 10))
        self.connect_button = ttk.Button(
            account, text="Se connecter", style="Primary.TButton", command=self.toggle_connection
        )
        self.connect_button.pack(side="left")
        self.account_var = tk.StringVar(
            value="Jeton : Réglages → Accès et API, portée « Publier des torrents »."
        )
        ttk.Label(account, textvariable=self.account_var).pack(side="left", padx=(12, 0))
        self.token_entry.bind("<Return>", lambda _e: self.toggle_connection())

        # Dossier.
        folder_row = ttk.Frame(outer)
        folder_row.pack(fill="x", pady=(0, 8))
        ttk.Label(folder_row, text="Dossier :", width=10).pack(side="left")
        self.folder_var = tk.StringVar()
        self.folder_entry = ttk.Entry(folder_row, textvariable=self.folder_var)
        self.folder_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(folder_row, text="Parcourir…", command=self.choose_folder).pack(side="left")

        # Données téléchargées : vérification du seed avant l'envoi.
        data_row = ttk.Frame(outer)
        data_row.pack(fill="x", pady=(0, 8))
        ttk.Label(data_row, text="Données :", width=10).pack(side="left")
        self.data_var = tk.StringVar(value=self.config.data_dir or "")
        ttk.Entry(data_row, textvariable=self.data_var).pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(data_row, text="Choisir…", command=self.choose_data_dir).pack(side="left")
        ttk.Label(data_row, text="Vérif. seed :").pack(side="left", padx=(10, 4))
        self.seed_labels = {
            "Rapide (échantillon)": "rapide",
            "Complète (toutes les pièces)": "complet",
            "Tailles seulement": "fichiers",
            "Aucune": "off",
        }
        default_seed = next(
            (label for label, mode in self.seed_labels.items() if mode == self.config.seed_check),
            "Rapide (échantillon)",
        )
        self.seed_var = tk.StringVar(value=default_seed)
        ttk.Combobox(
            data_row, textvariable=self.seed_var, state="readonly", width=26,
            values=list(self.seed_labels),
        ).pack(side="left")

        # Fiches TMDB : aucune, clé personnelle, ou recherche faite par le site.
        tmdb_row = ttk.Frame(outer)
        tmdb_row.pack(fill="x", pady=(0, 8))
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
        self.tmdb_remember_var = tk.BooleanVar(value=core.tmdb.key_file(self._base_dir()).exists())
        ttk.Checkbutton(tmdb_row, text="Mémoriser sur cet ordinateur", variable=self.tmdb_remember_var).pack(
            side="left"
        )
        self.tmdb_hint_var = tk.StringVar(value="")
        ttk.Label(tmdb_row, textvariable=self.tmdb_hint_var).pack(side="left", padx=(10, 0))

        # CSV facultatif : titres, catégories, descriptions, attributs.
        csv_row = ttk.Frame(outer)
        csv_row.pack(fill="x", pady=(0, 8))
        ttk.Label(csv_row, text="CSV :", width=10).pack(side="left")
        self.csv_var = tk.StringVar()
        ttk.Entry(csv_row, textvariable=self.csv_var).pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(csv_row, text="Choisir…", command=self.choose_csv).pack(side="left")
        ttk.Label(csv_row, text="(facultatif : titre, catégorie, description, attributs)").pack(
            side="left", padx=(8, 0)
        )

        # Options.
        options = ttk.Frame(outer)
        options.pack(fill="x", pady=(0, 10))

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

        self.recursive_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(options, text="Sous-dossiers", variable=self.recursive_var).pack(side="left", padx=(0, 18))

        ttk.Label(options, text="Limite :").pack(side="left")
        self.limit_var = tk.IntVar(value=500)
        ttk.Spinbox(options, from_=0, to=100000, increment=100, width=8, textvariable=self.limit_var).pack(
            side="left", padx=(6, 6)
        )
        ttk.Label(options, text="(0 = tous)").pack(side="left", padx=(0, 18))

        # Actions, sur leur propre ligne pour rester visibles.
        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(0, 10))
        options = actions

        self.scan_button = ttk.Button(
            options, text="Analyser", style="Primary.TButton", command=self.start_scan
        )
        self.scan_button.pack(side="left", padx=(0, 8))

        self.publish_button = ttk.Button(
            options, text="Publier…", style="Primary.TButton", command=self.start_publish, state="disabled"
        )
        self.publish_button.pack(side="left", padx=(0, 8))

        self.stop_button = ttk.Button(options, text="Arrêter", command=self.stop_publish, state="disabled")
        self.stop_button.pack(side="left", padx=(0, 8))

        self.export_button = ttk.Button(options, text="Exporter le CSV…", command=self.export_csv)
        self.export_button.pack(side="left")

        # Tableau + panneau de détail.
        split = ttk.Panedwindow(outer, orient="horizontal")
        split.pack(fill="both", expand=True)

        table_frame = ttk.Frame(split)
        split.add(table_frame, weight=4)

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
            anchor="w", fill="x", pady=(0, 6)
        )

        ttk.Label(details, text="Description qui serait envoyée :").pack(anchor="w")
        self.detail_description = tk.Text(
            details, height=8, wrap="word", state="disabled", font=("DejaVu Sans", 9)
        )
        self.detail_description.pack(fill="both", expand=True, pady=(4, 8))

        self.detail_files_var = tk.StringVar(value="")
        ttk.Label(details, textvariable=self.detail_files_var, wraplength=360, justify="left").pack(
            anchor="w", fill="x"
        )

        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        # Journal.
        log_frame = ttk.Labelframe(outer, text="Journal", padding=6)
        log_frame.pack(fill="x", pady=(10, 0))
        self.log = tk.Text(log_frame, height=7, wrap="word", state="disabled", font=("DejaVu Sans Mono", 9))
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=log_scroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

        # Barre d'état.
        self.status_var = tk.StringVar(value="Prêt. Choisissez un dossier puis lancez l'analyse.")
        ttk.Label(outer, textvariable=self.status_var, anchor="w").pack(fill="x", pady=(8, 0))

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

    def choose_csv(self) -> None:
        chosen = filedialog.askopenfilename(
            title="CSV de réglages par fichier",
            filetypes=[("CSV", "*.csv"), ("Tous les fichiers", "*.*")],
        )
        if chosen:
            self.csv_var.set(chosen)

    # ------------------------------------------------------- identification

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
        self.account = account
        self.upload_blocked = account.blocking_reason()
        self.config.base_url = site
        self.config.token = token
        self.catalog = catalog
        self.connected = True
        self.username = username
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
        if self.rows and self.folder:
            self.log_line("Nouvelle analyse avec les catégories et attributs du site…")
            self.start_scan()
        self._refresh_buttons()

    def _disconnect(self) -> None:
        self.connected = False
        self.username = ""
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
                f"Téléchargez-la sur :\n{release.page_url}",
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
        busy = self.scanning or self.publishing
        self.scan_button.configure(state="disabled" if busy else "normal")
        self.export_button.configure(state="disabled" if busy else "normal")
        can_publish = self.connected and not busy and not self.upload_blocked and any(self._sendable(row) for row in self.rows)
        self.publish_button.configure(state="normal" if can_publish else "disabled")
        self.stop_button.configure(state="normal" if self.publishing else "disabled")
        self.connect_button.configure(state="disabled" if busy else "normal")

    # ----------------------------------------------------------- publication

    def _sendable(self, item: core.PreviewItem) -> bool:
        return item.meta is not None and item.error is None and item.category_id is not None

    def start_publish(self) -> None:
        if not self.connected or self.publishing or self.scanning:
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

        candidates = [row for row in self.rows if self._sendable(row)]
        already = [row for row in candidates if row.meta.info_hash in uploads]  # type: ignore[union-attr]
        to_send = [row for row in candidates if row.meta.info_hash not in uploads]  # type: ignore[union-attr]
        if not to_send:
            messagebox.showinfo(
                "Rien à publier",
                "Aucun fichier valide à publier"
                + (f" ({len(already)} déjà traité(s) d'après state.json)." if already else "."),
            )
            return

        blocked = len(self.rows) - len(candidates)
        who = f" avec le compte {self.username}" if self.username else ""
        minutes = len(to_send) * max(self.config.delay_seconds, 0) / 60
        confirmed = messagebox.askyesno(
            "Confirmer la publication",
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
            icon="warning",
            default="no",
        )
        if not confirmed:
            self.log_line("Publication annulée : rien n'a été envoyé.")
            return

        report_path = self.base_dir / f"upload-report-{datetime.now():%Y%m%d-%H%M%S}.csv"
        self.publishing = True
        self.stop_requested.clear()
        self._refresh_buttons()
        self.log_line(f"Publication de {len(to_send)} fichier(s)… rapport : {report_path}")
        threading.Thread(
            target=self._publish_worker, args=(to_send, state, report_path), daemon=True
        ).start()

    def stop_publish(self) -> None:
        if self.publishing:
            self.stop_requested.set()
            self.log_line("Arrêt demandé : le fichier en cours se termine, puis la publication s'arrête.")

    def _publish_worker(self, items: list[core.PreviewItem], state: dict, report_path: Path) -> None:
        counters: dict[str, int] = {}
        self._published_ids: list = []
        report = core.Report(report_path)
        try:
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
        if self.scanning:
            return

        folder = Path(self.folder_var.get().strip())
        if not folder.is_dir():
            messagebox.showerror("Dossier introuvable", f"Le dossier n'existe pas :\n{folder}")
            return

        self.folder = folder
        self.scanning = True
        self._refresh_buttons()
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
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
        self.log_line(f"Analyse de {folder} …")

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
        seed_config.data_dir = data_text or None
        seed_config.seed_check = self.seed_labels.get(self.seed_var.get(), "rapide")
        try:
            seeding = core.seed_settings(seed_config)
        except core.seed.SeedError as exc:
            messagebox.showerror("qBittorrent", str(exc))
            self.scanning = False
            self._refresh_buttons()
            return
        if data_text and not Path(data_text).is_dir():
            messagebox.showerror("Dossier des données introuvable", data_text)
            self.scanning = False
            self._refresh_buttons()
            return
        self.seeding = seeding
        ok, tmdb_client = self._tmdb_client_for_scan()
        if not ok:
            self.scanning = False
            self._refresh_buttons()
            return

        worker = threading.Thread(
            target=self._scan_worker,
            args=(folder, recursive, limit, forced, visibility, overrides, seeding, tmdb_client),
            daemon=True,
        )
        worker.start()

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
    ) -> None:
        try:
            files = core.discover_torrents(folder, recursive)
            total = len(files)
            if limit > 0:
                files = files[:limit]

            self.queue.put(("info", f"{total} fichier(s) .torrent trouvé(s) ; analyse de {len(files)}."))
            self.queue.put(("info", f"Filtre : {core.VISIBILITY_LABELS[visibility]}."))
            self.queue.put(("info", f"Seed : {core._seed_label(seeding)}."))

            filtered = 0
            for index, torrent_path in enumerate(files, start=1):
                try:
                    relative = torrent_path.relative_to(folder)
                except ValueError:
                    relative = torrent_path

                item = core.build_preview(
                    self.config,
                    torrent_path,
                    relative,
                    overrides,
                    forced,
                    self.catalog,
                )

                if item.meta is not None and not core.matches_visibility(item.meta, visibility):
                    filtered += 1
                else:
                    core.apply_tmdb(item, self.config, tmdb_client, overrides, relative)
                    core.apply_site_tmdb(item, self.config)
                    core.apply_seed_check(item, seeding)
                    self.queue.put(("row", item))

                if index % 25 == 0 or index == len(files):
                    self.queue.put(("progress", (index, len(files))))

            self.queue.put(("done", (len(files), total, filtered)))
        except Exception as exc:  # noqa: BLE001 - on veut remonter l'erreur à l'UI
            self.queue.put(("fatal", str(exc)))

    def _pump(self) -> None:
        try:
            while True:
                kind, payload = self.queue.get_nowait()

                if kind == "row":
                    self._insert_row(payload)
                elif kind == "info":
                    self.log_line(str(payload))
                elif kind == "progress":
                    done, total = payload
                    self.status_var.set(f"Analyse… {done}/{total}")
                elif kind == "done":
                    done, total, filtered = payload
                    invalid = sum(1 for row in self.rows if row.invalid_format)
                    errors = sum(1 for row in self.rows if row.error and not row.invalid_format)
                    self.log_line(
                        f"Terminé : {done} inspecté(s), {filtered} filtré(s), "
                        f"{invalid} format(s) invalide(s), {errors} erreur(s)."
                    )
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
                    self.detail_title_var.set("Sélectionnez une ligne…")
                    self._refresh_buttons()
                elif kind == "fatal":
                    self.log_line(f"Erreur : {payload}")
                    self.status_var.set("Erreur pendant l'analyse.")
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
                "",
                "⚠ erreur",
                "",
                "",
                "",
                "",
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

    def _on_select(self, _event: object = None) -> None:
        selection = self.tree.selection()
        if not selection:
            return

        item = self.item_by_iid.get(selection[0])
        if item is None:
            return

        meta = item.meta
        self.detail_title_var.set(item.title or item.path.name)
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
            extras.append(f"NFO : {item.nfo.name}" if item.nfo else "NFO : aucun")
            extras.append(
                f"captures : {', '.join(p.name for p in item.screenshots)}"
                if item.screenshots
                else "captures : aucune"
            )
            if item.tmdb_note:
                extras.append(item.tmdb_note)
            if item.seed_note:
                extras.append(f"seed : {item.seed_note}")
            if item.attribute_labels:
                extras.append(f"attributs : {', '.join(item.attribute_labels)}")
            if meta.announce:
                # La clé personnelle (passkey) de l'annonce n'est jamais affichée.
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
        if not self.rows:
            messagebox.showinfo("Rien à exporter", "Lancez d'abord une analyse.")
            return

        suggested = f"apercu-veldra-{datetime.now():%Y%m%d-%H%M%S}.csv"
        chosen = filedialog.asksaveasfilename(
            title="Exporter l'aperçu en CSV",
            defaultextension=".csv",
            initialfile=suggested,
            filetypes=[("CSV", "*.csv"), ("Tous les fichiers", "*.*")],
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
                    "size_bytes",
                    "files",
                    "private",
                    "info_hash",
                    "error",
                ]
            )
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
