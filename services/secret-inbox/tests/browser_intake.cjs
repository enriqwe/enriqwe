const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');
(async () => {
const pair=await webcrypto.subtle.generateKey({name:'RSA-OAEP',modulusLength:2048,publicExponent:new Uint8Array([1,0,1]),hash:'SHA-256'},true,['encrypt','decrypt']);
const der=Buffer.from(await webcrypto.subtle.exportKey('spki',pair.publicKey));
const text=' synthetic opaque café\r\n雪\n ';
let handler, gate;
const nodes={payload:{value:text,addEventListener:type=>assert.equal(type,'input')},csrf:{value:'synthetic-csrf'},submit:{},'public-key':{textContent:'-----BEGIN PUBLIC KEY-----\n'+der.toString('base64')+'\n-----END PUBLIC KEY-----'},status:{},'secret-form':{addEventListener:(_,fn)=>handler=fn}};
const requests=[], shown=[];
let release;
const pause=new Promise(resolve=>release=resolve);
const context={crypto:webcrypto,TextEncoder,Uint8Array,JSON,Error,RegExp,Promise,setTimeout:fn=>{fn();},atob:s=>Buffer.from(s,'base64').toString('binary'),btoa:s=>Buffer.from(s,'binary').toString('base64'),document:{getElementById:id=>nodes[id]},fetch:async(url,opts)=>{
requests.push({url,opts});
if(url.endsWith('/messages')) {
 const {chunks}=JSON.parse(opts.body); const parts=[];
 for(const chunk of chunks) parts.push(Buffer.from(await webcrypto.subtle.decrypt({name:'RSA-OAEP'},pair.privateKey,Buffer.from(chunk,'base64'))));
 assert.deepEqual(JSON.parse(Buffer.concat(parts).toString()),{text});
 return {ok:true,json:async()=>({id:'a'.repeat(32),status:'queued'})};
}
shown.push(nodes.status.textContent); await pause;
return {ok:true,json:async()=>({id:'a'.repeat(32),status:'stored'})};
}};
vm.runInNewContext(fs.readFileSync(process.argv[2],'utf8'),context);
const running=handler({preventDefault(){}});
while(!shown.length) await new Promise(resolve=>setTimeout(resolve,5));
assert.match(shown[0],/cola/i); assert.doesNotMatch(shown[0],/Guardado/);
release(); await running;
assert.match(nodes.status.textContent,/Guardado/);
assert.equal(nodes.payload.value,'');
assert(!JSON.stringify(requests).includes(text));
assert(!JSON.stringify(requests).includes('INBOX_'));
console.log(JSON.stringify({wire:'text',queuedBeforeStored:true,noSecretOrNameInRequests:true}));
})().catch(e=>{console.error(e);process.exit(1)});
