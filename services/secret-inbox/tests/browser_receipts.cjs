const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const {webcrypto}=require('node:crypto');
(async()=>{
 const pair=await webcrypto.subtle.generateKey({name:'RSA-OAEP',modulusLength:2048,publicExponent:new Uint8Array([1,0,1]),hash:'SHA-256'},true,['encrypt','decrypt']);
 const der=Buffer.from(await webcrypto.subtle.exportKey('spki',pair.publicKey));
 const id='b'.repeat(32), text='TOKEN=synthetic-only';
 const source=fs.readFileSync(process.argv[2],'utf8');
 const cases=['network','http','json','mismatched','unknown','timeout','rejected','conflict','expired','stored','enqueue-status'];
 const terminalModes=['stored','expired','rejected','conflict'];
 const scenarios=cases.map(mode=>({mode,edit:null})).concat(terminalModes.flatMap(mode=>['replacement','reverted'].map(edit=>({mode,edit}))));
 const failures=[];
 for(const {mode,edit} of scenarios){
  const edited=edit!==null;
  const newerText='synthetic unsent edit\n  untouched whitespace  ';
  let handler, inputHandler, polls=0;
  const requests=[];
  const nodes={payload:{value:text,addEventListener:(type,fn)=>{assert.equal(type,'input');inputHandler=fn;}},csrf:{value:'synthetic'},submit:{},'public-key':{textContent:'-----BEGIN PUBLIC KEY-----\n'+der.toString('base64')+'\n-----END PUBLIC KEY-----'},status:{},'secret-form':{addEventListener:(_,fn)=>handler=fn}};
  const context={crypto:webcrypto,TextEncoder,Uint8Array,JSON,Error,RegExp,Promise,setTimeout:fn=>fn(),atob:s=>Buffer.from(s,'base64').toString('binary'),btoa:s=>Buffer.from(s,'binary').toString('base64'),document:{getElementById:id=>nodes[id]},fetch:async(url,opts)=>{
   requests.push({url,opts});
   if(url.endsWith('/messages'))return {ok:true,json:async()=>({id,status:mode==='enqueue-status'?'unexpected':'queued'})};
   polls++;
   assert(nodes.payload.value===(edit==='replacement' && polls>1?newerText:text),mode+': input must survive enqueue/poll');
   assert(nodes.status.textContent.includes(id));
   if(edited && polls===1){
    nodes.payload.value=newerText; // User edits after enqueue while the earlier receipt is still pending.
    if(inputHandler) inputHandler({type:'input'});
    if(edit==='reverted'){
     nodes.payload.value=text; // A second user input event restores the submitted string.
     if(inputHandler) inputHandler({type:'input'});
    }
    return {ok:true,json:async()=>({id,status:'queued'})};
   }
   if(mode==='network')throw Error('synthetic');
   if(mode==='http')return {ok:false};
   if(mode==='json')return {ok:true,json:async()=>{throw Error('synthetic')}};
   return {ok:true,json:async()=>({id:mode==='mismatched'?'c'.repeat(32):id,status:mode==='timeout'?'queued':mode})};
  }};
  for(const storage of ['localStorage','sessionStorage','console']) Object.defineProperty(context,storage,{get(){throw Error('forbidden plaintext sink')}});
  vm.runInNewContext(source,context);
  await handler({preventDefault(){}});
  assert(nodes.status.textContent.includes(id),mode+': receipt ID must survive every post-enqueue outcome');
  const clearsInput=['stored','expired','rejected'].includes(mode);
  if(nodes.payload.value!==(edited?(edit==='reverted'?text:newerText):clearsInput?'':text)) failures.push(mode+'/'+edit+': input must survive conflict or pending receipt and all newer edits');
  if(edited){
   assert.equal(polls,2);
   if(!/edición actual no se ha enviado/i.test(nodes.status.textContent)) failures.push(mode+'/'+edit+': current edit must be reported as not sent');
  }
  assert.equal(nodes.submit.disabled,false);
  if(mode==='stored')assert.match(nodes.status.textContent,/Guardado verificado/);
  else assert.doesNotMatch(nodes.status.textContent,/Guardado verificado/);
  if(mode==='rejected')assert.match(nodes.status.textContent,/rechazado/i);
  if(mode==='conflict')assert.match(nodes.status.textContent,/conflicto/i);
  if(mode==='timeout')assert.equal(polls,450);
  assert(!JSON.stringify(requests).includes(text));
  assert(!JSON.stringify(requests).includes(newerText));
  assert.equal(requests.filter(request=>request.opts.method==='POST').length,1);
  assert(!JSON.stringify(requests).includes('TOKEN'));
 }
 assert.deepEqual(failures,[]);
 console.log(JSON.stringify({cases:scenarios.length,receiptRetained:true,inputRetainedUntilTerminal:true,noPlaintextSinks:true}));
})().catch(e=>{console.error(e);process.exit(1)});
