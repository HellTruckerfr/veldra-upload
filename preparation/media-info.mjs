import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { once } from 'node:events';
import path from 'node:path';
import { createServer } from 'node:http';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { promisify } from 'node:util';
import { fileUnder } from './torrent.mjs';
import { detectMediaAttributes } from './media-attributes.mjs';

export const videoFile = /\.(mkv|mp4|m4v|mov|avi|m2ts|mts|ts|webm|mpg|mpeg|wmv|vob)$/i;
const runLocal = promisify(execFile);
let probeExecutable;
const formats = 'matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,avi,mpegts,mpeg,asf';
const entries = [
  'format=format_name,duration,bit_rate', 'format_tags=source,source_type',
  'stream=index,codec_type,codec_name,profile,width,height,field_order,avg_frame_rate,bit_rate,pix_fmt,color_transfer,channels,channel_layout',
  'stream_tags',
  'stream_disposition=attached_pic,forced'
].join(':');

export async function mediaToolReady() {
  if (probeExecutable) return true;
  const candidates = ['ffprobe'];
  if (process.platform === 'win32' && process.env.LOCALAPPDATA) {
    candidates.push(path.join(process.env.LOCALAPPDATA, 'Microsoft', 'WinGet', 'Links', 'ffprobe.exe'));
  }
  for (const candidate of candidates) {
    try {
      const { stdout } = await runLocal(candidate, ['-version'], { windowsHide: true, timeout: 5000 });
      if (stdout.startsWith('ffprobe version ')) {
        probeExecutable = candidate;
        return true;
      }
    } catch { /* Try the next installation location. */ }
  }
  return false;
}

export async function installMediaTool() {
  if (await mediaToolReady()) return;
  try {
    await runLocal('winget.exe', ['install', '--id', 'Gyan.FFmpeg', '--exact', '--source', 'winget',
      '--scope', 'user', '--disable-interactivity', '--accept-package-agreements', '--accept-source-agreements'],
    { windowsHide: true, timeout: 5 * 60 * 1000, maxBuffer: 1024 * 1024 });
  } catch {
    if (!await mediaToolReady()) throw Error('WinGet n’a pas pu installer FFmpeg. Utilisez le lien de téléchargement de FFmpeg.');
  }
  if (!await mediaToolReady()) throw Error('FFmpeg a été installé. Relancez Veldra Local pour le détecter.');
}

function rate(value) {
  const bits = Number(value);
  return Number.isFinite(bits) && bits > 0
    ? new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 2 }).format(bits / (bits >= 1e6 ? 1e6 : 1e3)) +
      (bits >= 1e6 ? ' Mb/s' : ' kb/s')
    : '';
}

function frameRate(value = '') {
  const [numerator, denominator] = value.split('/').map(Number);
  const frames = numerator / denominator;
  return Number.isFinite(frames) && frames > 0
    ? new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 3 }).format(frames) + ' i/s' : '';
}

function codec(name) {
  return { h264: 'H.264 / AVC', hevc: 'H.265 / HEVC', eac3: 'E-AC-3', ac3: 'AC-3', truehd: 'Dolby TrueHD',
    dts: 'DTS', aac: 'AAC', subrip: 'SRT', hdmv_pgs_subtitle: 'PGS' }[name] ?? name ?? 'codec non renseigné';
}

export function declaredSource(name) {
  const token = '(?:^|[. _-])';
  const end = '(?:$|[. _-])';
  if (new RegExp(token + '(?:UHD[. _-]*)?Blu[. _-]*ray' + end, 'i').test(name)) {
    const remux = new RegExp(token + 'remux' + end, 'i').test(name);
    return 'Blu-ray' + (remux ? ' Remux' : '');
  }
  const source = name.match(new RegExp(token + '(WEB[. _-]*(?:DL|RIP)|BDRIP|BRRIP|HDTV|DVDRIP)' + end, 'i'));
  return source?.[1].toUpperCase().replace(/^WEB[. _-]*DL$/, 'WEB-DL').replace(/^WEB[. _-]*RIP$/, 'WEBRip');
}

export function sourceHint(name) {
  const source = declaredSource(name);
  return source ?? (/(?:^|[. _-])WEB(?:$|[. _-])/i.test(name) ? 'WEB' : undefined);
}

export function technicalDescription(info, filename, releaseName) {
  const streams = Array.isArray(info?.streams) ? info.streams : [];
  const video = streams.filter(stream => stream.codec_type === 'video' && !stream.disposition?.attached_pic);
  if (!video.length) throw Error('Aucune piste vidéo détectée dans ce fichier.');
  const source = declaredSource(filename) ?? declaredSource(releaseName);
  const format = info.format ?? {};
  const lines = ['## Données techniques', 'Fichier analysé : ' + filename,
    'Source : ' + (source ? source + ' (indiquée dans le nom)' : 'à renseigner'),
    'Conteneur : ' + ({ mkv: 'Matroska (MKV)', mp4: 'MP4', m2ts: 'MPEG-TS (M2TS)' }[filename.split('.').at(-1).toLowerCase()]
      ?? format.format_name ?? 'non renseigné')];
  const duration = Number(format.duration);
  if (Number.isFinite(duration) && duration > 0) {
    const seconds = Math.round(duration);
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor(seconds / 60) % 60;
    lines.push('Durée : ' + [hours ? hours + ' h' : '', minutes ? minutes + ' min' : '',
      seconds % 60 + ' s'].filter(Boolean).join(' '));
  }
  lines.push('Débit global : ' + (rate(format.bit_rate) || 'non renseigné'));
  const details = parts => parts.filter(Boolean).join(' · ');
  let audio = 0;
  let subtitles = 0;
  for (const stream of streams) {
    const tags = Object.fromEntries(Object.entries(stream.tags ?? {}).map(([key, value]) => [key.toLowerCase(), value]));
    const taggedBitrate = tags.bps ?? Object.entries(tags).find(([key]) => key.startsWith('bps-'))?.[1];
    const bitrate = rate(stream.bit_rate) || rate(taggedBitrate);
    const language = tags.language && tags.language !== 'und' ? tags.language : 'langue non renseignée';
    if (video.includes(stream)) {
      lines.push('Vidéo : ' + details([codec(stream.codec_name), stream.profile,
        stream.width && stream.height ? stream.width + ' × ' + stream.height : '',
        frameRate(stream.avg_frame_rate), bitrate || 'débit vidéo non renseigné', stream.pix_fmt,
        { smpte2084: 'PQ', 'arib-std-b67': 'HLG' }[stream.color_transfer],
        tags.encoder ? 'encodeur déclaré : ' + tags.encoder : '']));
    } else if (stream.codec_type === 'audio') {
      lines.push('Audio ' + (++audio) + ' : ' + details([language, codec(stream.codec_name), stream.profile,
        stream.channel_layout || (stream.channels ? stream.channels + ' canaux' : ''),
        bitrate || 'débit non renseigné', tags.title]));
    } else if (stream.codec_type === 'subtitle') {
      lines.push('Sous-titres ' + (++subtitles) + ' : ' +
        details([language, codec(stream.codec_name), stream.disposition?.forced ? 'forcés' : '', tags.title]));
    }
  }
  if (!audio) lines.push('Audio : aucune piste détectée');
  if (!subtitles) lines.push('Sous-titres : aucune piste intégrée détectée');
  return lines.join('\n');
}

async function withSftpMedia(source, filename, size, operation) {
  const tokenPath = '/' + randomUUID();
  const server = createServer((request, response) => {
    if (request.url !== tokenPath || !['HEAD', 'GET'].includes(request.method)) {
      return response.writeHead(404).end();
    }
    const range = request.headers.range;
    const matches = range && /^bytes=(\d+)-(\d*)$/.exec(range);
    const start = matches ? Number(matches[1]) : 0;
    const end = matches?.[2] ? Math.min(Number(matches[2]) + 1, size) : size;
    if (range && (!matches || !Number.isSafeInteger(start) || start >= end)) {
      return response.writeHead(416, { 'Content-Range': 'bytes */' + size }).end();
    }
    const headers = { 'Accept-Ranges': 'bytes', 'Content-Length': end - start,
      'Content-Type': 'application/octet-stream' };
    if (matches) headers['Content-Range'] = 'bytes ' + start + '-' + (end - 1) + '/' + size;
    response.writeHead(matches ? 206 : 200, headers);
    if (request.method === 'HEAD') return response.end();
    pipeline(Readable.from(source.readMedia(filename, size, { start, end })), response).catch(() => {
      // FFprobe may close a range early when it has enough data or needs to seek.
    });
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  try { return await operation('http://127.0.0.1:' + server.address().port + tokenPath); }
  finally {
    server.close();
    server.closeAllConnections();
  }
}

export async function inspectMedia(lot, release, index) {
  const file = release.files[index];
  const name = file?.parts.at(-1) ?? release.name;
  if (!Number.isInteger(index) || !file || !videoFile.test(name)) throw Error('Choisissez un fichier vidéo de la release.');
  const filename = await fileUnder(lot.root, [release.name, ...file.parts], file.length, lot.source);
  if (!await mediaToolReady()) throw Error('FFmpeg (ffprobe) doit être installé sur ce PC Windows.');
  const probe = input => runLocal(probeExecutable, ['-v', 'error', '-protocol_whitelist', lot.source.remote ? 'http,tcp' : 'file',
    '-format_whitelist', formats, '-show_entries', entries, '-of', 'json', '-i', input],
  { windowsHide: true, timeout: 25000, maxBuffer: 1024 * 1024,
    env: { ...process.env, no_proxy: '127.0.0.1' } });
  let stdout;
  try {
    ({ stdout } = lot.source.remote ? await withSftpMedia(lot.source, filename, file.length, probe) : await probe(filename));
  } catch (error) {
    if (error.code === 'ENOENT') throw Error('FFmpeg (ffprobe) doit être installé sur ce PC Windows.');
    throw Error(error.killed ? 'L’analyse vidéo a dépassé le délai.' : 'ffprobe n’a pas pu analyser ce fichier.');
  }
  const info = JSON.parse(stdout);
  const description = technicalDescription(info, name, release.name);
  return { description, sourceTags: Object.entries(info.format?.tags ?? {}).filter(([key]) => /^(source|source_type)$/i.test(key)).map(([,value]) => String(value).slice(0,256)), audioTracks: info.streams.filter(stream => stream.codec_type === 'audio').map(stream => ({
    codec: stream.codec_name, channels: stream.channels, layout: stream.channel_layout
  })), detected: detectMediaAttributes(info, declaredSource(name) ?? declaredSource(release.name),
    [name, release.name]),
    sourceHint: sourceHint(name) ?? sourceHint(release.name) };
}
