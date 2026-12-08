// Noms de fichiers proposés à partir du nom existant, sans rien inventer :
// chaque étiquette (langue, résolution, source, codec, groupe) doit déjà figurer
// dans le nom d'origine. Le script PowerShell « Renommer-Medias.ps1 » applique
// la même convention sur un dossier Windows ; ce module permet de la proposer
// aussi sur une seedbox, où PowerShell ne peut pas travailler.
//
//   Titre.Numéro.Langue.Résolution.Plateforme.Source.Codec-GROUPE.ext
//
// Numéro vaut l'année pour un film, SxxEyy pour un épisode.

export const VIDEO_EXTENSIONS = new Set(['.mkv', '.mp4', '.avi', '.m4v', '.mov', '.ts', '.webm', '.m2ts']);

const SOURCES = { WEB: 'WEB', WEBDL: 'WEB-DL', WEBRIP: 'WEBRip', BLURAY: 'BluRay', HDTV: 'HDTV', DVDRIP: 'DVDRip', BDRIP: 'BDRip' };
const LANGUAGE_VARIANT = 'VFF|VFQ|VFB|VF2|VOF|VOQ|VOB';
const LANGUAGE_TAGS = `(?:(?:MULTi|FRENCH)\\.(?:${LANGUAGE_VARIANT})|TRUEFRENCH|FRENCH|MULTi|VOSTFR|VOST|VO|${LANGUAGE_VARIANT})`;
const TECHNICAL_ONLY = /^(?:480p|576p|720p|1080p|2160p|x264|x265|H\.?26[45]|AV1|BluRay|BDRip|BRRip|WEB|WEB-?DL|WEB-?Rip|HDTV|DVDRip|MULTi|FRENCH|TRUEFRENCH|VOSTFR|VO|NF|AMZN|DSNP|HMAX|ATVP|CR)$/i;
const RESERVED = /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)/i;
const FORBIDDEN = /[\\/:*?"<>|\x00-\x1f]/;

function firstMatch(value, pattern) {
  return value.match(new RegExp(pattern, 'i'))?.[0] ?? '';
}

export function extensionOf(fileName) {
  const dot = fileName.lastIndexOf('.');
  return dot > 0 ? fileName.slice(dot).toLowerCase() : '';
}

export function safeTitle(value) {
  return String(value).replace(/[:\\/*?"<>|]/g, ' ').replace(/[\s._]+/g, '.').replace(/^\.+|\.+$/g, '');
}

export function normalizeSource(value) {
  return SOURCES[String(value).replace(/[ ._-]/g, '').toUpperCase()] ?? '';
}

// Les étiquettes techniques d'un film sans année ne font pas partie du titre.
function stripTrailingTags(candidate) {
  return candidate
    .replace(/[ ._-]+(?:TRUEFRENCH|FRENCH|MULTi|VOSTFR|VFQ|VO|480p|576p|720p|1080p|2160p|BluRay|BDRip|WEB[ ._-]?DL|WEB[ ._-]?Rip|HDTV|DVDRip|x264|x265|H[ ._-]?264|H[ ._-]?265|AV1)(?:[ ._-].*)?$/i, '')
    .replace(/[ ._-]+(?:NF|AMZN|DSNP|HMAX|ATVP)[ ._-].*$/i, '');
}

/**
 * Décompose le nom d'un fichier vidéo. Renvoie `undefined` si aucun titre ne
 * peut être isolé : mieux vaut ne rien proposer qu'un nom inventé.
 */
export function parseRelease(fileName) {
  const extension = extensionOf(fileName);
  const base = extension ? fileName.slice(0, -extension.length) : fileName;
  const episode = base.match(/(?<![A-Za-z0-9])(?:S)?(\d{1,2})(?:[ ._-]*E|x)(\d{1,3})(?!\d)/i);
  const series = Boolean(episode);
  const year = series ? '' : firstMatch(base, '(?<!\\d)((?:19|20)\\d{2})(?!\\d)');

  let candidate;
  let number;
  if (series) {
    candidate = base.slice(0, episode.index)
      .replace(/\s*\[(?:tvdb|tmdb|imdb)id[-=:][^\]]+\]/i, '')
      .replace(/[ ._-]+\(?(?:19|20)\d{2}\)?[ ._-]*$/, '');
    number = 'S' + String(Number(episode[1])).padStart(2, '0') + 'E' + String(Number(episode[2])).padStart(2, '0');
  } else if (year) {
    candidate = base.slice(0, base.search(new RegExp(`(?<!\\d)${year}(?!\\d)`)));
    number = year;
  } else {
    candidate = stripTrailingTags(base);
    number = '';
  }

  const title = safeTitle(candidate.replace(/[._]+/g, ' ').replace(/\s+/g, ' ').replace(/^[\s.-]+|[\s.-]+$/g, ''));
  // Un nom réduit à une étiquette technique ne contient pas de titre.
  if (!title || TECHNICAL_ONLY.test(title)) return undefined;

  const language = (firstMatch(base, `(?<![A-Za-z0-9])(${LANGUAGE_TAGS})(?![A-Za-z0-9])`) || '')
    .toUpperCase().replace(/^MULTI(?=\.|$)/, 'MULTi');
  const source = normalizeSource(firstMatch(base, '(?<![A-Za-z0-9])(Blu[ ._-]?Ray|WEB[ ._-]?DL|WEB[ ._-]?Rip|WEB|HDTV|DVDRip|BDRip)(?![A-Za-z0-9])'));
  const platform = ['WEB', 'WEB-DL', 'WEBRip'].includes(source)
    ? firstMatch(base, '(?<![A-Za-z0-9])(NF|AMZN|DSNP|HMAX|ATVP|CR)(?![A-Za-z0-9])').toUpperCase() : '';

  return {
    kind: series ? 'tv' : 'movie',
    title,
    number,
    language,
    resolution: firstMatch(base, '(?<!\\d)(480p|576p|720p|1080p|2160p)(?!\\d)').toLowerCase(),
    platform,
    source,
    codec: firstMatch(base, '(?<![A-Za-z0-9])(x264|x265|H[ ._-]?264|H[ ._-]?265|AV1)(?![A-Za-z0-9])').replace(/[ ._-]/g, ''),
    group: base.match(/(?<![ ._-])-([A-Za-z0-9][A-Za-z0-9_-]*)$/)?.[1] ?? '',
    extension
  };
}

export function proposeName(fields) {
  const parts = [fields.title, fields.number, fields.language, fields.resolution, fields.platform, fields.source, fields.codec];
  return parts.filter(Boolean).join('.') + (fields.group ? '-' + fields.group : '') + fields.extension;
}

/** Ce qui manque pour que la proposition respecte la convention du site. */
export function missingFields(fields) {
  const missing = [];
  if (!fields.number) missing.push(fields.kind === 'tv' ? 'numéro d’épisode' : 'année');
  if (!fields.source) missing.push('source');
  if (!fields.resolution) missing.push('résolution');
  return missing;
}

/**
 * Un nom cible doit rester ouvrable sous Windows comme sous Linux, et garder
 * l'extension d'origine : renommer un .mkv en .mp4 ne convertit rien.
 */
export function validateTargetName(name, extension) {
  if (typeof name !== 'string' || !name || name.length > 255) return 'Nom vide ou trop long.';
  if (FORBIDDEN.test(name) || name.includes('/')) return 'Caractère interdit dans le nom.';
  if (name.endsWith('.') || name.endsWith(' ') || name.startsWith(' ')) return 'Le nom ne peut pas commencer ou finir par un espace ou un point.';
  if (RESERVED.test(name)) return 'Nom réservé par Windows.';
  if (extensionOf(name) !== extension) return 'L’extension doit rester ' + extension + '.';
  return '';
}

/**
 * Noms cibles en double, ou déjà pris dans le dossier par un autre fichier.
 * Renvoyer la liste plutôt que renommer au fil de l'eau évite d'écraser quoi
 * que ce soit : rien n'est appliqué tant qu'un conflit subsiste.
 */
export function conflicts(rows, existingNames) {
  const taken = new Map();
  for (const name of existingNames) taken.set(name.toLowerCase(), name);
  const seen = new Map();
  const found = [];
  for (const { original, target } of rows) {
    const key = target.toLowerCase();
    if (seen.has(key)) found.push({ target, reason: 'proposé deux fois' });
    else seen.set(key, original);
    const existing = taken.get(key);
    if (existing && existing.toLowerCase() !== original.toLowerCase()) found.push({ target, reason: 'déjà présent dans le dossier' });
  }
  return found;
}
