import { movieGenres } from './media-attributes.mjs';

export async function lookupOmdb({ apiKey, imdb, title }, fetcher = fetch) {
  if (typeof apiKey !== 'string' || !/^[a-z0-9]{1,128}$/i.test(apiKey)) throw Error('Renseignez votre clé OMDb.');
  const url = new URL('https://www.omdbapi.com/');
  url.searchParams.set('apikey', apiKey);
  url.searchParams.set('plot', 'full');
  if (typeof imdb === 'string' && imdb) {
    if (!/^tt\d{7,18}$/.test(imdb)) throw Error('Saisissez un identifiant IMDb du type tt1234567.');
    url.searchParams.set('i', imdb);
  } else {
    if (typeof title !== 'string' || !title.trim() || title.length > 255) throw Error('Renseignez un titre de film ou de série.');
    const match = title.match(/^(.*?)\s*\((\d{4})\)\s*$/);
    url.searchParams.set('t', (match?.[1] ?? title).trim());
    if (match) url.searchParams.set('y', match[2]);
  }
  let response;
  let result;
  try {
    response = await fetcher(url, { signal: AbortSignal.timeout(8000), redirect: 'error' });
    result = await response.json();
  } catch {
    throw Error('OMDb ne répond pas. Vérifiez la connexion puis réessayez.');
  }
  if (response.status === 429 || /request limit/i.test(result?.Error ?? '')) {
    throw Error('La limite de requêtes OMDb est atteinte.');
  }
  if (response.status === 401 || /invalid api key/i.test(result?.Error ?? '')) {
    throw Error('OMDb a refusé la clé API. Vérifiez sa saisie et son activation.');
  }
  if (!response.ok || result.Response !== 'True' || !/^tt\d{7,18}$/.test(result.imdbID) ||
      typeof result.Title !== 'string' || (imdb && imdb !== result.imdbID)) {
    throw Error('Aucun résultat OMDb. Essayez avec le titre original ou un identifiant IMDb (tt…).');
  }
  return { imdb: result.imdbID, title: result.Title, year: result.Year, type: result.Type,
    genres: movieGenres('omdb', result.Genre),
    plot: typeof result.Plot === 'string' && !/^N\/A$/i.test(result.Plot.trim()) ? result.Plot.trim() : '' };
}

