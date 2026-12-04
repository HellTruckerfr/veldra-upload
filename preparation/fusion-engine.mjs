import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

export async function invokeEngine(data) {
  const frozen = fileURLToPath(new URL('./runtime/Veldra-Upload-Engine.exe', import.meta.url));
  const source = fileURLToPath(new URL('../veldra_upload.py', import.meta.url));
  const bundled = process.platform === 'win32' && existsSync(frozen);
  const command = bundled ? frozen : (process.env.VELDRA_FUSION_PYTHON || (process.platform === 'win32' ? 'python' : 'python3'));
  const args = bundled ? ['--fusion-bridge'] : [source, '--fusion-bridge'];
  const payload = JSON.stringify(data);
  if (Buffer.byteLength(payload) > 8 * 1024 * 1024) throw Error('Demande trop volumineuse.');
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'] });
    let output = '';
    const timer = setTimeout(() => { child.kill(); reject(Error('Réponse du moteur inconnue : vérifiez les publications sur Veldra avant de réessayer.')); }, 480000);
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', chunk => { output += chunk; if (output.length > 2 * 1024 * 1024) child.kill(); });
    child.stdin.on('error', () => {});
    child.on('error', () => { clearTimeout(timer); reject(Error('Le moteur Veldra est indisponible.')); });
    child.on('close', code => {
      clearTimeout(timer);
      try {
        if (code !== 0 || output.length > 2 * 1024 * 1024) throw Error();
        const value = JSON.parse(output);
        if (typeof value.ok !== 'boolean') throw Error();
        resolve(value);
      } catch { reject(Error('Réponse du moteur inconnue : vérifiez le site avant de réessayer.')); }
    });
    child.stdin.end(payload, 'utf8');
  });
}
