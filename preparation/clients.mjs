import { setTimeout as delay } from 'node:timers/promises';

export async function connectClient({ type, address, username, password }) {
  let url;
  try { url = new URL(address); } catch { throw Error('Saisissez l’adresse complète du client.'); }
  const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
  if ((url.protocol !== 'https:' && !(loopback && url.protocol === 'http:')) ||
      url.username || url.password || url.search || url.hash) {
    throw Error('Utilisez HTTPS, ou HTTP pour un client sur ce PC, sans identifiants dans l’adresse.');
  }
  const base = url.href.replace(/\/+$/, '');
  async function send(target, headers, body, method = 'POST') {
    let response;
    try {
      response = await fetch(target, { method, headers, body, redirect: 'manual',
        signal: AbortSignal.timeout(20000) });
    } catch { throw Error('Client inaccessible. Vérifiez son adresse et sa connexion.'); }
    if ([401, 403].includes(response.status)) throw Error('Le client a refusé la connexion.');
    return response;
  }
  if (type === 'rutorrent') {
    if (username.includes(':')) throw Error('Nom d’utilisateur ruTorrent invalide.');
    const headers = {
      Origin: url.origin, Referer: base + '/'
    };
    if (username) headers.Authorization = 'Basic ' + Buffer.from(username + ':' + password).toString('base64');
    const page = await send(base + '/', headers, undefined, 'GET');
    if (!page.ok) {
      throw Error('L’adresse ruTorrent ne renvoie pas son interface (HTTP ' + page.status + ').');
    }
    const html = await page.text();
    const namedPage = /<title[^>]*>[^<]*\brutorrent\b/i.test(html);
    const legacyPage = /\bjs\/rtorrent\.js\b/i.test(html) && /\bjs\/webui\.js\b/i.test(html);
    if (!namedPage && !legacyPage) {
      throw Error('Le serveur répond, mais la page reçue ne correspond pas à l’interface ruTorrent.');
    }
    async function rpc(mode, hash) {
      const body = 'mode=' + mode + (hash ? '&hash=' + hash : '');
      const response = await send(base + '/plugins/httprpc/action.php',
        { ...headers, 'Content-Type': 'application/x-www-form-urlencoded' }, body);
      const result = response.ok ? await response.json().catch(() => null) : null;
      if (!result || result.error) throw Error('Commande ruTorrent non confirmée.');
      return result;
    }

    async function torrentState(hash) {
      const { t } = await rpc('list');
      if (!t || typeof t !== 'object') throw Error('État ruTorrent indisponible.');
      return t[hash] ?? t[hash.toLowerCase()];
    }

    return async (bytes, folder, hash) => {
      const targetHash = /^[a-f0-9]{40}$/i.test(hash) ? hash.toUpperCase() : null;
      const previous = targetHash ? await torrentState(targetHash).catch(() => null) : null;
      if (previous) return { duplicate: true };
      const form = new FormData();
      form.set('torrent_file', new Blob([bytes]), 'release.torrent');
      form.set('dir_edit', folder);
      form.set('torrents_start_stopped', '1');
      form.set('json', '1');
      form.set('json_results', '1');
      const response = await send(base + '/php/addtorrent.php', headers, form);
      const reply = response.ok ? await response.json().catch(() => null) : null;
      let status = reply?.results?.[0]?.status ?? reply?.result;
      if (response.status === 302 || response.status === 303) {
        const redirect = response.headers.get('location');
        if (redirect) {
          const target = new URL(redirect, base + '/php/addtorrent.php');
          if (target.origin === url.origin && target.pathname === url.pathname.replace(/\/+$/, '') + '/php/addtorrent.php') {
            status = target.searchParams.get('result[]') ?? target.searchParams.get('result');
          }
        }
      }
      if (status === 'Duplicate') return { duplicate: true };
      if (status === 'FailedDirectory') throw Error('ruTorrent ne peut pas utiliser ce dossier.');
      if (status !== 'Success') throw Error('Ajout non confirmé. Vérifiez la liste ruTorrent avant de réessayer.');
      if (!targetHash || previous === null) return { verification: 'unavailable' };
      try {
        let state = await torrentState(targetHash);
        for (let attempt = 0; !state && attempt < 5; attempt++) {
          await delay(1000);
          state = await torrentState(targetHash);
        }
        if (!Array.isArray(state)) return { verification: 'unavailable' };
        await rpc('recheck', targetHash);
        const deadline = Date.now() + 10 * 60_000;
        do {
          await delay(2000);
          state = await torrentState(targetHash);
          if (!Array.isArray(state)) return { verification: 'unavailable' };
          // The httprpc list omits the hash from each row.
          const [, checking, checked, running, , , completed, total] = state;
          if (String(checking) !== '0' || String(checked) !== '1') continue;
          if (!(/^\d+$/.test(String(total)) && Number(total) > 0 && String(completed) === String(total))) {
            return { verification: 'incomplete' };
          }
          if (String(running) !== '1') await rpc('start', targetHash);
          return { verification: 'started' };
        } while (Date.now() < deadline);
        return { verification: 'timeout' };
      } catch {
        return { verification: 'unavailable' };
      }
    };
  }
  if (type === 'transmission') {
    if (!url.pathname.endsWith('/rpc')) throw Error('Indiquez l’adresse RPC Transmission, terminée par /rpc.');
    if (username.includes(':')) throw Error('Nom d’utilisateur Transmission invalide.');
    const headers = { 'Content-Type': 'application/json' };
    if (username) headers.Authorization = 'Basic ' + Buffer.from(username + ':' + password).toString('base64');
    let modern = true;
    async function rpc(method, args = {}, probe = false) {
      const body = JSON.stringify(modern
        ? { jsonrpc: '2.0', id: 1, method: method.replaceAll('-', '_'), params: args }
        : { method, arguments: args });
      let response = await send(base, headers, body);
      if (response.status === 409 && response.headers.has('x-transmission-session-id')) {
        headers['X-Transmission-Session-Id'] = response.headers.get('x-transmission-session-id');
        await response.body?.cancel();
        response = await send(base, headers, body);
      }
      const reply = response.ok ? await response.json().catch(() => null) : null;
      if (modern && reply?.jsonrpc === '2.0' && reply.result) return reply.result;
      if (!modern && reply?.result === 'success') return reply.arguments;
      if (probe) return null;
      throw Error('Transmission a refusé la demande. Vérifiez l’adresse RPC.');
    }
    if (!await rpc('session-get', {}, true)) {
      modern = false;
      await rpc('session-get');
    }
    return async (bytes, folder) => {
      const result = await rpc('torrent-add', { metainfo: bytes.toString('base64'),
        [modern ? 'download_dir' : 'download-dir']: folder, paused: true });
      if (result?.['torrent-duplicate'] || result?.torrent_duplicate) return { duplicate: true };
      if (!result?.['torrent-added'] && !result?.torrent_added) throw Error('Transmission n’a pas confirmé l’ajout.');
      return { duplicate: false };
    };
  }
  if (type !== 'qbittorrent') throw Error('Client BitTorrent inconnu.');
  const headers = { Origin: url.origin, Referer: base + '/' };
  const login = await send(base + '/api/v2/auth/login', headers, new URLSearchParams({ username, password }));
  const cookie = login.headers.getSetCookie().map(value => value.split(';')[0]).find(value => value.startsWith('SID='));
  if (!login.ok || !cookie || (await login.text()).trim() !== 'Ok.') throw Error('Connexion qBittorrent refusée.');
  headers.Cookie = cookie;
  return async (bytes, folder, hash) => {
    const info = await send(base + '/api/v2/torrents/info', headers, new URLSearchParams({ hashes: hash }));
    const existing = info.ok ? await info.json().catch(() => null) : null;
    if (!Array.isArray(existing)) throw Error('Impossible de vérifier les doublons dans qBittorrent.');
    if (existing.some(torrent => torrent.hash === hash)) return { duplicate: true };
    const form = new FormData();
    form.set('torrents', new Blob([bytes]), 'release.torrent');
    form.set('savepath', folder);
    form.set('autoTMM', 'false');
    form.set('contentLayout', 'Original');
    form.set('stopped', 'true');
    form.set('paused', 'true');
    const reply = await send(base + '/api/v2/torrents/add', headers, form);
    if (!reply.ok || (await reply.text()).trim() !== 'Ok.') throw Error('qBittorrent a refusé le torrent.');
    return { duplicate: false };
  };
}

