const videoCodecs = { h264: 'x264 / H.264', hevc: 'x265 / HEVC', av1: 'AV1', vp9: 'VP9',
  mpeg2video: 'MPEG-2', vc1: 'VC-1' };
const audioCodecs = { eac3: 'E-AC3 / DD+', ac3: 'AC3 / DD', flac: 'FLAC', aac: 'AAC', opus: 'Opus', mp3: 'MP3' };
const languages = { fr: 'Français', en: 'Anglais' };

function trackLanguage(stream) {
  const tag = stream.tags?.language;
  if (typeof tag !== 'string' || !/^[a-z]{2,3}(?:[-_][a-z0-9]+)*$/i.test(tag)) return undefined;
  try {
    const language = new Intl.Locale(tag.replaceAll('_', '-')).language;
    return ['und', 'zxx', 'mul'].includes(language) ? undefined : language;
  } catch { return undefined; }
}

function audioEdition(audio, subtitles) {
  if (!audio.length) return ['Muet'];
  const tagged = audio.map(trackLanguage);
  const known = new Set(tagged.filter(Boolean));
  if (known.size >= 2) return ['MULTi'];
  if (tagged.some(language => !language)) return [];
  if (!known.has('fr')) return [subtitles.some(stream => trackLanguage(stream) === 'fr' &&
    !stream.disposition?.forced) ? 'VOSTFR' : 'VO'];

  const regions = new Set(audio.map(stream => new Intl.Locale(stream.tags.language.replaceAll('_', '-')).region)
    .filter(Boolean));
  if (!regions.size || (regions.size === 1 && regions.has('FR'))) return ['VFF (France)'];
  if (regions.size === 1 && regions.has('CA')) return ['VFQ (Québec)'];
  return [];
}

function resolution(video, names) {
  const { width, height, field_order: order } = video;
  if (!Number.isInteger(width) || !Number.isInteger(height) || height <= 0) return undefined;
  const interlaced = ['tt', 'bb', 'tb', 'bt'].includes(order);
  if (height === 1080 && [1920, 1440].includes(width) && interlaced) return '1080i';
  if (interlaced) return undefined;
  const tier = ({ 4096: 2160, 3840: 2160, 2560: 1440, 1920: 1080, 1280: 720 }[width] ??
    (width === 720 && [576, 480].includes(height) ? height : undefined));
  if (!tier || height > tier || height < width / 3) return undefined;
  if (order !== 'progressive') {
    const hints = new Set(names.flatMap(name => [...name.matchAll(/(?:^|[. _-])(2160p|1440p|1080p|1080i|720p|576p|480p)(?=$|[. _-])/gi)]
      .map(match => match[1].toLowerCase())));
    if (hints.size !== 1 || !hints.has(tier + 'p')) return undefined;
  }
  return tier === 2160 ? '4K / 2160p' : tier + 'p';
}

export function detectMediaAttributes(info, source, names = []) {
  const video = info.streams.filter(stream => stream.codec_type === 'video' && !stream.disposition?.attached_pic);
  const audio = info.streams.filter(stream => stream.codec_type === 'audio');
  const subtitles = info.streams.filter(stream => stream.codec_type === 'subtitle');
  const values = {
    resolution: video.length === 1 ? [resolution(video[0], names)] : [],
    source: [source === 'Blu-ray Remux' ? 'BluRay Remux' : source === 'Blu-ray' ? 'BluRay' : source],
    'codec-video': video.map(stream => videoCodecs[stream.codec_name]),
    'codec-audio': audio.map(stream => audioCodecs[stream.codec_name]),
    'langue-audio': audioEdition(audio, subtitles),
    'sous-titres': subtitles.flatMap(stream => [languages[trackLanguage(stream)],
      stream.disposition?.forced ? 'Forcés' : undefined]),
    dynamique: video.length === 1 && video[0].color_transfer === 'arib-std-b67' ? ['HLG'] : []
  };
  return Object.fromEntries(Object.entries(values).map(([field, options]) =>
    [field, [...new Set(options.filter(Boolean))]]));
}

const tmdbGenres = {
  12: 'Aventure', 16: 'Animation', 18: 'Drame', 27: 'Épouvante / Horreur', 28: 'Action', 35: 'Comédie',
  36: 'Historique', 37: 'Western', 53: 'Thriller', 80: 'Policier', 99: 'Documentaire', 10402: 'Musical',
  10749: 'Romance', 10751: 'Famille', 10752: 'Guerre', 878: 'Science-fiction', 14: 'Fantastique',
  10759: ['Action', 'Aventure'], 10765: ['Science-fiction', 'Fantastique'], 10768: 'Guerre'
};
const omdbGenres = { Action: 'Action', Adventure: 'Aventure', Animation: 'Animation', Biography: 'Biopic',
  Comedy: 'Comédie', Crime: 'Policier', Documentary: 'Documentaire', Drama: 'Drame', Fantasy: 'Fantastique',
  History: 'Historique', Horror: 'Épouvante / Horreur', Musical: 'Musical', Romance: 'Romance',
  'Sci-Fi': 'Science-fiction', Thriller: 'Thriller', War: 'Guerre', Western: 'Western' };

export function movieGenres(service, value) {
  if (service === 'tmdb') return Array.isArray(value) ? value.flatMap(id => tmdbGenres[id] ?? []) : [];
  return typeof value === 'string' ? value.split(',').map(name => omdbGenres[name.trim()]).filter(Boolean) : [];
}
