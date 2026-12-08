import {build} from 'esbuild';
import fs from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createHash} from 'node:crypto';

const here = path.dirname(fileURLToPath(import.meta.url));
const output = path.join(here, '../mailapi_shared/static/vendor/passkeys');
await fs.mkdir(output, {recursive:true});
await build({absWorkingDir:here, entryPoints:['passkey-browser.js'], bundle:true,
  format:'iife', globalName:'SimpleWebAuthnBrowser', target:'es2020', minify:true,
  legalComments:'inline', outfile:path.join(output,'passkeys.js')});
const source = path.join(here,'node_modules/@simplewebauthn/browser');
const metadata = JSON.parse(await fs.readFile(path.join(source,'package.json'),'utf8'));
await fs.copyFile(path.join(source,'LICENSE.md'),path.join(output,'LICENSE.md'));
const manifestPath = path.join(output,'../manifest.json');
const manifest = JSON.parse(await fs.readFile(manifestPath,'utf8')).filter(item => item.package !== metadata.name);
const sha256 = {};
for (const name of ['passkeys.js','LICENSE.md']) sha256[name] = createHash('sha256').update(await fs.readFile(path.join(output,name))).digest('hex');
manifest.push({package:metadata.name, version:metadata.version, license:metadata.license,
  source:'frontend/passkey-browser.js',sha256});
await fs.writeFile(manifestPath,JSON.stringify(manifest,null,2)+'\n');
