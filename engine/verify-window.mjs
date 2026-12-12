// Single-use user verification window. Never interact with the puzzle or another tab.
import {input,connect} from './connection.mjs';
const end = (state, data) => process.stdout.write(JSON.stringify({state,data})+'\n',()=>process.exit(0));
let expire=()=>end('expired');
const expired = setTimeout(()=>expire(),420000);
function page(url) {
  const u=new URL(url);
  return u.origin==='https://tieba.baidu.com' && !u.username && !u.password &&
      u.pathname==='/mo/q/wise-grow-operate/aiCode';
}
function approved(url) {
  const u=new URL(url);
  return u.origin==='https://seccaptcha.baidu.com' && !u.username && !u.password &&
      /^\/v1\/webapi\/verint\/verify(?:\/|$)/.test(u.pathname);
}
function passed(res) {
  return (res?.code===0 || res?.code==='0') && [true,1,'1','true'].includes(res?.data?.pass);
}
async function main() {
  const {url,profile}=input;
  if(!/^[a-f0-9]{64}$/.test(profile)) return end('account_unavailable');
  if (!page(url)) return end('invalid');
  const ws=await connect();
  await new Promise((ok,fail)=>{ws.onopen=ok;ws.onerror=fail;setTimeout(fail,8000).unref()});
  let id=0,sessionId,targetId,active=false,finished=false;
  const calls=new Map(), ids=new Set();
  function rpc(method,params={},session=sessionId) {
    return new Promise((ok,fail)=>{
      const n=++id;
      const timer=setTimeout(()=>{calls.delete(n);fail()},35000);
      calls.set(n,m=>{clearTimeout(timer);calls.delete(n);m.error?fail():ok(m.result)});
      ws.send(JSON.stringify({id:n,method,params,sessionId:session}));
    });
  }
  async function complete(state, data) {
    if(finished) return;
    finished=true;
    clearTimeout(expired);
    // Only release our own view, and only while it still displays the original URL.
    try {
      const tree=await rpc('Page.getFrameTree');
      if(tree.frameTree.frame.url===url || (!active && tree.frameTree.frame.url==='about:blank')) {
        await rpc('Target.closeTarget',{targetId},null);
      }
    } catch {}
    end(state,data);
  }
  function progress(state){
    process.stdout.write(JSON.stringify({state})+'\n');
  }
  expire=()=>{progress('verification_timeout');return complete('expired')};
  ws.onclose=()=>{if(!finished) end('closed')};
  ws.onerror=()=>{if(!finished) end('disconnected')};
  // Only compare a public profile identifier from this new view. No access to cookies.
  async function identity() {
    const query=async()=>{
      if(location.origin!=='https://tieba.baidu.com') return null;
      const r=await fetch('/f/user/json_userinfo',{credentials:'same-origin',redirect:'error',
           cache:'no-store',signal:AbortSignal.timeout(8000)});
      if(!r.ok)return null;
      const {data}=await r.json();
      if(Number(data?.is_login)!==1 || !data?.user_portrait) return null;
      const bytes=new TextEncoder().encode(data.user_portrait.split('?')[0]);
      const hash=await crypto.subtle.digest('SHA-256',bytes);
      return Array.from(new Uint8Array(hash),b=>b.toString(16).padStart(2,'0')).join('');
    };
    const result=await rpc('Runtime.evaluate',{expression:'('+query.toString()+')()',awaitPromise:true,returnByValue:true});
    const value=result.result?.value;
    return !value?'account_unavailable':value===profile?'account_matched':'account_mismatch';
  }
  let checking=false,accountCheck;
  async function checkProfile() {
    for (let i=0;i<2;i++) {
      try {
        const state=await identity();
        if(state==='account_matched') {
          process.stdout.write('{"state":"account_matched"}\n');
          return state;
        }
        if(state==='account_mismatch')return state;
      } catch {}
      await new Promise(resolve=>setTimeout(resolve,500));
    }
    return 'account_unavailable';
  }
  async function waitForDisplay(){
    if(checking) return;
    checking=true;
    const limit=Date.now()+60000;
    while(!finished && Date.now()<limit){
      try {
        const r=await rpc('Runtime.evaluate',{expression:"document.visibilityState==='visible' && !!document.body && /请完成|向右滑动|拖动|滑块|拖拽|滑动/.test(document.body.innerText) && document.images.length>0",returnByValue:true});
        if(r.result?.value===true && !finished) {
          process.stdout.write('{"state":"window_ready"}\n');
          return;
        }
      } catch {}
      await new Promise(resolve=>setTimeout(resolve,750));
    }
  }
  async function event(m) {
    if(m.id) return calls.get(m.id)?.(m);
    const p=m.params;
    if(!finished && sessionId && m.method==='Target.detachedFromTarget' && p.sessionId===sessionId) return end('closed');
    if(!sessionId || m.sessionId!==sessionId || finished) return;
    if(m.method==='Page.frameNavigated' && !p.frame.parentId) {
      if(!active && p.frame.url==='about:blank') return;
      if(!page(p.frame.url) || (active && p.frame.url!==url)) return end('left_page');
      active=true;
      if(!accountCheck) accountCheck=checkProfile();
      accountCheck.then(state=>{
        if(state==='account_matched')void waitForDisplay();
        else void complete(state);
      });
      process.stdout.write('{"state":"window_open"}\n');
    }
    if(!active) return;
    if(m.method==='Inspector.targetCrashed')return end('unavailable');
    if(m.method==='Network.responseReceived' && ['XHR','Fetch'].includes(p.type) && approved(p.response.url)){
      if (p.response.status!==200) {progress('verification_http_error'); return}
      progress('verification_response');
      ids.add(p.requestId);
    }
    if(m.method==='Network.loadingFinished' && ids.delete(p.requestId)){
      let r;
      try { r=await rpc('Network.getResponseBody',{requestId:p.requestId}) }
      catch { progress('verification_body_unavailable');return end('unexpected_result') }
      if(r.body.length>65536) return end('unexpected_result');
      const payload=JSON.parse(r.base64Encoded?Buffer.from(r.body,'base64').toString():r.body);
      if(!passed(payload)){progress('verification_not_passed'); return}
      if(!finished && (await accountCheck)==='account_matched'){
        progress(payload.code===0?'verification_passed_number':'verification_passed_string');
        return complete('passed',payload.data);
      }
    }
  }
  ws.onmessage=e=>event(JSON.parse(e.data)).catch(()=>end('unexpected_result'));
  try {
  ({targetId}=await rpc('Target.createTarget',{url:'about:blank'}));
  ({sessionId}=await rpc('Target.attachToTarget',{targetId,flatten:true}));
  await rpc('Page.enable');
  await rpc('Network.enable');
  const nav=await rpc('Page.navigate',{url});
  if(nav.errorText) return complete('open_failed');
  } catch { return complete('unavailable'); }
}
main().catch(()=>end('unavailable'));
