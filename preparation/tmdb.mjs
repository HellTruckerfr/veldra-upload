import { movieGenres } from './media-attributes.mjs';

export function posterUrl(path) {
  return typeof path === 'string' && /^\/[a-z0-9_-]+\.jpg$/i.test(path)
    ? 'https://image.tmdb.org/t/p/w500' + path : undefined;
}

export async function seriesStatus({ apiKey, id, imdb }, fetcher = fetch) {
  if (typeof apiKey !== 'string' || !/^[a-f0-9]{32}$/i.test(apiKey)) return;
  async function get(path, params = {}) {
    const url = new URL('https://api.themoviedb.org/3/' + path);
    url.search = new URLSearchParams({ api_key: apiKey, ...params });
    const response = await fetcher(url, { signal: AbortSignal.timeout(8000), redirect: 'error' });
    return response.ok ? response.json() : undefined;
  }
  if (typeof imdb === 'string' && /^tt\d{7,18}$/.test(imdb)) {
    const found = await get('find/' + imdb, { external_source: 'imdb_id' });
    if (found?.tv_results?.length !== 1) return;
    id = found.tv_results[0].id;
  }
  if (!Number.isSafeInteger(id) || id < 1) return;
  const series = await get('tv/' + id, { language: 'en-US' });
  if (!series) return;
  if (series.status === 'Canceled') return 'Annulée';
  if (series.type === 'Miniseries') return 'Mini-série';
  if (series.status === 'Ended') return 'Terminée';
  if (series.status === 'Returning Series') return 'En cours';
}

export async function seasonPoster({ apiKey, id, season }, fetcher = fetch) {
  if (!/^[a-f0-9]{32}$/i.test(apiKey) || !Number.isSafeInteger(id) || id < 1 ||
      !Number.isInteger(season) || season < 1 || season > 999) return undefined;
  const url = new URL(`https://api.themoviedb.org/3/tv/${id}/season/${season}`);
  url.search = new URLSearchParams({ api_key: apiKey, language: 'fr-FR' });
  const response = await fetcher(url, { signal: AbortSignal.timeout(8000), redirect: 'error' });
  if (response.ok) {
    const { poster_path: path } = await response.json();
    return posterUrl(path) ? path : undefined;
  }
}

export async function lookupTmdb({ apiKey, title }, fetcher = fetch) {
  if (typeof apiKey !== 'string' || !/^[a-f0-9]{32}$/i.test(apiKey)) throw Error('Renseignez votre clé API TMDB v3.');
  if (typeof title !== 'string' || !title.trim() || title.length > 255) throw Error('Renseignez un titre de film ou de série.');
  const match = title.match(/^(.*?)\s*\((\d{4})\)\s*$/);
  const query = (match?.[1] ?? title).trim();
  if (!query) throw Error('Renseignez un titre de film ou de série.');
  const url = new URL('https://api.themoviedb.org/3/search/multi');
  url.search = new URLSearchParams({ api_key: apiKey, query, language: 'fr-FR', include_adult: 'false' });
  let response;
  try { response = await fetcher(url, { signal: AbortSignal.timeout(8000), redirect: 'error' }); }
  catch { throw Error('TMDB ne répond pas. Réessayez dans un instant.'); }
  if (response.status === 401) throw Error('TMDB a refusé la clé API.');
  if (response.status === 429) throw Error('La limite de requêtes TMDB est atteinte. Réessayez dans un instant.');
  if (!response.ok) throw Error('TMDB n’a pas pu traiter la recherche.');
  const { results } = await response.json();
  const matches = (Array.isArray(results) ? results : [])
    .filter(item => item && ['movie', 'tv'].includes(item.media_type) && Number.isSafeInteger(item.id) && item.id > 0)
    .map(item => ({ id: item.id, type: item.media_type, title: item.title ?? item.name,
      poster: posterUrl(item.poster_path) ? item.poster_path : undefined,
      genres: movieGenres('tmdb', item.genre_ids),
      year: (item.release_date ?? item.first_air_date ?? '').slice(0, 4),
      plot: typeof item.overview === 'string' ? item.overview : '' }))
    .filter(item => typeof item.title === 'string' && (!match || item.year === match[2]))
    .slice(0, 8);
  if (!matches.length) throw Error('Aucun film ou série trouvé sur TMDB. Vérifiez le titre et l’année.');
  return matches;
}

