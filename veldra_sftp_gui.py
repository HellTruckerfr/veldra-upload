"""Fenêtre de connexion et sélection de dossiers SFTP."""
from __future__ import annotations

import posixpath
import queue
import stat
import threading
import tkinter as tk
from tkinter import ttk
from typing import Optional

import veldra_profiles as profiles
from veldra_sftp import FingerprintRequired, SftpSession, connect, valid_segment


class DirectoryPicker:
    def __init__(self, parent: tk.Tk, session: Optional[SftpSession], initial: str, *, file_mode: bool = False,
                 title: Optional[str] = None, hint: str = "") -> None:
        self.initial = initial
        self.file_mode = file_mode
        self.files = set()
        self.session = session
        self.selected: Optional[str] = None
        self.folder: Optional[str] = None
        self.names: list[str] = []
        self.busy = False
        self.results: queue.Queue = queue.Queue()
        self.window = tk.Toplevel(parent)
        self.window.title(title or ("Seedbox SFTP — choisir un fichier" if file_mode else "Seedbox SFTP — choisir un dossier"))
        self.window.geometry("680x560")
        self.window.minsize(560, 460)
        self.window.transient(parent)
        self.window.protocol("WM_DELETE_WINDOW", self.cancel)
        outer = ttk.Frame(self.window, padding=12)
        outer.pack(fill="both", expand=True)
        if hint:
            ttk.Label(outer, text=hint, wraplength=620, justify="left").pack(fill="x", pady=(0, 8))
        self.status = tk.StringVar(value="Connexion SFTP chiffrée ; mot de passe conservé uniquement pour la session.")
        self.connection = ttk.Labelframe(outer, text="Connexion à la seedbox", padding=8)
        self.connection.pack(fill="x")
        saved = profiles.load("sftp")
        self.remember = tk.BooleanVar(value=bool(saved))
        self.connection_values = {}
        self.fields = {}
        for row, (key, label, default) in enumerate((
            ("host", "Serveur", ""), ("port", "Port", "22"),
            ("user", "Identifiant", ""), ("password", "Mot de passe", ""),
            ("fingerprint", "Empreinte SSH SHA256", ""),
        )):
            ttk.Label(self.connection, text=label).grid(row=row, column=0, sticky="w", padx=4, pady=2)
            var = tk.StringVar(value=saved.get(key, default))
            self.fields[key] = var
            ttk.Entry(self.connection, textvariable=var, show="*" if key == "password" else "").grid(
                row=row, column=1, sticky="ew", pady=2)
        self.connection.columnconfigure(1, weight=1)
        self.connect_button = ttk.Button(self.connection, text="Connecter / vérifier l’empreinte",
                                         command=self.start_connect)
        self.connect_button.grid(row=5, column=1, sticky="e", pady=4)
        ttk.Checkbutton(self.connection, text="Mémoriser la connexion",
                        variable=self.remember, command=self._forget_unchecked).grid(row=5, column=0, sticky="w")
        self.observed = tk.StringVar()
        self.observed_entry = ttk.Entry(self.connection, textvariable=self.observed, state="readonly")

        self.browser = ttk.Frame(outer, padding=(0, 8))
        self.browser.pack(fill="both", expand=True)
        self.path = tk.StringVar(value=initial)
        path_row = ttk.Frame(self.browser)
        path_row.pack(fill="x")
        entry = ttk.Entry(path_row, textvariable=self.path)
        entry.pack(side="left", fill="x", expand=True)
        entry.bind("<Return>", lambda event: self.browse(self.path.get()))
        self.go = ttk.Button(path_row, text="Ouvrir", command=lambda: self.browse(self.path.get()))
        self.go.pack(side="left", padx=4)
        self.up = ttk.Button(path_row, text="Parent", command=self.parent)
        self.up.pack(side="left")
        list_frame = ttk.Frame(self.browser)
        list_frame.pack(fill="both", expand=True, pady=8)
        self.listbox = tk.Listbox(list_frame, exportselection=False)
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scrollbar.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.listbox.bind("<Double-Button-1>", self.open_selected)
        self.listbox.bind("<Return>", self.open_selected)
        self.listbox.bind("<<ListboxSelect>>", lambda _event: self.refresh())
        ttk.Label(outer, textvariable=self.status, wraplength=640).pack(fill="x", pady=4)
        actions = ttk.Frame(outer)
        actions.pack(fill="x")
        ttk.Button(actions, text="Annuler", command=self.cancel).pack(side="right")
        self.choose = ttk.Button(actions, text="Choisir ce fichier" if file_mode else "Choisir ce dossier", command=self.accept)
        self.choose.pack(side="right", padx=6)
        self.refresh()
        if session:
            self.connection.pack_forget()
            self.browse(initial if initial.startswith("/") else session.home)
        self.window.after(70, self.poll)
        self.window.grab_set()

    def refresh(self) -> None:
        self.connect_button.configure(state="disabled" if self.busy else "normal")
        state = "normal" if self.session and not self.busy else "disabled"
        for widget in (self.go, self.up, self.listbox):
            widget.configure(state=state)
        selection = self.listbox.curselection()
        available = self.folder and (not self.file_mode or (selection and self.names[selection[0]] in self.files))
        self.choose.configure(state="normal" if available and not self.busy else "disabled")

    def work(self, operation: str, callback) -> None:
        if self.busy:
            return
        self.busy = True
        self.refresh()
        self.status.set("Connexion…" if operation == "connect" else "Lecture des dossiers…")

        def worker() -> None:
            try:
                self.results.put((operation, callback(), None))
            except Exception as exc:
                self.results.put((operation, None, exc))

        threading.Thread(target=worker, daemon=True).start()

    def start_connect(self) -> None:
        try:
            port = int(self.fields["port"].get())
        except ValueError:
            self.status.set("Port incorrect.")
            return
        host = self.fields["host"].get().strip()
        user = self.fields["user"].get().strip()
        password = self.fields["password"].get()
        fingerprint = self.fields["fingerprint"].get().strip()
        self.connection_values = {"host": host, "port": str(port), "user": user, "password": password, "fingerprint": fingerprint}
        self.work("connect", lambda: connect(host, port, user, password, fingerprint))

    def _forget_unchecked(self) -> None:
        if not self.remember.get():
            try:
                profiles.save("sftp", {})
            except OSError:
                self.status.set("Impossible d’effacer la connexion enregistrée.")

    def browse(self, folder: str) -> None:
        if not self.session or self.busy:
            return
        self.folder = None
        session = self.session
        def list_entries():
            canonical = session.directory(folder)
            entries = session.entries(canonical)
            directories = [entry.filename for entry in entries
                           if stat.S_ISDIR(entry.st_mode) and valid_segment(entry.filename)]
            files = {entry.filename for entry in entries
                     if stat.S_ISREG(entry.st_mode) and valid_segment(entry.filename, portable=self.file_mode)
                     and (not self.file_mode or not entry.filename.lower().endswith((".torrent", ".nfo")))}
            return canonical, directories + sorted(files, key=str.casefold), files
        self.work("browse", list_entries)

    def parent(self) -> None:
        if self.folder:
            self.browse(posixpath.dirname(self.folder))

    def open_selected(self, _event=None) -> None:
        selected = self.listbox.curselection()
        if selected and self.folder:
            name = self.names[selected[0]]
            if name not in self.files:
                self.browse(posixpath.join(self.folder, name))
            elif self.file_mode:
                self.accept()

    def poll(self) -> None:
        try:
            operation, result, error = self.results.get_nowait()
        except queue.Empty:
            self.window.after(70, self.poll)
            return
        self.busy = False
        if error:
            if isinstance(error, FingerprintRequired):
                self.observed.set(error.fingerprint)
                self.observed_entry.grid(row=6, column=1, sticky="ew")
            self.status.set(str(error) if isinstance(error, ValueError) else "Lecture ou connexion SFTP impossible.")
        elif operation == "connect":
            self.session = result
            if self.remember.get():
                try:
                    profiles.save("sftp", self.connection_values)
                except OSError:
                    from tkinter import messagebox
                    messagebox.showwarning("Seedbox", "Connexion ouverte. Mémorisation chiffrée impossible.", parent=self.window)
            self.connection_values.clear()
            self.fields["password"].set("")
            self.connection.pack_forget()
            self.browse(self.initial if self.initial.startswith("/") else result.home)
        else:
            self.folder, self.names, self.files = result
            self.path.set(self.folder)
            self.listbox.configure(state="normal")
            self.listbox.delete(0, "end")
            for name in self.names:
                self.listbox.insert("end", name + ("/" if name not in self.files else ""))
            self.status.set(
                "Double-cliquez sur un dossier pour l’ouvrir ou sur un fichier pour le choisir."
                if self.file_mode else
                "Double-cliquez sur un sous-dossier pour l’ouvrir. Les fichiers affichés indiquent le contenu du dossier."
            )
        self.refresh()
        self.window.after(70, self.poll)

    def accept(self) -> None:
        if not self.busy and self.folder:
            if self.file_mode:
                selection = self.listbox.curselection()
                if not selection or self.names[selection[0]] not in self.files:
                    return
                self.selected = posixpath.join(self.folder, self.names[selection[0]])
            else:
                self.selected = self.folder
            self.window.destroy()

    def cancel(self) -> None:
        if self.busy:
            self.status.set("Attendez la fin de l’opération en cours.")
            return
        self.window.destroy()


def choose_directory(parent: tk.Tk, session: Optional[SftpSession], initial: str = "", *, file_mode: bool = False,
                     title: Optional[str] = None, hint: str = ""):
    dialog = DirectoryPicker(parent, session, initial, file_mode=file_mode, title=title, hint=hint)
    parent.wait_window(dialog.window)
    return dialog.session, dialog.selected
