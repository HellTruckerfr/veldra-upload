import { createHash } from 'node:crypto';
import { localSource } from './folders.mjs';

const sha1 = data => createHash('sha1').update(data).digest();
const ascii = value => Buffer.from(value, 'ascii');
const utf8 = new TextDecoder('utf-8', { fatal: true });

export function encode(value) {
  if (typeof value === 'string') return encode(Buffer.from(value));
  if (Buffer.isBuffer(value)) return Buffer.concat([ascii(value.length + ':'), value]);
  if (Number.isSafeInteger(value)) return ascii('i' + value + 'e');
  if (Array.isArray(value)) return Buffer.concat([ascii('l'), ...value.map(encode), ascii('e')]);
  const keys = Object.keys(value).sort((a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b)));
  return Buffer.concat([ascii('d'), ...keys.flatMap(key => [encode(key), encode(value[key])]), ascii('e')]);
}

function decode(data) {
  let cursor = 0;
  let rawInfo;
  function read(depth) {
    if (depth > 64 || cursor >= data.length) throw Error('Métadonnées torrent invalides');
    const tag = data[cursor];
    if (tag === 105 || (tag >= 48 && tag <= 57)) {
      const integer = tag === 105;
      const start = cursor + Number(integer);
      const end = data.indexOf(integer ? 101 : 58, start);
      if (end < 0 || end - start > 20) throw Error('Nombre bencode invalide');
      const digits = data.toString('latin1', start, end);
      const number = Number(digits);
      if (!/^(0|-?[1-9][0-9]*)$/.test(digits) || !Number.isSafeInteger(number)) {
        throw Error('Nombre bencode invalide');
      }
      cursor = end + 1;
      if (integer) return number;
      if (number < 0 || cursor + number > data.length) throw Error('Chaîne bencode invalide');
      cursor += number;
      return data.subarray(end + 1, cursor);
    }
    if (tag !== 100 && tag !== 108) throw Error('Type bencode invalide');
    cursor++;
    const dictionary = tag === 100;
    const result = dictionary ? Object.create(null) : [];
    while (data[cursor] !== 101) {
      if (!dictionary) {
        result.push(read(depth + 1));
        continue;
      }
      if (data[cursor] < 48 || data[cursor] > 57) throw Error('Clé bencode invalide');
      const key = read(depth + 1).toString('latin1');
      if (Object.hasOwn(result, key)) throw Error('Clé bencode en double');
      const start = cursor;
      result[key] = read(depth + 1);
      if (depth === 0 && key === 'info') rawInfo = data.subarray(start, cursor);
    }
    cursor++;
    return result;
  }
  const root = read(0);
  if (!rawInfo || cursor !== data.length) throw Error('Métadonnées torrent incomplètes');
  return { root, rawInfo };
}

export function safeName(name) {
  if (!name || name === '.' || name === '..' || /[<>:"/\\|?*\x00-\x1f]|[. ]$/.test(name) ||
      /^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(?:\.|$)/i.test(name)) {
    throw Error('Nom incompatible avec Windows');
  }
  return name;
}

export function parseTorrent(data) {
  const { root, rawInfo } = decode(data);
  const info = root.info;
  const pieceLength = info['piece length'];
  if (!Buffer.isBuffer(info.pieces) || !Number.isSafeInteger(pieceLength) || pieceLength < 1 ||
      pieceLength > 64 * 1024 * 1024) throw Error('Torrent sans données v1 prises en charge');
  const name = safeName(utf8.decode(info['name.utf-8'] ?? info.name));
  const multi = Array.isArray(info.files);
  if (Object.hasOwn(info, 'files') === Object.hasOwn(info, 'length') ||
      (Object.hasOwn(info, 'files') && !multi)) throw Error('Liste de fichiers invalide');
  const files = multi ? info.files.map(file => {
    const parts = (file['path.utf-8'] ?? file.path).map(part => safeName(utf8.decode(part)));
    if (!parts.length) throw Error('Chemin torrent vide');
    if (file.attr?.includes?.(108)) throw Error('Lien symbolique dans le torrent');
    return { parts, length: file.length };
  }) : [{ parts: [], length: info.length }];
  const paths = new Set(files.map(file => file.parts.join('/').toLowerCase()));
  const size = files.reduce((total, file) => {
    if (!Number.isSafeInteger(file.length) || file.length < 0) throw Error('Taille de fichier invalide');
    return total + file.length;
  }, 0);
  if (!Number.isSafeInteger(size) || !size || paths.size !== files.length ||
      info.pieces.length !== Math.ceil(size / pieceLength) * 20) throw Error('Pièces torrent incohérentes');
  return { name, multi, files, size, pieceLength, pieces: info.pieces,
    hash: sha1(rawInfo).toString('hex'), private: info.private === 1 };
}

export async function fileUnder(root, parts, expected, source = localSource) {
  const { path, lstat } = source;
  let current = root;
  const base = await lstat(root);
  if (base.isSymbolicLink() || !base.isDirectory()) throw Error('Dossier source inaccessible');
  for (const [index, part] of parts.entries()) {
    current = path.join(current, safeName(part));
    const stat = await lstat(current);
    const last = index === parts.length - 1;
    if (stat.isSymbolicLink() || (last ? !stat.isFile() || stat.size !== expected : !stat.isDirectory())) {
      throw Error('Fichier absent, déplacé ou modifié');
    }
  }
  return current;
}

export async function hashPieces(root, name, files, pieceLength, source = localSource, onBytes, signal) {
  const pieces = [];
  let hash = createHash('sha1');
  let written = 0;
  for (const file of files) {
    signal?.throwIfAborted();
    const filename = await fileUnder(root, [name, ...file.parts], file.length, source);
    signal?.throwIfAborted();
    let remaining = file.length;
    const stream = source.readMedia ? source.readMedia(filename, file.length, undefined, signal) :
      source.createReadStream(filename, { signal });
    for await (const chunk of stream) {
      signal?.throwIfAborted();
      remaining -= chunk.length;
      if (remaining < 0) throw Error('Fichier agrandi pendant la lecture');
      for (let offset = 0; offset < chunk.length;) {
        const end = Math.min(chunk.length, offset + pieceLength - written);
        hash.update(chunk.subarray(offset, end));
        written += end - offset;
        offset = end;
        if (written === pieceLength) {
          pieces.push(hash.digest());
          hash = createHash('sha1');
          written = 0;
        }
      }
      onBytes?.(chunk.length);
    }
    if (remaining) throw Error('Fichier raccourci pendant la lecture');
  }
  if (written) pieces.push(hash.digest());
  return Buffer.concat(pieces);
}

export function validateAnnounce(announce) {
  let url;
  try { url = new URL(announce); } catch { throw Error('Saisissez une URL de tracker valide'); }
  if (!['http:', 'https:', 'udp:'].includes(url.protocol) || !url.hostname || url.hash) {
    throw Error('Utilisez une URL de tracker HTTP, HTTPS ou UDP, sans fragment');
  }
  return announce;
}

export async function createTorrent(root, release, announce, source = localSource, onBytes, signal) {
  validateAnnounce(announce);
  signal?.throwIfAborted();
  const pieceLength = Math.min(16 * 1024 * 1024, 2 ** Math.max(18, Math.ceil(Math.log2(release.size / 2048))));
  const { name, files, multi } = release;
  const pieces = await hashPieces(root, name, files, pieceLength, source, onBytes, signal);
  const layout = multi ? { files: files.map(file => ({ length: file.length, path: file.parts })) } :
    { length: files[0].length };
  return encode({ announce, info: { ...layout, name, 'piece length': pieceLength, pieces, private: 1 } });
}
