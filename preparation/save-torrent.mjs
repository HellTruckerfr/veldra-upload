import { constants } from 'node:fs';
import { access, lstat, mkdir, open, rm, stat } from 'node:fs/promises';
import path from 'node:path';

export async function outputFolder(folder) {
  if (!path.isAbsolute(folder) || !((await stat(folder)).isDirectory())) {
    throw Error('Choisissez un dossier Windows existant pour enregistrer le torrent.');
  }
  await access(folder, constants.W_OK);
  return path.normalize(folder);
}

export const torrentSubfolder = '.veldra-torrents';

export async function lotTorrentFolder(root, source) {
  const folder = source.path.join(root, torrentSubfolder);
  const inspect = source.remote ? source.lstat : lstat;
  try { await (source.remote ? source.mkdir(folder) : mkdir(folder)); }
  catch { /* An existing directory is checked below. */ }
  const entry = await inspect(folder);
  if (!entry.isDirectory() || entry.isSymbolicLink()) throw Error('Dossier des torrents invalide.');
  return folder;
}

export async function saveTorrent(folder, name, bytes, source) {
  const remote = source?.remote === true;
  const targetPath = remote ? source.path : path;
  for (let index = 0; index < 1000; index++) {
    const target = targetPath.join(folder, name + (index ? ' (' + index + ')' : '') + '.torrent');
    let file;
    try { file = await (remote ? source.openTorrent(target) : open(target, 'wx')); }
    catch (error) {
      if (error.code === 'EEXIST') continue;
      throw error;
    }
    try {
      try { await file.writeFile(bytes); }
      finally { await file.close(); }
      return target;
    } catch (error) {
      if (remote) await source.unlink(target).catch(() => {});
      else await rm(target, { force: true });
      throw error;
    }
  }
  throw Error('Trop de fichiers portent déjà ce nom dans le dossier choisi.');
}
