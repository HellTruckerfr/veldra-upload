import { scan } from './lot.mjs';
import { inspectMedia } from './media-info.mjs';
import { localSource } from './folders.mjs';
import { connectSftp } from './seedbox.mjs';
let input = '';
for await (const chunk of process.stdin) {
  input += chunk;
  if (input.length > 65536) process.exit(1);
}
let source = localSource;
try {
  const { file, sftp } = JSON.parse(input);
  if (sftp) source = await connectSftp(sftp);
  const lot = await scan(file, source, undefined, undefined, true);
  const release = lot.releases.find(item => item.name === source.path.basename(file));
  if (!release) throw Error();
  const report = await inspectMedia(lot, release, 0);
  console.log(JSON.stringify({ description: report.description, detected: report.detected, audioTracks: report.audioTracks, sourceTags: report.sourceTags }));
} catch {
  console.log(JSON.stringify({ error: 'Analyse impossible. Vérifiez la connexion, le fichier et la disponibilité de FFmpeg.' }));
} finally {
  if (source.remote) source.close();
}
