import { spawn } from 'node:child_process';
import { mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';

const directory = process.env.VELDRA_PROFILE_DIRECTORY ?? path.join(process.env.LOCALAPPDATA ?? '', 'VeldraLocal');
const seedboxFilename = 'seedbox.profile';
const protectScript = `
$ErrorActionPreference = 'Stop'
$null = [Reflection.Assembly]::Load('System.Security, Version=4.0.0.0, Culture=neutral, PublicKeyToken=b03f5f7f11d50a3a')
$bytes = [Convert]::FromBase64String([Console]::In.ReadToEnd())
$protected = [Security.Cryptography.ProtectedData]::Protect($bytes, $null, 'CurrentUser')
[Console]::Write([Convert]::ToBase64String($protected))
`;
const unprotectScript = `
$ErrorActionPreference = 'Stop'
$null = [Reflection.Assembly]::Load('System.Security, Version=4.0.0.0, Culture=neutral, PublicKeyToken=b03f5f7f11d50a3a')
$bytes = [Convert]::FromBase64String([Console]::In.ReadToEnd())
$unprotected = [Security.Cryptography.ProtectedData]::Unprotect($bytes, $null, 'CurrentUser')
[Console]::Write([Convert]::ToBase64String($unprotected))
`;

function transform(script, input) {
  return new Promise((resolve, reject) => {
    const powershell = process.env.SystemRoot
      ? path.join(process.env.SystemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
      : 'powershell.exe';
    const child = spawn(powershell, ['-NoProfile', '-NonInteractive', '-EncodedCommand',
      Buffer.from(script, 'utf16le').toString('base64')], { windowsHide: true });
    const chunks = [];
    const timer = setTimeout(() => child.kill(), 8000);
    child.stdout.on('data', chunk => chunks.push(chunk));
    child.stderr.resume();
    child.on('error', () => reject(Error('Protection du profil Windows indisponible.')));
    child.stdin.on('error', () => {});
    child.on('close', code => {
      clearTimeout(timer);
      if (code === 0) resolve(Buffer.concat(chunks).toString('ascii'));
      else reject(Error('Windows ne peut pas ouvrir ou protéger les paramètres enregistrés.'));
    });
    child.stdin.end(input, 'ascii');
  });
}

export async function readProfile(name = seedboxFilename) {
  const filename = path.join(directory, name);
  let ciphertext;
  try { ciphertext = await readFile(filename, 'ascii'); }
  catch (error) {
    if (error.code === 'ENOENT') return null;
    throw error;
  }
  const encoded = await transform(unprotectScript, ciphertext);
  return JSON.parse(Buffer.from(encoded, 'base64').toString('utf8'));
}

export async function saveProfile(profile, name = seedboxFilename) {
  const filename = path.join(directory, name);
  if (!process.env.LOCALAPPDATA) throw Error('Le dossier de votre profil Windows est introuvable.');
  const encoded = Buffer.from(JSON.stringify(profile), 'utf8').toString('base64');
  const ciphertext = await transform(protectScript, encoded);
  await mkdir(directory, { recursive: true });
  const temporary = filename + '.' + process.pid + '.tmp';
  try {
    await writeFile(temporary, ciphertext, 'ascii');
    await rename(temporary, filename);
  } finally { await rm(temporary, { force: true }); }
}

export async function forgetProfile(name = seedboxFilename) {
  await rm(path.join(directory, name), { force: true });
}
