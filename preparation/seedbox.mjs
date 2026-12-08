import { createHash } from 'node:crypto';
import { posix as path } from 'node:path';
import ssh2 from 'ssh2';

function call(handle, method, ...args) {
  return new Promise((resolve, reject) => {
    handle[method](...args, (error, value) => {
      if (error?.code === 2) reject(Error('Dossier ou fichier distant introuvable.'));
      else if (error?.code === 3) reject(Error('Accès refusé sur la seedbox.'));
      else if (error) reject(Error('Impossible de lire la seedbox : ' + error.message));
      else resolve(value);
    });
  });
}

async function* readMedia(sftp, name, size, range, signal) {
  const blockSize = 32 * 1024;
  const parallelReads = range ? 4 : 24;
  const end = range?.end ?? size;
  const file = await call(sftp, 'open', name, 'r');
  let completed = false;
  async function block(position, length) {
    const bytes = Buffer.allocUnsafe(length);
    for (let filled = 0; filled < length;) {
      signal?.throwIfAborted();
      const read = await call(sftp, 'read', file, bytes, filled, length - filled, position + filled);
      if (!read) throw Error('Fichier raccourci pendant la lecture');
      filled += read;
    }
    return bytes;
  }
  try {
    for (let offset = range?.start ?? 0; offset < end;) {
      signal?.throwIfAborted();
      const batch = [];
      while (offset < end && batch.length < parallelReads) {
        const length = Math.min(blockSize, end - offset);
        batch.push(block(offset, length));
        offset += length;
      }
      const results = await Promise.allSettled(batch);
      signal?.throwIfAborted();
      for (const result of results) {
        if (result.status === 'rejected') throw result.reason;
        yield result.value;
      }
    }
    if ((await call(sftp, 'fstat', file)).size !== size) throw Error('La taille du fichier a changé pendant la lecture');
    completed = true;
  } finally {
    try { await call(sftp, 'close', file); }
    catch (error) { if (completed) throw error; }
  }
}

export async function connectSftp({ host, port, username, password, fingerprint }) {
  if (typeof host !== 'string' || !/^[a-z0-9][a-z0-9.-]*$/i.test(host) ||
      !Number.isInteger(port) || port < 1 || port > 65535 ||
      typeof username !== 'string' || !username || typeof password !== 'string' || !password ||
      (fingerprint !== undefined && !/^SHA256:[A-Za-z0-9+/]{43}$/.test(fingerprint))) {
    throw Error('Renseignez le nom du serveur, le port, le nom d’utilisateur et le mot de passe.');
  }
  const client = new ssh2.Client();
  let observed;
  let phase = "connexion SSH";
  let answered = false;
  try {
    await new Promise((resolve, reject) => {
      client.on('error', reject);
      client.once('close', () => reject(Error('La connexion SFTP s’est fermée.')));
      client.once('ready', resolve);
      client.on('keyboard-interactive', (_name, _instructions, _lang, prompts, finish) => {
        if (!fingerprint || observed !== fingerprint || answered || prompts.length !== 1 || prompts[0].echo) { finish([]); return; }
        answered = true;
        finish([password]);
      });
      client.connect({ host, port, username, password, tryKeyboard: true, readyTimeout: 15000,
        keepaliveInterval: 10000, keepaliveCountMax: 2,
        hostVerifier(key) {
          observed = 'SHA256:' + createHash('sha256').update(key).digest('base64').replace(/=+$/, '');
          return fingerprint === observed;
        }
      });
    });
    phase = 'ouverture SFTP';
    const handle = await call(client, 'sftp');
    phase = 'lecture du dossier distant';
    const home = await call(handle, 'realpath', '.');
    return {
      remote: true, path, home,
      close: () => client.end(),
      realpath: name => call(handle, 'realpath', name),
      lstat: name => call(handle, 'lstat', name),
      readFile: name => call(handle, 'readFile', name),
      mkdir: name => call(handle, 'mkdir', name),
      unlink: name => call(handle, 'unlink', name),
      // Les serveurs n'écrasent pas tous un fichier existant de la même façon :
      // l'appelant vérifie que la destination est libre avant de renommer.
      rename: (from, to) => call(handle, 'rename', from, to),
      async openTorrent(name) {
        let file;
        try { file = await call(handle, 'open', name, 'wx'); }
        catch (error) {
          if (await call(handle, 'lstat', name).catch(() => null)) error.code = 'EEXIST';
          throw error;
        }
        return {
          writeFile: async bytes => {
            for (let offset = 0; offset < bytes.length; offset += 32768) {
              await call(handle, 'write', file, bytes, offset, Math.min(32768, bytes.length - offset), offset);
            }
          },
          close: () => call(handle, 'close', file)
        };
      },
      readdir: async name => (await call(handle, 'readdir', name))
        .filter(({ filename }) => filename !== '.' && filename !== '..' && !/[\/\x00]/.test(filename))
        .map(({ filename, attrs }) => ({
          name: filename,
          isFile: () => attrs.isFile(),
          isDirectory: () => attrs.isDirectory(),
          isSymbolicLink: () => attrs.isSymbolicLink(),
          metadata: Number.isSafeInteger(attrs.size) && attrs.size >= 0 &&
            (attrs.isFile() || attrs.isDirectory() || attrs.isSymbolicLink()) ? attrs : undefined
        })),
      readMedia: (name, size, range, signal) => readMedia(handle, name, size, range, signal)
    };
  } catch (error) {
    client.destroy();
    if (observed && !fingerprint) return { fingerprint: observed };
    if (observed && fingerprint !== observed) throw Error('L’empreinte du serveur a changé. Vérifiez-la auprès de votre hébergeur.');
    if (error.level === 'client-authentication') throw Error('La seedbox a refusé la connexion. Vérifiez vos identifiants SFTP.');
    if (/timed? out|timeout/i.test(error.message ?? "")) throw Error("Délai dépassé : " + phase + ".");
    throw Error("Connexion impossible : " + phase + ".");
  }
}
