import { parseTorrent } from './torrent.mjs';
import { localSource, openFolder } from './folders.mjs';
import { sourceHint, videoFile } from './media-info.mjs';
import { torrentSubfolder } from './save-torrent.mjs';

const isTorrent = name => /\.torrent$/i.test(name);
const maxTorrentSize = 32 * 1024 * 1024;

export async function scan(folder, source = localSource, progress = { entries: 0 }, destination, singleFile = false, singleFolder = false) {
  const { path } = source;
  let selected;
  if (singleFile || singleFolder) {
    if (singleFolder && (typeof folder !== 'string' || !path.isAbsolute(folder))) {
      throw Error('Choisissez le dossier de la série avec son chemin complet.');
    }
    if (singleFile && (typeof folder !== 'string' || !path.isAbsolute(folder) || isTorrent(folder))) {
      throw Error('Choisissez un fichier de données avec son chemin complet.');
    }
    const entry = await source.lstat(folder);
    if (entry.isSymbolicLink() || !(singleFolder ? entry.isDirectory() : entry.isFile())) {
      throw Error(singleFolder ? 'Choisissez un dossier de données ordinaire.' : 'Choisissez un fichier de données ordinaire.');
    }
    selected = path.basename(folder);
    if (!selected) throw Error('Choisissez un sous-dossier de ce lecteur.');
    folder = path.dirname(folder);
  }
  const { lstat, readdir } = source;
  const { folder: root, entries: rootEntries } = await openFolder(folder, source);
  const compareName = value => source.remote ? value : value.toLowerCase();
  const key = parts => compareName(parts.join('/'));
  const releases = [];
  let torrents = [];
  const warnings = [];
  const index = new Map();
  const parentsByEntry = new Map();
  const localTorrents = new Map();
  async function addTorrent(origin, base, parts, stat, label, savedPath) {
    const absolute = origin.path.join(base, ...parts);
    const key = absolute.toLowerCase();
    const existing = !origin.remote && localTorrents.get(key);
    if (existing) {
      if (savedPath) existing.savedPath = savedPath;
      return;
    }
    const torrent = { id: torrents.length, label, absolute, parts, byteLength: stat.size,
      fileSource: origin, fileRoot: base, savedPath };
    torrents.push(torrent);
    if (!origin.remote) localTorrents.set(key, torrent);
    try {
      if (stat.size > maxTorrentSize) throw Error('Métadonnées trop volumineuses');
      torrent.data = parseTorrent(await origin.readFile(absolute));
    } catch (error) { torrent.problem = error.message; }
  }
  function remember(parts) {
    const name = compareName(parts.at(-1));
    if (!parentsByEntry.has(name)) parentsByEntry.set(name, []);
    parentsByEntry.get(name).push(parts.slice(0, -1));
  }
  async function walk(parts, files) {
    const entries = parts.length ? await readdir(path.join(root, ...parts), { withFileTypes: true }) : rootEntries;
    for (const entry of entries.sort((a, b) => Buffer.compare(Buffer.from(a.name), Buffer.from(b.name)))) {
      if (selected && (parts.length ? !singleFolder && !isTorrent(entry.name) :
        key([entry.name]) !== key([selected]) && entry.name !== torrentSubfolder && !isTorrent(entry.name))) continue;
      progress.entries++;
      const current = [...parts, entry.name];
      const absolute = path.join(root, ...current);
      try {
        const stat = entry.metadata ?? await lstat(absolute);
        if (stat.isSymbolicLink()) {
          warnings.push(current.join('/') + ' · lien ignoré');
        } else if (stat.isDirectory()) {
          if (selected && !singleFolder && (parts.length || entry.name !== torrentSubfolder)) continue;
          remember(current);
          const contents = files ?? [];
          await walk(current, contents);
          if (!files && contents.length) addRelease(entry.name, true, contents);
        } else if (stat.isFile() && isTorrent(entry.name)) {
          await addTorrent(source, root, current, stat, current.join('/'),
            current[0] === torrentSubfolder ? absolute : undefined);
        } else if (stat.isFile()) {
          remember(current);
          const file = { parts: current.slice(1), length: stat.size };
          index.set(key(current), stat.size);
          if (files) files.push(file);
          else addRelease(entry.name, false, [file]);
        }
      } catch {
        warnings.push(current.join('/') + ' · lecture incomplète');
        if (files) throw Error('Lecture incomplète');
      }
    }
  }
  function addRelease(name, multi, files) {
    releases.push({ id: releases.length, name, multi, files,
      size: files.reduce((total, file) => total + file.length, 0) });
  }
  await walk([]);
  if (selected && !releases.some(release => key([release.name]) === key([selected]))) {
    throw Error(singleFolder ? 'Le dossier est vide ou sa lecture est incomplète.' : 'Le fichier sélectionné ne peut plus être lu.');
  }
  if (destination) {
    try {
      const { folder: savedFolder, entries } = await openFolder(destination);
      for (const entry of entries) {
        if (!entry.isFile() || !isTorrent(entry.name)) continue;
        const absolute = localSource.path.join(savedFolder, entry.name);
        try {
          const stat = await localSource.lstat(absolute);
          if (stat.isFile() && !stat.isSymbolicLink()) {
            await addTorrent(localSource, savedFolder, [entry.name], stat, entry.name, absolute);
          }
        } catch { warnings.push(entry.name + ' · torrent enregistré illisible'); }
      }
    } catch { warnings.push('Impossible de lire les .torrent du dossier Windows configuré.'); }
  }
  for (const torrent of torrents) {
    if (!torrent.data) continue;
    const { name, files } = torrent.data;
    const matches = [];
    for (const parent of parentsByEntry.get(compareName(name)) ?? []) {
      if (files.every(file => index.get(key([...parent, name, ...file.parts])) === file.length)) {
        matches.push(parent);
      }
    }
    if (matches.length > 1) {
      warnings.push(torrent.label + ' · plusieurs emplacements possibles pour les données');
      continue;
    }
    if (matches.length === 1) {
      torrent.base = matches[0];
      torrent.releaseId = releases.find(release =>
        compareName(release.name) === compareName(torrent.base[0] ?? name))?.id;
    }
  }
  if (selected) {
    torrents = torrents.filter(torrent => Number.isInteger(torrent.releaseId) &&
      (!singleFolder || (!torrent.base.length && torrent.data.files.length === releases[0].files.length)));
    torrents.forEach((torrent, id) => { torrent.id = id; });
  }
  const saved = torrents.filter(torrent => torrent.savedPath && !torrent.problem);
  const matched = new Set(saved.map(torrent => torrent.releaseId).filter(Number.isInteger));
  const destinationReport = destination ? { folder: destination, files: saved.length, matched: matched.size } : undefined;
  return { root, releases, torrents, warnings, source, destinationReport };
}

export function preview(lot) {
  return {
    root: lot.root,
    destinationReport: lot.destinationReport,
    remote: Boolean(lot.source.remote),
    releases: lot.releases.map(({ id, name, size, files }) => ({
      id, name, size, namedSource: sourceHint(name), files: files.map(file => ({
        path: file.parts.join('/') || name, size: file.length, video: videoFile.test(file.parts.at(-1) ?? name)
      }))
    })),
    warnings: lot.warnings,
    torrents: lot.torrents.map(({ id, label, data, problem, base, releaseId, byteLength, savedPath }) => ({
      id, label, problem, releaseId, byteLength, savedPath, name: data?.name, hash: data?.hash, private: data?.private,
      dataSize: data?.files.reduce((total, file) => total + file.length, 0),
      seedPath: base && lot.source.path.join(lot.root, ...base)
    }))
  };
}
