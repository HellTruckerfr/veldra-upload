import assert from 'node:assert/strict';
import { connectClient } from '../preparation/clients.mjs';

const bytes = Buffer.from('Métadonnées fictives');
const folder = '/home/demo/Films';
let duplicate = false;
globalThis.fetch = async (url, request) => {
  assert.equal(request.redirect, 'manual');
  if (url.endsWith('/rutorrent/')) {
    assert.equal(request.method, 'GET');
    return new Response('<title></title><script src="./js/webui.js"></script><script src="./js/rtorrent.js"></script>');
  }
  if (url.endsWith('/rutorrent/php/addtorrent.php')) {
    assert.equal(request.body.get('dir_edit'), folder);
    assert.equal(request.body.get('torrents_start_stopped'), '1');
    assert.equal(request.body.has('not_add_path'), false);
    assert.deepEqual(Buffer.from(await request.body.get('torrent_file').arrayBuffer()), bytes);
    return duplicate
      ? new Response(null, {status: 302, headers: {Location: 'addtorrent.php?result%5B%5D=Duplicate'}})
      : Response.json({results: [{status: 'Success'}]});
  }
  if (url.endsWith('/rpc')) {
    assert.match(request.headers.Authorization, /^Basic /);
    if (!request.headers['X-Transmission-Session-Id']) {
      return new Response(null, { status: 409, headers: { 'X-Transmission-Session-Id': 'test' } });
    }
    const body = JSON.parse(request.body);
    if (body.method === 'session_get') return Response.json({ jsonrpc: '2.0', result: {} });
    assert.equal(body.method, 'torrent_add');
    assert.deepEqual(body.params, { metainfo: bytes.toString('base64'), download_dir: folder, paused: true });
    return Response.json({ jsonrpc: '2.0', result: { torrent_added: { id: 1 } } });
  }
  if (url.endsWith('/auth/login')) {
    assert.equal(request.body.get('username'), 'demo');
    return new Response('Ok.', { headers: { 'Set-Cookie': 'SID=fake; HttpOnly' } });
  }
  assert.equal(request.headers.Cookie, 'SID=fake');
  if (url.endsWith('/torrents/info')) return Response.json(duplicate ? [{ hash: 'fixture' }] : []);
  assert.ok(url.endsWith('/torrents/add'));
  assert.equal(request.body.get('savepath'), folder);
  assert.equal(request.body.get('stopped'), 'true');
  assert.equal(request.body.get('autoTMM'), 'false');
  assert.deepEqual(Buffer.from(await request.body.get('torrents').arrayBuffer()), bytes);
  return new Response('Ok.');
};

const credentials = { username: 'demo', password: 'fictif' };
const transmission = await connectClient({ ...credentials, type: 'transmission', address: 'https://test.invalid/transmission/rpc' });
assert.deepEqual(await transmission(bytes, folder), { duplicate: false });
const qbittorrent = await connectClient({ ...credentials, type: 'qbittorrent', address: 'https://test.invalid/qbit/' });
assert.deepEqual(await qbittorrent(bytes, folder, 'fixture'), { duplicate: false });
const rutorrent = await connectClient({ ...credentials, type: 'rutorrent', address: 'https://test.invalid/rutorrent/' });
assert.deepEqual(await rutorrent(bytes, folder), { verification: 'unavailable' });
assert.equal(typeof await connectClient({ ...credentials, type: 'qbittorrent', address: 'http://127.0.0.1:8080' }), 'function');
duplicate = true;
assert.deepEqual(await qbittorrent(bytes, folder, 'fixture'), { duplicate: true });
assert.deepEqual(await rutorrent(bytes, folder), { duplicate: true });
await assert.rejects(connectClient({ ...credentials, type: 'qbittorrent', address: 'http://test.invalid' }), /HTTPS/);
console.log('OK · Transmission et qBittorrent simulés, ajout à l’arrêt et détection du doublon');
