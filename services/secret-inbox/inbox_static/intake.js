'use strict';
const publicKeyPem = document.getElementById('public-key').textContent;
const status = document.getElementById('status');
function show(message, kind) { status.textContent = message; status.className = 'status ' + kind; }
function toDer(pem) { return Uint8Array.from(atob(pem.replace(/-----(BEGIN|END) PUBLIC KEY-----/g, '').replace(/\s/g, '')), c => c.charCodeAt(0)); }
function toB64(bytes) { let value = ''; for (const byte of bytes) value += String.fromCharCode(byte); return btoa(value); }
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const payload = document.getElementById('payload');
const mode = document.getElementById('delivery-mode');
const origin = document.getElementById('login-origin');
const identifier = document.getElementById('login-identifier');
const password = document.getElementById('login-password');
let inputRevision = 0;
for (const field of [payload, mode, origin, identifier, password]) {
  if (field) field.addEventListener('input', () => { inputRevision++; });
}
if (mode) mode.addEventListener('change', () => {
  inputRevision++;
  document.getElementById('login-fields').hidden = mode.value !== 'login';
  document.getElementById('secret-fields').hidden = mode.value === 'login';
});
document.getElementById('secret-form').addEventListener('submit', async event => {
  event.preventDefault();
  const isLogin = mode && mode.value === 'login';
  let text = payload.value; // Never trim/normalize the submitted text.
  if (isLogin) {
    const valid = value => value && !value.includes('\0') && new TextEncoder().encode(value).length <= 4096;
    if (origin.value !== 'https://enriqwe.es' || !valid(identifier.value) || identifier.value !== identifier.value.trim() || !valid(password.value)) {
      show('Login no válido: usa el origen exacto https://enriqwe.es, usuario sin espacios exteriores y contraseña no vacía (máximo 4096 bytes por campo).', 'error');
      return;
    }
    text = JSON.stringify({version:1, kind:'login', origin:origin.value, identifier_type:'username', identifier:identifier.value, password:password.value});
  }
  let loginDestination = isLogin;
  if (!isLogin) {
    try { loginDestination = JSON.parse(text).kind === 'login'; } catch (_) { /* Legacy non-JSON text. */ }
  }
  const submittedRevision = inputRevision;
  if (!text || text.includes('\0')) { show('Introduce un texto válido.', 'error'); return; }
  function showTerminal(message, kind, preserveInput = false) {
    const field = document.getElementById('payload');
    const hasUnsentEdit = inputRevision !== submittedRevision;
    if (!hasUnsentEdit && !preserveInput) {
      if (isLogin) { identifier.value = ''; password.value = ''; }
      else field.value = '';
    }
    show(message + (hasUnsentEdit ? ' La edición actual no se ha enviado; se conserva en el campo.' : ''), kind);
  }
  const button = document.getElementById('submit'); button.disabled = true;
  let receiptId = null;
  try {
    const plaintext = new TextEncoder().encode(JSON.stringify({text}));
    if (plaintext.length > 48640) { show('Texto demasiado largo.', 'error'); return; }
    const key = await crypto.subtle.importKey('spki', toDer(publicKeyPem), {name:'RSA-OAEP', hash:'SHA-256'}, false, ['encrypt']);
    const chunks = [];
    for (let i = 0; i < plaintext.length; i += 190) chunks.push(toB64(new Uint8Array(await crypto.subtle.encrypt({name:'RSA-OAEP'}, key, plaintext.slice(i, i + 190)))));
    const response = await fetch('/api/secret-inbox/messages', {method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json','X-CSRF-Token':document.getElementById('csrf').value}, body:JSON.stringify({chunks})});
    if (!response.ok) throw new Error();
    const receipt = await response.json();
    if (!/^[0-9a-f]{32}$/.test(receipt.id)) throw new Error();
    receiptId = receipt.id; // Preserve this even if any subsequent validation fails.
    if (receipt.status !== 'queued') throw new Error();
    show('En cola; guardado aún no confirmado. ID: ' + receipt.id, 'pending');
    // Bounded polling. Only authenticated receiver acknowledgement means stored.
    for (let attempt = 0; attempt < 450; attempt++) {
      await sleep(2000);
      const check = await fetch('/api/secret-inbox/status/' + receipt.id, {credentials:'same-origin', cache:'no-store'});
      if (!check.ok) throw new Error();
      const state = await check.json();
      if (state.id !== receipt.id) throw new Error();
      if (state.status === 'stored') {
        const destination = loginDestination ? 'native browser login (browser_vault), no secretos/variables' : 'secretos/variables del vault local';
        showTerminal('Guardado verificado en ' + destination + '. ID: ' + receipt.id + (loginDestination ? '.' : '. Si era texto sin etiqueta: INBOX_' + receipt.id.toUpperCase() + '.') + ' No confirma activación en procesos ya abiertos.', 'ok');
        return;
      }
      if (['expired', 'rejected', 'conflict'].includes(state.status)) {
        const messages = {expired:'Caducado sin confirmación de guardado.', rejected:'Rechazado por el receptor; no se ha guardado.', conflict:'Conflicto; esta entrega no se ha guardado.'};
        showTerminal(messages[state.status] + ' ID: ' + receipt.id, 'error', state.status === 'conflict');
        return;
      }
      if (state.status !== 'queued') throw new Error();
    }
    show('Sin confirmación de guardado; consulta el estado con el ID: ' + receipt.id, 'pending');
  } catch (_) {
    show(receiptId ? 'Enviado; no se ha podido confirmar el guardado. No asumas que falló. ID: ' + receiptId : 'No se ha podido confirmar la puesta en cola. No asumas que se guardó.', 'error');
  } finally { button.disabled = false; }
});
