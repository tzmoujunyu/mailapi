/* A software authenticator exercises the real browser adapter without personal credentials. */
const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');
const assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
const read = name => fs.readFileSync(path.join(__dirname,'../../../mailapi_shared/static',name),'utf8');
const pending = new Map();
let sequence = 0;
const lines = readline.createInterface({input:process.stdin});
lines.on('line', line => { const response=JSON.parse(line); const reply=pending.get(response.id); if(reply) {pending.delete(response.id); response.error?reply.reject(new Error(response.error)):reply.resolve(response.result);} });
function rpc(message) {
  return new Promise((resolve,reject) => {const id=++sequence;pending.set(id,{resolve,reject});process.stdout.write(JSON.stringify({id,...message})+'\n');});
}
async function run() {
  const dom = new JSDOM('<html data-account-security="enabled"></html>',{url:'http://localhost:8001/account',runScripts:'outside-only'});
  const w=dom.window;
  Object.defineProperty(w,'isSecureContext',{value:true});
  w.PublicKeyCredential=function(){};
  w.fetch=async (url,options={})=>{
    const result=await rpc({op:'request',url,method:options.method||'GET',body:options.body?JSON.parse(options.body):undefined});
    return {ok:result.status>=200&&result.status<300,status:result.status,json:async()=>result.body};
  };
  const encoded=buffer=>Buffer.from(buffer).toString('base64url');
  const decoded=value=>w.Uint8Array.from(Buffer.from(value,'base64url')).buffer;
  async function emulate(publicKey,register) {
    const options={publicKey:{challenge:encoded(publicKey.challenge)}};
    if(register) options.publicKey.user={id:encoded(publicKey.user.id)};
    const credential=await rpc({op:'authenticator',options,register});
    const response={};
    for(const [name,value] of Object.entries(credential.response)) if(value) response[name]=decoded(value);
    response.getTransports=()=>['internal'];
    return {...credential,rawId:decoded(credential.rawId),response,getClientExtensionResults:()=>({})};
  }
  Object.defineProperty(w.navigator,'credentials',{value:{create:({publicKey})=>emulate(publicKey,true),get:({publicKey})=>emulate(publicKey,false)}});
  w.eval(read('vendor/passkeys/passkeys.js'));
  w.eval(read('account-identity.js'));
  const api=w.SiteSecurity.api;
  await api('/api/auth/login',{username:'alice',password:'fixture-entry-1673'});
  const proof=await api('/api/auth/security/verify',{method:'password',value:'fixture-entry-1673',purpose:'security.manage'});
  const bound=await w.SiteSecurity.passkey({purpose:'register',name:'临时软件验证器',...proof});
  assert.equal(bound.user.security_limited,null);
  assert.equal(bound.recovery_codes.length,10);
  assert.equal((await api('/api/auth/security')).has_passkey,true);
  await api('/api/auth/logout',{});
  const attempt=await api('/api/auth/login/start',{username:'alice'});
  assert.equal(attempt.step,'passkey');
  const login=await w.SiteSecurity.passkey({flow_id:attempt.flow_id});
  assert.equal(login.user.username,'alice');
  assert.equal(login.user.security_limited,null);
  const reveal=await w.SiteSecurity.passkey({purpose:'bank.reveal'});
  assert.equal((await api('/api/auth/profile/bank-card',reveal)).bank_card_number,'');
  await assert.rejects(api('/api/auth/profile/bank-card',reveal));
  const management=await w.SiteSecurity.passkey({purpose:'security.manage'});
  await api('/api/auth/security/manage',{...management,action:'disable'});
  assert.equal((await api('/api/auth/security')).has_passkey,false);
  assert.equal(w.localStorage.length,0); assert.equal(w.sessionStorage.length,0);
  dom.window.close();
}
run().then(()=>{process.stdout.write(JSON.stringify({op:'done',ok:true})+'\n');lines.close();},error=>{process.stdout.write(JSON.stringify({op:'done',error:error.message})+'\n');lines.close();process.exitCode=1;});
