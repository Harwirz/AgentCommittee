// An IndexedDB CryptoKey is local to this origin (including the port).
// Only the public point goes to the server. Short sessions live in this tab.
const bytes = data => Array.from(new Uint8Array(data),n=>n.toString(16).padStart(2,'0')).join('');
let session=null, validUntil=0, renewing=null, remembered=false;
const storage='agent-committee-keys';
const item='leader';
const revokeChannel = typeof BroadcastChannel==='function' ? new BroadcastChannel('committee-access') : null;

async function record(action,value) {
  const db=await new Promise((resolve,reject)=>{
    const req=indexedDB.open(storage,1);
    req.onupgradeneeded=()=>req.result.createObjectStore('keys');
    req.onsuccess=()=>resolve(req.result);
    req.onerror=req.onblocked=()=>reject(Error('浏览器不允许持久保存密钥'));
  });
  try {
    return await new Promise((resolve,reject)=>{
      const tx=db.transaction('keys',action==='get'?'readonly':'readwrite');
      const store=tx.objectStore('keys');
      const req=action==='put'?store.put(value,item):store[action](item);
      tx.oncomplete=()=>resolve(req.result);
      tx.onabort=tx.onerror=()=>reject(Error('无法保存浏览器密钥'));
    });
  } finally { db.close(); }
}

async function post(path,data,auth='') {
  const response=await fetch(path,{
    method:'POST',cache:'no-store',redirect:'error',credentials:'omit',signal:AbortSignal.timeout(7000),
    headers:{'Content-Type':'application/json','X-Committee':'1',...(auth?{Authorization:'Bearer '+auth}:{})},
    body:JSON.stringify(data)
  });
  const result=await response.json();
  if(!response.ok) {
    const error=Error(result.message||'委员长凭据无效，请核对登录入口');
    error.revoked=response.status===401;
    throw error;
  }
  return result;
}
function use(result) {
  session=result.access;
  remembered=!!result.remember_until;
  validUntil=performance.now()+result.valid_for*1000;
  return session;
}
export async function enroll(leader,remember) {
  if(!remember) {
    const result=await post('/browser/enroll',{},leader);
    await record('delete').catch(()=>{});
    use(result);
    return;
  }
  let keys;
  try {
    keys=await crypto.subtle.generateKey({name:'ECDSA',namedCurve:'P-256'},false,['sign','verify']);
  } catch { throw Error('浏览器无法保存密钥，可取消勾选后临时登录。'); }
  const point=bytes(await crypto.subtle.exportKey('raw',keys.publicKey));
  const result=await post('/browser/enroll',{public_key:point},leader);
  try {
    await record('put',{device:result.device,key:keys.privateKey});
  } catch {
    await post('/api/forget',{},result.access).catch(()=>{});
    throw Error('无法记住此浏览器，可取消勾选后临时登录。');
  }
  use(result);
}
async function prove() {
  const pair=await record('get').catch(()=>null);
  if(!pair) return null;
  try {
    const {challenge}=await post('/browser/challenge',{device:pair.device});
    const signed=await crypto.subtle.sign({name:'ECDSA',hash:'SHA-256'},pair.key,new TextEncoder().encode(challenge));
    const response=await post('/browser/prove',{challenge,signature:bytes(signed)});
    return use(response);
  } catch(error) {
    if(error.revoked) {
      await record('delete').catch(()=>{});
      session=null;
    }
    throw error;
  }
}
export async function authorize(force=false) {
  if(session && (!remembered || (!force && performance.now()+5000<validUntil))) return session;
  if(!renewing) renewing=prove().finally(()=>{renewing=null;});
  return renewing;
}
export function watchLogout(fn) {
  if(revokeChannel) revokeChannel.onmessage=event=>{if(event.data==='logout' && remembered) fn();};
}
export async function logout() {
  // Remove local access even if the service is currently down.
  try {
    const token=await authorize();
    if(token) await post('/api/forget',{},token);
  } finally {
    session=null;
    if(remembered) {
      await record('delete').catch(()=>{});
      revokeChannel?.postMessage('logout');
    }
  }
}
