const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const {webcrypto}=require('node:crypto');
(async()=>{
 const pair=await webcrypto.subtle.generateKey({name:'RSA-OAEP',modulusLength:2048,publicExponent:new Uint8Array([1,0,1]),hash:'SHA-256'},true,['encrypt','decrypt']);
 const der=Buffer.from(await webcrypto.subtle.exportKey('spki',pair.publicKey));
 const source=fs.readFileSync(process.argv[2],'utf8');
 const template=fs.readFileSync(require('node:path').join(require('node:path').dirname(process.argv[2]),'../templates/secret_inbox.html'),'utf8');
 for(const field of ['delivery-mode','login-origin','login-identifier','login-password']) assert(template.includes('id="'+field+'"'), 'missing structured login field '+field);
 let cases=0;
 for(const outcome of ['stored','rejected','conflict','http','legacy-stored']){
  const legacy=outcome==='legacy-stored';
  for(const origin of (legacy ? ['https://enriqwe.es'] : ['https://enriqwe.es','https://enriqwe.es/login','https://user@enriqwe.es','https://enriqwe.es:443','https://www.enriqwe.es'])){
   let handler; const requests=[]; const id='d'.repeat(32);
   const node=value=>({value,addEventListener(){}});
   const nodes={payload:node('legacy text must not be sent'), 'delivery-mode':node('login'), 'login-origin':node(origin), 'login-identifier':node('synthetic-user'), 'login-password':node(' SYNTHETIC-only-雪\t '), 'login-fields':{}, 'secret-fields':{},csrf:node('synthetic'),submit:{},status:{},'public-key':{textContent:'-----BEGIN PUBLIC KEY-----\n'+der.toString('base64')+'\n-----END PUBLIC KEY-----'},'secret-form':{addEventListener:(_,fn)=>handler=fn}};
   if(legacy){nodes['delivery-mode'].value='secret';nodes.payload.value=JSON.stringify({version:1,kind:'login',origin,identifier_type:'username',identifier:'synthetic-user',password:' SYNTHETIC-only-雪\t '});}
   const context={crypto:webcrypto,TextEncoder,Uint8Array,JSON,Error,RegExp,Promise,setTimeout:fn=>fn(),atob:s=>Buffer.from(s,'base64').toString('binary'),btoa:s=>Buffer.from(s,'binary').toString('base64'),document:{getElementById:id=>nodes[id]},fetch:async(url,opts)=>{
    requests.push({url,opts});
    if(url.endsWith('/messages')){
     const parts=[]; for(const chunk of JSON.parse(opts.body).chunks) parts.push(Buffer.from(await webcrypto.subtle.decrypt({name:'RSA-OAEP'},pair.privateKey,Buffer.from(chunk,'base64'))));
     assert.deepEqual(JSON.parse(JSON.parse(Buffer.concat(parts).toString()).text),{version:1,kind:'login',origin,identifier_type:'username',identifier:'synthetic-user',password:' SYNTHETIC-only-雪\t '});
     return {ok:outcome!=='http',json:async()=>({id,status:'queued'})};
    }
    return {ok:true,json:async()=>({id,status:legacy?'stored':outcome})};
   }};
   for(const sink of ['console','localStorage','sessionStorage']) Object.defineProperty(context,sink,{get(){throw Error('plaintext sink forbidden')}});
   vm.runInNewContext(source,context); await handler({preventDefault(){}});
   if(origin!=='https://enriqwe.es') assert.equal(requests.length,0,'nonliteral origin submitted');
   else {
    assert(!JSON.stringify(requests).includes('synthetic-user')); assert(!JSON.stringify(requests).includes('SYNTHETIC-only'));
    if(outcome==='stored'||legacy){assert.match(nodes.status.textContent,/native browser login/);assert.doesNotMatch(nodes.status.textContent,/INBOX_/);assert.equal(legacy?nodes.payload.value:nodes['login-password'].value,'');}
    else assert.doesNotMatch(nodes.status.textContent,/Guardado verificado/);
   }
   cases++;
  }
 }
 console.log(JSON.stringify({cases,noPlaintext:true}));
})().catch(e=>{console.error(e);process.exit(1)});
