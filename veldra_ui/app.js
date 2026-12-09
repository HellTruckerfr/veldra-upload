/* Veldra Upload — interface « bureau ».
 *
 * Toute la logique (analyse, publication, création, mises à jour, connexion)
 * vit en Python : cette page affiche et transmet. Le pont est QWebChannel,
 * l'objet `backend` (voir veldra_desktop.py). */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (text) => String(text ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = (name, cls = "") => `<svg class="${cls}"><use href="#i-${name}"/></svg>`;

let B = null;          // objet Python
let S = {};            // état initial + réglages courants
const ui = {
    screen: "boot",
    connected: false,
    username: "",
    role: "",
    site: "",
    blocked: "",
    rows: new Map(),
    order: [],
    filter: "all",
    selected: null,
    status: {},
    autoState: "idle",
    autoDeclined: false,
    siteSession: "",
    siteWindow: false,
    modalDepth: 0,
    explorer: { path: "", back: [], forward: [], entries: [], selected: null, filter: "", data: null },
    logUnread: 0,
    pendingUpdate: null,
    bootDone: false,
    connectTried: false,
};

function call(name, ...args) {
    return new Promise((resolve) => B[name](...args, resolve));
}
function send(name, ...args) { B[name](...args); }
function parse(text) { try { return JSON.parse(text || "{}"); } catch { return {}; } }

/* ------------------------------------------------------------------ Démarrage */

document.addEventListener("DOMContentLoaded", () => {
    new QWebChannel(qt.webChannelTransport, async (channel) => {
        B = channel.objects.backend;
        B.event.connect((json) => onEvent(parse(json)));
        S = parse(await call("initialState"));
        start();
    });
});

function start() {
    ui.site = S.site;
    $("#version").textContent = S.version;
    $("#system").textContent = S.system;
    $("#storage-label").textContent = S.storage.charAt(0).toUpperCase() + S.storage.slice(1);
    $("#sitewin-title").textContent = `Site Veldra : ${hostOf(S.site)}`;
    $("#remember").checked = S.remember_token;
    $("#autoconnect").checked = S.auto_connect;
    $("#saved-box").hidden = !S.has_saved_token;
    applyTheme(S.theme);
    setFolder(S.folder);
    modeLine();
    document.documentElement.style.setProperty("--left", `${Math.round((S.split || 0.46) * 100)}%`);
    tickClock();

    wireWindow();
    wireLogin();
    wireDesk();
    wireExplorer();
    wireTaskbar();

    const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const minBoot = reduce ? 300 : 2900;
    if (S.auto_connect && S.has_saved_token) {
        ui.connectTried = true;
        setBootStatus(`Connexion à ${hostOf(S.site)}…`);
        call("connectSaved");
    } else {
        setBootStatus(S.first_run ? "Premier démarrage" : "Prêt");
    }
    const finish = () => {
        if (ui.bootDone) return;
        if (ui.connectTried && !ui.connected && !ui.connectSettled && performance.now() < minBoot + 9000) {
            setTimeout(finish, 150);
            return;
        }
        endBoot();
    };
    setTimeout(finish, minBoot);
    $("#boot").addEventListener("click", () => { if (performance.now() > 900) endBoot(); });
    // Ne connecte la seedbox que si elle est configurée ET a un mot de passe ET une empreinte
    if (S.seedbox?.auto_connect && S.seedbox.has_password && S.seedbox.fingerprint && S.seedbox.host) {
        send("seedboxConnectSaved");
    }
    if (S.check_updates) setTimeout(() => send("checkUpdate", false), 4000);
}

function setBootStatus(text) { $("#boot-status").textContent = text; }

function endBoot() {
    if (ui.bootDone) return;
    ui.bootDone = true;
    const boot = $("#boot");
    boot.classList.add("is-leaving");
    document.body.classList.remove("is-booting");
    setTimeout(() => boot.remove(), 700);
    showScreen(ui.connected ? "desk" : "login");
    if (S.first_run) {
        setTimeout(() => toast("Veldra Upload s'ouvre en grande fenêtre. Voulez-vous qu'il démarre en plein écran la prochaine fois ?", "info", [
            ["Oui, en plein écran", () => setPref("fullscreen_on_start", true, "Il démarrera en plein écran. Modifiable dans Paramètres.")],
            ["Non merci", () => setPref("fullscreen_on_start", false)],
        ], 0), 1400);
    }
}

function showScreen(name) {
    ui.screen = name;
    $("#login").hidden = name !== "login";
    $("#desk").hidden = name !== "desk";
    $("#taskbar").hidden = name !== "desk";
    document.body.classList.toggle("on-login", name === "login");
    if (name === "desk" && !ui.explorer.path) openDir(S.explorer_path);
    if (name !== "desk") closeSiteWindow();
    refreshChip();
    syncSite();
    setTimeout(syncSite, 600);
}

/* ------------------------------------------------------------------ Fenêtre */

function wireWindow() {
    $$("[data-win]").forEach((b) => b.addEventListener("click", () => {
        const action = b.dataset.win;
        if (action === "close") send("close");
        else if (action === "minimize") send("minimize");
        else if (action === "maximize") send("toggleMaximize");
        else if (action === "fullscreen") send("toggleFullscreen");
    }));
    const bar = $("#titlebar");
    bar.addEventListener("mousedown", (e) => {
        if (e.button !== 0 || e.target.closest("button, .session-chip")) return;
        send("startMove");
    });
    bar.addEventListener("dblclick", (e) => { if (!e.target.closest("button")) send("toggleMaximize"); });
    $$(".edges i").forEach((edge) => edge.addEventListener("mousedown", (e) => {
        if (e.button === 0) { e.preventDefault(); send("startResize", edge.dataset.edge); }
    }));
    new ResizeObserver(() => syncSite()).observe(document.body);
    window.addEventListener("resize", syncSite);
    document.addEventListener("mousedown", (e) => {
        if (!e.target.closest("#start-menu, #start")) closeMenu();
        if (!e.target.closest("#ctx")) $("#ctx").hidden = true;
    });
}

function tickClock() {
    const now = new Date();
    $("#clock").textContent = now.toLocaleDateString("fr-FR", { weekday: "short", day: "numeric", month: "short" }) + "  " +
        now.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
}

function refreshChip() {
    const chip = $("#session-chip");
    if (ui.screen === "boot") { chip.hidden = true; return; }
    chip.hidden = ui.screen === "login" && !ui.connected;
    chip.classList.toggle("is-offline", !ui.connected);
    chip.textContent = ui.connected ? (ui.username || "Connecté") : "Hors ligne";
}

/* --------------------------------------------- Vue du site (widget natif) */

/* Le site est une vue native posée par-dessus la page : on lui donne la
 * place du cadre « navigateur » visible, et on la cache dès qu'une fenêtre
 * de dialogue s'ouvre (elle la recouvrirait). */
function syncSite() {
    if (!B || document.documentElement.classList.contains("native-webview")) return;
    let viewport = null;
    if (ui.bootDone && ui.modalDepth === 0) {
        if (ui.siteWindow) viewport = $("#sitewin [data-viewport]");
        else if (ui.screen === "login") viewport = $("#login [data-viewport]");
    }
    if (!viewport) { send("setSiteRect", 0, 0, 0, 0, false); return; }
    const r = viewport.getBoundingClientRect();
    send("setSiteRect", Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height), true);
}

function wireBrowserBars() {
    $$("[data-site]").forEach((b) => b.addEventListener("click", () => send("siteCommand", b.dataset.site)));
}

function showSiteUrl(url) {
    let host = "", path = "";
    try { const u = new URL(url); host = u.host; path = u.pathname + (u.pathname.startsWith("/application/autorisee") ? "" : u.search); } catch { host = url; }
    $$("[data-host]").forEach((el) => { el.textContent = host; });
    $$("[data-spath]").forEach((el) => { el.textContent = path === "/" ? "" : path; });
    const plain = url.startsWith("http://");
    $$("[data-lock]").forEach((el) => { el.classList.toggle("is-plain", plain); el.parentElement.title = plain ? "Connexion non chiffrée (site local de test)" : "Connexion chiffrée"; });
}

function hostOf(url) { try { return new URL(url).host; } catch { return url; } }

/* ------------------------------------------------------------------ Connexion */

function wireLogin() {
    wireBrowserBars();
    $("#token-form").addEventListener("submit", (e) => {
        e.preventDefault();
        const token = $("#token").value.trim();
        if (!token) { loginError("Collez votre jeton API, ou connectez-vous sur le site à droite."); return; }
        loginError("");
        $("#token-submit").disabled = true;
        send("connectToken", token, $("#remember").checked, $("#autoconnect").checked);
    });
    $("#token-eye").addEventListener("click", () => {
        const input = $("#token");
        input.type = input.type === "password" ? "text" : "password";
    });
    $("#remember").addEventListener("change", () => { if (!$("#remember").checked) $("#autoconnect").checked = false; });
    $("#autoconnect").addEventListener("change", () => { if ($("#autoconnect").checked) $("#remember").checked = true; });
    $("#show-token").addEventListener("click", () => {
        ui.tokenFormForced = true;
        $("#token-form").hidden = false;
        $("#show-token").hidden = true;
        $("#token").focus();
    });
    $("#use-saved").addEventListener("click", () => { loginError(""); call("connectSaved"); });
    $("#forget-saved").addEventListener("click", () => send("forgetToken"));
    $("#offline").addEventListener("click", () => showScreen("desk"));
    $("#site-edit").addEventListener("click", siteAddressModal);
}

function loginError(message) {
    const box = $("#login-error");
    box.textContent = message;
    box.hidden = !message;
}

function renderAuto() {
    const box = $("#auto-box"), body = $("#auto-body");
    const state = ui.autoState;
    const loggedOnSite = ui.siteSession === "connecte";
    if (ui.connected || (state === "idle" && (!loggedOnSite || ui.autoDeclined))) {
        box.hidden = true;
        $("#token-form").hidden = false;
        $("#show-token").hidden = true;
        syncSite();
        return;
    }
    box.hidden = false;
    // L'invitation remplace le formulaire : un seul chemin à la fois.
    if (!ui.tokenFormForced) { $("#token-form").hidden = true; $("#show-token").hidden = false; }
    if (state === "idle") {
        body.innerHTML = `<h3>Vous êtes connecté sur le site.</h3>
            <p>Se connecter automatiquement ? Le site vous demandera de confirmer la création d'un jeton « Publier des torrents ».</p>
            <div class="row"><button class="btn btn--primary btn--sm" id="auto-yes">Oui, me connecter</button>
            <button class="btn btn--ghost btn--sm" id="auto-no">Non, je saisis mon jeton</button></div>`;
        $("#auto-yes").onclick = () => {
            ui.autoState = "starting";
            send("autoLoginStart", $("#remember").checked, $("#autoconnect").checked);
            renderAuto();
        };
        $("#auto-no").onclick = () => { ui.autoDeclined = true; renderAuto(); $("#token").focus(); };
    } else if (state === "consent" || state === "starting") {
        body.innerHTML = `<h3>Confirmez sur le site</h3>
            <p>À droite, cliquez sur « Autoriser Veldra Upload ». Le jeton arrive ici tout seul : rien à copier.</p>
            <div class="row"><button class="btn btn--ghost btn--sm" id="auto-cancel">Annuler</button></div>`;
        $("#auto-cancel").onclick = () => { send("autoLoginCancel"); ui.autoDeclined = true; };
    } else if (state === "exchanging" || state === "connected") {
        body.innerHTML = `<h3><span class="spinner"></span>Connexion en cours…</h3><p>Le site a donné son accord.</p>`;
    } else if (state === "denied" || state === "error") {
        body.innerHTML = `<h3>${state === "denied" ? "Autorisation refusée" : "Connexion automatique impossible"}</h3>
            <p>${esc(ui.autoMessage || "Aucun jeton n'a été créé. Vous pouvez réessayer, ou coller un jeton à la main.")}</p>
            <div class="row"><button class="btn btn--primary btn--sm" id="auto-retry">Réessayer</button>
            <button class="btn btn--ghost btn--sm" id="auto-close">Fermer</button></div>`;
        $("#auto-retry").onclick = () => { ui.autoState = "starting"; send("autoLoginStart", $("#remember").checked, $("#autoconnect").checked); renderAuto(); };
        $("#auto-close").onclick = () => { ui.autoState = "idle"; ui.autoDeclined = true; renderAuto(); };
    }
    syncSite();
}

function siteAddressModal() {
    if (ui.connected) { toast("Déconnectez-vous avant de changer de site.", "warn"); return; }
    modal({
        title: "Adresse du site",
        body: `<p>Veldra Upload se connecte à <strong>${esc(ui.site)}</strong>. Ne changez cette adresse que si le staff vous l'a demandé.</p>
               <input class="input" id="m-site" value="${esc(ui.site)}" spellcheck="false">`,
        actions: [["Annuler"], ["Enregistrer", () => { send("setSite", $("#m-site").value.trim()); }, "primary"]],
    });
}

/* ------------------------------------------------------------------ Bureau */

function wireDesk() {
    $("#pick-folder").addEventListener("click", async () => {
        const chosen = await call("pickFolder", "Dossier contenant les fichiers .torrent", S.folder || "");
        if (chosen) { setFolder(chosen, true); await openDir(chosen); }
    });
    $("#pick-folder-remote").addEventListener("click", async () => {
        const chosen = await pickRemote("Seedbox : dossier contenant les fichiers .torrent", isRemote(S.folder) ? S.folder : "");
        if (chosen) { setFolder(chosen, true); await openDir(chosen); }
    });
    const deskData = $("#desk-data");
    deskData.value = S.data_dir_manual ? S.data_dir : "";
    deskData.dataset.auto = deskData.value ? "0" : "1";  // 1 = modifiable auto par la fenêtre Créer
    deskData.addEventListener("input", () => {
        const v = deskData.value.trim();
        if (v) { deskData.dataset.auto = "0"; S.data_dir = v; S.data_dir_manual = true; send("setPref", "data_dir", JSON.stringify(v)); send("setPref", "data_dir_manual", "true"); }
        else if (S.data_dir_manual) { deskData.dataset.auto = "1"; S.data_dir = ""; S.data_dir_manual = false; send("setPref", "data_dir", '""'); send("setPref", "data_dir_manual", "false"); }
    });
    $("#desk-data-pick").addEventListener("click", async () => {
        const chosen = await call("pickFolder", "Dossier des données (médias, .nfo, metadata.json)", deskData.value || S.folder || "");
        if (chosen) { deskData.value = chosen; deskData.dispatchEvent(new Event("input", { bubbles: true })); }
    });
    $("#desk-data-remote").addEventListener("click", async () => {
        const chosen = await pickRemote("Seedbox : dossier des données à seeder", isRemote(deskData.value) ? deskData.value : "");
        if (chosen) { deskData.value = chosen; deskData.dispatchEvent(new Event("input", { bubbles: true })); }
    });
    $("#scan").addEventListener("click", () => startScan(ui.explorer.path || S.folder));
    $("#open-options").addEventListener("click", optionsModal);
    $$(".tab").forEach((tab) => tab.addEventListener("click", () => {
        $$(".tab").forEach((t) => t.classList.toggle("is-on", t === tab));
        ui.filter = tab.dataset.filter;
        renderRows();
    }));
    $("#rows").addEventListener("click", (e) => {
        const li = e.target.closest(".r");
        if (li) selectRow(Number(li.dataset.id));
    });
    $("#rows").addEventListener("dblclick", (e) => {
        const li = e.target.closest(".r");
        if (li) editRow(Number(li.dataset.id));
    });
    $("#sheet-close").addEventListener("click", closeSheet);
    $("#sheet-edit").addEventListener("click", () => ui.selected && editRow(ui.selected));
    $("#sheet-show").addEventListener("click", () => {
        const row = ui.rows.get(ui.selected);
        if (row && ui.sheetPath) revealInExplorer(ui.sheetPath);
    });
    $("#publish-btn").addEventListener("click", publish);
    $("#stop-btn").addEventListener("click", () => send(ui.status.scanning ? "scanCancel" : "publishStop"));
    $("#client-btn").addEventListener("click", () => clientModal());
    $("#sheet-client").addEventListener("click", () => ui.selected && clientModal(ui.selected));
    $("#tools-btn").addEventListener("click", () => {
        const r = $("#tools-btn").getBoundingClientRect();
        const busy = ui.status.scanning || ui.status.publishing || ui.status.tool;
        const actions = [
            { label: "Créer un NFO (rapport FFmpeg)", icon: "text", run: () => nfoModal({}) },
            { label: S.seedbox?.connected ? `Seedbox : ${S.seedbox.label}` : "Connecter une seedbox", icon: "server", run: () => (S.seedbox?.connected ? openDir(S.seedbox.home) : seedboxModal()) },
            ...(!busy && S.system === "Windows" ? [{ label: "Renommer les médias…", icon: "text", run: () => renameModal() }] : []),
            ...(busy ? [] : [{ label: "Exporter le CSV", icon: "export", run: () => send("exportCsv") }]),
            { label: S.theme === "light" ? "Thème sombre" : "Thème clair", icon: "theme", run: () => applyTheme(S.theme === "light" ? "dark" : "light", true) },
        ];
        openCtx(actions, r.left, r.top - actions.length * 36 - 16);
    });
    $("#create-btn").addEventListener("click", () => createModal({}));

    const drop = $("#drop-folder");
    drop.addEventListener("dragover", (e) => { if (e.dataTransfer.types.includes("text/x-veldra-path")) { e.preventDefault(); drop.classList.add("is-over"); } });
    drop.addEventListener("dragleave", () => drop.classList.remove("is-over"));
    drop.addEventListener("drop", (e) => {
        e.preventDefault();
        drop.classList.remove("is-over");
        const payload = parse(e.dataTransfer.getData("text/x-veldra-path"));
        if (!payload.path) return;
        const folder = payload.dir ? payload.path : parentOf(payload.path);
        setFolder(folder, true);
        if (folder !== ui.explorer.path) openDir(folder);
    });

    const splitter = $("#splitter"), split = $("#split");
    splitter.addEventListener("mousedown", (e) => {
        e.preventDefault();
        const rect = split.getBoundingClientRect();
        const move = (ev) => {
            const ratio = Math.min(.68, Math.max(.32, (ev.clientX - rect.left) / rect.width));
            document.documentElement.style.setProperty("--left", `${(ratio * 100).toFixed(1)}%`);
            S.split = ratio;
        };
        const up = () => { removeEventListener("mousemove", move); removeEventListener("mouseup", up); setPref("split", S.split); };
        addEventListener("mousemove", move);
        addEventListener("mouseup", up);
    });
}

function setFolder(path, save = false) {
    S.folder = path || "";
    $("#folder-path").textContent = S.folder ? displayPath(S.folder) : "Aucun dossier choisi";
    $("#folder-path").title = S.folder;
    if (save) setPref("folder", S.folder);
}

function parentOf(path) {
    if (isRemote(path)) { const p = path.slice(5).replace(/\/+$/, ""); return "sftp:" + (p.slice(0, p.lastIndexOf("/")) || "/"); }
    const sep = path.includes("\\") && !path.includes("/") ? "\\" : "/";
    const parts = path.split(sep);
    parts.pop();
    return parts.join(sep) || sep;
}

function setPref(key, value, message) {
    S[key] = value;
    send("setPref", key, JSON.stringify(value));
    if (message) toast(message, "ok");
}

function scanOptions() {
    return {
        folder: S.folder, data_dir: S.data_dir, csv: S.csv, seed_mode: S.seed_mode, tmdb_mode: S.tmdb_mode,
        tmdb_key: S.tmdb_key_input || "", tmdb_remember: S.tmdb_remember, visibility: S.visibility,
        category: S.category || "", recursive: S.recursive, limit: S.limit, pack_kind: S.pack_kind || "",
        scan_workers: Math.max(1, Math.min(32, Number(S.scan_workers) || 1)),
    };
}

function deskDataValue() { const el = $("#desk-data"); return el ? el.value.trim() : (S.data_dir_manual ? S.data_dir : ""); }

function startScan(folder = S.folder, overrides = {}) {
    if (!folder) { toast("Choisissez d'abord le dossier qui contient vos .torrent.", "warn"); return; }
    const dataFolder = overrides.data_dir || deskDataValue() || (S.data_dir_manual ? S.data_dir : folder);
    if ((isRemote(folder) || isRemote(dataFolder)) && !S.seedbox?.connected) {
        toast("Ce dossier est sur la seedbox : connectez-la d'abord.", "warn", [["Connecter", () => seedboxModal()]]);
        return;
    }
    // Si l'UI croit qu'une opération tourne (état désyncrh après création), on
    // force la réinitialisation côté backend AVANT d'envoyer le nouveau scan.
    if (ui.status.scanning || ui.status.publishing || ui.status.tool || ui.status.creating) {
        send("forceResetBusy");
        ui.status.scanning = false; ui.status.publishing = false; ui.status.tool = ""; ui.status.creating = false;
        toast("État réinitialisé, analyse relancée…", "info");
    }
    send("startScan", JSON.stringify({ ...scanOptions(), ...overrides, folder, data_dir: dataFolder }));
    S.tmdb_key_input = "";
}

function modeLine() {
    const line = $("#mode-line");
    if (ui.connected) {
        line.innerHTML = `Connecté en tant que <b>${esc(ui.username || "?")}</b>${ui.role ? ` (${esc(ui.role)})` : ""} sur ${esc(hostOf(ui.site))}. ${esc(ui.connStatus || "")}`;
    } else {
        line.innerHTML = `Hors ligne : simulation, rien n'est envoyé. <button class="link" id="go-login">Se connecter pour publier</button>`;
        $("#go-login").onclick = () => showScreen("login");
    }
    const blocked = $("#blocked");
    blocked.hidden = !(ui.connected && ui.blocked);
    blocked.textContent = ui.blocked;
}

/* ---------------------------------------------------------------- Lignes */

function rowBucket(row) {
    if (row.status === "sent") return "done";
    if (row.status === "ok") return "ready";
    return "fix";
}

function rowHtml(row) {
    const sub = row.warning || [row.attrs, row.seed].filter(Boolean).join(" ; ") || row.file;
    return `<li class="r r--${row.status}${ui.selected === row.id ? " is-sel" : ""}" data-id="${row.id}" title="${esc(row.file)}">
        <span class="r__dot"></span>
        <span class="r__main"><span class="r__title">${esc(row.title)}</span><span class="r__sub">${esc(sub)}</span></span>
        <span class="r__cat${row.private ? "" : " is-public"}" title="${row.private ? "Torrent privé" : "Torrent public"}">${esc(row.category || "sans catégorie")}</span>
        <span class="r__size">${esc(row.size)}</span></li>`;
}

function renderRows() {
    const list = $("#rows");
    const rows = ui.order.map((id) => ui.rows.get(id)).filter((r) => ui.filter === "all" || rowBucket(r) === ui.filter);
    // Un seul rendu global par frame (évite le clignotement quand plusieurs
    // événements arrivent dans le même tick).
    if (renderRows._raf) cancelAnimationFrame(renderRows._raf);
    renderRows._raf = requestAnimationFrame(() => {
        renderRows._raf = 0;
        const sel = ui.selected;
        list.innerHTML = rows.map(rowHtml).join("");
        if (sel != null) $$("#rows .r").forEach((li) => li.classList.toggle("is-sel", Number(li.dataset.id) === sel));
        $("#empty").hidden = ui.order.length > 0;
        updateCounts();
    });
}

function appendRows(rows) {
    for (const row of rows) {
        ui.rows.set(row.id, row);
        ui.order.push(row.id);
    }
    renderRows();
}

function updateRow(row) {
    ui.rows.set(row.id, row);
    renderRows();  // rendu différé au prochain frame, avec la sélection préservée
    if (ui.selected === row.id && !$("#sheet").hidden) selectRow(row.id);
}

function updateCounts() {
    const counts = { all: ui.order.length, ready: 0, fix: 0, done: 0 };
    for (const id of ui.order) counts[rowBucket(ui.rows.get(id))] += 1;
    for (const key of Object.keys(counts)) $(`#count-${key}`).textContent = counts[key];
}

async function selectRow(id) {
    ui.selected = id;
    $$("#rows .r").forEach((li) => li.classList.toggle("is-sel", Number(li.dataset.id) === id));
    const d = parse(await call("detail", id));
    if (!d.row) return;
    ui.sheetPath = d.path;
    $("#sheet-title").textContent = d.row.title;
    const tags = [d.row.category || "sans catégorie", d.row.private ? "privé" : "public", d.row.size, d.row.manual ? "corrigé à la main" : ""].filter(Boolean);
    $("#sheet-body").innerHTML = `
        ${d.error ? `<div class="err">${esc(d.error)}</div>` : ""}
        ${d.row.status === "sent" || d.row.status === "failed" ? `<div class="${d.row.status === "failed" ? "err" : "pill"}">${esc(d.row.warning)}</div>` : ""}
        <div class="tag-line">${tags.map((t) => `<span class="pill">${esc(t)}</span>`).join("")}</div>
        ${d.lines.length ? `<ul>${d.lines.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>` : ""}
        ${d.row.editable ? `<button type="button" class="btn btn--ghost" id="sheet-content">Voir les ${d.row.files} fichiers du torrent</button>` : ""}
        <div><div class="field__label" style="margin-bottom:6px">Description envoyée</div><pre>${esc(d.description)}</pre></div>
        ${d.info_hash ? `<div class="hash">info_hash ${esc(d.info_hash)}</div>` : ""}
        <div class="hash">${esc(d.path)}</div>`;
    $("#sheet-edit").hidden = !d.row.editable;
    if ($("#sheet-content")) $("#sheet-content").onclick = () => torrentContentsModal([id]);
    $("#sheet").hidden = false;
}

function closeSheet() {
    $("#sheet").hidden = true;
    ui.selected = null;
    $$("#rows .r.is-sel").forEach((li) => li.classList.remove("is-sel"));
}

/* ------------------------------------------------------------- Correction */

async function editRow(id) {
    const data = parse(await call("editor", id));
    if (data.error) { alertModal("Correction impossible", data.error); return; }
    const state = { category: data.categories.find((c) => c.id === data.category_id)?.slug || "", chosen: new Set(data.chosen) };
    const catOptions = [`<option value="">Choisir une catégorie…</option>`]
        .concat(data.categories.map((c) => `<option value="${esc(c.slug)}"${c.slug === state.category ? " selected" : ""}>${esc(c.label)}</option>`)).join("");
    const m = modal({
        wide: true,
        title: `Corriger « ${data.file.replace(/\.torrent$/i, "")} »`,
        body: `${data.connected ? "" : `<p class="notice notice--warn" style="margin:0">Connectez-vous pour voir les catégories et attributs réels du site.</p>`}
            <label class="field"><span class="field__label">Titre</span><input class="input" id="e-title" value="${esc(data.title)}"></label>
            <label class="field"><span class="field__label">Catégorie</span><select class="input" id="e-cat">${catOptions}</select></label>
            <div class="groups" id="e-groups"></div>
            <label class="field"><span class="field__label">Description (laissez-la telle quelle pour garder l'automatique)</span><textarea class="input" id="e-desc">${esc(data.description)}</textarea></label>
            <div class="field cover-row">
              <span class="field__label">Cover (première image envoyée, affichée sur la carte)</span>
              <div class="cover-row__body">
                ${data.cover ? `<span class="cover-thumb" id="e-cover-thumb"></span><span class="cover-name" id="e-cover-name">${esc(data.cover.name)} (${humanSize(data.cover.size)})</span>` : `<span class="muted" id="e-cover-name">Aucune cover trouvée</span>`}
                <input type="hidden" id="e-cover" value="${esc(data.cover ? data.cover.path : "")}">
                <button type="button" class="btn btn--ghost btn--sm" id="e-cover-pick">Choisir…</button>
                ${data.cover && data.cover.remote ? `<button type="button" class="btn btn--ghost btn--sm" id="e-cover-remote"><svg><use href="#i-server"/></svg>Seedbox…</button>` : ""}
                ${data.cover ? `<button type="button" class="btn btn--ghost btn--sm" id="e-cover-clear">Retirer</button>` : ""}
              </div>
            </div>
            ${data.meta ? `
            <details class="meta" id="e-meta" open>
              <summary>Fiche trouvée : <strong>${esc(data.meta.title || data.meta.source)}</strong> <span class="pill">${esc(data.meta.note || data.meta.source)}</span></summary>
              <div class="meta__body">
                ${data.meta.authors?.length ? `<p><span class="field__label">Auteur(s)</span> ${esc(data.meta.authors.join(", "))}</p>` : ""}
                ${data.meta.narrators?.length ? `<p><span class="field__label">Narrateur(s)</span> ${esc(data.meta.narrators.join(", "))}</p>` : ""}
                ${data.meta.publisher ? `<p><span class="field__label">Éditeur</span> ${esc(data.meta.publisher)}</p>` : ""}
                ${data.meta.year ? `<p><span class="field__label">Année</span> ${esc(String(data.meta.year))}</p>` : ""}
                ${data.meta.isbn ? `<p><span class="field__label">ISBN</span> ${esc(data.meta.isbn)}</p>` : ""}
                ${data.meta.asin ? `<p><span class="field__label">ASIN</span> ${esc(data.meta.asin)}</p>` : ""}
                ${data.meta.duration_seconds ? `<p><span class="field__label">Durée</span> ${(() => { const s = Math.round(data.meta.duration_seconds); const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60); return h ? `${h}h${String(m).padStart(2, "0")}` : `${m} min`; })()}</p>` : ""}
                ${data.meta.genres?.length ? `<p><span class="field__label">Genres</span> ${esc(data.meta.genres.slice(0, 6).join(", "))}</p>` : ""}
                ${data.meta.overview ? `<p><span class="field__label">Résumé</span></p><pre class="meta__overview">${esc(data.meta.overview)}</pre>` : ""}
                <button type="button" class="btn btn--ghost" id="e-meta-gen">Générer la description depuis la fiche</button>
              </div>
            </details>` : `<p class="muted" style="margin:0">Aucun .nfo trouvé pour ce fichier (à côté du .torrent, dans le pack du dossier des données, ou dans le dossier d'origine mémorisé à la création).</p>`}
            <label class="check"><input type="checkbox" id="e-rule"><span>Appliquer ces attributs à l'avenir aux titres contenant :</span></label>
            <input class="input" id="e-rule-text" placeholder="ex. MULTi.1080p" disabled>
            <p class="form-error" id="e-error" hidden></p>`,
        actions: [
            ...(data.has_manual ? [["Revenir à l'automatique", () => { send("resetEdit", id); }, "ghost left"]] : []),
            ["Annuler"],
            ["Enregistrer", async () => {
                const tokens = [];
                const cat = data.categories.find((c) => c.slug === $("#e-cat").value);
                for (const group of cat?.groups || []) for (const v of group.values) if (state.chosen.has(v.id)) tokens.push(`${group.slug}:${v.slug}`);
                const payload = {
                    title: $("#e-title").value, category: $("#e-cat").value, tokens,
                    description: $("#e-desc").value, rule: $("#e-rule").checked ? $("#e-rule-text").value : "",
                    cover: $("#e-cover") ? $("#e-cover").value : "",
                };
                const error = await call("applyEdit", id, JSON.stringify(payload));
                if (error) { const box = $("#e-error"); box.textContent = error; box.hidden = false; return false; }
                toast("Correction enregistrée.", "ok");
                return true;
            }, "primary"],
        ],
    });
    const renderGroups = () => {
        const cat = data.categories.find((c) => c.slug === $("#e-cat").value);
        const host = $("#e-groups", m);
        if (!cat || !cat.groups.length) { host.innerHTML = `<p style="margin:0">Aucun attribut pour cette catégorie.</p>`; return; }
        host.innerHTML = cat.groups.map((g, gi) => `<div><div class="group__label">${esc(g.label)}${g.required ? " <i>obligatoire</i>" : ""}${g.multiple ? "" : " <small style='color:var(--faint)'>(un seul choix)</small>"}</div>
            <div class="chips">${g.values.map((v) => `<button type="button" class="chip${state.chosen.has(v.id) ? " is-on" : ""}" data-g="${gi}" data-v="${v.id}">${esc(v.name)}</button>`).join("")}</div></div>`).join("");
        $$(".chip", host).forEach((chip) => chip.addEventListener("click", () => {
            const g = cat.groups[Number(chip.dataset.g)], v = Number(chip.dataset.v);
            if (state.chosen.has(v)) state.chosen.delete(v);
            else {
                if (!g.multiple) g.values.forEach((x) => state.chosen.delete(x.id));
                state.chosen.add(v);
            }
            renderGroups();
        }));
    };
    $("#e-cat", m).addEventListener("change", renderGroups);
    $("#e-rule", m).addEventListener("change", () => { $("#e-rule-text", m).disabled = !$("#e-rule", m).checked; });
    if (data.meta && $("#e-meta-gen", m)) {
        $("#e-meta-gen", m).addEventListener("click", () => {
            const box = $("#e-desc");
            box.value = data.meta.description || "";
            box.dispatchEvent(new Event("input", { bubbles: true }));
            toast("Description générée depuis la fiche.", "ok");
        });
    }
    // Cover : aperçu local via file:// si chemin local, boutons pour changer/retirer.
    const coverInput = $("#e-cover", m);
    const thumb = $("#e-cover-thumb", m);
    const showThumb = (path) => {
        if (!thumb || !path || isRemote(path)) { if (thumb) thumb.textContent = ""; return; }
        thumb.innerHTML = `<img src="file:///${path.replace(/\\/g, "/")}" alt="cover" onerror="this.parentElement.textContent=''">`;
    };
    if (coverInput) {
        showThumb(coverInput.value);
        $("#e-cover-pick", m).addEventListener("click", async () => {
            const c = await call("pickFile", "Choisir une cover", "Images (*.jpg *.jpeg *.png *.webp *.gif);;Tous les fichiers (*)");
            if (c) { coverInput.value = c; $("#e-cover-name", m).textContent = c.split(/[\\/]/).pop(); showThumb(c); }
        });
        if ($("#e-cover-remote", m)) $("#e-cover-remote", m).addEventListener("click", async () => {
            const c = await pickRemote("Seedbox : choisir une cover", isRemote(coverInput.value) ? coverInput.value : "", true);
            if (c) { coverInput.value = c; $("#e-cover-name", m).textContent = c.slice(5).split("/").pop(); if (thumb) thumb.textContent = ""; }
        });
        if ($("#e-cover-clear", m)) $("#e-cover-clear", m).addEventListener("click", () => {
            coverInput.value = "";
            $("#e-cover-name", m).textContent = "Aucune cover envoyée";
            if (thumb) thumb.textContent = "";
        });
    }
    renderGroups();
}

/* ------------------------------------------------------------- Publication */

async function publish() {
    const p = parse(await call("publishPrepare"));
    if (p.error) { alertModal("Publication impossible pour l'instant", p.error); return; }
    if (!p.to_send) {
        alertModal("Rien à publier", "Aucun fichier valide à publier" + (p.already ? ` (${p.already} déjà traité(s) d'après state.json).` : "."));
        return;
    }
    const facts = [
        `Les torrents seront visibles sur le site, ou envoyés en validation.`,
        p.already ? `${p.already} fichier(s) déjà publié(s) seront ignorés.` : "",
        p.blocked ? `${p.blocked} fichier(s) à corriger ne seront pas envoyés.` : "",
        p.tmdb_site ? `Fiches TMDB cherchées par le site : un peu plus long.` : "",
        `Durée estimée : ${p.minutes || "moins d'une"} minute(s).`,
    ].filter(Boolean);
    const m = modal({
        wide: true,
        title: `Publier ${p.to_send} torrent${p.to_send > 1 ? "s" : ""} ?`,
        body: `<p>Sur <strong>${esc(hostOf(p.site))}</strong>${p.username ? `, avec le compte <strong>${esc(p.username)}</strong>` : ""}.</p>
            <ul class="facts">${facts.map((f) => `<li>${esc(f)}</li>`).join("")}
            ${p.seed_checked ? "" : `<li class="warn">Seed non vérifié. Le dossier des données se sélectionne dans les réglages de l’analyse.</li>`}</ul>
            <button type="button" class="btn btn--ghost" id="publish-content">Vérifier les fichiers inclus avant publication</button>
            ${p.drafts.map((draft) => `
                <div class="field">
                    <label class="field__label" for="publish-title-${draft.id}">Titre sur Veldra · ${esc(draft.file)}</label>
                    <div class="inline-pick">
                        <input class="input" id="publish-title-${draft.id}" data-title-id="${draft.id}" value="${esc(draft.title)}" maxlength="255" spellcheck="false">
                        ${draft.suggested ? `<button type="button" class="btn btn--ghost btn--sm" data-suggest-id="${draft.id}">Proposer le titre Veldra</button>` : ""}
                    </div>
                    <label class="field__label" for="publish-desc-${draft.id}">Description sur Veldra</label>
                    <textarea class="input" id="publish-desc-${draft.id}" rows="5" maxlength="${p.description_max}" placeholder="Description complétée par le site si TMDB est activé">${esc(draft.description)}</textarea>
                    ${draft.report_inserted ? '<p class="field__help">Rapport technique inséré automatiquement.</p>' : ''}
                    ${draft.report_warning ? `<p class="field__help">${esc(draft.report_warning)}</p>` : ''}
                    ${!draft.has_nfo ? `<button type="button" class="btn btn--ghost btn--sm" data-report-id="${draft.id}" data-generate="true">Générer le rapport technique</button>` : ""}
                    <button type="button" class="btn btn--ghost btn--sm" data-report-id="${draft.id}">${draft.has_nfo ? "Insérer le rapport détecté" : "Importer un rapport technique…"}</button>
                </div>`).join("")}
            <p class="form-error" id="publish-error" hidden></p>`,
        actions: [["Annuler"], [`Publier ${p.to_send} torrent${p.to_send > 1 ? "s" : ""}`, async () => {
            const button = $(".btn--primary", m);
            button.disabled = true;
            const drafts = Object.fromEntries($$("[data-title-id]", m).map((input) => {
                const id = input.dataset.titleId;
                return [id, { title: input.value, description: $(`#publish-desc-${id}`, m).value, generated_report: m._generatedReports?.[id] || "" }];
            }));
            const error = await call("publishStart", JSON.stringify(drafts));
            if (!error) return true;
            const box = $("#publish-error", m);
            box.textContent = error;
            box.hidden = false;
            button.disabled = false;
            return false;
        }, "primary"]],
    });
    $("#publish-content", m).onclick = () => torrentContentsModal(p.drafts.map(d => d.id));
    $$("[data-suggest-id]", m).forEach((button) => {
        button.onclick = () => {
            const draft = p.drafts.find((entry) => String(entry.id) === button.dataset.suggestId);
            const input = $(`#publish-title-${draft.id}`, m);
            input.value = draft.suggested;
            input.focus();
        };
    });
    const reportButtons = $$("[data-report-id]", m);
    reportButtons.forEach((button) => {
        button.onclick = async () => {
            const id = Number(button.dataset.reportId);
            const box = $("#publish-error", m);
            const submit = $(".btn--primary", m);
            reportButtons.forEach(control => { control.disabled = true; });
            submit.disabled = true;
            box.hidden = true;
            try {
                const generated = button.dataset.generate === "true";
                const result = generated ? await new Promise(resolve => {
                    const requestId = ++nextDirectoryRequest;
                    pendingContents.set(requestId, resolve);
                    send("generateTechnicalReport", requestId, id);
                }) : parse(await call("publishTechnicalReport", id));
                if (result.error) { box.textContent = result.error; box.hidden = false; return; }
                if (!result.report || !m.isConnected) return;
                if (generated) {
                    (m._generatedReports ||= {})[id] = result.report;
                    button.textContent = "Rapport généré";
                    toast("Le rapport sera joint à la fiche technique.", "ok");
                    return;
                }
                const editor = $(`#publish-desc-${id}`, m);
                const heading = "## Données techniques";
                const block = result.report.startsWith(heading) ? result.report : heading + "\n" + result.report;
                let description = editor.value.trim() || result.intro;
                if (description.includes(block)) return;
                description = [description, block].filter(Boolean).join("\n\n");
                if (description.length > p.description_max) {
                    box.textContent = "Le rapport dépasse la longueur maximale de la description.";
                    box.hidden = false;
                    return;
                }
                editor.value = description;
                editor.focus();
            } finally {
                reportButtons.forEach(control => { control.disabled = false; });
                submit.disabled = false;
            }
        };
    });
}

/* ------------------------------------------------------------ Réglages analyse */

async function optionsModal() {
    const seeds = Object.entries(S.seed_modes).map(([k, v]) => `<option value="${k}"${k === S.seed_mode ? " selected" : ""}>${esc(v)}</option>`).join("");
    const tmdb = Object.entries(S.tmdb_modes).map(([k, v]) => `<option value="${k}"${k === S.tmdb_mode ? " selected" : ""}>${esc(v)}</option>`).join("");
    const vis = Object.entries(S.visibilities).map(([k, v]) => `<option value="${k}"${k === S.visibility ? " selected" : ""}>${esc(v)}</option>`).join("");
    const cats = `<option value="">Automatique (règles)</option>` + (S.categories || []).map((c) => `<option value="${esc(c.slug)}"${c.slug === S.category ? " selected" : ""}>${esc(c.label)}</option>`).join("");
    const suggestion = !S.data_dir && S.suggested_data_dir
        ? `<button type="button" class="link" id="o-suggest">Utiliser ${esc(S.suggested_data_dir)} (dossier de votre client torrent)</button>` : "";
    const m = modal({
        wide: true,
        title: "Réglages de l'analyse",
        body: `
        <label class="field"><span class="field__label">Dossier des données (celui où votre client torrent a les fichiers)</span>
            <span class="inline-pick"><input class="input" id="o-data" value="${esc(S.data_dir_manual ? S.data_dir : S.folder || S.data_dir)}" spellcheck="false"><button type="button" class="btn btn--ghost btn--sm" id="o-data-pick">Choisir…</button><button type="button" class="btn btn--ghost btn--sm" id="o-data-remote">${icon("server")}Seedbox…</button></span>
            <span class="field__help">Sert à vérifier que vous partagez bien chaque torrent avant de le publier. ${suggestion}</span></label>
        <label class="check"><input type="checkbox" id="o-data-manual"${S.data_dir_manual ? " checked" : ""}><span>Utiliser un dossier des données différent</span></label>
        <div class="grid2">
            <label class="field"><span class="field__label">Vérification du seed</span><select class="input" id="o-seed">${seeds}</select></label>
            <label class="field"><span class="field__label">Type de torrents</span><select class="input" id="o-vis">${vis}</select></label>
        </div>
        <div class="grid2">
            <label class="field"><span class="field__label">Catégorie</span><select class="input" id="o-cat">${cats}</select></label>
            <label class="field"><span class="field__label">Nombre maximum de fichiers (0 = tous)</span><input class="input" id="o-limit" type="number" min="0" step="100" value="${Number(S.limit) || 0}"></label>
        </div>
        <label class="field"><span class="field__label">Torrents analysés en parallèle (workers)</span>
            <input class="input" id="o-workers" type="number" min="1" max="32" step="1" value="${Number(S.scan_workers) || 1}">
            <span class="field__help">1 = un par un (recommandé : un seul canal SFTP), plus = test de perf uniquement.</span></label>
        <label class="field"><span class="field__label">Découpage des packs de séries</span><select class="input" id="o-pack">${Object.entries(S.pack_kinds || {}).map(([k, v]) => `<option value="${esc(k)}"${k === (S.pack_kind || "") ? " selected" : ""}>${esc(v)}</option>`).join("")}</select>
            <span class="field__help">Automatique : épisode, saison ou intégrale d'après le contenu du torrent, confirmé par TMDB quand c'est possible.</span></label>
        <label class="field"><span class="field__label">Fiches TMDB (affiche, résumé)</span><select class="input" id="o-tmdb">${tmdb}</select>
            <span class="field__help" id="o-tmdb-help"></span></label>
        <div id="o-tmdb-key" hidden>
            <label class="field"><span class="field__label">Ma clé TMDB</span><input class="input" id="o-key" type="password" placeholder="${S.has_tmdb_key ? "Clé mémorisée" : "Collez votre clé"}" spellcheck="false"></label>
            <label class="check" style="margin-top:10px"><input type="checkbox" id="o-key-remember"${S.tmdb_remember ? " checked" : ""}><span>Mémoriser la clé <em>(${esc(S.storage)})</em></span></label>
        </div>
        <label class="field"><span class="field__label">Fichier CSV de réglages (facultatif : titre, catégorie, description, attributs)</span>
            <span class="inline-pick"><input class="input" id="o-csv" value="${esc(S.csv)}" spellcheck="false"><button type="button" class="btn btn--ghost btn--sm" id="o-csv-pick">Choisir…</button></span></label>
        <div class="toggle-row"><div><b>Inclure les sous-dossiers</b><small>Cherche aussi les .torrent rangés plus bas.</small></div>
            <label class="switch"><input type="checkbox" id="o-rec"${S.recursive ? " checked" : ""}><i></i></label></div>`,
        actions: [["Annuler"], ["Enregistrer", () => {
            const values = {
                data_dir: $("#o-data-manual").checked ? $("#o-data").value.trim() : S.folder,
                data_dir_manual: $("#o-data-manual").checked, seed_mode: $("#o-seed").value, visibility: $("#o-vis").value,
                tmdb_mode: $("#o-tmdb").value, csv: $("#o-csv").value.trim(), recursive: $("#o-rec").checked,
                limit: Math.max(0, parseInt($("#o-limit").value, 10) || 0), pack_kind: $("#o-pack").value,
                scan_workers: Math.max(1, Math.min(32, parseInt($("#o-workers").value, 10) || 8)),
            };
            for (const [k, v] of Object.entries(values)) setPref(k, v);
            S.category = $("#o-cat").value;
            S.tmdb_remember = $("#o-key-remember").checked;
            S.tmdb_key_input = $("#o-key").value.trim();
            toast("Réglages enregistrés. Ils servent à la prochaine analyse.", "ok");
        }, "primary"]],
    });
    const helps = { off: "Aucune fiche : description tirée du NFO ou du titre.", own: "Votre clé gratuite (themoviedb.org › Paramètres › API).", site: "Le site cherche la fiche avec sa propre clé. Plus lent : un appel par torrent." };
    const sync = () => { $("#o-tmdb-key", m).hidden = $("#o-tmdb", m).value !== "own"; $("#o-tmdb-help", m).textContent = helps[$("#o-tmdb", m).value] || ""; };
    $("#o-tmdb", m).addEventListener("change", sync);
    sync();
    $("#o-data", m).addEventListener("input", () => { $("#o-data-manual", m).checked = true; });
    $("#o-data-pick", m).onclick = async () => { const c = await call("pickFolder", "Dossier des données téléchargées", $("#o-data").value); if (c) { $("#o-data").value = c; $("#o-data-manual").checked = true; } };
    $("#o-data-remote", m).onclick = async () => { const c = await pickRemote("Seedbox : dossier des données à seeder", isRemote($("#o-data").value) ? $("#o-data").value : ""); if (c) { $("#o-data").value = c; $("#o-data-manual").checked = true; } };
    $("#o-csv-pick", m).onclick = async () => { const c = await call("pickFile", "CSV de réglages", "CSV (*.csv);;Tous les fichiers (*)"); if (c) $("#o-csv").value = c; };
    const sug = $("#o-suggest", m);
    if (sug) sug.onclick = () => { $("#o-data").value = S.suggested_data_dir; $("#o-data-manual").checked = true; sug.remove(); };
}

/* ------------------------------------------------------------- Création */

function createModal({ source = "", each = false, output = "", integral = false }) {
    if (ui.status.creating) { toast("Une création est déjà en cours.", "warn"); return; }
    const remote = isRemote(source);
    const sb = S.seedbox || {};
    const ru = S.client_create?.type === "rutorrent" && S.client_create?.has_password;
    const methods = [["local", "Sur ce PC"], ["batch", "Création en lot"], ["seedbox", "Sur la seedbox (SFTP)"], ["rutorrent", "Sur la seedbox avec ruTorrent"]];
    const m = modal({
        wide: true,
        title: "Créer des .torrent",
        body: `
        <div class="segmented" id="c-method">${methods.map(([k, l]) => `<button type="button" data-m="${k}">${esc(l)}</button>`).join("")}</div>
        <p class="field__help" id="c-method-help"></p>
        <label class="field" id="c-batch-type-row" hidden><span class="field__label">Type de contenu</span>
            <select class="input" id="c-batch-type">
                <option value="series">Séries / Saisons</option>
                <option value="audiobooks">Livres audio</option>
                <option value="ebooks">Ebooks</option>
                <option value="movies">Films</option>
            </select></label>
        <label class="field"><span class="field__label">Contenu à partager</span>
            <span class="inline-pick"><input class="input" id="c-src" value="${esc(source || (remote ? "" : S.data_dir || ""))}" spellcheck="false">
            <button type="button" class="btn btn--ghost btn--sm" id="c-file">Fichier…</button><button type="button" class="btn btn--ghost btn--sm" id="c-dir">Dossier…</button></span></label>
        <label class="check" id="c-each-row"><input type="checkbox" id="c-each"${each ? " checked" : ""}><span>Un .torrent pour chaque fichier ou sous-dossier de ce dossier</span></label>
        <label class="check" id="c-integral-row"><input type="checkbox" id="c-integral"${integral ? " checked" : ""}><span>Ce dossier contient une série intégrale (tous les épisodes)</span></label>
        <label class="field"><span class="field__label">Enregistrer les .torrent dans${!output && S.create_output ? ' <small style="color:var(--faint)">(chemin par défaut des Paramètres)</small>' : ""}</span>
            <span class="inline-pick"><input class="input" id="c-out" value="${esc(output || S.create_output || (remote ? parentOf(source) : (isRemote(S.folder) ? "" : S.folder || "")))}" spellcheck="false"><button type="button" class="btn btn--ghost btn--sm" id="c-out-pick">Choisir…</button><button type="button" class="btn btn--ghost btn--sm" id="c-out-remote"><svg><use href="#i-server"/></svg>Seedbox…</button></span></label>
        <label class="check" id="c-private-row"><input type="checkbox" id="c-private" checked><span>Torrent privé (recommandé pour Veldra)</span></label>
        <div id="c-announce-row" hidden><label class="field"><span class="field__label">Adresse d'annonce (vous n'êtes pas connecté)</span><input class="input" id="c-announce" type="password" spellcheck="false" placeholder="https://…/announce"></label></div>
        <label class="field" id="c-client-source-row" hidden><span class="field__label">Chemin vu par qBittorrent (facultatif, pour Docker)</span><input class="input" id="c-client-source" spellcheck="false" placeholder="/downloads/Livre"></label>
        <p id="c-announce-note">${ui.connected ? "Adresse d'annonce : celle de votre compte (elle n'est jamais affichée)." : "Vous n'êtes pas connecté : le .torrent n'aura pas d'adresse d'annonce."}</p>
        <div id="c-progress" hidden><div class="bigbar"><i id="c-bar"></i></div><p id="c-text" style="margin-top:8px"></p></div>`,
        actions: [["Fermer", () => { if (m._creating) { send("createCancel"); return false; } }], ["Aperçu avant création", () => { go(false); return false; }, "primary"]],
    });
    m.dataset.kind = "create";
    m._integral = integral;
    m._batchType = "series"; // Type de lot par défaut
    $("#c-integral", m).onchange = () => { m._integral = $("#c-integral", m).checked; if (m._integral) $("#c-each", m).checked = false; };
    $("#c-each", m).onchange = () => { if ($("#c-each", m).checked) { $("#c-integral", m).checked = false; m._integral = false; } };
    $("#c-batch-type", m).onchange = () => { m._batchType = $("#c-batch-type", m).value; sync(); };
    let method = remote ? "seedbox" : (S.client_create?.type === "rutorrent" && S.client_create?.has_password && isRemote(S.create_output || "") ? "rutorrent" : "local");
    const helps = {
        local: "Les fichiers sont lus sur cet ordinateur.",
        batch: "Création en lot : un torrent par sous-dossier, avec préservation de l'arborescence.",
        seedbox: sb.connected ? `Le .torrent est calculé en lisant les fichiers sur ${sb.label} : rien n'est téléchargé.` : "Connectez d'abord la seedbox (explorateur, à droite).",
        rutorrent: ru ? "ruTorrent calcule le .torrent sur la Seedbox pour un fichier ou un dossier." : "Mémorisez d'abord votre connexion ruTorrent dans Paramètres → Clients BitTorrent (rôle « Création »).",
    };
    const batchHelps = {
        series: "Sélectionnez le dossier de la série. Un torrent par sous-dossier (saison), arborescence conservée.",
        audiobooks: "Sélectionnez la racine Audiobooks. Un torrent par dossier de livre, avec les chemins auteur et série conservés.",
        ebooks: "Sélectionnez le dossier racine. Un torrent par sous-dossier d'ebook, arborescence conservée.",
        movies: "Sélectionnez le dossier racine. Un torrent par sous-dossier de film, arborescence conservée.",
    };
    const sync = () => {
        $$("#c-method button", m).forEach((b) => b.classList.toggle("is-on", b.dataset.m === method));
        const isBatch = method === "batch";
        const local = ["local", "batch"].includes(method);

        // Afficher/masquer et mettre à jour le texte d'aide
        $("#c-batch-type-row", m).hidden = !isBatch;
        if (isBatch) {
            $("#c-method-help", m).textContent = batchHelps[m._batchType] || batchHelps.series;
        } else {
            $("#c-method-help", m).textContent = helps[method];
        }

        // Les deux checkboxes sont toujours visibles maintenant, sauf pour le mode batch où on affiche aussi
        $("#c-each-row", m).hidden = false;
        $("#c-integral-row", m).hidden = ["seedbox", "rutorrent"].includes(method);
        $("#c-client-source-row", m).hidden = true;
        $("#c-private-row", m).hidden = !local && method !== "seedbox";
        $("#c-announce-row", m).hidden = local || ui.connected;
        $("#c-announce-note", m).hidden = !local && !ui.connected;
        if (!local && !isRemote($("#c-src", m).value)) $("#c-src", m).value = "";
        if (!local && !isRemote($("#c-out", m).value) && S.create_output) $("#c-out", m).value = S.create_output;  // le défaut seedbox s'applique aux méthodes distantes
        if (local && isRemote($("#c-src", m).value)) $("#c-src", m).value = "";
        if (local && isRemote($("#c-out", m).value)) $("#c-out", m).value = "";
    };
    $$("#c-method button", m).forEach((b) => b.onclick = () => { method = b.dataset.m; sync(); });
    sync();
    const go = async (withoutAnnounce) => {
        if (!["local", "batch"].includes(method) && !sb.connected) { seedboxModal(); return; }
        const actualMethod = method === "batch" ? m._batchType : method;
        const options = {
            method: actualMethod, source: $("#c-src").value.trim(), each: !m._integral && $("#c-each").checked, output: $("#c-out").value.trim(),
            client_source: $("#c-client-source", m).value.trim(),
            private: $("#c-private").checked, without_announce: withoutAnnounce, announce: $("#c-announce").value.trim(),
        };
        if (withoutAnnounce) { send("createStart", JSON.stringify(options)); return; }
        const button = $(".btn--primary", m);
        button.disabled = true;
        try {
            const inventory = await previewContent(options.source, actualMethod, options.each);
            if (!m.isConnected) return;
            if (inventory.error) { alertModal("Aperçu impossible", inventory.error); return; }
            contentModal(inventory, "Vérifier le contenu avant création", [["Retour"], ["Confirmer la création", () => send("createStart", JSON.stringify(options)), "primary"]]);
        } finally { if (m.isConnected) button.disabled = false; }
    };
    m._go = go;
    // Quand on choisit le contenu à partager, le dossier des données suit
    // automatiquement (parent du pack choisi), sauf si l'utilisateur l'a modifié
    // manuellement entre-temps.
    const syncDataDirFromSource = () => {
        const src = $("#c-src").value.trim();
        if (!src) return;
        const parent = parentOf(src);
        const el = $("#desk-data");
        if (el && (!el.value.trim() || el.dataset.auto === "1")) {
            el.value = parent;
            el.dataset.auto = "1";
            el.dispatchEvent(new Event("input", { bubbles: true }));
        }
    };
    $("#c-file", m).onclick = async () => {
        const c = ["local", "batch"].includes(method) ? await call("pickFile", "Fichier à partager", "") : await pickRemote("Seedbox : fichier à partager", $("#c-src").value, true);
        if (c) { $("#c-src").value = c; syncDataDirFromSource(); }
    };
    $("#c-dir", m).onclick = async () => {
        const c = ["local", "batch"].includes(method) ? await call("pickFolder", "Dossier à partager", $("#c-src").value) : await pickRemote("Seedbox : dossier à partager", $("#c-src").value);
        if (c) { $("#c-src").value = c; syncDataDirFromSource(); }
    };
    $("#c-out-pick", m).onclick = async () => {
        const c = ["local", "batch"].includes(method) ? await call("pickFolder", "Dossier des .torrent", $("#c-out").value) : await pickRemote("Seedbox : où enregistrer le .torrent", $("#c-out").value || parentOf($("#c-src").value || sb.home));
        if (c) $("#c-out").value = c;
    };
    $("#c-out-remote", m).onclick = async () => {
        const c = await pickRemote("Seedbox : où enregistrer le .torrent", isRemote($("#c-out").value) ? $("#c-out").value : "");
        if (c) $("#c-out").value = c;
    };
}

/* ------------------------------------------------------------- Outils avancés */

function isRemote(path) { return typeof path === "string" && path.startsWith("sftp:/"); }
function displayPath(path) { return isRemote(path) ? `${S.seedbox?.label || "Seedbox"} : ${path.slice(5)}` : path; }

function applyTheme(theme, save = false) {
    S.theme = theme === "light" ? "light" : "dark";
    document.documentElement.dataset.theme = S.theme;
    const label = $("#menu-theme");
    if (label) label.textContent = S.theme === "light" ? "Thème sombre" : "Thème clair";
    if (save) setPref("theme", S.theme);
}

function refreshSeedbox(state) {
    if (state) S.seedbox = state;
    setFolder(S.folder);
    const label = $("#menu-seedbox");
    if (label) label.textContent = S.seedbox?.connected ? `Seedbox : ${S.seedbox.label}` : "Connecter une seedbox";
    // Bouton de reconnexion dans la barre des tâches quand la session SFTP est tombée.
    const task = $("#task-seedbox");
    if (task) {
        const wasConfigured = S.seedbox?.host && S.seedbox?.has_password && S.seedbox?.fingerprint;
        task.hidden = !(wasConfigured && !S.seedbox?.connected);
        if (!task.hidden) $("#task-seedbox-label").textContent = `Seedbox (${S.seedbox.label || S.seedbox.host})`;
    }
    renderPlaces();
}

function seedboxModal() {
    const sb = S.seedbox || {};
    const m = modal({
        title: "Connecter une seedbox",
        body: `<p style="margin-top:0">Accès SFTP (SSH) de votre seedbox : vous pourrez parcourir ses dossiers dans l'explorateur, y analyser des .torrent, vérifier le seed et créer des .torrent sans rien télécharger.</p>
        <div class="grid2" style="grid-template-columns:1fr 110px">
            <label class="field"><span class="field__label">Serveur</span><input class="input" id="s-host" value="${esc(sb.host || "")}" placeholder="seedbox.exemple.com" spellcheck="false"></label>
            <label class="field"><span class="field__label">Port</span><input class="input" id="s-port" type="number" min="1" max="65535" value="${Number(sb.port) || 22}"></label>
        </div>
        <div class="grid2">
            <label class="field"><span class="field__label">Identifiant</span><input class="input" id="s-user" value="${esc(sb.user || "")}" spellcheck="false"></label>
            <label class="field"><span class="field__label">Mot de passe</span><input class="input" id="s-pass" type="password" placeholder="${sb.has_password ? "Mot de passe mémorisé" : ""}"></label>
        </div>
        <label class="field"><span class="field__label">Empreinte du serveur (SHA256)</span><input class="input mono" id="s-fp" value="${esc(sb.fingerprint || "")}" placeholder="Remplie à la première connexion, après votre confirmation" spellcheck="false">
            <span class="field__help">Elle garantit que vous parlez bien à votre seedbox. Comparez-la avec celle donnée par votre hébergeur.</span></label>
        <label class="check"><input type="checkbox" id="s-remember"${sb.remember ? " checked" : ""}><span>Mémoriser cette connexion <em>${esc(S.storage)}</em></span></label>
        <label class="check"><input type="checkbox" id="s-auto"${sb.auto_connect ? " checked" : ""}${sb.remember ? "" : " disabled"}><span>Connecter la Seedbox au démarrage</span></label>
        <p class="form-error" id="s-error" hidden></p>`,
        actions: [
            ...(sb.host ? [["Oublier", () => { send("seedboxForget"); }, "ghost left"]] : []),
            ["Annuler"],
            ["Se connecter", () => { connect(); return false; }, "primary"],
        ],
    });
    m.dataset.kind = "seedbox";
    $("#s-remember", m).addEventListener("change", (event) => {
        $("#s-auto", m).disabled = !event.target.checked;
    });
    const connect = (fingerprint) => {
        $("#s-error", m).hidden = true;
        const btn = $(".btn--primary", m);
        btn.disabled = true;
        btn.innerHTML = `<span class="spinner"></span>Connexion…`;
        send("seedboxConnect", JSON.stringify({
            host: $("#s-host", m).value.trim(), port: Number($("#s-port", m).value) || 22, user: $("#s-user", m).value.trim(),
            password: $("#s-pass", m).value, fingerprint: fingerprint ?? $("#s-fp", m).value.trim(), remember: $("#s-remember", m).checked, auto_connect: $("#s-auto", m).checked,
        }));
    };
    m._connect = connect;
    $$("input", m).forEach((i) => i.addEventListener("keydown", (ev) => { if (ev.key === "Enter") connect(); }));
}

function seedboxEvent(e) {
    const m = $$("#modal-host .modal").find((x) => x.dataset.kind === "seedbox");
    const reset = () => { if (m) { const b = $(".btn--primary", m); b.disabled = false; b.textContent = "Se connecter"; } };
    if (e.state === "fingerprint") {
        reset();
        modal({
            title: "Première connexion à ce serveur",
            body: `<p>Empreinte présentée par <strong>${esc(e.values.host)}</strong> :</p><p class="mono fp">${esc(e.fingerprint)}</p>
                <p>Vérifiez qu'elle correspond à celle de votre hébergeur. Si oui, elle sera retenue : une empreinte différente bloquera la connexion avant l'envoi du mot de passe.</p>`,
            actions: [["Annuler"], ["Elle est correcte, se connecter", () => { if (m) { $("#s-fp", m).value = e.fingerprint; m._connect(e.fingerprint); } }, "primary"]],
        });
    } else if (e.state === "error") {
        reset();
        if (m) { const box = $("#s-error", m); box.textContent = e.message; box.hidden = false; }
        else if (e.automatic) toast(`Connexion automatique à la Seedbox impossible : ${e.message}`, "warn");
        else alertModal("Seedbox", e.message);
    } else if (e.state === "connected") {
        closeModal(m);
        refreshSeedbox(e.seedbox);
        toast(`Seedbox connectée : ${e.seedbox.label}.`, "ok");
        if (!e.automatic || isRemote(ui.explorer.path)) openDir(e.seedbox.home);
    } else if (e.state === "disconnected" || e.state === "forgotten") {
        refreshSeedbox(e.seedbox);
        if (isRemote(ui.explorer.path)) openDir(S.explorer_local || "");
        if (e.state === "forgotten") toast("Connexion à la seedbox oubliée.", "ok");
        else if (!m) toast("Seedbox déconnectée (session expirée). Utilisez le bouton « Seedbox » de la barre des tâches pour vous reconnecter.", "warn", [["Reconnecter", () => send("seedboxConnectSaved")]], 9000);
    }
}

/* Petit explorateur distant pour choisir un dossier (ou un fichier) de la seedbox. */
function pickRemote(title, start, files = false) {
    return new Promise((resolve) => {
        if (!S.seedbox?.connected) { seedboxModal(); resolve(""); return; }
        let path = isRemote(start) ? start : S.seedbox.home;
        let chosen = "";
        const m = modal({
            wide: true,
            title,
            body: `<div class="rpick"><div class="rpick__bar"><button type="button" class="icon-btn" id="r-up" title="Dossier parent">${icon("up")}</button><span class="rpick__path" id="r-path"></span></div>
                <ul class="rpick__list" id="r-list"></ul></div>`,
            actions: [["Annuler"], [files ? "Choisir ce fichier" : "Choisir ce dossier", () => { if (files && !chosen) return false; resolve(files ? chosen : path); }, "primary"]],
        });
        const btn = $(".btn--primary", m);
        const load = async (target) => {
            const data = await listDirectory(target);
            path = data.path || target;
            chosen = "";
            $("#r-path", m).textContent = path.slice(5);
            if (files) btn.disabled = true;
            const entries = (data.entries || []).filter((x) => x.dir || files);
            $("#r-list", m).innerHTML = data.error ? `<li class="files__empty">${esc(data.error)}</li>` :
                entries.length ? entries.map((x, i) => `<li class="f f--${x.kind}" data-i="${i}">${icon(x.dir ? "folder" : x.kind)}<span>${esc(x.name)}</span><small>${x.dir ? "" : humanSize(x.size)}</small></li>`).join("")
                : `<li class="files__empty">${files ? "Dossier vide." : "Aucun sous-dossier."}</li>`;
            $$("#r-list .f", m).forEach((li) => {
                const x = entries[Number(li.dataset.i)];
                li.onclick = () => { if (x.dir) { if (!files) { $$("#r-list .f", m).forEach((o) => o.classList.toggle("is-sel", o === li)); path = x.path; $("#r-path", m).textContent = path.slice(5); } } else { chosen = x.path; btn.disabled = false; $$("#r-list .f", m).forEach((o) => o.classList.toggle("is-sel", o === li)); } };
                li.ondblclick = () => { if (x.dir) load(x.path); };
            });
            $("#r-up", m).disabled = !data.parent;
            $("#r-up", m).onclick = () => data.parent && load(data.parent);
        };
        $("[data-close]", m).addEventListener("click", () => resolve(""));
        $(".btn--ghost", m).addEventListener("click", () => resolve(""));
        load(path);
    });
}

function clientModal(onlyId) {
    if (ui.status.tool || ui.status.scanning || ui.status.publishing) { toast("Une opération est en cours : attendez sa fin.", "warn"); return; }
    const rows = [...ui.rows.values()];
    const ready = rows.filter((r) => r.status === "ok" || r.status === "sent").map((r) => r.id);
    const readable = rows.filter((r) => r.editable).map((r) => r.id);
    const selected = onlyId ?? ui.selected;
    if (!readable.length) { toast("Analysez d'abord un dossier de .torrent.", "warn"); return; }
    const c = S.client_send || {};
    const types = Object.entries(c.types || {}).map(([k, v]) => `<option value="${k}"${k === (c.type || "qbittorrent") ? " selected" : ""}>${esc(v)}</option>`).join("");
    const data = S.data_dir || "";
    const m = modal({
        wide: true,
        title: "Envoyer au client BitTorrent",
        body: `<p style="margin-top:0">Les .torrent sont ajoutés <strong>à l'arrêt</strong> dans votre client (sur ce PC ou sur la seedbox), pointés sur le dossier des données : il ne reste qu'à vérifier puis démarrer.</p>
        <div class="segmented" id="k-scope">
            ${selected != null && ui.rows.get(selected)?.editable ? `<button type="button" data-s="one">Ligne sélectionnée</button>` : ""}
            <button type="button" data-s="ready">Les ${ready.length} prêt(s)</button>
            <button type="button" data-s="all">Tous les ${readable.length} lisibles</button>
        </div>
        <button type="button" class="btn btn--ghost" id="k-content">Vérifier les fichiers à envoyer</button>
        <div id="k-content-summary" class="field__help"></div>
        <div class="grid2">
            <label class="field"><span class="field__label">Client</span><select class="input" id="k-type">${types}</select></label>
            <label class="field"><span class="field__label">Adresse de l'interface Web</span><input class="input" id="k-addr" value="${esc(c.address || "")}" placeholder="https://… ou http://localhost:8080" spellcheck="false"></label>
        </div>
        <div class="grid2">
            <label class="field"><span class="field__label">Identifiant</span><input class="input" id="k-user" value="${esc(c.username || "")}" spellcheck="false"></label>
            <label class="field"><span class="field__label">Mot de passe</span><input class="input" id="k-pass" type="password" placeholder="${c.has_password ? "Mot de passe mémorisé" : ""}"></label>
        </div>
        <label class="check"><input type="checkbox" id="k-auto" checked><span>Détecter automatiquement le dossier de chaque torrent</span></label>
        <label class="field"><span class="field__label">Dossier des données, tel que le client le voit</span>
            <span class="inline-pick"><input class="input" id="k-folder" value="${esc(data)}" spellcheck="false"><button type="button" class="btn btn--ghost btn--sm" id="k-pick">Ce PC…</button><button type="button" class="btn btn--ghost btn--sm" id="k-remote">${icon("server")}Seedbox…</button></span>
            <span class="field__help">ruTorrent : copiez l'adresse de ruTorrent depuis votre navigateur. Un chemin de la seedbox est converti pour le client.</span></label>
        <label class="check"><input type="checkbox" id="k-remember"${c.remember ? " checked" : ""}><span>Mémoriser cette connexion <em>${esc(S.storage)}</em></span></label>
        <div id="k-progress" hidden><div class="bigbar"><i id="k-bar"></i></div><p id="k-text" style="margin-top:8px"></p></div>`,
        actions: [
            ...(c.address ? [["Oublier la connexion", () => { send("clientForget", JSON.stringify("send")); }, "ghost left"]] : []),
            ["Fermer"],
            ["Envoyer", () => {
                const ids = scope === "one" ? [selected] : scope === "ready" ? ready : readable;
                if (!ids.length) { toast("Aucun torrent prêt : choisissez « Tous les lisibles ».", "warn"); return false; }
                send("clientSend", JSON.stringify({
                    ids, role: "send", type: $("#k-type", m).value, address: $("#k-addr", m).value.trim(), username: $("#k-user", m).value.trim(),
                    password: $("#k-pass", m).value, folder: $("#k-folder", m).value.trim(), automatic: $("#k-auto", m).checked, remember: $("#k-remember", m).checked,
                }));
                return false;
            }, "primary"],
        ],
    });
    m.dataset.kind = "client";
    let scope = selected != null && onlyId != null ? "one" : "ready";
    const syncFolder = () => {
        const automatic = $("#k-auto", m).checked;
        const field = $("#k-folder", m);
        field.readOnly = automatic;
        $("#k-pick", m).disabled = automatic;
        $("#k-remote", m).disabled = automatic;
        if (automatic) {
            const ids = scope === "one" ? [selected] : scope === "ready" ? ready : readable;
            const folders = new Set(ids.map(id => ui.rows.get(id)?.client_data_dir || ""));
            field.value = folders.size === 1 ? [...folders][0] : "";
            field.placeholder = folders.size > 1 ? "Dossier propre à chaque torrent" : "Dossier à vérifier automatiquement";
        } else if (!field.value) field.value = data;
    };
    const syncScope = () => {
        $$("#k-scope button", m).forEach((b) => b.classList.toggle("is-on", b.dataset.s === scope)); syncFolder();
        const ids = scope === "one" ? [selected] : scope === "ready" ? ready : readable;
        const count = ids.reduce((n, id) => n + Number(ui.rows.get(id)?.files || 0), 0);
        $("#k-content-summary", m).textContent = `${ids.length} torrent(s) · ${count} fichier(s) inclus, disponibles dans l’aperçu.`;
    };
    $("#k-content", m).onclick = () => torrentContentsModal(scope === "one" ? [selected] : scope === "ready" ? ready : readable);
    $("#k-auto", m).onchange = syncFolder;
    $$("#k-scope button", m).forEach((b) => b.onclick = () => { scope = b.dataset.s; syncScope(); });
    if (!$(`#k-scope [data-s="${scope}"]`, m)) scope = "ready";
    syncScope();
    $("#k-pick", m).onclick = async () => { const x = await call("pickFolder", "Dossier des données", $("#k-folder", m).value); if (x) $("#k-folder", m).value = x; };
    $("#k-remote", m).onclick = async () => { const x = await pickRemote("Seedbox : dossier des données", $("#k-folder", m).value); if (x) $("#k-folder", m).value = x; };
}

function nfoModal({ source = "" }) {
    if (ui.status.tool || ui.status.scanning || ui.status.publishing) { toast("Une opération est en cours : attendez sa fin.", "warn"); return; }
    if (!S.has_node) { alertModal("Node.js nécessaire", "La création de NFO utilise Node.js 22 ou plus récent et FFmpeg (ffprobe). Installez-les puis relancez Veldra Upload."); return; }
    const name = (p) => p.split(/[\\/]/).pop();
    const m = modal({
        wide: true,
        title: "Créer un NFO",
        body: `<p style="margin-top:0">Rapport technique de la vidéo (FFmpeg : codec, résolution, langues, sous-titres), à joindre à la publication.</p>
        <label class="field"><span class="field__label">Vidéo</span>
            <span class="inline-pick"><input class="input" id="n-src" value="${esc(source)}" spellcheck="false"><button type="button" class="btn btn--ghost btn--sm" id="n-pick">Ce PC…</button><button type="button" class="btn btn--ghost btn--sm" id="n-remote">${icon("server")}Seedbox…</button></span></label>
        <label class="field"><span class="field__label">Enregistrer le NFO sous</span>
            <span class="inline-pick"><input class="input" id="n-out" value="" spellcheck="false"><button type="button" class="btn btn--ghost btn--sm" id="n-out-pick">Ce PC…</button><button type="button" class="btn btn--ghost btn--sm" id="n-out-remote">${icon("server")}Seedbox…</button></span>
            <span class="field__help">Par défaut, le rapport est enregistré à côté de la vidéo. Vous pouvez choisir une autre destination.</span></label>
        <div id="n-progress" hidden><div class="bigbar is-busy"><i></i></div><p style="margin-top:8px">Analyse de la vidéo…</p></div>`,
        actions: [["Fermer"], ["Créer le NFO", () => {
            send("nfoCreate", JSON.stringify({ source: $("#n-src", m).value.trim(), target: $("#n-out", m).value.trim() }));
            return false;
        }, "primary"]],
    });
    m.dataset.kind = "nfo";
    const suggest = () => {
        const src = $("#n-src", m).value.trim();
        $("#n-out", m).value = src ? src + ".nfo" : "";
    };
    $("#n-src", m).addEventListener("change", suggest);
    $("#n-pick", m).onclick = async () => { const x = await call("pickFile", "Vidéo à analyser", "Vidéos (*.mkv *.mp4 *.avi *.m2ts *.ts *.mov *.wmv *.webm);;Tous les fichiers (*)"); if (x) { $("#n-src", m).value = x; suggest(); } };
    $("#n-remote", m).onclick = async () => { const x = await pickRemote("Seedbox : vidéo à analyser", $("#n-src", m).value ? parentOf($("#n-src", m).value) : isRemote(ui.explorer.path) ? ui.explorer.path : S.seedbox?.home || "", true); if (x) { $("#n-src", m).value = x; suggest(); } };
    suggest();
    $("#n-out-pick", m).onclick = async () => {
        const output = $("#n-out", m);
        const x = await call("pickSave", "Enregistrer le NFO", isRemote(output.value) ? name(output.value) : output.value);
        if (x) output.value = x;
    };
    $("#n-out-remote", m).onclick = async () => {
        if (!S.seedbox?.connected) {
            alertModal("Seedbox déconnectée", "Connectez la seedbox pour enregistrer le rapport.");
            return;
        }
        const src = $("#n-src", m).value.trim();
        const output = $("#n-out", m);
        const start = isRemote(output.value) ? parentOf(output.value) : isRemote(src) ? parentOf(src) : S.seedbox.home;
        const folder = await pickRemote("Seedbox : dossier où enregistrer le NFO", start);
        if (folder) output.value = folder.replace(/\/+$/, "") + "/" + (src ? name(src) : "rapport") + ".nfo";
    };
}

function toolEvent(e) {
    const m = $$("#modal-host .modal").find((x) => x.dataset.kind === e.tool);
    if (e.type === "tool_started") {
        if (m) { const p = $(`#${e.tool === "client" ? "k" : "n"}-progress`, m); if (p) p.hidden = false; $(".btn--primary", m).disabled = true; }
    } else if (e.type === "tool_progress") {
        if (m && e.tool === "client") { $("#k-bar", m).style.width = `${(100 * (e.index - 1)) / e.total}%`; $("#k-text", m).textContent = `${e.index} / ${e.total} : ${e.name}`; }
    } else if (e.type === "tool_done") {
        closeModal(m);
        toast(e.message, e.ok ? "ok" : "warn", e.ok ? [] : [["Voir le journal", () => toggleJournal(true)]], 8000);
        if (e.tool === "nfo" && ui.explorer.path) openDir(ui.explorer.path, false);
    }
}

/* ------------------------------------------------------------- Explorateur */

function wireExplorer() {
    $("#fx-back").onclick = () => { const p = ui.explorer.back.pop(); if (p) { ui.explorer.forward.push(ui.explorer.path); openDir(p, false); } };
    $("#fx-forward").onclick = () => { const p = ui.explorer.forward.pop(); if (p) { ui.explorer.back.push(ui.explorer.path); openDir(p, false); } };
    $("#fx-up").onclick = () => { if (ui.explorer.data?.parent) openDir(ui.explorer.data.parent); };
    $("#fx-reload").onclick = () => openDir(ui.explorer.path, false);
    $("#fx-search").addEventListener("input", (e) => { ui.explorer.filter = e.target.value.toLowerCase(); renderFiles(); });
    const list = $("#fx-list");
    list.addEventListener("click", (e) => {
        const li = e.target.closest(".f");
        if (li) selectFile(Number(li.dataset.i));
    });
    list.addEventListener("dblclick", (e) => {
        const li = e.target.closest(".f");
        if (!li) return;
        const entry = visibleEntries()[Number(li.dataset.i)];
        if (entry.dir) openDir(entry.path);
        else if (entry.kind === "torrent") askScanFolder(parentOf(entry.path));
    });
    list.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        const li = e.target.closest(".f");
        if (li) selectFile(Number(li.dataset.i));
        else { ui.explorer.selected = null; renderActions(); }
        openCtx(fileActions(), e.clientX, e.clientY);
    });
    list.addEventListener("dragstart", (e) => {
        const li = e.target.closest(".f");
        if (!li) return;
        const entry = visibleEntries()[Number(li.dataset.i)];
        e.dataTransfer.setData("text/x-veldra-path", JSON.stringify({ path: entry.path, dir: entry.dir }));
        e.dataTransfer.effectAllowed = "copy";
    });
    list.addEventListener("keydown", (e) => {
        const entries = visibleEntries();
        if (!entries.length) return;
        let i = ui.explorer.selected ?? -1;
        if (e.key === "ArrowDown") i = Math.min(entries.length - 1, i + 1);
        else if (e.key === "ArrowUp") i = Math.max(0, i - 1);
        else if (e.key === "Enter" && i >= 0 && entries[i].dir) { openDir(entries[i].path); return; }
        else if (e.key === "Backspace") { $("#fx-up").click(); return; }
        else return;
        e.preventDefault();
        selectFile(i);
        $(`#fx-list .f[data-i="${i}"]`)?.scrollIntoView({ block: "nearest" });
    });
    renderPlaces();
}

function openCtx(actions, x, y) {
    if (!actions.length) return;
    const ctx = $("#ctx");
    ctx.innerHTML = actions.map((a, i) => `<button data-i="${i}">${icon(a.icon)}${esc(a.label)}</button>`).join("");
    ctx.hidden = false;
    const w = 270, h = actions.length * 36 + 12;
    ctx.style.left = `${Math.max(8, Math.min(x, innerWidth - w - 8))}px`;
    ctx.style.top = `${Math.max(8, Math.min(y, innerHeight - h - 8))}px`;
    $$("button", ctx).forEach((b) => b.onclick = () => { ctx.hidden = true; actions[Number(b.dataset.i)].run(); });
}

function renderPlaces() {
    const groups = [["Raccourcis", ["home", "desktop", "downloads", "documents", "videos"]], ["Clients torrent", ["client"]], [S.system === "Windows" ? "Lecteurs" : "Disques", ["drive", "mount"]]];
    const iconFor = { home: "home", desktop: "desktop", downloads: "downloads", documents: "documents", videos: "videos", client: "client", drive: "drive", mount: "mount" };
    $("#places").innerHTML = groups.map(([title, kinds]) => {
        const items = S.places.filter((p) => kinds.includes(p.kind));
        if (!items.length) return "";
        return `<div class="places__title">${esc(title)}</div>` + items.map((p) =>
            `<button class="place place--${p.kind}" data-path="${esc(p.path)}" title="${esc(p.path)}">${icon(iconFor[p.kind] || "folder")}<span>${esc(p.label)}</span>${p.detail && p.kind !== "client" ? `<small>${esc(p.detail)}</small>` : ""}</button>`).join("");
    }).join("");
    const sb = S.seedbox || {};
    $("#places").insertAdjacentHTML("beforeend", `<div class="places__title">Seedbox</div>` + (sb.connected
        ? `<button class="place place--seedbox" data-path="${esc(sb.home)}" title="${esc(sb.label)}">${icon("server")}<span>${esc(sb.label)}</span><small>SFTP</small></button>
           <button class="place place--action" id="sb-off">${icon("x")}<span>Déconnecter</span></button>`
        : `<button class="place place--action" id="sb-on">${icon("server")}<span>${sb.host ? `Reconnecter ${esc(sb.host)}` : "Connecter une seedbox…"}</span></button>`));
    $$(".place[data-path]").forEach((b) => b.onclick = () => openDir(b.dataset.path));
    const on = $("#sb-on"), off = $("#sb-off");
    if (on) on.onclick = () => seedboxModal();
    if (off) off.onclick = () => send("seedboxDisconnect");
}

const pendingDirectories = new Map();
const pendingContents = new Map();
let nextDirectoryRequest = 0;
let explorerRequest = 0;

async function listDirectory(path) {
    const requestId = ++nextDirectoryRequest;
    return new Promise(resolve => {
        pendingDirectories.set(requestId, resolve);
        send("listDirectory", requestId, path);
    });
}

function previewContent(path, method = isRemote(path) ? "seedbox" : "local", each = false) {
    const requestId = ++nextDirectoryRequest;
    return new Promise(resolve => {
        pendingContents.set(requestId, resolve);
        send("previewContent", requestId, path, method, each);
    });
}

function renderContent(container, data) {
    if (data.error) { container.textContent = data.error; return; }
    const entries = data.entries || [];
    container.innerHTML = `<p><b>${data.count} fichier(s) · ${esc(humanSize(data.size))}</b> · ${data.torrents || 1} torrent(s)</p>
        ${data.estimated ? `<p class="field__help">Inventaire du dossier : ruTorrent détermine le contenu final. Vérifiez le torrent obtenu avant envoi.</p>` : ""}
        <input type="search" class="input" data-content-filter placeholder="Filtrer les fichiers et dossiers…">
        <div data-content-rows style="max-height:46vh;overflow:auto"></div>
        <div class="row"><button type="button" class="btn btn--ghost btn--sm" data-content-prev>Précédent</button><span data-content-page></span><button type="button" class="btn btn--ghost btn--sm" data-content-next>Suivant</button></div>`;
    let page = 0;
    const pageSize = 100;
    const filter = $("[data-content-filter]", container);
    const redraw = () => {
        const query = filter.value.toLocaleLowerCase();
        const visible = entries.filter(e => e.path.toLocaleLowerCase().includes(query));
        const pages = Math.max(1, Math.ceil(visible.length / pageSize));
        page = Math.min(page, pages - 1);
        const group = visible.slice(page * pageSize, (page + 1) * pageSize);
        let last = null;
        $("[data-content-rows]", container).innerHTML = group.map(e => {
            const parts = e.path.split("/");
            const name = parts.pop();
            const parent = parts.join("/") || "Racine";
            const heading = last !== parent ? `<div class="field__label" style="margin-top:12px">📁 ${esc(parent)}</div>` : "";
            last = parent;
            return `${heading}<div class="row" style="justify-content:space-between;gap:12px;padding:5px 0"><span style="overflow-wrap:anywhere">${esc(name)}${e.padding ? " (remplissage)" : ""}</span><small style="white-space:nowrap">${esc(humanSize(e.size))}</small></div>`;
        }).join("") || "Aucun fichier correspondant.";
        $("[data-content-page]", container).textContent = `${page + 1}/${pages} · ${visible.length} fichier(s)`;
        $("[data-content-prev]", container).disabled = page === 0;
        $("[data-content-next]", container).disabled = page + 1 >= pages;
    };
    filter.oninput = () => { page = 0; redraw(); };
    $("[data-content-prev]", container).onclick = () => { page--; redraw(); };
    $("[data-content-next]", container).onclick = () => { page++; redraw(); };
    redraw();
}

function contentModal(data, title = "Contenu du dossier", actions = [["Fermer"]]) {
    const m = modal({title, wide: true, body: `<p>${esc(data.name || "")}</p><div data-content-body></div>`, actions});
    renderContent($("[data-content-body]", m), data);
    return m;
}

async function folderContentsModal(path) {
    if (!path) return;
    const m = modal({title: "Fichiers du dossier et des sous-dossiers", wide: true, body: `<p>${esc(displayPath(path))}</p><div data-content-body>Lecture du dossier…</div>`});
    const data = await previewContent(path);
    if (m.isConnected) renderContent($("[data-content-body]", m), data);
}

function torrentContentsModal(ids) {
    if (!ids.length) { toast("Aucun torrent à vérifier.", "warn"); return; }
    const m = modal({title: "Fichiers inclus dans les torrents", wide: true,
        body: `<label class="field"><span class="field__label">Torrent</span><select class="input" data-content-torrent>${ids.map(id => `<option value="${id}">${esc(ui.rows.get(id)?.title || String(id))}</option>`).join("")}</select></label><div data-content-body>Lecture du contenu…</div>`});
    const select = $("[data-content-torrent]", m);
    let request = 0;
    const load = async () => {
        const current = ++request;
        const data = parse(await call("torrentContent", Number(select.value)));
        if (m.isConnected && current === request) renderContent($("[data-content-body]", m), data);
    };
    select.onchange = load;
    load();
}

async function openDir(path, remember = true) {
    const requested = ++explorerRequest;
    const data = await listDirectory(path || "");
    if (requested !== explorerRequest) return;
    if (data.error && !data.entries.length && data.error === "Dossier introuvable.") {
        toast(`Dossier introuvable : ${path}`, "warn");
        if (!ui.explorer.path) openDir("");
        return;
    }
    if (remember && ui.explorer.path && ui.explorer.path !== data.path) { ui.explorer.back.push(ui.explorer.path); ui.explorer.forward = []; }
    ui.explorer.path = data.path;
    ui.explorer.data = data;
    ui.explorer.selected = null;
    ui.explorer.filter = "";
    $("#fx-search").value = "";
    if (isRemote(data.path)) { if (data.error && !data.entries.length && !S.seedbox?.connected) { refreshSeedbox(); } }
    else { setPref("explorer_path", data.path); S.explorer_local = data.path; }
    $(".files").classList.toggle("is-remote", isRemote(data.path));
    $("#crumbs").innerHTML = data.crumbs.map((c, i) => `${i ? `<span class="crumb-sep">›</span>` : ""}<button class="crumb" data-path="${esc(c.path)}">${esc(c.label)}</button>`).join("");
    $$(".crumb").forEach((b) => b.onclick = () => openDir(b.dataset.path));
    const crumbs = $("#crumbs");
    crumbs.scrollLeft = crumbs.scrollWidth;
    $("#fx-back").disabled = !ui.explorer.back.length;
    $("#fx-forward").disabled = !ui.explorer.forward.length;
    $("#fx-up").disabled = !data.parent;
    $$(".place").forEach((b) => b.classList.toggle("is-on", b.dataset.path === data.path || (b.classList.contains("place--seedbox") && isRemote(data.path))));
    renderFiles();
}

function visibleEntries() {
    const all = ui.explorer.data?.entries || [];
    return ui.explorer.filter ? all.filter((e) => e.name.toLowerCase().includes(ui.explorer.filter)) : all;
}

function humanSize(bytes) {
    if (!bytes) return "";
    const units = ["o", "Ko", "Mo", "Go", "To"];
    let i = 0, n = bytes;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
    return `${n.toFixed(n < 10 && i ? 1 : 0).replace(".", ",")} ${units[i]}`;
}

function renderFiles() {
    const data = ui.explorer.data;
    const entries = visibleEntries();
    const list = $("#fx-list");
    if (data.error) list.innerHTML = `<li class="files__empty">${esc(data.error)}</li>`;
    else if (!entries.length) list.innerHTML = `<li class="files__empty">${ui.explorer.filter ? "Aucun élément ne correspond." : "Ce dossier est vide."}</li>`;
    else {
        const formatter = new Intl.DateTimeFormat("fr-FR", { day: "2-digit", month: "short", year: "numeric" });
        const date = (t) => t ? formatter.format(new Date(t * 1000)) : "";
        list.innerHTML = entries.map((e, i) => `<li class="f f--${e.kind}${ui.explorer.selected === i ? " is-sel" : ""}" data-i="${i}" draggable="true" title="${esc(e.name)}">
            <span class="f__name">${icon(e.kind === "folder" ? "folder" : e.kind)}<span>${esc(e.name)}</span></span>
            <span class="f__size">${e.dir ? "" : humanSize(e.size)}</span><span class="f__date">${date(e.modified)}</span></li>`).join("")
            + (data.truncated ? `<li class="files__empty">Dossier très grand : seuls les premiers éléments sont affichés.</li>` : "");
    }
    renderActions();
}

function selectFile(i) {
    ui.explorer.selected = i;
    $$("#fx-list .f").forEach((li) => li.classList.toggle("is-sel", Number(li.dataset.i) === i));
    renderActions();
}

function fileManagerName() {
    return S.system === "Windows" ? "l'Explorateur Windows" : S.system === "macOS" ? "le Finder" : "le gestionnaire de fichiers";
}

function fileActions() {
    const entry = ui.explorer.selected != null ? visibleEntries()[ui.explorer.selected] : null;
    const here = ui.explorer.path;
    const remote = isRemote(here);
    const where = remote ? "sur la seedbox" : "";
    const actions = [];
    const video = (e) => e && !e.dir && e.kind === "video";
    if (!entry) {
        if (here && !ui.explorer.data?.error) actions.push({ label: "Analyser ce dossier", icon: "upload", primary: true, run: () => scanHere(here) });
        if (here && !ui.explorer.data?.error) actions.push({ label: "Voir tous les fichiers", icon: "folder", run: () => folderContentsModal(here) });
        if (here && !ui.explorer.data?.error) actions.push({ label: "Créer un .torrent du dossier complet", icon: "hammer", run: () => createModal({ source: here, output: here, integral: S.pack_kind === "Série complète" }) });
        if (!remote) actions.push({ label: "Créer un .torrent par élément", icon: "hammer", run: () => createModal({ source: here, each: true }) });
        actions.push({ label: "En faire le dossier des données", icon: "data", run: () => setData(here) });
        if (remote) actions.push({ label: "Déconnecter la seedbox", icon: "x", run: () => send("seedboxDisconnect") });
        else actions.push({ label: `Ouvrir dans ${fileManagerName()}`, icon: "open", run: () => send("openInSystem", here) });
        return actions;
    }
    if (entry.dir) {
        actions.push({ label: "Analyser ce dossier", icon: "upload", primary: true, run: () => scanHere(entry.path) });
        actions.push({ label: "Voir tous les fichiers", icon: "folder", run: () => folderContentsModal(entry.path) });
        actions.push({ label: `Créer un .torrent ${where}`.trim(), icon: "hammer", run: () => createModal({ source: entry.path }) });
        actions.push({ label: "En faire le dossier des données", icon: "data", run: () => setData(entry.path) });
    } else if (entry.kind === "torrent") {
        actions.push({ label: "Analyser son dossier", icon: "upload", primary: true, run: () => scanHere(parentOf(entry.path)) });
    } else {
        if (ui.explorer.data?.torrents) actions.push({ label: "Analyser ce dossier", icon: "upload", primary: true, run: () => scanHere(here) });
        actions.push({ label: `Créer un .torrent ${where}`.trim(), icon: "hammer", primary: !ui.explorer.data?.torrents, run: () => createModal({ source: entry.path }) });
        if (video(entry)) actions.push({ label: "Créer un NFO", icon: "text", run: () => nfoModal({ source: entry.path }) });
    }
    if (!remote) actions.push({ label: `Montrer dans ${fileManagerName()}`, icon: "open", run: () => send("openInSystem", entry.path) });
    return actions;
}

function renderActions() {
    const bar = $("#fx-actions");
    const entry = ui.explorer.selected != null ? visibleEntries()[ui.explorer.selected] : null;
    const data = ui.explorer.data || {};
    const label = entry ? `<b>${esc(entry.name)}</b>` :
        (data.torrents ? `Ce dossier contient <b>${data.torrents} .torrent</b>` : `${(data.entries || []).length} élément(s)`);
    const actions = fileActions();
    const shown = actions.slice(0, 2);
    bar.innerHTML = `<span class="sel">${label}</span>` + shown.map((a, i) =>
        `<button class="btn btn--sm ${a.primary ? "btn--primary" : "btn--ghost"}" data-i="${i}">${icon(a.icon)}${esc(a.label)}</button>`).join("")
        + (actions.length > shown.length ? `<button class="btn btn--sm btn--ghost" data-more title="Autres actions">Plus…</button>` : "");
    $$("button[data-i]", bar).forEach((b) => b.onclick = () => actions[Number(b.dataset.i)].run());
    const more = $("[data-more]", bar);
    if (more) more.onclick = () => { const r = more.getBoundingClientRect(); openCtx(actions.slice(shown.length), r.left, r.top - (actions.length - shown.length) * 36 - 16); };
}

function scanHere(path) {
    startScan(path);
}

function askScanFolder(path) {
    modal({
        title: "Analyser ce dossier ?",
        body: `<p>Les .torrent de <strong>${esc(path)}</strong> seront analysés. Rien n'est envoyé.</p>`,
        actions: [["Annuler"], ["Analyser", () => scanHere(path), "primary"]],
    });
}

function setData(path) {
    setPref("data_dir_manual", true);
    setPref("data_dir", path, isRemote(path) ? "Dossier des données sur la seedbox : le seed sera vérifié par SFTP." : "Dossier des données enregistré : il sert à vérifier le seed.");
}

function revealInExplorer(path) {
    openDir(parentOf(path)).then(() => {
        const name = path.split(/[\\/]/).pop();
        const i = visibleEntries().findIndex((e) => e.name === name);
        if (i >= 0) { selectFile(i); $(`#fx-list .f[data-i="${i}"]`)?.scrollIntoView({ block: "center" }); }
    });
}

/* ---------------------------------------------------------- Barre des tâches */

function wireTaskbar() {
    $("#start").onclick = () => {
        const menu = $("#start-menu");
        if (!menu.hidden) { closeMenu(); return; }
        $("#menu-who").innerHTML = ui.connected
            ? `<b>${esc(ui.username)}</b>${esc(hostOf(ui.site))}` : `<b>Hors ligne</b>Simulation : rien n'est envoyé`;
        $("#menu-logout").innerHTML = ui.connected ? `${icon("logout")}Se déconnecter` : `${icon("logout")}Se connecter`;
        menu.hidden = false;
        $("#start").classList.add("is-on");
    };
    $$("#start-menu [data-action]").forEach((b) => b.onclick = () => { closeMenu(); menuAction(b.dataset.action); });
    $("#task-upload").onclick = () => { closeSiteWindow(); $("#journal").hidden = true; };
    $("#task-site").onclick = () => (ui.siteWindow ? closeSiteWindow() : openSiteWindow());
    $("#task-log").onclick = () => toggleJournal();
    $("#journal-close").onclick = () => toggleJournal(false);
    $("#sitewin-close").onclick = closeSiteWindow;
    $("#update-pill").onclick = () => ui.pendingUpdate && updateModal(ui.pendingUpdate);
    $("#task-seedbox").onclick = () => {
        if (S.seedbox?.connected) { openDir(S.seedbox.home); return; }
        toast("Reconnexion à la seedbox…", "info");
        send("seedboxConnectSaved");
    };
    $("#task-settings").onclick = () => settingsModal();
}

function closeMenu() { $("#start-menu").hidden = true; $("#start").classList.remove("is-on"); }

function menuAction(action) {
    if (action === "settings") settingsModal();
    else if (action === "help") helpModal();
    else if (action === "seedbox") { if (S.seedbox?.connected) openDir(S.seedbox.home); else seedboxModal(); }
    else if (action === "theme") applyTheme(S.theme === "light" ? "dark" : "light", true);
    else if (action === "about") aboutModal();
    else if (action === "update") { toast("Recherche d'une mise à jour…"); send("checkUpdate", true); }
    else if (action === "logout") { if (ui.connected) send("disconnect"); else showScreen("login"); }
    else if (action === "quit") send("close");
}

function openSiteWindow() {
    send("retrySiteSession");
    ui.siteWindow = true;
    $("#sitewin").hidden = false;
    $("#task-site").classList.add("is-on");
    $("#task-upload").classList.remove("is-on");
    requestAnimationFrame(syncSite);
}

function closeSiteWindow() {
    ui.siteWindow = false;
    $("#sitewin").hidden = true;
    $("#task-site").classList.remove("is-on");
    $("#task-upload").classList.add("is-on");
    syncSite();
}

function toggleJournal(force) {
    const j = $("#journal");
    j.hidden = force === undefined ? !j.hidden : !force;
    $("#task-log").classList.toggle("is-on", !j.hidden);
    if (!j.hidden) { ui.logUnread = 0; $("#log-badge").hidden = true; const list = $("#journal-list"); list.scrollTop = list.scrollHeight; }
}

function addLog({ message, level, time }) {
    const list = $("#journal-list");
    const li = document.createElement("li");
    li.className = level;
    li.innerHTML = `<time>${esc(time)}</time><span>${esc(message)}</span>`;
    list.append(li);
    while (list.children.length > 3000) list.firstChild.remove();
    if ($("#journal").hidden) {
        if (level === "error" || level === "warn") { ui.logUnread += 1; $("#log-badge").textContent = ui.logUnread; $("#log-badge").hidden = false; }
    } else list.scrollTop = list.scrollHeight;
}

/* ------------------------------------------------------------- Paramètres */

function settingsModal() {
    const row = (id, title, help, checked, disabled = false) => `<div class="toggle-row"><div><b>${title}</b><small>${help}</small></div>
        <label class="switch"><input type="checkbox" id="${id}"${checked ? " checked" : ""}${disabled ? " disabled" : ""}><i></i></label></div>`;
    const m = modal({
        title: "Paramètres",
        body: `<div>
            ${row("p-full", "Démarrer en plein écran", "Sinon, Veldra Upload s'ouvre en grande fenêtre.", S.fullscreen_on_start)}
            ${row("p-auto", "Me connecter tout seul au démarrage", S.remember_token ? "Avec le jeton mémorisé sur cet ordinateur." : "Mémorisez d'abord un jeton à la connexion.", S.auto_connect, !S.remember_token)}
            ${row("p-upd", "Chercher les mises à jour au démarrage", "Rien n'est installé sans votre accord.", S.check_updates)}
            ${row("p-hidden", "Afficher les fichiers cachés", "Dans l'explorateur.", S.show_hidden)}
            ${row("p-theme", "Thème clair", "Sinon, le thème sombre « Nuit Veldra ».", S.theme === "light")}
            </div>
            <div class="row"><button class="btn btn--ghost btn--sm" id="p-forget"${S.remember_token ? "" : " disabled"}>Oublier le jeton mémorisé</button>
            <button class="btn btn--ghost btn--sm" id="p-site">Adresse du site…</button></div>
            <h4 class="modal__sub">Création des .torrent</h4>
            <div class="field"><span class="field__label">Dossier par défaut où enregistrer les .torrent créés</span>
                <span class="inline-pick"><input class="input" id="p-create-out" value="${esc(S.create_output || "")}" spellcheck="false" placeholder="Laisser vide : le dossier de la source">
                <button type="button" class="btn btn--ghost btn--sm" id="p-create-out-pick">Choisir…</button>
                <button type="button" class="btn btn--ghost btn--sm" id="p-create-out-remote"><svg><use href="#i-server"/></svg>Seedbox…</button></span>
                <span class="field__help">Pré-rempli dans la fenêtre « Créer », modifiable à chaque création.</span></div>
            <h4 class="modal__sub">Clients BitTorrent</h4>
            ${clientPrefBlock("send", "Envoi des .torrent", "« Envoyer au client » ajoute les .torrent à ce client.", S.client_send)}
            ${clientPrefBlock("create", "Création sur la seedbox", "ruTorrent / qBittorrent calcule le .torrent sur la seedbox.", S.client_create)}`,
        actions: [["Fermer", null, "primary"]],
    });
    $("#p-full", m).onchange = (e) => setPref("fullscreen_on_start", e.target.checked);
    $("#p-auto", m).onchange = (e) => setPref("auto_connect", e.target.checked);
    $("#p-upd", m).onchange = (e) => setPref("check_updates", e.target.checked);
    $("#p-hidden", m).onchange = (e) => { setPref("show_hidden", e.target.checked); openDir(ui.explorer.path, false); };
    $("#p-theme", m).onchange = (e) => applyTheme(e.target.checked ? "light" : "dark", true);
    $("#p-forget", m).onclick = () => { send("forgetToken"); closeModal(m); };
    $("#p-site", m).onclick = () => { closeModal(m); siteAddressModal(); };
    const saveCreateOut = () => setPref("create_output", $("#p-create-out", m).value.trim(), "Dossier de création enregistré.");
    $("#p-create-out", m).onchange = saveCreateOut;
    $("#p-create-out-pick", m).onclick = async () => {
        const c = await call("pickFolder", "Dossier par défaut des .torrent créés", $("#p-create-out", m).value);
        if (c) { $("#p-create-out", m).value = c; saveCreateOut(); }
    };
    $("#p-create-out-remote", m).onclick = async () => {
        const c = await pickRemote("Seedbox : dossier par défaut des .torrent créés", isRemote($("#p-create-out", m).value) ? $("#p-create-out", m).value : "");
        if (c) { $("#p-create-out", m).value = c; saveCreateOut(); }
    };
    for (const role of ["send", "create"]) {
        const c = role === "create" ? S.client_create : S.client_send;
        $(`#p-cl-${role}-save`, m).onclick = () => {
            send("clientSave", JSON.stringify(role), JSON.stringify({
                type: $(`#p-cl-${role}-type`, m).value, address: $(`#p-cl-${role}-addr`, m).value.trim(),
                username: $(`#p-cl-${role}-user`, m).value.trim(), password: $(`#p-cl-${role}-pass`, m).value,
                remember: $(`#p-cl-${role}-remember`, m).checked,
            }));
        };
        $(`#p-cl-${role}-forget`, m).onclick = () => send("clientForget", JSON.stringify(role));
    }
}

function clientPrefBlock(role, title, help, c) {
    c = c || {};
    const types = Object.entries(c.types || { qbittorrent: "qBittorrent", transmission: "Transmission", rutorrent: "ruTorrent" })
        .map(([k, v]) => `<option value="${k}"${k === (c.type || "qbittorrent") ? " selected" : ""}>${esc(v)}</option>`).join("");
    return `<fieldset class="client-pref">
        <legend>${esc(title)}</legend>
        <p class="field__help">${esc(help)}</p>
        <div class="grid2">
            <label class="field"><span class="field__label">Client</span><select class="input" id="p-cl-${role}-type">${types}</select></label>
            <label class="field"><span class="field__label">Adresse de l'interface Web</span><input class="input" id="p-cl-${role}-addr" value="${esc(c.address || "")}" placeholder="https://… ou http://localhost:8080" spellcheck="false"></label>
        </div>
        <div class="grid2">
            <label class="field"><span class="field__label">Identifiant</span><input class="input" id="p-cl-${role}-user" value="${esc(c.username || "")}" spellcheck="false"></label>
            <label class="field"><span class="field__label">Mot de passe</span><input class="input" id="p-cl-${role}-pass" type="password" placeholder="${c.has_password ? "Mot de passe mémorisé" : ""}"></label>
        </div>
        <div class="row">
            <label class="check"><input type="checkbox" id="p-cl-${role}-remember"${c.remember ? " checked" : ""}><span>Mémoriser <em>${esc(S.storage)}</em></span></label>
            <button class="btn btn--ghost btn--sm" id="p-cl-${role}-save">Enregistrer</button>
            <button class="btn btn--ghost btn--sm" id="p-cl-${role}-forget"${c.address ? "" : " disabled"}>Oublier</button>
        </div>
    </fieldset>`;
}

function helpModal() {
    modal({
        wide: true,
        title: "Mode d'emploi",
        body: `<ol class="facts" style="list-style:none">
            <li>Dans l'explorateur, à droite, ouvrez le dossier qui contient vos .torrent, puis « Analyser ce dossier ». Ou glissez-le sur « Dossier des .torrent ».</li>
            <li>L'analyse ne publie rien. Les lignes rouges sont à corriger : cliquez dessus puis « Corriger » (titre, catégorie, attributs, description).</li>
            <li>« Réglages de l'analyse » : dossier des données pour vérifier le seed, fiches TMDB, CSV de réglages, type, catégorie imposée.</li>
            <li>Connecté, « Publier » envoie les lignes prêtes après une confirmation. Les fichiers déjà publiés sont notés dans state.json et ne sont jamais renvoyés.</li>
            <li>« Créer des .torrent » fabrique les .torrent à partir de vos fichiers, avec l'adresse d'annonce de votre compte : sur ce PC, ou directement sur la seedbox (SFTP ou ruTorrent).</li>
            <li>Seedbox : « Connecter une seedbox » dans l'explorateur. Ses dossiers s'ouvrent comme ceux du PC : analyse, vérification du seed par SFTP, création de .torrent sans rien télécharger.</li>
            <li>« Envoyer au client » ajoute les .torrent à qBittorrent, Transmission ou ruTorrent, à l'arrêt, pointés sur vos données. « Créer un NFO » produit le rapport technique d'une vidéo (FFmpeg).</li>
            <li>Les quatre boutons en haut à gauche : fermer, réduire, agrandir, et plein écran total (Échap ou F11 pour en sortir).</li>
        </ol>
        <p>Le jeton n'est jamais affiché ni écrit dans un fichier en clair : il est mémorisé ${esc(S.storage)}, seulement si vous le demandez.</p>`,
        actions: [["Compris", null, "primary"]],
    });
}

function aboutModal() {
    const clients = (S.clients || []).map((c) => c.name).join(", ") || "aucun détecté";
    modal({
        title: "Veldra Upload",
        body: `<p><strong>Version ${esc(S.version)}</strong> pour ${esc(S.system)}.</p>
            <ul class="facts"><li>Clients torrent trouvés sur cet ordinateur : ${esc(clients)}.</li>
            <li>Jeton : ${esc(S.storage)}.</li>
            <li>Le site s'affiche dans un navigateur privé et isolé : Veldra Upload ne lit ni vos identifiants ni vos cookies.</li>
            <li>Code source libre (GPL v3) : github.com/Veldra-opensource/veldra-upload.</li></ul>`,
        actions: [["Page du projet", () => send("openUrl", "https://github.com/Veldra-opensource/veldra-upload"), "ghost left"], ["Fermer", null, "primary"]],
    });
}

function updateModal(u) {
    const m = modal({
        title: `Version ${u.version} disponible`,
        body: `<p>Vous avez la version ${esc(u.current)}. ${u.installable
            ? `La version pour ${esc(u.system)} sera téléchargée depuis GitHub, son empreinte SHA-256 vérifiée, puis elle remplacera celle-ci.`
            : `Téléchargez-la sur la page du projet.`}</p>
            ${u.notes ? `<pre class="notes">${esc(u.notes)}</pre>` : ""}
            <div id="u-progress" hidden><div class="bigbar"><i id="u-bar"></i></div><p id="u-text" style="margin-top:8px">Téléchargement…</p></div>`,
        actions: u.installable
            ? [["Plus tard"], ["Installer la mise à jour", () => { send("installUpdate"); $("#u-progress").hidden = false; return false; }, "primary"]]
            : [["Plus tard"], ["Ouvrir la page", () => send("openUrl", u.page), "primary"]],
    });
    m.dataset.kind = "update";
}

/* ------------------------------------------------------------------ Modales */

async function renameModal() {
    const m = modal({
        title: "Renommer les médias", wide: true,
        body: `<div class="rename-head"><span id="rename-status">Sélection du dossier…</span><progress id="rename-progress"></progress></div><div class="row"><span id="rename-tmdb-status">TMDB : vérification…</span><input class="input" type="password" id="rename-tmdb-key" placeholder="Clé TMDB (facultatif si mémorisée)"></div>
          <div class="rename-workspace"><div class="rename-files">
            <input class="input" id="rename-filter" placeholder="Filtrer les fichiers">
            <div class="row"><button class="btn btn--ghost btn--sm" id="rename-all">Tout sélectionner</button><button class="btn btn--ghost btn--sm" id="rename-none">Tout désélectionner</button></div>
            <div id="rename-list"></div></div>
          <div class="rename-editor" id="rename-editor">Sélectionnez un fichier.</div></div>
          <div class="row"><button class="btn btn--ghost" id="rename-bulk">Appliquer les champs communs à la sélection</button><button class="btn btn--primary" id="rename-apply" disabled>Vérifier et appliquer</button></div>`,
        actions: [["Fermer"]],
    });
    m.classList.add("rename-modal");
    m.dataset.kind = "rename";
    m._renamePhase = "working";
    m._rows = new Map(); m._selected = new Set(); m._current = null;
    const list = $("#rename-list", m);
    const format = row => {
        const f = row.fields;
        const part = value => String(value || "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").match(/[A-Za-z0-9]+/g)?.join(".") || "";
        const parts = f.kind === "video"
            ? [part(f.title), f.marker || f.year, f.language, f.resolution, f.platform, f.source, f.audio, f.codec]
            : [part(f.author), part(f.title), f.marker, f.year, f.language, f.kind === "audio" ? "AUDIOBOOK" : "", row.extension.slice(1).toUpperCase()];
        return parts.filter(Boolean).join(".") + (f.group ? "-" + f.group : "") + row.extension;
    };
    const complete = row => row.fields.title.trim() && (row.fields.kind === "video"
        ? (row.fields.marker || row.fields.year) && row.fields.language && row.fields.source && row.fields.resolution && row.fields.codec
        : row.fields.author && row.fields.language);
    function renderList() {
        const filter = $("#rename-filter",m).value.toLowerCase();
        list.innerHTML = [...m._rows.values()].filter(row => row.original.toLowerCase().includes(filter)).map(row =>
            `<div class="rename-file${m._current === row.id ? " is-sel" : ""}" data-rename-id="${esc(row.id)}">
              <input type="checkbox" aria-label="Sélectionner" ${m._selected.has(row.id) ? "checked" : ""}>
              <button type="button" class="rename-file-name"><b>${esc(row.original)}</b><small>${esc(row.proposed)}</small><small>${complete(row) ? "Champs renseignés" : "À compléter"}</small></button></div>`).join("");
        $$(".rename-file",list).forEach(el => {
            const id=el.dataset.renameId;
            $("input",el).onchange = e => { if(e.target.checked) m._selected.add(id); else m._selected.delete(id); updateButton(); };
            $("button",el).onclick = () => { m._current=id; renderEditor(); renderList(); };
        });
        updateButton();
    }
    function updateButton() {
        const count=m._selected.size;
        const button=$("#rename-apply",m);
        button.disabled=m._renamePhase!=="ready" || !count;
        button.textContent=`Vérifier et appliquer (${count})`;
    }
    function renderEditor() {
        const row=m._rows.get(m._current);
        if (!row) return;
        const f=row.fields, panel=$("#rename-editor",m);
        const fields=f.kind==="video" ? [["title","Titre"],["year","Année"],["marker","Saison / épisode"],["language","Langue"],["resolution","Résolution"],["platform","Plateforme"],["source","Source"],["audio","Codec audio"],["codec","Codec vidéo"],["group","Groupe"]]
            : [["author","Auteur"],["title","Titre"],["marker","Tome / intégrale"],["year","Année"],["language","Langue"],["group","Groupe"]];
        panel.innerHTML=`<h4>${esc(row.original)}</h4><p class="field__help">${esc(row.note || "Informations à contrôler")}</p>
          <label class="field">Type<select class="input" id="rename-kind">${[["video","Film / série"],["book","Livre"],["comic","BD"],["audio","Livre audio"]].map(([id,label])=>`<option value="${id}" ${id===f.kind?"selected":""}>${label}</option>`).join("")}</select></label>
          <div class="rename-fields">${fields.map(([key,label])=>`<label class="field">${label}<input class="input" data-field="${key}" value="${esc(f[key])}"></label>`).join("")}</div>
          ${f.kind==="video"?'<div class="row"><button class="btn btn--ghost" id="rename-tmdb-search">Rechercher sur TMDB</button>' + (f.tmdb_candidates?.length ? '<button class="btn btn--ghost" id="rename-tmdb-candidates">Voir les résultats TMDB</button>' : "") + '</div>':""}
          ${f.kind==="video"?`<p class="field__help" id="rename-source-status">Source : ${esc(f.source_status || "à renseigner")}</p><div class="row"><button class="btn btn--ghost" id="rename-source-save">Confirmer et mémoriser la source</button><button class="btn btn--ghost" id="rename-source-bulk">Source pour la sélection</button></div>`:""}
          <label class="field">Nom final (modifiable)<input class="input" id="rename-final" value="${esc(row.proposed)}" maxlength="255"></label>`;
        const saveSource=$("#rename-source-save",panel);
        if(saveSource) saveSource.onclick=async()=>{
            if(!f.source.trim() || m._renamePhase!=="ready")return;
            if(await call("renameRememberSource",row.id,f.source)){
                f.source_status="confirmée par l'utilisateur";renderEditor();
            }else alertModal("Source","Impossible de mémoriser cette source. Vérifiez sa valeur.");
        };
        const bulkSource=$("#rename-source-bulk",panel);
        if(bulkSource) bulkSource.onclick=()=>{
            if(!f.source.trim() || !m._selected.size)return;
            modal({title:"Appliquer la source",body:`<p>Appliquer ${esc(f.source)} aux vidéos sélectionnées ? Les sources existantes seront remplacées.</p>`,actions:[["Annuler"],["Appliquer",()=>{for(const id of m._selected){const target=m._rows.get(id);if(target.fields.kind!=="video")continue;target.fields.source=f.source;target.fields.source_status="choisie manuellement";target.proposed=format(target);}renderEditor();renderList();},"primary"]]});
        };
        const cached=$("#rename-tmdb-candidates",panel);
        if(cached) cached.onclick=()=>{if(m._renamePhase==="ready")renameEvent({type:"tmdb_results",id:row.id,results:f.tmdb_candidates});};
        const search=$("#rename-tmdb-search",panel);
        if(search) search.onclick=async()=>{
            if(m._renamePhase!=="ready")return;
            m._renamePhase="searching";updateButton();search.disabled=true;
            if(!await call("renameSearch",row.id,f.title,f.marker?"tv":"movie",$("#rename-tmdb-key",m).value)){
                m._renamePhase="ready";search.disabled=false;updateButton();
            }
        };
        $("#rename-kind",panel).onchange=e=>{f.kind=e.target.value;row.proposed=format(row);renderEditor();renderList();};
        $$("[data-field]",panel).forEach(input=>input.oninput=()=>{f[input.dataset.field]=input.value;if(input.dataset.field==="source"){f.source_status="choisie manuellement";$("#rename-source-status",panel).textContent="Source : choisie manuellement";}row.proposed=format(row);$("#rename-final",panel).value=row.proposed;renderList();});
        $("#rename-final",panel).oninput=e=>{row.proposed=e.target.value;renderList();};
    }
    m._renderList=renderList; m._renderEditor=renderEditor;
    m._selectTmdb=(row, match)=>{row.fields.title=match.title;if(match.year)row.fields.year=match.year;row.note="Titre TMDB sélectionné"+(match.year?" — année "+match.year:" — année absente de la fiche");row.proposed=format(row);renderEditor();renderList();};
    $("#rename-filter",m).oninput=renderList;
    $("#rename-all",m).onclick=()=>{for(const id of m._rows.keys())m._selected.add(id);renderList();};
    $("#rename-none",m).onclick=()=>{m._selected.clear();renderList();};
    $("#rename-bulk",m).onclick=()=>{
        const src=m._rows.get(m._current); if(!src)return;
        for(const id of m._selected){const row=m._rows.get(id);if(row.fields.kind!==src.fields.kind)continue;
            for(const key of ["language","source","platform","group"])row.fields[key]=src.fields[key];if(row.fields.kind==="video")row.fields.source_status="choisie manuellement";
            row.proposed=format(row);
        }renderEditor();renderList();
    };
    $("#rename-apply",m).onclick=()=>{
        const rows=[...m._selected].map(id=>m._rows.get(id));
        const incomplete=rows.filter(row=>!complete(row));
        if(incomplete.length){alertModal("Informations manquantes", `${incomplete.length} fichier(s) à compléter avant de renommer. Vérifiez les champs ou désélectionnez-les.`);return;}
        modal({title:"Confirmer le renommage",wide:true,body:`<p>${rows.length} fichier(s). Vérifiez les noms et assurez-vous qu’ils ne sont pas utilisés par un torrent en cours de partage.</p><div class="rename-preview">${rows.map(row=>`<p>${esc(row.original)}<br><b>${esc(row.proposed)}</b></p>`).join("")}</div>`,
            actions:[["Annuler"],["Appliquer",async()=>{
                m._renamePhase="applying";updateButton();
                $(".rename-workspace",m).inert=true;
                if(!await call("renameReply",JSON.stringify(Object.fromEntries(rows.map(row=>[row.id,row.proposed]))))){m._renamePhase="ready";$(".rename-workspace",m).inert=false;updateButton();}
            },"primary"]]});
    };
    const started=await call("renameLocalMedia",isRemote(ui.explorer.path)?"":(ui.explorer.path||""),S.tmdb_key_input||"");
    if(!started){m.dataset.kind="";closeModal(m);}
}

function renameEvent(event) {
    const m=$$("#modal-host .modal").find(el=>el.dataset.kind==="rename");
    if(!m)return;
    const status=$("#rename-status",m), progress=$("#rename-progress",m);
    if(event.type==="tmdb_status"){ $("#rename-tmdb-status",m).textContent=event.text; }
    else if(event.type==="tmdb_results"){
        m._renamePhase="ready";m._renderEditor();m._renderList();
        const row=m._rows.get(event.id);
        if(row && event.results?.length){row.fields.tmdb_candidates=event.results;m._renderEditor();}
        if(event.error || !event.results?.length){alertModal("TMDB",event.error||"Aucun résultat.");return;}
        const choice=modal({title:"Choisir la fiche TMDB",body:event.results.map((match,i)=>`<label class="field"><input type="radio" name="rename-match" value="${i}" ${i===0?"checked":""}> ${esc(match.title)} (${esc(match.year||"?")}) — ${esc(match.original)}</label>`).join(""),actions:[["Annuler"],["Utiliser",()=>{m._selectTmdb(row,event.results[Number($("input:checked",choice).value)]);},"primary"]]});
    }
    else if(event.type==="row"){
        m._rows.set(event.row.id,event.row);
        progress.max=event.total;progress.value=event.done;status.textContent=`Analyse ${event.done} / ${event.total}`;
        if(m._current===null){m._current=event.row.id;m._renderEditor();}
        m._renderList();
    }else if(event.type==="empty"){
        m._emptyText=event.text;
    }else if(event.type==="ready"){
        m._renamePhase="ready";progress.hidden=true;
        status.textContent=m._rows.size
            ? `${m._rows.size} fichier(s) — sélectionnez les fichiers à renommer.`
            : (m._emptyText || "Aucun média à renommer dans ce dossier.");
        m._renderList();
    }else if(event.type==="error"){
        m._renamePhase="ready";status.textContent=event.text;$(".rename-workspace",m).inert=false;m._renderList();
    }else if(event.type==="complete"){
        status.textContent=event.text;
    }else if(event.type==="done"){
        m._renamePhase="done";$("#rename-apply",m).disabled=true;
        if(ui.explorer.path&&!isRemote(ui.explorer.path))openDir(ui.explorer.path,false);
    }
}

function modal({ title, body, actions = [["Fermer"]], wide = false }) {
    const host = $("#modal-host");
    const el = document.createElement("div");
    el.className = `modal${wide ? " modal--wide" : ""}`;
    el.setAttribute("role", "dialog");
    el.setAttribute("aria-modal", "true");
    el.innerHTML = `<header class="modal__head"><h3>${esc(title)}</h3><button class="icon-btn" data-close title="Fermer">${icon("x")}</button></header>
        <div class="modal__body">${body}</div>
        <footer class="modal__foot">${actions.map(([label, , kind = "ghost"], i) => `<button class="btn btn--${kind.split(" ")[0]} ${kind.includes("left") ? "left" : ""}" data-a="${i}">${esc(label)}</button>`).join("")}</footer>`;
    host.append(el);
    ui.modalDepth += 1;
    $("#scrim").hidden = false;
    // Une seule frame de rendu pour poser la modale AVANT l'animation :
    // sinon WebEngine peut peindre la modale à moitié (glitch visuel).
    el.style.opacity = "0";
    requestAnimationFrame(() => requestAnimationFrame(() => { el.style.opacity = ""; }));
    syncSite();
    $("[data-close]", el).onclick = () => closeModal(el);
    $$("[data-a]", el).forEach((b) => b.onclick = async () => {
        const fn = actions[Number(b.dataset.a)][1];
        const keep = fn ? await fn() === false : false;
        if (!keep) closeModal(el);
    });
    setTimeout(() => ($("input:not([type=checkbox]), select, textarea", el) || $(".btn--primary", el))?.focus(), 30);
    return el;
}

function closeModal(el) {
    if (!el || !el.isConnected) return;
    if (el.dataset.kind === "create" && el._creating) { send("createCancel"); return; }
    if (el.dataset.kind === "rename") {
        if (el._renamePhase === "applying") return;
        if (el._renamePhase !== "done") send("renameAbort");
    }
    // Fade-out court puis suppression (évite la modale qui disparaît en un éclair).
    el.style.animation = "none";
    el.style.transition = "opacity .12s ease-out";
    el.style.opacity = "0";
    const kill = () => {
        el.remove();
        ui.modalDepth = Math.max(0, ui.modalDepth - 1);
        if (!ui.modalDepth) $("#scrim").hidden = true;
        syncSite();
    };
    setTimeout(kill, 120);
    el.addEventListener("transitionend", kill, { once: true });
}

function topModal() { const all = $$("#modal-host .modal"); return all[all.length - 1]; }

function alertModal(title, message) {
    modal({ title, body: `<p style="white-space:pre-line">${esc(message)}</p>`, actions: [["OK", null, "primary"]] });
}

function toast(message, level = "info", buttons = [], timeout = 5200) {
    const el = document.createElement("div");
    el.className = `toast toast--${level}`;
    const name = level === "ok" ? "check" : level === "warn" || level === "error" ? "warn" : "spark";
    el.innerHTML = `${icon(name)}<div class="toast__body"><span>${esc(message)}</span>${buttons.length ? `<div class="row">${buttons.map(([l], i) => `<button class="btn btn--sm ${i ? "btn--ghost" : "btn--primary"}" data-b="${i}">${esc(l)}</button>`).join("")}</div>` : ""}</div>`;
    const remove = () => { el.classList.add("is-out"); setTimeout(() => el.remove(), 260); };
    $$("[data-b]", el).forEach((b) => b.onclick = () => { buttons[Number(b.dataset.b)][1]?.(); remove(); });
    $("#toasts").append(el);
    if (timeout) setTimeout(remove, timeout);
}

/* ------------------------------------------------------------------ Événements */

function onEvent(e) {
    switch (e.type) {
    case "log": addLog(e); break;
    case "rename_event": renameEvent(e.event); break;
    case "toast": toast(e.message, e.level); break;
    case "alert": alertModal(e.title, e.message); break;
    case "window_state":
        document.body.classList.toggle("is-max", e.maximized);
        document.body.classList.toggle("is-full", e.fullscreen);
        setTimeout(syncSite, 50);
        break;
    case "escape": {
        const m = topModal();
        if (m) closeModal(m);
        else if (!$("#ctx").hidden) $("#ctx").hidden = true;
        else if (!$("#start-menu").hidden) closeMenu();
        else if (!$("#journal").hidden) toggleJournal(false);
        else if (ui.siteWindow) closeSiteWindow();
        else if (!$("#sheet").hidden) closeSheet();
        break;
    }
    case "site_url": showSiteUrl(e.url); break;
    case "site_loading": $$("[data-load]").forEach((el) => el.classList.toggle("is-on", e.loading)); break;
    case "site_session":
        ui.siteSession = e.state;
        if (e.state !== "connecte" && ui.autoState === "idle") ui.autoDeclined = false;
        renderAuto();
        break;
    case "site_scope_missing":
        toast("Le site n'a pas pu être connecté avec ce jeton. Sur le site, dans Paramètres › Accès, cliquez sur « Autoriser l'ouverture du site » pour ce jeton, ou utilisez la connexion automatique.", "warn", [], 12000);
        break;
    case "site_changed": ui.site = e.site; S.site = e.site; $("#sitewin-title").textContent = `Site Veldra : ${hostOf(e.site)}`; toast(`Site : ${e.site}`, "ok"); break;
    case "autologin":
        ui.autoState = e.state;
        ui.autoMessage = e.message || "";
        renderAuto();
        break;
    case "connecting":
        $("#token-submit").disabled = true;
        $("#token-submit").innerHTML = `<span class="spinner"></span>Connexion…`;
        break;
    case "connected":
        ui.connected = true;
        ui.connectSettled = true;
        ui.username = e.username;
        ui.role = e.role;
        ui.site = e.site;
        ui.blocked = e.blocked;
        ui.connStatus = e.status;
        S.categories = e.categories;
        ui.autoState = "idle";
        $("#token").value = "";
        $("#token-submit").disabled = false;
        $("#token-submit").textContent = "Se connecter";
        modeLine();
        refreshChip();
        if (ui.bootDone && ui.screen === "login") {
            showScreen("desk");
            toast(`Bienvenue ${e.username || ""}.`.replace(" .", "."), "ok");
        }
        if (e.blocked) toast(e.blocked, "warn", [], 9000);
        break;
    case "connect_failed":
        ui.connectSettled = true;
        $("#token-submit").disabled = false;
        $("#token-submit").textContent = "Se connecter";
        if (ui.autoState !== "idle") { ui.autoState = "error"; ui.autoMessage = e.message; renderAuto(); }
        if (ui.bootDone) { if (ui.screen === "login") loginError(e.message); else alertModal("Connexion impossible", e.message); }
        else setTimeout(() => loginError(e.message), 900);
        break;
    case "disconnected":
        ui.connected = false;
        ui.username = "";
        ui.blocked = "";
        S.categories = e.categories;
        S.has_saved_token = S.remember_token;
        modeLine();
        refreshChip();
        showScreen("login");
        break;
    case "token_forgotten":
        S.remember_token = false; S.auto_connect = false; S.has_saved_token = false;
        $("#saved-box").hidden = true;
        $("#remember").checked = false;
        $("#autoconnect").checked = false;
        break;
    case "scan_started":
        ui.scanPack = e.pack_kind || "";
        S.pack_kind = ui.scanPack;
        setFolder(e.folder);
        S.data_dir = e.data_dir;
        // Met à jour le champ visible « Dossier des données » (peut avoir suivi la création)
        const dd = $("#desk-data");
        if (dd) { dd.value = e.data_dir || ""; dd.dataset.auto = dd.value ? "0" : "1"; }
        ui.scanFolder = e.folder;
        $("#empty-message").textContent = "Analyse en cours…";
        $("#empty-create").hidden = true;
        $("#empty-content").hidden = true;
        ui.rows.clear(); ui.order = []; closeSheet(); renderRows();
        $("#scan-progress").hidden = false;
        $("#scan-progress i").style.width = "4%";
        break;
    case "scan_progress": $("#scan-progress i").style.width = `${Math.max(4, (100 * e.done) / Math.max(1, e.total))}%`; break;
    case "rows": appendRows(e.rows); break;
    case "row_updated": updateRow(e.row); break;
    case "scan_done":
        $("#scan-progress").hidden = true;
        $("#empty-message").textContent = e.cancelled ? "Analyse arrêtée." : "Aucun résultat pour cette analyse.";
        if (!e.cancelled && (e.total === 0 || (ui.scanPack === "Série complète" && e.total === e.filtered)) && ui.scanFolder) {
            const folder = ui.scanFolder;
            const name = displayPath(folder).split(/[\\/]/).filter(Boolean).pop() || displayPath(folder);
            $("#empty-message").textContent = ui.scanPack === "Série complète" ? `Aucun torrent intégral dans « ${name} ». Créez un seul torrent contenant toutes les saisons.` : `Aucun .torrent dans « ${name} ».`;
            $("#empty-create").hidden = false;
            $("#empty-content").hidden = false;
            $("#empty-content").onclick = () => folderContentsModal(folder);
            if (ui.scanPack === "Série complète") folderContentsModal(folder);
            $("#empty-create").onclick = () => createModal({ source: folder, output: folder, integral: ui.scanPack === "Série complète" });
        }
        if (e.cancelled) { toast(`Analyse arrêtée : ${e.done} fichier(s) analysé(s).`, "warn"); break; }
        toast(e.ready ? `${e.ready} torrent(s) prêt(s)${e.errors + e.invalid ? `, ${e.errors + e.invalid} à corriger` : ""}.` :
            `Analyse terminée : ${e.done} fichier(s), aucun prêt à publier.`, e.ready ? "ok" : "warn");
        break;
    case "status": {
        ui.status = e;
        const btn = $("#publish-btn");
        btn.disabled = !e.can_publish;
        $("#publish-label").textContent = e.sendable ? `Publier ${e.sendable} torrent${e.sendable > 1 ? "s" : ""}` : "Publier";
        btn.title = !e.connected ? "Connectez-vous pour publier" : e.blocked ? e.blocked : "";
        // Le bouton reste CLIQUABLE même pendant une analyse : si l'état est
        // resté bloqué (scan fantôme), le clic force le reset puis relance.
        $("#scan").disabled = e.publishing;
        $("#scan").textContent = e.scanning ? "Relancer l'analyse…" : "Analyser";
        $("#scan").title = e.scanning ? "Une analyse semble bloquée : cliquez pour réinitialiser et relancer" : "";
        $("#stop-btn").hidden = !(e.publishing || e.scanning);
        $("#stop-btn").textContent = e.scanning ? "Arrêter l'analyse" : "Arrêter";
        $("#client-btn").disabled = Boolean(e.scanning || e.publishing || e.tool);
        $("#status-line").textContent = e.publishing ? "Publication en cours…" : e.scanning ? "Analyse en cours…" :
            e.tool === "client" ? "Envoi au client…" : e.tool === "nfo" ? "Création du NFO…" : e.tool === "create" ? "Création sur la seedbox…" :
            e.total ? `${e.sendable} prêt(s) sur ${e.total}` : (ui.connected ? `Connecté à ${hostOf(ui.site)}` : "Hors ligne : simulation");
        if (e.blocked !== undefined && ui.connected) { ui.blocked = e.blocked; modeLine(); }
        break;
    }
    case "publish_started":
        $("#publish-progress").hidden = false;
        $("#publish-progress .progress i").style.width = "2%";
        $("#publish-text").textContent = `0 / ${e.total}`;
        break;
    case "publish_progress":
        $("#publish-progress .progress i").style.width = `${(100 * (e.index - 1)) / e.total}%`;
        $("#publish-text").textContent = `${e.index} / ${e.total} : ${e.name}`;
        break;
    case "publish_done":
        $("#publish-progress .progress i").style.width = "100%";
        setTimeout(() => { $("#publish-progress").hidden = true; }, 1200);
        modal({
            title: e.stopped ? "Publication arrêtée" : "Publication terminée",
            body: `<p>${esc(e.summary.charAt(0).toUpperCase() + e.summary.slice(1))}.</p><p>Rapport : <strong>${esc(e.report)}</strong></p>`,
            actions: [["Voir le journal", () => toggleJournal(true), "ghost left"], ["OK", null, "primary"]],
        });
        break;
    case "create_needs_confirm": {
        const m = $$("#modal-host .modal").find((x) => x.dataset.kind === "create");
        modal({
            title: "Sans adresse d'annonce ?",
            body: `<p>${ui.connected ? "Le site n'a pas fourni d'adresse d'annonce pour votre compte" : "Vous n'êtes pas connecté"} : le .torrent n'en aura pas. Continuer quand même ?</p>`,
            actions: [["Annuler"], ["Continuer", () => m?._go(true), "primary"]],
        });
        break;
    }
    case "create_started": {
        const m = $$("#modal-host .modal").find((x) => x.dataset.kind === "create");
        if (m) { m._creating = true; $("#c-progress", m).hidden = false; $(".btn--primary", m).disabled = true; $("[data-a='0']", m).textContent = "Annuler la création"; $$(".modal__body input, .modal__body button", m).forEach(b => b.disabled = true); }
        break;
    }
    case "create_cancelling": {
        const m = $$("#modal-host .modal").find(x => x.dataset.kind === "create");
        if (m) { $("[data-a='0']", m).disabled = true; $("#c-text", m).textContent = "Annulation en cours…"; }
        break;
    }
    case "create_progress": {
        const m = $$("#modal-host .modal").find((x) => x.dataset.kind === "create");
        if (m) { $("#c-bar", m).style.width = `${e.percent}%`; $("#c-text", m).textContent = `${e.index}/${e.count} : ${e.name} (${e.text})`; }
        break;
    }
    case "create_done": {
        const m = $$("#modal-host .modal").find((x) => x.dataset.kind === "create");
        const integral = Boolean(m?._integral);
        if (m) m._creating = false;
        closeModal(m);
        if (e.cancelled) toast("Création annulée. Les fichiers médias sont conservés.", "ok");
        if (e.errors.length) alertModal("Certains .torrent n'ont pas été créés", e.errors.join("\n"));
        if (e.made) modal({
            title: `${e.made} .torrent créé${e.made > 1 ? "s" : ""}`,
            body: `<p>Dans <strong>${esc(displayPath(e.output))}</strong>. Les analyser maintenant ?</p>`,
            actions: [["Plus tard"], ["Analyser", () => {
                startScan(e.output, { data_dir: e.data_parent || e.output, created_files: e.files || [], recursive: false, ...(integral ? { pack_kind: "Série complète", category: "series" } : {}) });
            }, "primary"]],
        });
        if (ui.explorer.path === e.output) openDir(e.output, false);
        break;
    }
    case "update_available":
        ui.pendingUpdate = e;
        $("#update-pill").hidden = false;
        $("#update-pill").textContent = `Version ${e.version} disponible`;
        toast(`La version ${e.version} de Veldra Upload est disponible.`, "info", [["Voir", () => updateModal(e)]], 9000);
        break;
    case "update_none": toast(`Vous avez la dernière version (${e.version}).`, "ok"); break;
    case "update_progress": {
        const bar = $("#u-bar");
        if (bar) { bar.style.width = `${e.percent}%`; $("#u-text").textContent = `Téléchargement… ${e.percent} %`; }
        break;
    }
    case "update_error":
        $$("#modal-host .modal").filter((x) => x.dataset.kind === "update").forEach(closeModal);
        alertModal("Mise à jour", e.message);
        break;
    case "update_installed":
        $$("#modal-host .modal").filter((x) => x.dataset.kind === "update").forEach(closeModal);
        $("#update-pill").hidden = true;
        modal({
            title: `Version ${e.version} installée`,
            body: "<p>Son empreinte a été vérifiée. Redémarrer Veldra Upload maintenant ?</p>",
            actions: [["Plus tard"], ["Redémarrer", () => send("restartApp"), "primary"]],
        });
        break;
    case "directory_result": {
        const resolve = pendingDirectories.get(e.request_id);
        if (resolve) {
            pendingDirectories.delete(e.request_id);
            resolve(e.data);
        }
        break;
    }
    case "content_result": {
        const resolve = pendingContents.get(e.request_id);
        if (resolve) { pendingContents.delete(e.request_id); resolve(e.data); }
        break;
    }
    case "seedbox": seedboxEvent(e); break;
    case "client_state":
        if (e.role === "create") S.client_create = e.client; else S.client_send = e.client;
        toast("Connexion au client oubliée.", "ok");
        break;
    case "tool_started": case "tool_progress": case "tool_done": toolEvent(e); break;
    case "confirm_quit":
        modal({
            title: "Quitter maintenant ?",
            body: "<p>Une opération est en cours. Elle sera arrêtée si possible ; l’application se fermera après la fin de l’opération, sans interrompre brutalement la connexion.</p>",
            actions: [["Continuer le travail", null, "primary"], ["Quitter quand même", () => send("forceQuit"), "danger"]],
        });
        break;
    case "quit_waiting":
        modal({title: "Fermeture en cours", body: "<p>Attente de l’arrêt des opérations et de la fermeture sécurisée de la Seedbox…</p>", actions: []});
        break;
    default: break;
    }
}

