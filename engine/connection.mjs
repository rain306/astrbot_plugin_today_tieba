import http from 'node:http';
import net from 'node:net';
import crypto from 'node:crypto';
import {readFileSync} from 'node:fs';
export const input=JSON.parse(readFileSync(0,'utf8'));
const endpoint=input.endpoint;
let unix=endpoint==='unix:cdp.sock';
if(!unix && !/^http:\/\/(localhost|127\.0\.0\.1):[1-9]\d{0,4}$/.test(endpoint))throw Error('CDP requires loopback or local socket');
function meta() {
 return new Promise((resolve,reject)=>{
  const r=http.get(unix ? {socketPath:'cdp.sock',path:'/json/version',headers:{Host:'localhost'}} : endpoint+'/json/version',res=>{
   let data='';res.on('data',v=>{data+=v;if(data.length>65536)r.destroy()});
   res.on('end',()=>{try{resolve(JSON.parse(data))}catch(e){reject(e)}});
  }); r.setTimeout(6000,()=>r.destroy(Error('timeout')));r.on('error',reject)
 })
}
export async function connect(){
 const wsPath=new URL((await meta()).webSocketDebuggerUrl).pathname;
 if(!/^\/devtools\/browser\/[a-fA-F0-9-]{20,60}$/.test(wsPath))throw Error('CDP unavailable');
 if(!unix)return new WebSocket(endpoint.replace(/^http/,'ws')+wsPath);
 const token='/'+crypto.randomBytes(32).toString('hex');
 const server=http.createServer((req,res)=>res.writeHead(403).end());
 server.on('upgrade',(req,socket,head)=>{
   if(req.url!==token||req.headers.origin){socket.destroy();return}
   server.close();
   const backend=net.createConnection({path:'cdp.sock'});
   backend.on('error',()=>socket.destroy());socket.on('error',()=>backend.destroy());
   socket.on('close',()=>backend.destroy());backend.on('close',()=>socket.destroy());
   backend.write('GET '+wsPath+' HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: '+req.headers['sec-websocket-key']+'\r\nSec-WebSocket-Version: 13\r\n\r\n');
   if(head.length)backend.write(head);
   socket.pipe(backend);backend.pipe(socket)
 });
 await new Promise((ok,fail)=>{server.on('error',fail);server.listen(0,'127.0.0.1',ok)});
 server.unref();
 return new WebSocket('ws://127.0.0.1:'+server.address().port+token);
}
