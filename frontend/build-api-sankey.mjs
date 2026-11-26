import {build} from 'esbuild';
import fs from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createHash} from 'node:crypto';

const here=path.dirname(fileURLToPath(import.meta.url));
const vendor=path.join(here,'../mailapi_shared/static/vendor');
const output=path.join(vendor,'sankey');
await fs.mkdir(output,{recursive:true});
await build({absWorkingDir:here,entryPoints:['api-sankey.js'],bundle:true,format:'iife',
  globalName:'MilvlgSankey',target:'es2022',minify:true,legalComments:'inline',
  footer:{js:'window.MilvlgSankey = MilvlgSankey;'},outfile:path.join(output,'sankey.js')});
const dependencies=[],licenses=[];
for(const name of ['d3-sankey','d3-array','d3-shape','d3-path','internmap']){
  const directory=path.join(here,'node_modules',name);
  const metadata=JSON.parse(await fs.readFile(path.join(directory,'package.json'),'utf8'));
  dependencies.push({name,version:metadata.version,license:metadata.license});
  licenses.push(`${name} ${metadata.version}\n${await fs.readFile(path.join(directory,'LICENSE'),'utf8')}`);
}
await fs.writeFile(path.join(output,'dependencies.json'),JSON.stringify(dependencies,null,2)+'\n');
await fs.writeFile(path.join(output,'LICENSES.txt'),licenses.join('\n\n'));
const manifestPath=path.join(vendor,'manifest.json');
const manifest=JSON.parse(await fs.readFile(manifestPath,'utf8')).filter(item=>item.package!=='d3-sankey');
const hashes={};
for(const name of ['sankey.js','dependencies.json','LICENSES.txt']){
  hashes[name]=createHash('sha256').update(await fs.readFile(path.join(output,name))).digest('hex');
}
manifest.push({package:'d3-sankey',version:'0.12.3',license:'BSD-3-Clause',source:'frontend/api-sankey.js',sha256:hashes});
await fs.writeFile(manifestPath,JSON.stringify(manifest,null,2)+'\n');
