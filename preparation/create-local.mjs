import { basename, dirname } from 'node:path';
import { scan } from './lot.mjs';
import { createTorrent, validateAnnounce } from './torrent.mjs';
import { outputFolder, saveTorrent } from './save-torrent.mjs';

let input = '';
for await (const chunk of process.stdin) {
  input += chunk;
  if (input.length > 1024 * 1024) process.exit(1);
}
let created = 0;
try {
  const { files, destination, announce, pack } = JSON.parse(input);
  validateAnnounce(announce);
  const target = await outputFolder(destination);
  for (const file of files) {
    const lot = await scan(file, undefined, undefined, undefined, !pack, Boolean(pack));
    const release = lot.releases.find(item => item.name === basename(file));
    if (!release?.size) throw new Error();
    const bytes = await createTorrent(dirname(file), release, announce);
    if (bytes.length > 2097152) throw new Error();
    await saveTorrent(target, release.name, bytes);
    created++;
  }
  console.log(JSON.stringify({ created, message: created + ' torrent(s) créé(s). Le dossier est prêt à analyser.' }));
} catch {
  console.log(JSON.stringify({ created, message: 'Création interrompue. Torrents enregistrés : ' + created + '.' }));
}
