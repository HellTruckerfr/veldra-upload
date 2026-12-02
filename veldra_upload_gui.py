#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Interface graphique de prévisualisation pour Veldra Upload.

Cette fenêtre est **strictement hors-ligne** :
  - elle lit les .torrent sur le disque ;
  - elle ne fait aucune requête réseau ;
  - elle n'envoie aucun fichier.

Elle sert à voir ce que le client d'upload en masse proposerait : titre,
catégorie, taille, nombre de fichiers, caractère privé/public, info_hash.
Le bouton « Exporter le CSV » produit un fichier réutilisable pour un import
réel lancé ensuite, explicitement, en ligne de commande.

Compatible Windows et Linux : Tkinter est fourni avec Python (sous Linux,
installer `python3-tk` si nécessaire).
"""

from __future__ import annotations

import csv
import os
import queue
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# Permet de lancer le fichier depuis n'importe quel dossier (double-clic,
# raccourci Windows, etc.) sans dépendre du répertoire courant.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import veldra_upload as core  # noqa: E402

APP_TITLE = "Veldra Upload — prévisualisation hors-ligne"
BANNER_TEXT = (
    "MODE SIMULATION  ·  lecture locale uniquement  ·  aucun envoi  ·  aucune connexion au site"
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
        self.root.geometry("1180x760")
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

    # ------------------------------------------------------------------ UI

    def _build_style(self) -> None:
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        style.configure(".", font=("DejaVu Sans", 10))
        style.configure("Title.TLabel", font=("DejaVu Sans", 15, "bold"))
        style.configure("Detail.TLabel", font=("DejaVu Sans", 10, "bold"))
        style.configure("Banner.TLabel", background="#23324a", foreground="#eaf2ff", padding=10)
        style.configure("Primary.TButton", font=("DejaVu Sans", 10, "bold"))
        style.configure("Treeview", rowheight=24)
        style.configure("Treeview.Heading", font=("DejaVu Sans", 10, "bold"))

    def _build_menu(self) -> None:
        menubar = tk.Menu(self.root)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Choisir un dossier…", accelerator="Ctrl+O", command=self.choose_folder)
        file_menu.add_command(label="Analyser (simulation)", accelerator="F5", command=self.start_scan)
        file_menu.add_command(label="Exporter le CSV…", accelerator="Ctrl+S", command=self.export_csv)
        file_menu.add_separator()
        file_menu.add_command(label="Quitter", accelerator="Ctrl+Q", command=self.root.destroy)
        menubar.add_cascade(label="Fichier", menu=file_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="Mode d'emploi", command=self.show_help)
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
            text="Analyse d'un dossier de .torrent avant publication — démonstration sans envoi.",
        ).pack(anchor="w", pady=(2, 8))

        banner = ttk.Label(outer, text=BANNER_TEXT, style="Banner.TLabel", anchor="center")
        banner.pack(fill="x", pady=(0, 10))

        # Dossier.
        folder_row = ttk.Frame(outer)
        folder_row.pack(fill="x", pady=(0, 8))
        ttk.Label(folder_row, text="Dossier :", width=10).pack(side="left")
        self.folder_var = tk.StringVar()
        self.folder_entry = ttk.Entry(folder_row, textvariable=self.folder_var)
        self.folder_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(folder_row, text="Parcourir…", command=self.choose_folder).pack(side="left")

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

        self.scan_button = ttk.Button(
            options, text="Analyser (simulation)", style="Primary.TButton", command=self.start_scan
        )
        self.scan_button.pack(side="left", padx=(0, 8))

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
            "warning": ("Avertissement", 300),
        }
        for key, (label, width) in headings.items():
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, minwidth=55, stretch=(key in ("file", "title", "warning")))

        self.tree.tag_configure("error", foreground="#b42318")
        self.tree.tag_configure("invalid", foreground="#b42318", background="#fee4e2")
        self.tree.tag_configure("public", foreground="#1d4ed8")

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

    def _load_gui_config(self) -> core.Config:
        # Exécutable autonome : la configuration se trouve à côté du .exe, pas
        # dans le dossier temporaire où il se décompresse.
        if getattr(sys, "frozen", False):
            base = Path(sys.executable).resolve().parent
        else:
            base = Path(__file__).resolve().parent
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

    def start_scan(self) -> None:
        if self.scanning:
            return

        folder = Path(self.folder_var.get().strip())
        if not folder.is_dir():
            messagebox.showerror("Dossier introuvable", f"Le dossier n'existe pas :\n{folder}")
            return

        self.folder = folder
        self.scanning = True
        self.scan_button.configure(state="disabled")
        self.export_button.configure(state="disabled")
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        self.item_by_iid.clear()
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

        worker = threading.Thread(
            target=self._scan_worker,
            args=(folder, recursive, limit, forced, visibility),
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
    ) -> None:
        try:
            files = core.discover_torrents(folder, recursive)
            total = len(files)
            if limit > 0:
                files = files[:limit]

            self.queue.put(("info", f"{total} fichier(s) .torrent trouvé(s) ; analyse de {len(files)}."))
            self.queue.put(("info", f"Filtre : {core.VISIBILITY_LABELS[visibility]}."))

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
                    {},
                    forced,
                    self.catalog,
                )

                if item.meta is not None and not core.matches_visibility(item.meta, visibility):
                    filtered += 1
                else:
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
                    self.status_var.set(
                        f"{done} inspecté(s) — {total} trouvé(s) — {filtered} filtré(s) — "
                        f"{invalid} format(s) invalide(s) — {errors} erreur(s) — aucun envoi effectué."
                    )
                    self.scanning = False
                    self.scan_button.configure(state="normal")
                    self.export_button.configure(state="normal")
                elif kind == "fatal":
                    self.log_line(f"Erreur : {payload}")
                    self.status_var.set("Erreur pendant l'analyse.")
                    self.scanning = False
                    self.scan_button.configure(state="normal")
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
            if meta.announce:
                extras.append(f"annonce : {meta.announce}")
            extras.append(f"fichier : {item.path}")
            self.detail_files_var.set("\n".join(extras))

        self.detail_description.configure(state="normal")
        self.detail_description.delete("1.0", "end")
        self.detail_description.insert("1.0", item.description or "(aucune description)")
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
            "3. Cliquez sur « Analyser (simulation) ».\n\n"
            "Les lignes rouges signalent un format torrent invalide :\n"
            "le fichier ne sera jamais publié et doit être corrigé.\n\n"
            "Cette fenêtre ne se connecte à aucun serveur et n'envoie rien.\n"
            "Le bouton « Exporter le CSV » produit un fichier réutilisable\n"
            "pour un import réel, lancé ensuite en ligne de commande :\n\n"
            "    veldra-upload --dir DOSSIER --csv apercu.csv --envoyer\n\n"
            "L'import réel exige un jeton avec la portée « upload »\n"
            "(Réglages → Accès et API) et l'activation de\n"
            "API_TORRENT_SUBMISSION côté serveur.",
        )

    def show_about(self) -> None:
        messagebox.showinfo(
            "À propos",
            "Veldra Upload — prévisualisation hors-ligne\n\n"
            "Client d'upload en masse pour Veldra (API v1).\n"
            "Cette interface est une démonstration : elle lit les .torrent\n"
            "en local (bencode) et ne fait aucune requête réseau.\n\n"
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
