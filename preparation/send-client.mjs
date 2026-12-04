import { connectClient } from './clients.mjs';
import { createHash } from 'node:crypto';

// The caller supplies a single validated torrent over stdin, never as arguments.
let input = '';
for await (const chunk of process.stdin) {
  input += chunk;
  if (input.length > 4 * 1024 * 1024) { process.stdout.write(JSON.stringify({error:'Requête trop grande.'})); process.exit(1); }
}
try {
  const data = JSON.parse(input);
  const bytes = Buffer.from(data.torrent, 'base64');
  if (!/^[a-f0-9]{40}$/i.test(data.hash) || bytes.length > 2 * 1024 * 1024 || !bytes.length ||
      createHash('sha256').update(bytes).digest('hex') !== data.digest ||
      typeof data.folder !== 'string' || !(/^(\/|[A-Za-z]:[\\/]|\\\\)/.test(data.folder)) || /[\x00-\x1f]/.test(data.folder)) {
    throw Error('Dossier ou torrent invalide.');
  }
  const add = await connectClient(data.profile);
  const result = await add(bytes, data.folder, data.hash);
  process.stdout.write(JSON.stringify(result));
} catch (error) {
  const known = /^(?:Dossier ou torrent invalide\.|Saisissez l’adresse complète du client\.|Utilisez HTTPS, ou HTTP pour un client sur ce PC, sans identifiants dans l’adresse\.|Client inaccessible\. Vérifiez son adresse et sa connexion\.|Le client a refusé la connexion\.|Nom d’utilisateur ruTorrent invalide\.|L’adresse ruTorrent ne renvoie pas son interface \(HTTP [1-5]\d\d\)\.|Le serveur répond, mais la page reçue ne correspond pas à l’interface ruTorrent\.|ruTorrent ne peut pas utiliser ce dossier\.)$/;
  const message = error instanceof Error && known.test(error.message) ? error.message
    : 'Ajout non confirmé. Vérifiez la liste du client avant de réessayer.';
  process.stdout.write(JSON.stringify({error: message}));
  process.exitCode = 1;
}
