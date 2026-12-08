import { lstat, readFile, readdir, realpath, rename } from 'node:fs/promises';
import { createReadStream } from 'node:fs';
import path from 'node:path';

export const localSource = { path, lstat, readFile, readdir, realpath, createReadStream, rename };

export async function openFolder(requested, source = localSource) {
  const { path } = source;
  if (typeof requested !== 'string' || !path.isAbsolute(requested)) {
    if (source.remote) throw Error('Saisissez un chemin distant commençant par /.');
    throw Error('Saisissez un chemin complet, par exemple D:\\Releases.');
  }
  const normalized = path.normalize(requested);
  let folder = normalized;
  try {
    folder = await source.realpath(normalized);
  } catch (error) {
    if (source.remote) throw error;
    // Some Windows network redirectors can list a folder but cannot resolve its final name.
  }
  try {
    return { folder, entries: await source.readdir(folder, { withFileTypes: true }) };
  } catch (error) {
    if (source.remote || process.platform !== 'win32' || !['EPERM', 'EACCES', 'UNKNOWN', 'ENOENT'].includes(error.code)) throw error;
    throw Error('Impossible d’ouvrir « ' + requested +
      ' ». Vérifiez que le dossier s’ouvre dans l’Explorateur et que le lecteur est connecté dans votre session Windows.');
  }
}
