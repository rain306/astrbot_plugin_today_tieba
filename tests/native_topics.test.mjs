import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../engine/browser.mjs', import.meta.url), 'utf8');
function fragment(start, end) {
  return source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start)));
}

test('multiline editor requires the new marker after the approved text', () => {
  const editor = {children: [{textContent:'首行'}, {textContent:''}, {textContent:'末行#\u200b'}]};
  const box = {document:{querySelector:()=>editor}};
  vm.runInNewContext(fragment('function markerReady', 'async function attachNative'), box);
  assert.ok(box.markerReady('首行\n\n末行'));
  assert.ok(!box.markerReady('首行\n末行'));
  editor.children[2].textContent = '末行';
  assert.ok(!box.markerReady('首行\n\n末行'));
});

test('a stalled topic account page can reload once, other actions cannot', async () => {
  for (const [kind, verify, count] of [['topic',false,2],['topic',true,1],['ordinary',false,1]]) {
    let loads = 0;
    const box = {kind, origin:'', navigate:async()=>loads++, verificationVisible:()=>verify,
      waitFor:async()=>{throw Error('timeout')}, waitForWithin:async()=>true};
    vm.runInNewContext(fragment('async function loadAccountPage', 'async function controlPoint'),box);
    const run = box.loadAccountPage({evalInPage:async fn=>fn===box.verificationVisible?verify:true});
    if (count===1) await assert.rejects(run); else await run;
    assert.equal(loads,count);
  }
});

test('recovery ends before submit, on verification, or when a receipt exists', () => {
  const box = {};
  vm.runInNewContext(fragment('function canReopenEditor', 'async function topic('),box);
  const allow = box.canReopenEditor;
  assert.ok(allow('话题光标',false,false,45000));
  assert.ok(!allow('话题候选',true,false,1000));
  assert.ok(!allow('发帖编辑器',false,true,1000));
  assert.ok(!allow('发布前核对',false,false,1));
  assert.ok(!allow('话题入口',false,false,110000));
});

test('ambiguous or hidden topic results are never selected', () => {
  const rows = [];
  const box = {document:{querySelectorAll:()=>rows}};
  vm.runInNewContext(fragment('function uniqueOption', 'async function attachNative'),box);
  const match = () => box.uniqueOption('.option','#测试#');
  rows.push({innerText:'#测试#',getClientRects:()=>[]});
  assert.ok(!match());
  rows.push({innerText:'#测试#',getClientRects:()=>[{}]});
  assert.ok(match());
  rows.push(rows[1]);
  assert.ok(!match());
});

test('fresh editor uses a different picker trigger, no duplicate marker', async () => {
  for (const toolbar of [false,true]) {
    const events = [];
    const box = {
      topicPhase:'', verificationVisible: () => false,
      delay:async()=>{}, click: async (_,sel,label)=>events.push(label),
      waitForWithin:async()=>true,
    };
    vm.runInNewContext(fragment('function markerReady', 'async function verifyNative'),box);
    const page = {
      evalInPage:async fn=>fn!==box.verificationVisible,
      call:async (method,data)=>{if(method==='Input.insertText')events.push(data.text);},
    };
    await box.attachNative(page,['测试'],'测试正文',toolbar);
    assert.deepEqual(events, [toolbar?'话题':'#','#测试#']);
  }
});

test('recover a missing menu only for a new marker at the end of unchanged text', async () => {
  for (const [text, offset, expected] of [['内容#',3,true],['内容#',2,false],['改过#',3,false]]) {
    const node = {nodeType:3, data:text, length:text.length};
    const el = {lastElementChild:{contains:n=>n===node},children:[{textContent:text}]};
    const box = {
      document:{querySelector:()=>el,activeElement:el,querySelectorAll:()=>[]},
      window:{getSelection:()=>({anchorNode:node,isCollapsed:true,anchorOffset:offset})},
      prefix:'内容',page:{evalInPage:(fn,arg)=>fn(arg)}
    };
    const body = fragment('const canUndo = await page.evalInPage', 'if (canUndo)');
    assert.equal(await vm.runInNewContext('(async()=>{'+body+'return canUndo})()', box),expected);
  }
});
