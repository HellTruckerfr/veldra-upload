import { createServer } from 'node:http';
import { createHash, randomUUID } from 'node:crypto';
import { spawn } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { win32, posix } from 'node:path';
import { fileURLToPath } from 'node:url';
import { scan, preview } from './lot.mjs';
import { localSource, openFolder } from './folders.mjs';
import { connectSftp } from './seedbox.mjs';
import { lookupOmdb } from './omdb.mjs';
import { lookupTmdb, posterUrl, seasonPoster, seriesStatus } from './tmdb.mjs';
import { readProfile, saveProfile, forgetProfile } from './seedbox-profile.mjs';
import { lotTorrentFolder, outputFolder, saveTorrent } from './save-torrent.mjs';
import { inspectMedia, installMediaTool, mediaToolReady } from './media-info.mjs';
import { validateCatalog } from './veldra-catalog.mjs';
import { createTorrent, fileUnder, hashPieces, parseTorrent, validateAnnounce } from './torrent.mjs';
import { connectClient } from './clients.mjs';
import { VIDEO_EXTENSIONS, conflicts, extensionOf, missingFields, parseRelease, proposeName, validateTargetName } from './rename.mjs';
import { invokeEngine } from './fusion-engine.mjs';
import { setTimeout as delay } from 'node:timers/promises';

const token = randomUUID();
const assets = new Map([
  ['/', ['index.html', 'text/html']], ['/ui.mjs', ['ui.mjs', 'text/javascript']],
  ['/style.css', ['style.css', 'text/css']], ['/tmdb-logo.svg', ['tmdb-logo.svg', 'image/svg+xml']]
]);
let lot;
let seedbox;
const clients = new Map();
const clientsProfile = 'clients.profile';
const verificationProfile = 'verification.profile';
const metadataProfile = 'metadata.profile';
const categoriesProfile = 'categories.profile';
const destinationProfile = 'destination.profile';
const publishTargets = new Map([
  ['production', 'https://veldra.cc']
]);
const validPublishToken = value => typeof value === 'string' && /^[\x21-\x7e]{1,512}$/.test(value);
let busy = false;
let scanProgress;
let createProgress;
let origin;
let lastPublishAt = 0;

async function body(request, maxLength = 16384) {
  const chunks = [];
  let length = 0;
  for await (const chunk of request) {
    length += chunk.length;
    if (length > maxLength) throw Error('Demande trop longue');
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

function json(response, value, status = 200) {
  response.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' });
  response.end(JSON.stringify(value));
}

async function torrentBytes(torrent) {
  if (torrent.bytes) return torrent.bytes;
  const { lstat, readFile } = torrent.fileSource;
  const stat = await lstat(torrent.absolute);
  if (!stat.isFile() || stat.size > 32 * 1024 * 1024) throw Error('Fichier torrent inaccessible');
  const filename = await fileUnder(torrent.fileRoot, torrent.parts, stat.size, torrent.fileSource);
  const bytes = await readFile(filename);
  if (parseTorrent(bytes).hash !== torrent.data.hash) throw Error('Le torrent a changé. Relancez l’analyse.');
  return bytes;
}

function verificationKey(torrent, currentLot) {
  return createHash('sha256').update(JSON.stringify([
    currentLot.source.verificationIdentity ?? 'windows', currentLot.root, torrent.base, torrent.data.hash
  ])).digest('hex');
}

async function verificationStamp(torrent, currentLot) {
  const { source } = currentLot;
  const base = source.path.join(currentLot.root, ...torrent.base);
  const stamp = createHash('sha256');
  for (const file of torrent.data.files) {
    const filename = await fileUnder(currentLot.root, [...torrent.base, torrent.data.name, ...file.parts], file.length, source);
    const stat = await source.lstat(filename);
    const modified = stat.mtimeMs ?? stat.mtime;
    if (!stat.isFile() || stat.isSymbolicLink() || stat.size !== file.length || !Number.isFinite(modified)) return null;
    stamp.update(JSON.stringify([base, filename, stat.size, modified, stat.ctimeMs, stat.ino]));
  }
  return stamp.digest('hex');
}

const server = createServer(async (request, response) => {
  response.setHeader('Cache-Control', 'no-store');
  response.setHeader('X-Content-Type-Options', 'nosniff');
  response.setHeader('Referrer-Policy', 'no-referrer');
  response.setHeader('Content-Security-Policy', "default-src 'self'; img-src 'self' https://image.tmdb.org; object-src 'none'; frame-ancestors 'none'; base-uri 'none'");
  if (request.headers.host !== new URL(origin).host) return json(response, { error: 'Hôte invalide' }, 403);
  const route = new URL(request.url, origin);
  const asset = assets.get(route.pathname);
  if (request.method === 'GET' && asset) {
    try {
      const contents = await readFile(new URL(asset[0], import.meta.url));
      response.writeHead(200, { 'Content-Type': asset[1] + '; charset=utf-8' });
      response.end(contents);
    } catch { json(response, { error: 'Fichier de l’interface inaccessible' }, 500); }
    return;
  }
  if (request.method !== 'POST' || request.headers.origin !== origin ||
      request.headers['x-veldra-session'] !== token ||
      request.headers['content-type'] !== 'application/json') {
    return json(response, { error: 'Ouvrez l’adresse affichée au lancement' }, 403);
  }
  const listing = ['/folders', '/scan/status', '/create/status', '/create/cancel', '/metadata/keys/status',
    '/categories/status', '/destination/status', '/media-tool/status', '/publish/token/status',
    '/client/saved', '/sftp/profile'].includes(route.pathname);
  if (!listing && busy) return json(response, { error: 'Une opération est déjà en cours' }, 409);
  if (!listing) busy = true;
  try {
    const data = await body(request, route.pathname === '/categories/import' ? 512 * 1024 : route.pathname === '/publish/submit' ? 2 * 1024 * 1024 : undefined);
    if (['/publish/token/status', '/publish/token'].includes(route.pathname)) {
      if (!publishTargets.has(data.destination)) throw Error('Choisissez une destination Veldra.');
      const profile = 'publish-' + data.destination + '.profile';
      if (route.pathname === '/publish/token/status') return json(response, { saved: validPublishToken((await readProfile(profile))?.token) });
      if (data.forget === true) { await forgetProfile(profile); return json(response, { saved: false }); }
      if (!validPublishToken(data.apiToken)) throw Error('Renseignez un jeton API valide.');
      await saveProfile({ token: data.apiToken }, profile);
      return json(response, { saved: true });
    }
    if (route.pathname === '/publish/catalog') {
      if (!publishTargets.has(data.destination)) throw Error('Destination invalide.');
      const apiToken = data.apiToken || (data.useSavedToken === true ? (await readProfile('publish-' + data.destination + '.profile'))?.token : undefined);
      if (!validPublishToken(apiToken)) throw Error('Renseignez votre jeton API Veldra.');
      return json(response, await invokeEngine({ action: 'catalog', destination: data.destination, token: apiToken }));
    }
    if (route.pathname === '/update/check') return json(response, await invokeEngine({ action: 'update' }));
    if (route.pathname === '/media-tool/status') return json(response, { ready: await mediaToolReady() });
    if (route.pathname === '/media-tool/install') {
      await installMediaTool();
      return json(response, { ready: true });
    }
    if (route.pathname === '/destination/status') return json(response, await readProfile(destinationProfile) ?? {});
    if (route.pathname === '/categories/status') return json(response, await readProfile(categoriesProfile) ?? []);
    if (route.pathname === '/categories/import') {
      const categories = validateCatalog(data.categories);
      await saveProfile(categories, categoriesProfile);
      return json(response, categories);
    }
    if (['/metadata/keys/status', '/metadata/keys'].includes(route.pathname)) {
      let keys = await readProfile(metadataProfile) ?? {};
      if (route.pathname === '/metadata/keys') {
        const next = {};
        for (const [service, pattern] of [['omdb', /^[a-z0-9]{1,128}$/i], ['tmdb', /^[a-f0-9]{32}$/i]]) {
          if (data[service]?.remember !== true) continue;
          const value = data[service].key || keys[service];
          if (typeof value !== 'string' || !pattern.test(value)) throw Error('Saisissez une clé ' + service.toUpperCase() + ' valide.');
          next[service] = value;
        }
        if (data.tracker?.remember === true) {
          const value = data.tracker.key || keys.tracker;
          if (typeof value !== 'string' || value.length > 4096) throw Error('Renseignez l’URL d’annonce du tracker.');
          next.tracker = validateAnnounce(value);
        }
        if (Object.keys(next).length) await saveProfile(next, metadataProfile);
        else await forgetProfile(metadataProfile);
        keys = next;
      }
      return json(response, { omdb: Boolean(keys.omdb), tmdb: Boolean(keys.tmdb), tracker: Boolean(keys.tracker) });
    }
    if (route.pathname === '/sftp/profile') {
      const profile = await readProfile();
      if (!profile) return json(response, {});
      const { host, port, username, folder } = profile;
      return json(response, { host, port, username, folder, saved: true, autoConnect: profile.autoConnect === true });
    }
    if (route.pathname === '/client/saved') {
      const saved = await readProfile(clientsProfile) ?? [];
      return json(response, saved.map(({ id, name, autoConnect }) => ({ id, name, autoConnect: autoConnect === true })));
    }
    if (route.pathname === '/client/autoconnect') {
      const saved = await readProfile(clientsProfile) ?? [];
      const profile = saved.find(client => client.id === data.id);
      if (!profile) throw Error('Client mémorisé introuvable.');
      profile.autoConnect = data.enabled === true;
      await saveProfile(saved, clientsProfile);
      return json(response, { autoConnect: profile.autoConnect });
    }
    if (route.pathname === '/sftp/autoconnect') {
      const profile = await readProfile();
      if (!profile) throw Error('Mémorisez d’abord la connexion SFTP.');
      profile.autoConnect = data.enabled === true;
      await saveProfile(profile);
      if (seedbox?.remembered) seedbox.remembered.autoConnect = profile.autoConnect;
      return json(response, { autoConnect: profile.autoConnect });
    }
    if (route.pathname === '/client/forget') {
      const saved = (await readProfile(clientsProfile) ?? []).filter(client => client.id !== data.id);
      if (saved.length) await saveProfile(saved, clientsProfile);
      else await forgetProfile(clientsProfile);
      return json(response, {});
    }
    if (route.pathname === '/client/connect') {
      const saved = data.savedId || data.remember === true ? await readProfile(clientsProfile) ?? [] : [];
      const profile = data.savedId ? saved.find(client => client.id === data.savedId) : data;
      if (!profile) throw Error('Client mémorisé introuvable.');
      const { type, address, username, password, location } = profile;
      if (![type, address, username, password].every(value => typeof value === 'string') ||
          !['windows', 'remote'].includes(location) || Boolean(username) !== Boolean(password)) {
        throw Error('Vérifiez l’adresse, l’emplacement et les identifiants du client.');
      }
      const add = await connectClient({ type, address, username, password });
      const clientId = data.savedId ? profile.id : randomUUID();
      if (!data.savedId && data.remember === true) {
        const name = typeof data.name === 'string' ? data.name.trim().slice(0, 120) : '';
        const duplicate = saved.find(client => client.type === type && client.address === address &&
          client.username === username && client.location === location);
        const entry = { id: duplicate?.id ?? clientId, name: name || type, type, address, username, password, location,
          autoConnect: data.autoConnect === true };
        await saveProfile([...saved.filter(client => client.id !== entry.id), entry], clientsProfile);
        clients.set(entry.id, { add, location });
        return json(response, { clientId: entry.id });
      }
      clients.set(clientId, { add, location });
      return json(response, { clientId });
    }
    if (route.pathname === '/client/remove') {
      return json(response, { removed: clients.delete(data.clientId) });
    }
    if (route.pathname === '/sftp/forget') {
      await forgetProfile();
      if (seedbox) seedbox.remembered = null;
      return json(response, {});
    }
    if (route.pathname === '/sftp/connect') {
      const profile = data.useSaved ? await readProfile() : data;
      if (!profile) throw Error('Le profil enregistré est introuvable.');
      const { host, port, username, password, fingerprint } = profile;
      const connection = await connectSftp({ host, port, username, password, fingerprint });
      if (connection.fingerprint) return json(response, { fingerprint: connection.fingerprint });
      connection.verificationIdentity = [host.toLowerCase(), port, username, fingerprint];
      if (data.remember === true && !data.useSaved) {
        const remembered = { host, port, username, password, fingerprint, folder: connection.home,
          autoConnect: data.autoConnect === true };
        try { await saveProfile(remembered); }
        catch (error) { connection.close(); throw error; }
        connection.remembered = remembered;
      }
      seedbox?.close();
      if (lot?.source.remote) lot = undefined;
      seedbox = connection;
      if (data.useSaved) seedbox.remembered = profile;
      return json(response, { folder: seedbox.remembered?.folder ?? connection.home, saved: Boolean(seedbox.remembered),
        autoConnect: seedbox.remembered?.autoConnect === true });
    }
    if (route.pathname === '/sftp/disconnect') {
      seedbox?.close();
      seedbox = undefined;
      if (lot?.source.remote) lot = undefined;
      return json(response, {});
    }
    const source = data.remote === true ? seedbox : localSource;
    if (route.pathname === '/scan/status') return json(response, scanProgress ?? {});
    if (route.pathname === '/create/status' || route.pathname === '/create/cancel') {
      const current = typeof data.operation === 'string' && createProgress?.operation === data.operation ? createProgress : undefined;
      if (route.pathname === '/create/cancel') {
        current?.controller.abort();
        return json(response, { accepted: Boolean(current) });
      }
      return json(response, current ? { bytes: current.bytes, stopping: current.controller.signal.aborted } : {});
    }
    // Renommage sans PowerShell : propositions calculées à partir du nom
    // existant, corrigeables une par une, appliquées seulement sur demande.
    // Seule voie possible sur une seedbox, où aucun script Windows ne tourne.
    if (route.pathname === '/rename-plan' || route.pathname === '/rename-apply') {
      if (!source) throw Error('Connectez-vous à la seedbox.');
      if (!source.rename) throw Error('Ce dossier ne permet pas le renommage.');
      const { folder, entries } = await openFolder(data.folder, source);
      const files = entries.filter(entry => entry.isFile() && VIDEO_EXTENSIONS.has(extensionOf(entry.name)));
      if (route.pathname === '/rename-plan') {
        const rows = [];
        for (const file of files) {
          const fields = parseRelease(file.name);
          if (!fields) { rows.push({ original: file.name, proposed: '', note: 'Aucun titre reconnu dans le nom.' }); continue; }
          const missing = missingFields(fields);
          rows.push({
            original: file.name,
            proposed: proposeName(fields),
            note: missing.length ? 'À compléter à la main : ' + missing.join(', ') + '.' : ''
          });
        }
        return json(response, { folder, rows });
      }
      if (!Array.isArray(data.rows) || !data.rows.length) throw Error('Aucun renommage demandé.');
      const names = files.map(file => file.name);
      const known = new Set(names);
      const plan = [];
      for (const row of data.rows) {
        const original = String(row?.original ?? '');
        const target = String(row?.target ?? '');
        if (!known.has(original)) throw Error('Fichier absent du dossier : ' + original);
        const invalid = validateTargetName(target, extensionOf(original));
        if (invalid) throw Error(invalid + ' (' + target + ')');
        if (target !== original) plan.push({ original, target });
      }
      if (!plan.length) throw Error('Les noms proposés sont identiques aux noms actuels.');
      const blocked = conflicts(plan, names);
      if (blocked.length) throw Error('Noms en conflit, rien n’a été renommé : ' +
        blocked.map(item => item.target + ' (' + item.reason + ')').join(', '));
      let renamed = 0;
      for (const { original, target } of plan) {
        const from = source.path.join(folder, original);
        const to = source.path.join(folder, target);
        // Jamais d'écrasement : si la destination existe maintenant, on s'arrête.
        if (await source.lstat(to).then(() => true, () => false)) {
          throw Error('Le nom « ' + target + ' » existe déjà. ' + renamed + ' fichier(s) renommé(s) avant l’arrêt.');
        }
        try { await source.rename(from, to); }
        catch (error) {
          throw Error('Renommage interrompu sur « ' + original + ' » : ' + error.message +
            '. ' + renamed + ' fichier(s) renommé(s).');
        }
        renamed++;
      }
      lot = undefined;
      return json(response, { renamed });
    }
    if (route.pathname === '/rename-media') {
      if (process.platform !== 'win32' || source !== localSource) {
        throw Error('Choisissez un dossier Windows ou un lecteur réseau monté sur ce PC.');
      }
      const { folder } = await openFolder(data.folder);
      const script = fileURLToPath(new URL('./Renommer-Medias.ps1', import.meta.url));
      const tmdbKey = data.apiKey || (data.useSaved === true ? (await readProfile(metadataProfile))?.tmdb : '') || '';
      if (tmdbKey && (typeof tmdbKey !== 'string' || !/^[a-f0-9]{32}$/i.test(tmdbKey))) {
        throw Error('Vérifiez la clé TMDB v3 dans les réglages.');
      }
      const powershell = win32.join(process.env.SystemRoot || 'C:\\Windows',
        'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
      const literal = value => "'" + value.replace(/['\u2018\u2019\u201A\u201B]/g, quote => quote + quote) + "'";
      const encode = command => Buffer.from(command, 'utf16le').toString('base64');
      const dialog = encode(`try { & ${literal(script)} -Dossier ${literal(folder)} }
catch { Write-Host $_ -ForegroundColor Red; Read-Host 'Entree pour fermer'; exit 1 }
Read-Host 'Entree pour fermer'; exit 0`);
      const launcher = encode(`$ErrorActionPreference = 'Stop'
$process = Start-Process -FilePath ${literal(powershell)} -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-EncodedCommand','${dialog}' -WindowStyle Normal -PassThru -Wait
exit $process.ExitCode`);
      try {
        await new Promise((resolve, reject) => {
          const child = spawn(powershell, ['-NoProfile', '-NonInteractive', '-EncodedCommand', launcher],
            { windowsHide: true, stdio: 'ignore', env: { ...process.env, VELDRA_RENAME_TMDB_KEY: tmdbKey } });
          child.once('error', reject);
          child.once('exit', code => code === 0 ? resolve() : reject(Error('Le renommage a été interrompu.')));
        });
      } finally {
        lot = undefined;
      }
      return json(response, { finished: true });
    }
    if (route.pathname === '/client/folder-mode') {
      const client = clients.get(data.clientId);
      if (!client) throw Error('Choisissez un client BitTorrent connecté.');
      if (client.location === 'windows') return json(response, { remote: false });
      if (!seedbox) {
        const profile = await readProfile();
        if (!profile) throw Error('Mémorisez d’abord la connexion SFTP de votre seedbox dans Fichiers.');
        const connection = await connectSftp(profile);
        if (connection.fingerprint) throw Error('Vérifiez l’empreinte de la seedbox dans Fichiers.');
        connection.verificationIdentity = [profile.host.toLowerCase(), profile.port, profile.username, profile.fingerprint];
        connection.remembered = profile;
        seedbox = connection;
      }
      return json(response, { remote: true, folder: seedbox.home });
    }
    if (route.pathname === '/windows-picker') {
      if (process.platform !== 'win32') return json(response, { supported: false });
      if (!['file', 'folder'].includes(data.kind)) throw Error('Type de sélection invalide.');
      const initial = typeof data.initial === 'string' && win32.isAbsolute(data.initial) ? data.initial : '';
      const script = fileURLToPath(new URL('./WindowsPicker.ps1', import.meta.url));
      const powershell = win32.join(process.env.SystemRoot || 'C:\\Windows',
        'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
      const selected = await new Promise((resolve, reject) => {
        const child = spawn(powershell, ['-NoProfile', '-STA', '-ExecutionPolicy', 'Bypass', '-File', script, '-Kind', data.kind],
          { windowsHide: true, stdio: ['ignore', 'pipe', 'ignore'],
            env: { ...process.env, VELDRA_PICKER_INITIAL: initial } });
        let output = '';
        child.stdout.setEncoding('utf8');
        child.stdout.on('data', chunk => { output += chunk; });
        child.once('error', reject);
        child.once('close', code => code === 0 ? resolve(output.trim()) : reject(Error('Impossible d’ouvrir le sélecteur Windows.')));
      });
      return json(response, { supported: true, path: selected ? Buffer.from(selected, 'base64').toString('utf8') : '' });
    }
    if (route.pathname === '/folders') {
      if (!source) throw Error('Connectez-vous à la seedbox.');
      const { path } = source;
      let requested = data.folder ?? source.home ?? homedir();
      if (data.files === true && typeof requested === 'string' && path.isAbsolute(requested) &&
          (await source.lstat(requested).catch(() => null))?.isFile()) requested = path.dirname(requested);
      const { folder, entries } = await openFolder(requested, source);
      const folders = entries.filter(entry => entry.isDirectory() && !entry.isSymbolicLink())
        .sort((a, b) => a.name.localeCompare(b.name, 'fr', { numeric: true }))
        .map(entry => ({ name: entry.name, path: path.join(folder, entry.name) }));
      const parent = path.dirname(folder);
      const files = data.files === true ? entries.filter(entry =>
        (entry.metadata ?? entry).isFile?.() && !/\.torrent$/i.test(entry.name))
        .sort((a, b) => a.name.localeCompare(b.name, 'fr', { numeric: true }))
        .map(entry => ({ name: entry.name, path: path.join(folder, entry.name) })) : undefined;
      return json(response, { folder, parent: parent === folder ? null : parent, folders, files });
    }
    if (route.pathname === '/scan') {
      if (!source) throw Error('Connectez-vous à la seedbox.');
      scanProgress = { entries: 0 };
      try {
        const configured = await readProfile(destinationProfile).catch(() => undefined);
        const destination = typeof data.destination === 'string' ? data.destination : configured?.folder;
        lot = await scan(data.folder, source, scanProgress, destination, data.singleFile === true, data.singleFolder === true);
        if (typeof data.destination === 'string' && data.destination !== (configured?.folder ?? '')) {
          try {
            if (destination) await saveProfile({ folder: destination }, destinationProfile);
            else await forgetProfile(destinationProfile);
          } catch { lot.warnings.push('Le dossier Windows des torrents n’a pas pu être mémorisé.'); }
        }
      } finally {
        scanProgress = undefined;
      }
      lot.id = randomUUID();
      if (source.remembered && source.remembered.folder !== lot.root) {
        const updated = { ...source.remembered, folder: lot.root };
        try {
          await saveProfile(updated);
          source.remembered = updated;
        } catch {
          lot.warnings.push('Le dossier analysé n’a pas pu être mémorisé par Windows.');
        }
      }
      const rememberedChecks = await readProfile(verificationProfile).catch(() => null);
      const verifiedTorrentIds = [];
      lot.verified = new Map();
      if (rememberedChecks) {
        for (const torrent of lot.torrents) {
          if (!torrent.base || !torrent.data) continue;
          const saved = rememberedChecks[verificationKey(torrent, lot)];
          if (saved && saved === await verificationStamp(torrent, lot).catch(() => null)) {
            verifiedTorrentIds.push(torrent.id);
            lot.verified.set(torrent.id, saved);
          }
        }
      }
      return json(response, { ...preview(lot), lotId: lot.id, verifiedTorrentIds });
    }
    if (!lot || data.lotId !== lot.id) throw Error('Relancez l’analyse pour reprendre ce lot');
    if (route.pathname === '/publish/submit') {
      const release = lot.releases[data.releaseId];
      const torrent = lot.torrents[data.torrentId];
      if (data.confirmed !== true || !Number.isInteger(data.releaseId) || !Number.isInteger(data.torrentId) ||
          !release || torrent?.releaseId !== release.id || !torrent.data?.private || !torrent.base) {
        throw Error('Confirmez l’envoi et choisissez un torrent privé associé à cette fiche.');
      }
      if (!publishTargets.has(data.destination)) throw Error('Destination invalide.');
      const apiToken = data.apiToken || (data.useSavedToken === true ? (await readProfile('publish-' + data.destination + '.profile'))?.token : undefined);
      if (!validPublishToken(apiToken)) throw Error('Renseignez votre jeton API Veldra.');
      const stamp = await verificationStamp(torrent, lot).catch(() => null);
      if (!stamp || lot.verified?.get(torrent.id) !== stamp) throw Error('Les données ne sont pas vérifiées ou ont changé. Relancez la vérification du torrent.');
      const bytes = await torrentBytes(torrent);
      if (bytes.length > 2097152) throw Error('Le torrent dépasse la limite Veldra de 2 Mio.');
      let poster;
      const cover = posterUrl(data.poster);
      if (cover) {
        try {
          const image = await fetch(cover, { redirect: 'error', signal: AbortSignal.timeout(8000) });
          if (!image.ok || image.headers.get('content-type')?.split(';')[0] !== 'image/jpeg') throw Error();
          const chunks = []; let size = 0;
          for await (const chunk of image.body) { size += chunk.length; if (size > 2097152) throw Error(); chunks.push(chunk); }
          if (!size) throw Error();
          poster = Buffer.concat(chunks).toString('base64');
        } catch { throw Error('Affiche TMDB indisponible. Réessayez ou retirez-la.'); }
      }
      await delay(Math.max(0, 6500 - (Date.now() - lastPublishAt)));
      lastPublishAt = Date.now();
      const result = await invokeEngine({ action: 'publish', destination: data.destination, token: apiToken,
        confirmed: true, verified: true, torrent: bytes.toString('base64'), hash: torrent.data.hash,
        fields: data.fields, attributes: data.attributes, nfo: data.nfo, poster });
      return json(response, result);
    }
    if (route.pathname === '/metadata/media') {
      const release = lot.releases[data.id];
      if (!Number.isInteger(data.id) || !release) throw Error('Sélectionnez une release.');
      return json(response, await inspectMedia(lot, release, data.fileIndex));
    }
    if (route.pathname === '/metadata/tmdb/status') {
      const apiKey = data.apiKey || (data.useSaved === true ? (await readProfile(metadataProfile))?.tmdb : undefined);
      return json(response, { status: await seriesStatus({ apiKey, id: data.id, imdb: data.imdb }) });
    }
    if (route.pathname === '/metadata/tmdb/season') {
      const apiKey = data.apiKey || (data.useSaved === true ? (await readProfile(metadataProfile))?.tmdb : undefined);
      return json(response, { poster: await seasonPoster({ apiKey, id: data.id, season: data.season }) });
    }
    if (route.pathname === '/metadata/omdb' || route.pathname === '/metadata/tmdb') {
      const service = route.pathname.endsWith('/omdb') ? 'omdb' : 'tmdb';
      const apiKey = data.apiKey || (data.useSaved === true ? (await readProfile(metadataProfile))?.[service] : undefined);
      const lookup = service === 'omdb' ? lookupOmdb : lookupTmdb;
      return json(response, await lookup({ ...data, apiKey }));
    }
    if (route.pathname === '/create') {
      const release = lot.releases[data.id];
      if (!Number.isInteger(data.id) || !release?.size) throw Error('Sélectionnez une release avec des données');
      if (data.authorized !== true) throw Error('Confirmez votre droit de partager cette release');
      const controller = new AbortController();
      const progress = { operation: data.operation, bytes: 0, controller };
      createProgress = progress;
      let bytes;
      let destination;
      try {
        const entered = typeof data.announce === 'string' ? data.announce.trim() : '';
        const announce = entered || (data.useSavedAnnounce === true ? (await readProfile(metadataProfile))?.tracker : '');
        if (!announce) throw Error('Renseignez le tracker');
        destination = typeof data.destination === 'string' && data.destination
          ? await outputFolder(data.destination) : undefined;
        bytes = await createTorrent(lot.root, release, announce, lot.source, count => {
          progress.bytes += count;
        }, controller.signal);
        controller.signal.throwIfAborted();
      } catch (error) {
        if (controller.signal.aborted) return json(response, { cancelled: true });
        throw error;
      } finally {
        createProgress = undefined;
      }
      const info = parseTorrent(bytes);
      const existing = lot.torrents.find(torrent => torrent.releaseId === release.id &&
        torrent.bytes?.equals(bytes));
      const torrentId = existing?.id ?? lot.torrents.length;
      if (!existing) lot.torrents.push({ id: torrentId, label: release.name + '.torrent',
        data: info, base: [], releaseId: release.id, bytes, byteLength: bytes.length });
      let saveError;
      let savedPath;
      if (!existing || destination || !existing.savedPath) {
        try {
          const folder = destination ?? await lotTorrentFolder(lot.root, lot.source);
          savedPath = await saveTorrent(folder, info.name, bytes, destination ? localSource : lot.source);
          lot.torrents[torrentId].savedPath = savedPath;
        }
        catch { saveError = 'Le torrent est prêt, mais le dossier choisi n’a pas pu être écrit. Utilisez Exporter le .torrent.'; }
        if (savedPath && destination) {
          try {
            if ((await readProfile(destinationProfile))?.folder !== destination) {
              await saveProfile({ folder: destination }, destinationProfile);
            }
          } catch { lot.warnings.push('Le dossier Windows des torrents n’a pas pu être mémorisé.'); }
        }
      } else savedPath = existing.savedPath;
      return json(response, { ...preview(lot), lotId: lot.id, torrentId, saveError, savedPath });
    }
    if (!['/verify', '/download', '/client/add'].includes(route.pathname)) return json(response, { error: 'Action inconnue' }, 404);
    const torrent = lot.torrents[data.id];
    if (!Number.isInteger(data.id) || !torrent?.data) throw Error('Torrent inaccessible');
    const bytes = await torrentBytes(torrent);
    if (route.pathname === '/client/add') {
      const client = clients.get(data.clientId);
      if (!client) throw Error('Connectez d’abord ce client BitTorrent.');
      if (!torrent.base) throw Error('Associez le torrent à ses fichiers.');
      const sameLocation = (client.location === 'remote') === Boolean(lot.source.remote);
      const folder = data.folder || (sameLocation ? lot.source.path.join(lot.root, ...torrent.base) : '');
      const clientPath = client.location === 'windows' ? win32 : posix;
      if (typeof folder !== 'string' || !clientPath.isAbsolute(folder) || /[\x00-\x1f]/.test(folder)) {
        throw Error('Indiquez un chemin absolu accessible par ce client.');
      }
      return json(response, await client.add(bytes, folder, torrent.data.hash));
    }
    if (route.pathname === '/download') {
      response.writeHead(200, { 'Content-Type': 'application/x-bittorrent' });
      return response.end(bytes);
    }
    if (!torrent.base) throw Error('Fichiers locaux introuvables');
    const { path, lstat } = lot.source;
    const base = path.join(lot.root, ...torrent.base);
    for (let depth = 1; depth <= torrent.base.length; depth++) {
      const stat = await lstat(path.join(lot.root, ...torrent.base.slice(0, depth)));
      if (stat.isSymbolicLink() || !stat.isDirectory()) throw Error('Le dossier source a changé');
    }
    const { name, files, pieceLength, pieces } = torrent.data;
    lot.verified.delete(torrent.id);
    const controller = new AbortController();
    const progress = { operation: data.operation, bytes: 0, controller };
    createProgress = progress;
    try {
      const before = await verificationStamp(torrent, lot).catch(() => null);
      const actual = await hashPieces(base, name, files, pieceLength, lot.source, count => {
        progress.bytes += count;
      }, controller.signal);
      const verified = actual.equals(pieces);
      const after = await verificationStamp(torrent, lot).catch(() => null);
      if (before && after && before !== after) throw Error('Les fichiers ont changé pendant la vérification.');
      if (verified && before && before === after) lot.verified.set(torrent.id, after);
      else lot.verified.delete(torrent.id);
      try {
        const key = verificationKey(torrent, lot);
        const stamps = Object.entries(await readProfile(verificationProfile) ?? {}).filter(([id]) => id !== key);
        if (verified && before && before === after) stamps.push([key, after]);
        await saveProfile(Object.fromEntries(stamps.slice(-500)), verificationProfile);
      } catch { /* The current verification remains usable if preferences cannot be written. */ }
      return json(response, { verified });
    } catch (error) {
      if (controller.signal.aborted) return json(response, { cancelled: true });
      throw error;
    } finally {
      createProgress = undefined;
    }
  } catch (error) {
    const message = error.code === 'ENOENT' ? 'Dossier ou fichier introuvable' :
      error.code === 'EACCES' ? 'Accès refusé au dossier ou au fichier' : error.message;
    return json(response, { error: message }, 400);
  } finally { if (!listing) busy = false; }
});

server.listen(0, '127.0.0.1', () => {
  origin = 'http://127.0.0.1:' + server.address().port;
  const url = origin + '/#' + token;
  console.log(url);
  if (process.platform === 'win32' && !process.argv.includes('--no-open')) {
    const browser = spawn('explorer.exe', [url], { stdio: 'ignore' });
    browser.on('error', () => console.log('Copiez cette adresse dans votre navigateur.'));
  }
});

