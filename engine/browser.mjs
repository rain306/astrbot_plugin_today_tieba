import { setTimeout as delay } from 'node:timers/promises';
import { writeFile, readFile, rename, lstat } from 'node:fs/promises';
import { createHash } from 'node:crypto';

import {input,connect} from './connection.mjs';
const tiebaJob=input.job,account=input.account,forum=tiebaJob.forum;
const origin='https://tieba.baidu.com';
const id = /^[1-9][0-9]{6,18}$/;
const mode = input.mode;
const attachment = tiebaJob.attachment;
const attachmentName = /^\/receipts\/attachment-([a-f0-9]{64})\.(jpe?g|png|gif|webp)$/;
const { key, kind, tid, parent, child, childName, childText, title, body, ownParent, section, sectionTab } = tiebaJob;

const isReply = ['ordinary', 'followup', 'water'].includes(kind);
const autoFallback = isReply && tiebaJob.webFallback === true && mode === 'publish';
let replyPhase = 'browser_connect';
let dispatchStarted = false;
function report(state, fields = {}) {
  if (isReply) fields = { ...fields, replyPhase, dispatchStarted };
  console.log('TIEBA_CDP=' + JSON.stringify({ state, ...fields }));
}

function postingPath(path, topic) {
  return /\/post\/add(?:_pc)?(?:\/|$)|\/addPost(?:\/|$)/i.test(path) ||
    (topic && /\/thread\/add(?:\/|$)/i.test(path));
}

function verificationStart(url) {
  return (url.origin === 'https://seccaptcha.baidu.com' && url.pathname === '/webapi/verint/load') ||
    (url.origin === 'https://passport.baidu.com' && url.pathname === '/cap/init');
}

function verificationInReply(response) {
  const needed = [response.need_vcode, response.info?.need_vcode, response.data?.need_vcode, response.data?.info?.need_vcode];
  const label = [response.errmsg, response.error_msg, response.error?.errmsg].find(value => typeof value === 'string');
  return needed.some(value => [true, 1, '1', 'true'].includes(value)) ||
    /安全验证|人机验证|验证码|\bcaptcha\b/i.test(label ?? '');
}

function verificationVisible() {
  const notice = [...document.querySelectorAll(
    '[role=dialog], [role=alert], .toast, .toast-content, iframe[src], [id*="captcha" i], [class*="captcha" i]'
  )].filter(node => node.getClientRects().length)
    .map(node => [node.innerText, node.id, node.className, node.getAttribute('src')].join(' ')).join(' ');
  return /安全验证|人机验证|验证码|请.{0,8}滑块|\bcaptcha\b/i.test(document.title + ' ' + notice);
}

async function openIsolated() {
  const socket = await connect();
  const pending = new Map();
  const replies = new Map();
  let serial = 0;
  let targetId;
  let sessionId;
  let fileChooser;
  let monitoringReply = false;
  let verificationStarted = false;
  let leaveOpen = false;
  socket.addEventListener('message', ({ data }) => {
    const message = JSON.parse(data);
    const callback = pending.get(message.id);
    if (callback) callback(message);
    if (message.method === 'Fetch.requestPaused' && message.sessionId === sessionId) {
      call('Fetch.failRequest', { requestId: message.params.requestId, errorReason: 'Aborted' }, sessionId)
        .catch(() => {});
    }
    if (message.sessionId !== sessionId || !message.params) return;
    if (message.method === 'Page.fileChooserOpened') fileChooser = message.params.backendNodeId;
    const { requestId, request, response } = message.params;
    if (message.method === 'Network.requestWillBeSent' && request) {
      const url = new URL(request.url);
      if (monitoringReply && verificationStart(url)) verificationStarted = true;
      if (request.method === 'POST' && [origin, 'https://tiebac.baidu.com'].includes(url.origin) &&
          postingPath(url.pathname, kind === 'topic')) {
        replies.set(requestId, { complete: false, failed: false, status: null });
      }
    }
    const reply = replies.get(requestId);
    if (reply && message.method === 'Network.responseReceived') reply.status = response.status;
    if (reply && ['Network.loadingFinished', 'Network.loadingFailed'].includes(message.method)) {
      reply.complete = true;
      reply.failed = message.method === 'Network.loadingFailed';
    }
  });
  try {
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(Error('browser connection timed out')), 5000);
      socket.addEventListener('open', () => { clearTimeout(timer); resolve(); }, { once: true });
      socket.addEventListener('error', () => { clearTimeout(timer); reject(Error('browser connection failed')); }, { once: true });
    });
  } catch (error) {
    socket.close();
    throw error;
  }
  function call(method, params = {}, session) {
    return new Promise((resolve, reject) => {
      const request = ++serial;
      const timer = setTimeout(() => { pending.delete(request); reject(Error('browser operation timed out: ' + method)); }, 30000);
      pending.set(request, answer => {
        clearTimeout(timer);
        pending.delete(request);
        if (answer.error) reject(Error(answer.error.message));
        else resolve(answer.result);
      });
      socket.send(JSON.stringify({ id: request, method, params, sessionId: session }));
    });
  }
  try {
    ({ targetId } = await call('Target.createTarget', { url: 'about:blank', background: true }));
    ({ sessionId } = await call('Target.attachToTarget', { targetId, flatten: true }));
    await call('Page.enable', {}, sessionId);
    await call('Network.enable', {}, sessionId);
    await call('Page.setWebLifecycleState', { state: 'active' }, sessionId);
    if (mode !== 'publish' || kind !== 'water') {
      await call('Fetch.enable', { patterns: ['Image', 'Media', 'Font'].map(resourceType => ({ resourceType })) }, sessionId);
    }
  } catch (error) {
    if (targetId) await call('Target.closeTarget', { targetId }).catch(() => {});
    socket.close();
    throw error;
  }
  async function evalInPage(fn, ...args) {
    const result = await call('Runtime.evaluate', {
      expression: '(' + fn.toString() + ')(...' + JSON.stringify(args) + ')', returnByValue: true,
    }, sessionId);
    if (result.exceptionDetails) throw Error('browser page operation failed');
    return result.result.value;
  }
  return { call: (method, params) => call(method, params, sessionId), evalInPage, replies,
    get fileChooser() { return fileChooser; },
    get verificationStarted() { return verificationStarted; },
    observeReply() {
      replies.clear();
      verificationStarted = false;
      monitoringReply = true;
    },
    keepOpen() { leaveOpen = true; },
    async close() {
      if (!leaveOpen) await call('Target.closeTarget', { targetId }).catch(() => {});
      socket.close();
    } };
}

let topicPhase = '账号页';
const pageWait = () => kind === 'topic' ? 45000 : 22000;

async function waitFor(page, fn, ...args) {
  return waitForWithin(page, pageWait(), fn, ...args);
}

async function waitForWithin(page, windowMs, fn, ...args) {
  const deadline = Date.now() + windowMs;
  let failure;
  while (Date.now() < deadline) {
    try {
      const output = await page.evalInPage(fn, ...args);
      if (output) return output;
    } catch (error) {
      failure = error.message;
    }
    await delay(450);
  }
  throw Error('page evidence did not appear: ' + (fn.name || failure || 'expected visible element'));
}

async function navigate(page, url) {
  await page.evalInPage(url => {
    setTimeout(() => {
      if (window.location.href === url) window.location.reload();
      else window.location.assign(url);
    }, 0);
    return true;
  }, url);
}

async function loadAccountPage(page) {
  const ready = () => location.origin === 'https://tieba.baidu.com' &&
    location.pathname === '/home/main' && document.body?.innerText.includes('编辑资料');
  await navigate(page, origin + '/home/main');
  try {
    await waitFor(page, ready);
  } catch (error) {
    // Only a stalled, read-only account page may be reloaded. No submit retry.
    if (kind !== 'topic' || page.verificationStarted ||
        await page.evalInPage(verificationVisible).catch(() => true)) throw error;
    const stalled = await page.evalInPage(() => location.href === 'about:blank' ||
      (location.origin === 'https://tieba.baidu.com' && location.pathname === '/home/main' &&
       !document.querySelector('input[type=password]') && !document.body?.innerText.includes('登录')));
    if (!stalled) throw error;
    await navigate(page, origin + '/home/main');
    await waitForWithin(page, 30000, ready);
  }
}

async function controlPoint(page, selector, label) {
  const xy = await page.evalInPage((selector, label) => {
    const matches = [...document.querySelectorAll(selector)].filter(element => element.getClientRects().length &&
      element.innerText.trim().replace(/\s+/g, ' ') === label &&
      !element.disabled && !element.classList.contains('button-wrapper-disabled'));
    if (matches.length !== 1) return null;
    const control = matches[0];
    control.scrollIntoView({ block: 'center', inline: 'center' });
    const rect = control.getBoundingClientRect();
    const x = rect.x + rect.width / 2;
    const y = rect.y + rect.height / 2;
    return control.contains(document.elementFromPoint(x, y)) ? { x, y } : null;
  }, selector, label);
  if (!xy) throw Error('exact control unavailable: ' + label);
  return xy;
}



async function formClick(page, selector, label) {
  return await page.evalInPage((selector, label) => {
    const matches = [...document.querySelectorAll(selector)].filter(element =>
      element.getClientRects().length &&
      element.innerText.trim().replace(/\s+/g, ' ') === label &&
      !element.disabled && !element.classList.contains('button-wrapper-disabled'));
    if (matches.length !== 1) return 'not_ready';
    const button = matches[0];
    if (typeof button.click !== 'function') return 'mouse_required';
    button.click();
    return 'submitted';
  }, selector, label);
}

async function press(page, xy) {
  await page.call('Input.dispatchMouseEvent', { type: 'mouseMoved', ...xy });
  await page.call('Input.dispatchMouseEvent', { type: 'mousePressed', ...xy, button: 'left', clickCount: 1 });
  await page.call('Input.dispatchMouseEvent', { type: 'mouseReleased', ...xy, button: 'left', clickCount: 1 });
}

async function click(page, selector, label) {
  await press(page, await controlPoint(page, selector, label));
}

async function publicationCheckpoint(file, stage, fields = {}) {
  const dest = file.replace(/\.attempt\.json$/, '.ack.json');
  const tmp = dest + '.tmp-' + process.pid;
  await writeFile(tmp, JSON.stringify({ stage, at: new Date().toISOString(), ...fields }), { mode: 0o600 });
  await rename(tmp, dest);
}

async function responseAfterClick(page, topic = false) {
  const deadline = Date.now() + 26000;
  let replyReceipt;
  let receiptObservedAt;
  while (Date.now() < deadline) {
    if (!topic && (page.verificationStarted || await page.evalInPage(verificationVisible).catch(() => false))) {
      return { ...replyReceipt, browserAck: 'verification_required', verification: true };
    }
    const done = !replyReceipt && [...page.replies].find(([, request]) => request.complete);
    if (done) {
      const [requestId, request] = done;
      if (request.failed) return { browserAck: 'request_failed', httpStatus: request.status };
      const result = { browserAck: 'request_finished', httpStatus: request.status };
      try {
        const payload = await page.call('Network.getResponseBody', { requestId });
        const text = payload.base64Encoded ? Buffer.from(payload.body, 'base64').toString('utf8') : payload.body;
        const response = JSON.parse(text);
        const codes = [response.no, response.errno, response.error?.errno, response.data?.errno,
          topic ? response.error_code : undefined]
          .filter(code => /^-?\d{1,8}$/.test(String(code)));
        if (codes.length) result.platformCode = Number(codes.find(code => Number(code) !== 0) ?? codes[0]);
        if (!topic && verificationInReply(response)) {
          return { ...result, browserAck: 'verification_required', verification: true };
        }
        if (topic && result.platformCode === 0 && result.httpStatus >= 200 && result.httpStatus < 300) {
          const tids = [response.tid, response.thread_id, response.data?.tid, response.data?.thread_id]
            .filter(value => typeof value === 'string' || Number.isSafeInteger(value))
            .map(String).filter(value => id.test(value));
          if (new Set(tids).size === 1) result.candidateTid = tids[0];
        }
      } catch { /* A transport receipt can be recorded without decoding the application reply. */ }
      if (topic) return result;
      replyReceipt = result;
      receiptObservedAt = Date.now();
    }
    const ui = await page.evalInPage(() => {
      const notice = [...document.querySelectorAll('[role=dialog], [role=alert], .toast, .toast-content')]
        .filter(node => node.getClientRects().length).map(node => node.innerText.trim()).join(' ');
      if (/验证码|安全验证|发布失败|回复失败/.test(notice)) return 'blocked_or_failed';
      if (/发布成功|回复成功/.test(notice)) return 'success_message';
      return null;
    }).catch(() => null);
    if (ui) return { ...replyReceipt, browserAck: ui };
    // Verification can initialize just after the post response.
    if (replyReceipt && Date.now() - receiptObservedAt >= 2400) return replyReceipt;
    await delay(400);
  }
  return replyReceipt ?? { browserAck: 'no_response_evidence' };
}

function threadEvidence(tid, title, forum) {
  return location.origin === 'https://tieba.baidu.com' && location.pathname === '/p/' + tid &&
    document.title.startsWith(title) && [...document.querySelectorAll('a[href]')].some(node => {
      const url = new URL(node.href, location.origin);
      return url.origin === location.origin && url.pathname === '/f' && url.searchParams.get('kw') === forum;
    }) &&
    document.querySelector('.thread-container') !== null;
}

function topReplies(author, text) {
  return [...document.querySelectorAll('.thread-container .pb-comment-item[data-id]')].flatMap(row => {
    if (row.parentElement.closest('.pb-comment-item[data-id]')) return [];
    const name = row.querySelector(':scope > .user-info .head-name');
    const content = [...row.querySelectorAll(':scope > .comment-content .pb-rich-text')]
      .find(node => !node.closest('.pb-lzl-item'));
    return name?.innerText.trim() === author && content?.innerText.trim() === text ? [row.dataset.id] : [];
  });
}

// Opening editors and changing sort order have no publishing side effects.
async function openControl(page, selector, label) {
  await controlPoint(page, selector, label);
  if (await page.evalInPage(verificationVisible)) throw Error('verification');
  if (await formClick(page,selector,label) !== 'submitted') throw Error('editor control changed');
}

async function openThread(page) {
  const query = parent ? '?mo_device=1&pid=' + parent + '#' + parent : '?mo_device=1';
  const previousTime = await page.evalInPage(() => performance.timeOrigin);
  await navigate(page, origin + '/p/' + tid + query);
  await waitForWithin(page, 40000, time => performance.timeOrigin !== time, previousTime);
  try {
    await waitForWithin(page, 62000, threadEvidence, tid, title, forum);
  } catch (error) {
    const evidence = await page.evalInPage(() => ({ path: location.pathname, title: document.title,
      editorLayout: !!document.querySelector('.thread-container'),
      forumLink: [...document.querySelectorAll('a[href*="kw="]')].slice(0, 4).map(node => node.textContent.trim()),
    }));
    throw Error(error.message + ' ' + JSON.stringify(evidence));
  }
  if (parent) {
    await page.evalInPage(() => document.querySelector('.pc-pb-reply-top')?.scrollIntoView({ block: 'center' }));
    const shown = await waitForWithin(page, 4500, floorVisible, parent).catch(() => false);
    if (!shown) {
      const reversed = await page.evalInPage(() => document.querySelector('.sub-tab-item-active')?.innerText.trim() === '倒序');
      if (!reversed) await openControl(page, '.pc-pb-reply-top .sub-tab-item', '倒序');
    }
    await waitFor(page, floorVisible, parent);
  } else {
    const reversed = await page.evalInPage(() => document.querySelector('.sub-tab-item-active')?.innerText.trim() === '倒序');
    if (!reversed) await openControl(page, '.pc-pb-reply-top .sub-tab-item', '倒序');
    await waitFor(page, () => document.querySelector('.sub-tab-item-active')?.innerText.trim() === '倒序');
  }
}

function floorVisible(pid) {
  const row = document.querySelector('.thread-container .pb-comment-item[data-id="' + pid + '"]');
  if (!row || row.parentElement.closest('.pb-comment-item')) return false;
  row.scrollIntoView({ block: 'center' });
  return true;
}

async function nestedAuthor(page, root) {
  const nameOf = (root, expected, text, child, account, ownParent, exact, requireText) => {
    const floor = document.querySelector(root);
    if (!floor) return null;
    const name = row => row.querySelector(':scope > .user-info .head-name')?.innerText.trim();
    const parentName = name(floor);
    if (ownParent && parentName !== account) return null;
    if (!child) return parentName;
    const clean = value => value.normalize('NFKC').replace(/\s+/g, ' ').trim();
    const signature = clean(text);
    const matches = [...floor.querySelectorAll('.pb-lzl-item')].filter(row => {
      const body = row.querySelector(':scope > .comment-content .pb-rich-text')?.innerText.trim()
        .replace(/^回复\s*[^:：\n]{1,80}\s*[:：]\s*/, '');
      const props = row.__vue__?.$props;
      const childId = props?.commentData?.id;
      const parentId = props?.pid;
      if (childId != null && (String(childId) !== child || String(parentId) !== floor.dataset.id)) return false;
      if (exact && (childId == null || parentId == null)) return false;
      return row.closest('.pb-comment-item') === floor && (!requireText || body && clean(body) === signature) && name(row) === expected;
    });
    if (matches.length !== 1) return null;
    matches[0].dataset.dshTarget = child;
    return expected;
  };
  const locate = () => page.evalInPage(nameOf, root, childName ?? null, childText ?? null, child ?? null, account, !!ownParent, !!tiebaJob.exactChildIdRequired, kind !== 'like');
  let author = await locate();
  const more = root + ' > .comment-content .lzl-wrapper > .show-more-lzl';
  for (let attempt = 0; child && !author && attempt < 3; attempt++) {
    const before = await page.evalInPage((more, root) => ({ label: document.querySelector(more)?.innerText.trim(),
      count: document.querySelectorAll(root + ' .pb-lzl-item').length }), more, root);
    if (!/^展开(?:\s+\d+\s+条回复|更多回复)$/.test(before.label ?? '')) break;
    await click(page, more, before.label);
    await waitForWithin(page, 15000, (root, count) => document.querySelectorAll(root + ' .pb-lzl-item').length > count,
      root, before.count);
    author = await locate();
  }
  if (!author) throw Error('exact nested author unavailable');
  return author;
}

async function sign(page, file) {
  await navigate(page, origin + '/f?kw=' + encodeURIComponent(forum) + '&fr=pb');
  await waitFor(page, board => location.origin === 'https://tieba.baidu.com' && location.pathname === '/f' &&
    document.title.startsWith(board + '吧'), forum);
  const controls = await waitFor(page, () => {
    const buttons = [...document.querySelectorAll('.operate-btn')].filter(node => node.getClientRects().length);
    return buttons.length && buttons.map(node => ({ label: node.innerText.trim(), cls: node.className }));
  });
  if (controls.some(row => row.label === '已签到')) return report('verified', { already: true });
  const safe = controls.find(row => row.label === '签到' && !row.cls.includes('follow-sign'));
  if (!safe || controls.some(row => /关注本吧|^关注$/.test(row.label))) {
    return report('blocked_before_click', { reason: '页面当前只有关注与签到组合入口' });
  }
  if (mode === 'preview') return report('preview_ready', { sent: false });
  if (mode === 'readback') return report('unknown', { reason: '页面尚未显示已签到' });
  const button = await controlPoint(page, '.operate-btn:not(.follow-sign)', '签到');
  await writeFile(file, JSON.stringify({ at: new Date().toISOString() }), { mode: 0o600, flag: 'wx' });
  await press(page, button);
  await waitFor(page, () => [...document.querySelectorAll('.operate-btn')].some(node => node.innerText.trim() === '已签到'));
  report('verified');
}

function boardEvidence(board) {
  const url = new URL(location.href);
  return url.origin === 'https://tieba.baidu.com' && url.pathname === '/f' &&
    url.searchParams.getAll('kw').length === 1 && url.searchParams.get('kw') === board &&
    [board + '吧', board + '吧_百度贴吧', board + '吧-百度贴吧'].includes(document.title);
}

async function openBoard(page, tab = null) {
  const previousTime = await page.evalInPage(() => performance.timeOrigin);
  const query = new URLSearchParams({ kw: forum });
  if (tab) query.set('tab', tab);
  await navigate(page, origin + '/f?' + query);
  await waitForWithin(page, Math.max(30000, pageWait()), time => performance.timeOrigin !== time, previousTime);
  await waitFor(page, boardEvidence, forum);
}

function topicTitleOnBoard(title) {
  return [...document.querySelectorAll('a[href]')].some(link => {
    if (!link.getClientRects().length || link.innerText.trim() !== title) return false;
    const url = new URL(link.href, location.origin);
    return url.origin === location.origin && /^\/p\/[1-9][0-9]{6,18}$/.test(url.pathname);
  });
}

function topicTabEvidence(board, section, tab) {
  const url = new URL(location.href);
  if (url.origin !== 'https://tieba.baidu.com' || url.pathname !== '/f' ||
      url.searchParams.get('kw') !== board || url.searchParams.get('tab') !== tab) return false;
  const links = [...document.querySelectorAll('a.tab-item.active')].filter(link =>
    link.getClientRects().length && link.id === 'tab-' + tab && link.innerText.trim() === section);
  if (links.length !== 1) return false;
  const href = new URL(links[0].href);
  return href.origin === url.origin && href.pathname === '/f' &&
    href.searchParams.get('kw') === board && href.searchParams.get('tab') === tab;
}

function topicComposer(board, titleExpected, bodyExpected, target, section = null, imageUrl = null, names = []) {
  const url = new URL(location.href);
  if (url.origin !== 'https://tieba.baidu.com' || url.pathname !== '/f' ||
      url.searchParams.getAll('kw').length !== 1 || url.searchParams.get('kw') !== board ||
      ![board + '吧', board + '吧_百度贴吧', board + '吧-百度贴吧'].includes(document.title)) return null;
  const visible = node => node.getClientRects().length && getComputedStyle(node).visibility === 'visible';
  const editors = [...document.querySelectorAll('#publish.publisher-container')].filter(visible);
  if (editors.length !== 1) return null;
  const scope = editors[0];
  const boardGroups = [...scope.querySelectorAll('.form-section')].filter(group =>
    visible(group) && group.querySelector(':scope > .item-title')?.innerText.trim() === '发布到吧');
  if (boardGroups.length !== 1) return null;
  const group = boardGroups[0];
  const boards = [...group.querySelectorAll('.search-warp input.search-box[placeholder="选择吧"]')].filter(visible);
  if (boards.length > 1) return null;
  const boardSelected = boards.length === 1
    ? boards[0].classList.contains('cursor-pointer') && boards[0].value === board
    : group.innerText.trim() === '发布到吧\n' + board;
  if (target === 'board-picker') return boards.length || boardSelected ? { selected: boardSelected } : null;
  if (!boardSelected) return null;
  if (section) {
    const groups = [...scope.querySelectorAll('.form-section.flex-top')].filter(group =>
      visible(group) && group.querySelector(':scope > .item-title')?.innerText.trim() === '版块分区');
    if (groups.length !== 1) return null;
    const options = [...groups[0].querySelectorAll(':scope > .plate-label-warp > .plate-label')].filter(visible);
    const matches = options.filter(node => node.innerText.trim() === section);
    if (matches.length !== 1) return null;
    const active = options.filter(node => node.classList.contains('active'));
    const selected = active.length === 1 && active[0] === matches[0];
    if (target === 'section-option') return { selected };
    if (!selected) return null;
  }
  const titles = [...scope.querySelectorAll('#tb-editor-title .ql-editor[contenteditable=true]')].filter(visible);
  const bodies = [...scope.querySelectorAll('#tb-editor-content .ql-editor[contenteditable=true]')].filter(visible);
  const buttons = [...scope.querySelectorAll('.footer-safe-issue .issue-btn.button-wrapper')].filter(node =>
    visible(node) && node.innerText.trim() === '发布');
  if (titles.length !== 1 || bodies.length !== 1 || buttons.length !== 1) return null;
  const [title] = titles;
  const [body] = bodies;
  const [button] = buttons;
  const editorText = (node, expectedImage = null) => {
    const children = [...node.childNodes];
    if (expectedImage) {
      const images = node.querySelectorAll('img:not(.tb-plugin-image__close)');
      const block = images[0]?.closest('.tb-plugin-image[contenteditable=false]');
      if (images.length !== 1 || !block || block.parentElement !== node ||
          block.querySelectorAll('video,audio,iframe,a').length) return null;
      const source = new URL(images[0].getAttribute('src'), location.href);
      source.protocol = 'https:';
      if (source.href !== expectedImage) return null;
      const index = children.indexOf(block);
      if (index === children.length - 2 && children.at(-1).outerHTML === '<p><br></p>') children.pop();
      children.splice(index, 1);
    }
    if (children.some(child => child.nodeName !== 'P' || child.querySelector('img,video,audio,iframe,a'))) return null;
    return children.map(paragraph => paragraph.textContent.replace(/\u00a0/g, ' ')).join('\n');
  };
  const activeTags = [...body.querySelectorAll('span.topic-inline')];
  if(activeTags.length!==names.length||activeTags.some((n,i)=>n.dataset.value!==names[i]||n.contentEditable!=='false'||n.textContent!=='#'+names[i]+'#'))return null;
  if (editorText(title) !== titleExpected || editorText(body, imageUrl) !== bodyExpected) return null;
  if (target === 'title' || target === 'body') {
    const editor = target === 'title' ? title : body;
    editor.focus();
    return document.activeElement === editor;
  }
  if (target !== 'submit') return true;
  if (button.disabled || button.getAttribute('aria-disabled') === 'true' ||
      button.classList.contains('button-wrapper-disabled') || button.classList.contains('btn_disabled')) return null;
  button.scrollIntoView({ block: 'center', inline: 'center' });
  const rect = button.getBoundingClientRect();
  const x = rect.x + rect.width / 2;
  const y = rect.y + rect.height / 2;
  return button.contains(document.elementFromPoint(x, y)) ? { x, y } : null;
}

function topicNames() {
  const list = tiebaJob.nativeTopics ?? [];
  if (!Array.isArray(list) || list.length > 3 || new Set(list).size !== list.length ||
      list.some(t=>typeof t!=='string'||t.trim()!==t||![...t].length||[...t].length>30||/[#<>\p{Cc}]/u.test(t))) throw Error('invalid topic labels');
  return list;
}

// Ignore only editor caret markers at the boundary. Final body checks stay exact.
function markerReady(prefix) {
  const el = document.querySelector('#tb-editor-content .ql-editor');
  if (!el) return false;
  const text = [...el.children].map(p => p.textContent.replace(/\u00a0/g, ' ')).join('\n');
  return text.replace(/[\u200B\uFEFF]+$/u, '').trimEnd() === prefix + '#';
}

function uniqueOption(selector, label) {
  const rows = [...document.querySelectorAll(selector)].filter(n =>
    n.getClientRects().length && n.innerText.trim() === label);
  return rows.length === 1;
}

async function attachNative(page, names, plain, useToolbar) {
  let prefix = plain;
  for (const [i, name] of names.entries()) {
    topicPhase = '话题入口';
    if (await page.evalInPage(verificationVisible)) throw Error('verification');
    await waitForWithin(page, 8000, (expected) => {
      const el = document.querySelector('#tb-editor-content .ql-editor');
      if (!el || !el.isContentEditable || !el.getClientRects().length) return false;
      if ([...el.children].map(p => p.textContent.replace(/\u00a0/g, ' ')).join('\n') !== expected) return false;
      el.focus();
      return el === document.activeElement;
    }, prefix);
    await delay(450);
    for (const type of ['keyDown', 'keyUp']) {
      await page.call('Input.dispatchKeyEvent', {type, key:'End', code:'End', windowsVirtualKeyCode:35, modifiers:2});
    }
    topicPhase = '话题光标';
    const label = '#' + name + '#';
    const atEnd = await page.evalInPage(() => {
      const el = document.querySelector('#tb-editor-content .ql-editor');
      if (!el || document.activeElement !== el || !el.lastElementChild) return false;
      const range = document.createRange();
      range.selectNodeContents(el.lastElementChild);
      range.collapse(false);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      return selection.isCollapsed && el.contains(selection.anchorNode);
    });
    if (!atEnd) throw Error('topic caret unavailable');
    if (useToolbar) {
      topicPhase = '话题按钮';
      await waitForWithin(page, 6000, uniqueOption, '#publish .action-btn', '话题');
      await click(page, '#publish .action-btn', '话题');
      topicPhase = '话题光标';
    } else {
      await page.call('Input.insertText', {text:'#'});
    }
    await waitForWithin(page, 15000, markerReady, prefix);
    if (!useToolbar) {
      const menuOpen = () => [...document.querySelectorAll('.topic-list')]
        .some(n => n.getClientRects().length);
      const opened = await waitForWithin(page, 5500, menuOpen).catch(() => false);
      if (!opened) {
        if (await page.evalInPage(verificationVisible)) throw Error('verification');
        // Undo only the marker we just inserted, never user text or an existing tag.
        const canUndo = await page.evalInPage((expected) => {
          const el = document.querySelector('#tb-editor-content .ql-editor');
          const sel = window.getSelection();
          if (!el || document.activeElement !== el || !sel?.isCollapsed ||
              !el.lastElementChild?.contains(sel.anchorNode) ||
              [...document.querySelectorAll('.topic-list')].some(n => n.getClientRects().length)) return false;
          const node = sel.anchorNode;
          return node.nodeType === 3 && sel.anchorOffset === node.length && node.data.endsWith('#') &&
            [...el.children].map(p => p.textContent.replace(/\u00a0/g, ' ')).join('\n') === expected + '#';
        }, prefix);
        if (canUndo) {
          for (const type of ['keyDown', 'keyUp']) {
            await page.call('Input.dispatchKeyEvent', {type, key:'Backspace', code:'Backspace', windowsVirtualKeyCode:8});
          }
          await waitForWithin(page, 3500, expected => {
            const el = document.querySelector('#tb-editor-content .ql-editor');
            return el && [...el.children].map(p => p.textContent.replace(/\u00a0/g, ' ')).join('\n') === expected;
          }, prefix);
          await click(page, '#publish .action-btn', '话题');
          await waitForWithin(page, 15000, markerReady, prefix);
        }
      }
    }
    topicPhase = '话题候选';
    const option = '.topic-list .topic-item .topic-name';
    const custom = '.topic-list .diy-topic .topic-name';
    let selector = option;
    // Give recommendations time to arrive before typing a search term.
    const visible = await waitForWithin(page, 2000, uniqueOption, option, label).catch(() => false);
    if (!visible) {
      if (await page.evalInPage(verificationVisible)) throw Error('verification');
      if (!await page.evalInPage(markerReady, prefix)) throw Error('topic marker changed');
      await page.call('Input.insertText', {text:name});
      if (!await waitForWithin(page, 6000, uniqueOption, option, label).catch(() => false)) {
        if (!(tiebaJob.observedTopics || []).includes(name)) throw Error('no native match');
        selector = custom;
        await waitForWithin(page, 5000, uniqueOption, selector, label);
      }
    }
    await click(page, selector, label);
    topicPhase = '话题标签';
    await waitForWithin(page, 10000, (wanted) => {
      const nodes = [...document.querySelectorAll('#tb-editor-content .ql-editor span.topic-inline')];
      return nodes.length === wanted.length && nodes.every((n,j) =>
        n.contentEditable === 'false' && n.dataset.value === wanted[j] && n.textContent === '#'+wanted[j]+'#');
    }, names.slice(0,i+1));
    prefix += label;
  }
}

async function verifyNative(page,candidate,names) {
  await navigate(page,origin+'/p/'+candidate);
  return waitForWithin(page,45000,(tid,expected)=>{
    if(location.origin!=='https://tieba.baidu.com'||location.pathname!=='/p/'+tid)return false;
    const main=[...document.querySelectorAll('.pb-content-wrap')].find(n=>n.getClientRects().length);
    if(!main)return false;
    const links=[...main.querySelectorAll('a.pb-link[href]')].filter(n=>n.getClientRects().length);
    return expected.every(t=>links.some(n=>{
      const u=new URL(n.href,location.href);
      return u.origin===location.origin&&u.pathname==='/mo/q/hotMessage'&&u.searchParams.get('topic_name')===t&&n.innerText.trim()==='#'+t+'#';
    }));
  },candidate,names);
}

function canReopenEditor(phase, hasReceipt, verification, elapsed) {
  return !hasReceipt && !verification && elapsed < 110000 &&
    ['发帖编辑器', '话题入口', '话题按钮', '话题光标', '话题候选', '话题标签'].includes(phase);
}

async function topic(page, file, reserve, useToolbar) {
  const names=topicNames();
  const contents = [forum, title, body];
  if(names.length) contents.push(names);
  if (section) contents.push(section, sectionTab ?? null);
  if (attachment) contents.push(attachmentName.exec(attachment)[1]);
  const digest = createHash('sha256').update(JSON.stringify(contents)).digest('hex');
  const sectionReceipt = section ? { section, ...(sectionTab ? { sectionTab } : {}) } : {};
  if(names.length)sectionReceipt.nativeTopics=names;
  if (mode === 'readback') {
    const receipt = JSON.parse(await readFile(file, 'utf8'));
    if (receipt.kind !== 'topic' || receipt.digest !== digest) {
      throw Error('topic attempt receipt unavailable');
    }
    return report('pending_mcp_readback', sectionReceipt);
  }
  topicPhase = '贴吧分区';
  await openBoard(page, sectionTab);
  if (sectionTab) await waitFor(page, topicTabEvidence, forum, section, sectionTab);
  if (await page.evalInPage(topicTitleOnBoard, title)) throw Error('same topic title already visible');
  await click(page, '.top-bar-wrapper .add-post .add-btn.button-wrapper--add-post', '发贴');
  topicPhase = '发帖编辑器';
  const boardPicker = '#publish .form-section .search-warp input.search-box[placeholder="选择吧"]';
  const boardField = await waitForWithin(page, 50000, topicComposer, forum, '', '', 'board-picker', section);
  if (!boardField.selected) {
    await click(page, boardPicker, '');
    const boardOption = '#publish .search-bottom .forum-item .forum-card-title .name';
    await waitFor(page, (selector, board) => [...document.querySelectorAll(selector)].some(node =>
      node.getClientRects().length && node.innerText.trim() === board), boardOption, forum);
    await waitForWithin(page,10000, (sel,f)=>[...document.querySelectorAll(sel)].filter(x=>x.getClientRects().length&&x.innerText.trim()===f).length===1,boardOption,forum);
    await click(page, boardOption, forum);
  }
  if (section) {
    const option = await waitFor(page, topicComposer, forum, '', '', 'section-option', section);
    if (!option.selected) {
      await click(page, '#publish .form-section.flex-top > .plate-label-warp > .plate-label', section);
    }
  }
  await waitFor(page, topicComposer, forum, '', '', 'title', section);
  await page.call('Input.insertText', { text: title });
  await waitFor(page, topicComposer, forum, title, '', 'body', section);
  topicPhase = '正文输入';
  const plain = names.length ? body.slice(0,-names.map(t=>'#'+t+'#').join('').length) : body;
  if(!plain.trim() || plain+names.map(t=>'#'+t+'#').join('')!==body)throw Error('tag text mismatch');
  await page.call('Input.insertText', { text: plain });
  if(names.length)await attachNative(page,names,plain,useToolbar);
  topicPhase = '发布前核对';
  await waitFor(page, topicComposer, forum, title, body, 'submit', section, null, names);
  const media = attachment ? await attachTopicImage(page, attachment) : null;
  if (media) await waitFor(page, topicComposer, forum, title, body, 'submit', section, media.imageUrl,names);
  if (mode === 'preview') return report('preview_ready', { sent: false, ...sectionReceipt, ...(media ? { media } : {}) });
  if (mode !== 'publish') throw Error('topic publish mode required');
  if (await page.evalInPage(topicTitleOnBoard, title)) throw Error('same topic title already visible');
  await writeFile(file, JSON.stringify({ kind: 'topic', digest, ...(media ? { media } : {}) }), { mode: 0o600, flag: 'wx' });
  reserve();
  const button = await page.evalInPage(topicComposer, forum, title, body, 'submit', section, media?.imageUrl ?? null,names);
  if (!button) throw Error('topic composer changed before submission');
  page.replies.clear();
  await press(page, button);
  return report('pending_mcp_readback', { ...sectionReceipt, ...(media ? { media } : {}), ...await responseAfterClick(page, true) });
}

async function forumPublicationRules(page) {
  const section = tiebaJob.section || '';
  await openBoard(page);
  let sectionTab = '';
  if (section) {
    const destination = await waitForWithin(page, 30000, (section, forum) => {
      const options = [...document.querySelectorAll('.card-tab.frs-bar a.tab-item[href]')].filter(node =>
        node.getClientRects().length && node.innerText.trim() === section);
      if (options.length !== 1) return null;
      const url = new URL(options[0].href);
      if (url.origin !== location.origin || url.pathname !== '/f' || url.searchParams.get('kw') !== forum) return null;
      const tab = url.searchParams.get('tab');
      return /^\d{1,12}$/.test(tab || '') ? { href: url.href, tab } : null;
    }, section, forum);
    await navigate(page, destination.href);
    await waitForWithin(page, 35000, (section, tab) => {
      const item = document.getElementById('tab-' + tab);
      return new URL(location.href).searchParams.get('tab') === tab &&
        item?.classList.contains('active') && item.innerText.trim() === section;
    }, section, destination.tab);
    sectionTab = destination.tab;
  }
  const selector = '.frs-sidebar .view-rule.button-wrapper';
  await waitForWithin(page, 35000, selector => !!document.querySelector(selector)?.getClientRects().length, selector);
  const sectionData = await page.evalInPage(section => {
    const sectionRules = [], sectionRuleLinks = [];
    if (section) {
      const titles = /分区规则|分区公告|分区须知|版规|发帖须知/;
      const visible = node => node.getClientRects().length > 0;
      for (const node of document.querySelectorAll('main [class*="notice"], main [class*="announce"], [class*="plate-rule"], [class*="section-rule"]')) {
        const text = node.innerText?.trim() || '';
        if (visible(node) && text.length <= 900 && titles.test(text) && !sectionRules.includes(text)) sectionRules.push(text);
      }
      for (const link of document.querySelectorAll('a[href*="/p/"]')) {
        if (!visible(link) || !titles.test(link.innerText?.trim() || '')) continue;
        const url = new URL(link.href, location.origin);
        const tid = url.origin === location.origin && /^\/p\/([1-9]\d{6,18})$/.exec(url.pathname)?.[1];
        if (tid && !sectionRuleLinks.some(item => item.tid === tid)) sectionRuleLinks.push({ tid, title: link.innerText.trim() });
      }
    }
    return { sectionRules: sectionRules.slice(0, 6), sectionRuleLinks: sectionRuleLinks.slice(0, 3) };
  }, section);
  await page.call('Page.bringToFront').catch(() => {});
  await click(page, selector, '查看完整吧规');
  const forumRules = await waitForWithin(page, 25000, () => {
    const rules = [...document.querySelectorAll('.dialog-wrapper.rule-dialog .rule-detail')].filter(n => n.getClientRects().length);
    if (rules.length !== 1) return null;
    const text = rules[0].innerText.trim();
    return text.length && text.length < 15000 ? text : null;
  });
  return report('rules_verified', { section, sectionTab, forumRules, ...sectionData });
}

async function chooseImageFile(page, scope, path) {
  const [, expected, extension] = attachmentName.exec(path);
  const local=path.split("/").pop();
  const info=await lstat(local);
  if (!info.isFile() || info.size < 8 || info.size > 5 * 1024 * 1024) {
    throw Error('invalid reply image file');
  }
  const bytes=await readFile(local);
  const header = bytes.subarray(0, 12).toString('hex');
  const imageFormat = {
    jpg: /^ffd8ff/, jpeg: /^ffd8ff/, png: /^89504e470d0a1a0a/,
    gif: /^47494638(?:3761|3961)/, webp: /^52494646[0-9a-f]{8}57454250/,
  };
  if (!imageFormat[extension].test(header)) throw Error('reply image format mismatch');
  if (createHash('sha256').update(bytes).digest('hex') !== expected) {
    throw Error('reply image digest mismatch');
  }
  const button = await page.evalInPage((scope) => {
    const matches = [...document.querySelectorAll(scope + ' .action-btn')].filter(node => {
      const icon = node.querySelector('use');
      return (icon?.getAttribute('href') ?? icon?.getAttribute('xlink:href')) === '#img' &&
        node.getClientRects().length;
    });
    if (matches.length !== 1) return null;
    const [node] = matches;
    node.scrollIntoView({ block: 'center', inline: 'center' });
    const rect = node.getBoundingClientRect();
    const point = { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 };
    return node.contains(document.elementFromPoint(point.x, point.y)) ? point : null;
  }, scope);
  if (!button) throw Error('reply image control unavailable');
  await page.call('Page.setInterceptFileChooserDialog', { enabled: true });
  await press(page, button);
  const until = Date.now() + 5000;
  while (Date.now() < until && !page.fileChooser) await delay(100);
  if (!page.fileChooser) throw Error('reply image chooser unavailable');
  const {object}=await page.call('DOM.resolveNode',{backendNodeId:page.fileChooser});
  const set=await page.call('Runtime.callFunctionOn',{objectId:object.objectId,functionDeclaration:
   'function(b64,name,type){const d=new DataTransfer();d.items.add(new File([Uint8Array.from(atob(b64),x=>x.charCodeAt(0))],name,{type}));this.files=d.files;this.dispatchEvent(new Event("input",{bubbles:true}));this.dispatchEvent(new Event("change",{bubbles:true}));return true}',
    arguments:[{value:bytes.toString('base64')},{value:local},{value:'image/'+(extension==='jpg'?'jpeg':extension)}],returnByValue:true});
  if(!set.result?.value) throw Error('attachment failed');
  return expected;
}

async function attachTopicImage(page, path) {
  const digest = await chooseImageFile(page, '#publish', path);
  return await waitFor(page, function topicImageReady(filename, digest) {
    const images = [...document.querySelectorAll('#publish #tb-editor-content .ql-editor img.tb-plugin-image__img')];
    if (images.length !== 1 || !images[0].getClientRects().length || images[0].dataset.name !== filename) return null;
    const url = new URL(images[0].getAttribute('src'), location.href);
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password ||
        url.hostname !== 'tiebapic.baidu.com' || !/^\/forum\/pic\/item\//.test(url.pathname)) return null;
    url.protocol = 'https:';
    return { digest, imageCount: images.length, imageUrl: url.href };
  }, path.split('/').at(-1), digest);
}


const faceList = tiebaJob.inlineFaces || [];
function inlineMatches(selector,body,faces) {
  const visible=[...document.querySelectorAll(selector)].filter(el=>el.getClientRects().length);
  if(visible.length!==1 || visible[0].innerText.replace(/\uFEFF/g,'').trim()!==body)return false;
  const icons=[...visible[0].querySelectorAll('img')];
  return icons.length===faces.length && icons.every((img,i)=>img.matches('.tb-toolbar-emoji__img') &&
      img.alt===faces[i].name && new URL(img.src).pathname.split('/').pop().split('@')[0]===faces[i].id);
}

async function insertFaces(page,scope,selector) {
  for (const [i,face] of faceList.entries()) {
    if(await page.evalInPage(verificationVisible))throw Error('verification');
    const opened=await page.evalInPage(s=>{
      const edit=document.querySelector(s);
      const visible=n=>n.getClientRects().length;
      const panels=[...document.querySelectorAll('.emoji-wrapper .all-emoji')].filter(visible);
      if(panels.length===1)return true;
      const control=[...edit.querySelectorAll('.action-btn')].find(el=>{
        const use=el.querySelector('use');
        return (use?.getAttribute('href')??use?.getAttribute('xlink:href'))==='#emoji';
      });
      if(!control||!visible(control))return false;
      control.click();return true;
    },scope);
    if(!opened)throw Error('no inline editor');
    await waitFor(page,id=>[...document.querySelectorAll('.emoji-wrapper .all-emoji img')].some(img=>
      img.getClientRects().length&&new URL(img.src).pathname.split('/').pop().split('@')[0]===id),face.id);
    const done=await page.evalInPage(id=>{
      const items=[...document.querySelectorAll('.emoji-wrapper .all-emoji img')].filter(img=>
        img.getClientRects().length&&new URL(img.src).pathname.split('/').pop().split('@')[0]===id);
      if(items.length!==1)return false;
      items[0].click();return true;
    },face.id);
    if(!done)throw Error('inline editor changed');
    await waitFor(page,inlineMatches,selector,body,faceList.slice(0,i+1));
  }
  await page.evalInPage(s=>document.querySelector(s)?.focus(),selector);
}

async function attachReplyImage(page, scope, selector, path) {
  const expected = await chooseImageFile(page, scope, path);
  return await waitFor(page, function replyImageReady(scope, selector, body, parent, child, digest) {
    const editor = document.querySelector(scope);
    const text = editor?.querySelector('.ql-editor[contenteditable=true]');
    if (!text?.matches(selector) || text.innerText.replace(/\uFEFF/g,'').trim() !== body ||
        (parent && text.closest('.pb-comment-item')?.dataset.id !== parent) ||
        (child && text.closest('.pb-lzl-item')?.dataset.dshTarget !== child)) return null;
    const images = editor.querySelectorAll('.imgs img');
    if (images?.length !== 1 || !images[0].getClientRects().length) return null;
    const src = images[0].getAttribute('src');
    if (!src) return null;
    const url = new URL(src, location.href);
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password ||
        !/\.(?:baidu\.com|bdimg\.com|bcebos\.com)$/.test(url.hostname)) return null;
    const sourceProtocol = url.protocol;
    url.protocol = 'https:';
    return { digest, imageCount: images.length, sourceProtocol, imageUrl: url.href };
  }, scope, selector, body, parent ?? null, child ?? null, expected);
}

// The web client owns the request body and login session. Never copy tokens
// from the page or resubmit after any DOM/physical publish event.
async function sameWebUser(page, expected) {
  const identity = async () => {
    if (location.origin !== 'https://tieba.baidu.com') return null;
    const r = await fetch('/f/user/json_userinfo', { credentials: 'same-origin', redirect: 'error',
      cache: 'no-store', signal: AbortSignal.timeout(8000) });
    if (!r.ok) return null;
    const {data} = await r.json();
    if (Number(data?.is_login) !== 1 || !data?.user_portrait) return null;
    const bytes = new TextEncoder().encode(data.user_portrait.split('?')[0]);
    const hash = await crypto.subtle.digest('SHA-256', bytes);
    return Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, '0')).join('');
  };
  const result = await page.call('Runtime.evaluate', {
    expression: '(' + identity.toString() + ')()', awaitPromise: true, returnByValue: true,
  });
  return !result.exceptionDetails && result.result?.value === expected;
}


async function reply(page, file, reserve) {
  replyPhase = 'browser_thread';
  await openThread(page);
  replyPhase = 'browser_target';
  if (mode === 'readback') {
    if (parent || attachment || faceList.length) return report('pending_mcp_readback', { parent });
    const { before } = JSON.parse(await readFile(file, 'utf8'));
    const matches = (await page.evalInPage(topReplies, account, body)).filter(pid => !before.includes(pid));
    return matches.length === 1 ? report('verified', { pid: matches[0], parent, fresh: true }) : report('unknown');
  }
  const root = parent ? '.thread-container .pb-comment-item[data-id="' + parent + '"]' : '';
  let scope = '.pc-pb-reply-box';
  if (parent) {
    const target = child ? root + ' .pb-lzl-item[data-dsh-target="' + child + '"]' : root;
    const author = await nestedAuthor(page, root);
    replyPhase = 'browser_editor';
    await openControl(page, target + ' > .comment-content > .pc-pb-comments-desc .reply-container .reply', '回复');
    try {
      await waitFor(page, function locateReplyEditor(author, floor, child, key) {
        const edits = [...document.querySelectorAll('.pc-pb-reply-box .ql-editor[contenteditable=true]')]
          .filter(node => node.getClientRects().length && node.closest('.pb-comment-item')?.dataset.id === floor &&
             node.dataset.placeholder?.replace(/^回复\s*/, '').trim() === author);
        if (edits.length !== 1) return false;
        const nested = edits[0].closest('.pb-lzl-item');
        if (child && (!nested || nested.dataset.dshTarget !== child ||
            (nested.__vue__?.$props?.commentData?.id != null &&
             String(nested.__vue__.$props.commentData.id) !== child))) return false;
        if (!child && nested) return false;
        edits[0].closest('.pc-pb-reply-box').dataset.dshEditor = key;
        return true;
      }, author, parent, child ?? null, key);
    } catch (error) {
      const editors = await page.evalInPage(() => [...document.querySelectorAll('.ql-editor[contenteditable=true]')]
        .filter(node => node.getClientRects().length).map(node => ({ placeholder: node.dataset.placeholder,
          floor: node.closest('.pb-comment-item')?.dataset.id ?? null,
        })));
      throw Error(error.message + ' ' + JSON.stringify(editors));
    }
    scope = '.pc-pb-reply-box[data-dsh-editor="' + key + '"]';
  } else {
    scope = '.pc-pb-reply-box:not(.pb-comment-item .pc-pb-reply-box)';
    replyPhase = 'browser_editor';
    await openControl(page, scope + ' .reply-input .box', '参与讨论涨经验 去APP回复经验更多');
  }
  const selector = scope + ' .ql-editor[contenteditable=true]';
  await waitFor(page, selector => [...document.querySelectorAll(selector)].filter(node => node.getClientRects().length).length === 1, selector);
  if (!parent && kind !== 'water' && (await page.evalInPage(topReplies, account, body)).length) {
    throw Error('same reply already visible');
  }
  const before = await page.evalInPage(() => [...document.querySelectorAll('.thread-container .pb-comment-item[data-id]')].map(el => el.dataset.id));
  const focused = await page.evalInPage(selector => {
    const edit = [...document.querySelectorAll(selector)].find(node => node.getClientRects().length);
    if (!edit || edit.innerText.trim()) return false;
    edit.focus();
    return document.activeElement === edit;
  }, selector);
  if (!focused) throw Error('reply editor unavailable or has content');
  await page.call('Input.insertText', { text: body });
  await waitFor(page, (selector, body) => document.activeElement?.matches(selector) && document.activeElement.innerText.trim() === body, selector, body);
  if (child && !(await page.evalInPage((selector, child, parent, exact) => {
    const node = document.querySelector(selector);
    const row = node?.closest('.pb-lzl-item');
    const props = row?.__vue__?.$props;
    return node === document.activeElement && row?.dataset.dshTarget === child &&
      row.closest('.pb-comment-item')?.dataset.id === parent &&
      (props?.commentData?.id != null
        ? String(props.commentData.id) === child && String(props.pid) === parent
        : !exact);
  }, selector, child, parent, !!tiebaJob.exactChildIdRequired))) throw Error('nested editor target changed');
  if(faceList.length){
    replyPhase='browser_inline';
    await insertFaces(page,scope,selector);
  }
  replyPhase = 'browser_attachment';
  const media = attachment ? await attachReplyImage(page, scope, selector, attachment) : null;
  replyPhase = 'browser_preflight';
  if (await page.evalInPage(verificationVisible).catch(() => false)) {
    if (!autoFallback) page.keepOpen();
    return report('blocked_before_click', { reason: 'captcha', verification: true });
  }
  if (!await sameWebUser(page, input.profile)) return report('blocked_before_click',{reason:'account_mismatch'});
  if (faceList.length && !await page.evalInPage(inlineMatches,selector,body,faceList)) throw Error('inline verification failed');
  const webForm = tiebaJob.via === 'web_form';
  const button = webForm ? null : await controlPoint(page, scope + ' .publish-btn', '发布');
  if (mode === 'preview') return report('preview_ready', { parent, child, sent: false, inlineFaces:faceList, ...(media ? { media } : {}) });
  await writeFile(file, JSON.stringify({ before, tid, parent, child, ...(media ? { media } : {}) }), { mode: 0o600, flag: 'wx' });
  reserve();
  await publicationCheckpoint(file,'dispatch_started');
  dispatchStarted=true;
  if (webForm) {
    const clicked = await formClick(page, scope + ' .publish-btn', '发布');
    if (clicked === 'not_ready' || clicked === 'mouse_required') {
      const point = await controlPoint(page, scope + ' .publish-btn', '发布');
      await press(page, point);
    }
  } else {
    await press(page,button);
  }
  replyPhase = 'browser_response';
  await publicationCheckpoint(file, 'dispatch_returned');
  const ack = await responseAfterClick(page);
  if (ack.verification && !autoFallback) page.keepOpen();
  await publicationCheckpoint(file, 'response_observed', ack);
  return report('pending_mcp_readback', { parent, ...ack });
}

async function verifyTopicSection(page) {
  const candidate = tiebaJob.candidateTid;
  if (!section || !sectionTab || !id.test(candidate)) throw Error('invalid topic section readback');
  await openBoard(page, sectionTab);
  await waitForWithin(page, 22000, topicTabEvidence, forum, section, sectionTab);
  await waitForWithin(page, 18000, (expected, candidate, section) => {
    const target = '/p/' + candidate;
    const expectedLabel = section + ' | ' + expected;
    return [...document.querySelectorAll('a[href]')].some(link => {
      if (!link.getClientRects().length) return false;
      const url = new URL(link.href, location.origin);
      if (url.origin !== location.origin || url.pathname !== target) return false;
      return link.innerText.split(/\r?\n/).some(line => {
        const text = line.trim().replace(/\s+/g, ' ');
        return text === expected || text === expectedLabel;
      });
    });
  }, title, candidate, section);
  topicPhase = '话题回读';
  const names=topicNames();
  if(names.length)await verifyNative(page,candidate,names);
  report('section_verified', { tid: candidate, section, sectionTab,nativeTopics:names });
}

function likeControl(parent, child, name, wantPoint) {
  let options;
  const sprite = use => use.getAttribute('href') || use.getAttribute('xlink:href');
  const icons = button => [...button.querySelectorAll('use')].map(sprite);
  const available = button => button.getClientRects().length && !button.closest('[aria-disabled="true"]') &&
    !button.classList.contains('button-wrapper-disabled');
  if (!parent) {
    options = [...document.querySelectorAll('.action-item')].filter(button => available(button) &&
      icons(button).some(href => ['#agree_pb', '#agree_done_pb'].includes(href)));
  } else {
    const floor = document.querySelector('.thread-container .pb-comment-item[data-id="' + parent + '"]');
    if (!floor || floor.parentElement.closest('.pb-comment-item')) return null;
    const row = child ? floor.querySelector('.pb-lzl-item[data-dsh-target="' + child + '"]') : floor;
    if (!row || row.querySelector(':scope > .user-info .head-name')?.innerText.trim() !== name) return null;
    options = [...row.querySelectorAll('.zan-container')].filter(button => available(button) &&
      (child ? button.closest('.pb-lzl-item') === row :
        !button.closest('.pb-lzl-item') && button.closest('.pb-comment-item') === row));
  }
  if (options.length !== 1) return null;
  const button = options[0];
  const active = icons(button).filter(href => ['#agree_done_pb', '#agree_done'].includes(href));
  const inactive = icons(button).filter(href => ['#agree_pb', '#agree_comment'].includes(href));
  if (active.length + inactive.length !== 1) return null;
  const count = button.innerText.trim();
  const state = { selected: active.length === 1, count };
  if (!wantPoint || state.selected) return state;
  button.scrollIntoView({ block: 'center' });
  const rect = button.getBoundingClientRect();
  const x = rect.x + rect.width / 2;
  const y = rect.y + rect.height / 2;
  return button.contains(document.elementFromPoint(x, y)) ? { ...state, x, y } : null;
}

async function like(page, file, reserve) {
  const who = tiebaJob.recipient;
  const getState = async () => {
    await openThread(page);
    if (child) {
      const selector = '.thread-container .pb-comment-item[data-id="' + parent + '"]';
      await nestedAuthor(page, selector);
    }
    return waitForWithin(page, 18000, likeControl, parent ?? null, child ?? null, who, false);
  };
  const before = await getState();
  if (mode === 'preview') {
    return report('preview_ready', { selected: before.selected, count: before.count, sent: false });
  }
  if (mode !== 'publish') throw Error('invalid like mode');
  if (before.selected) return report('already_liked');
  const point = await page.evalInPage(likeControl, parent ?? null, child ?? null, who, true);
  if (!point || point.selected) throw Error('exact unselected like control unavailable');
  await writeFile(file, JSON.stringify({ kind: 'like', tid, parent, child }), { mode: 0o600, flag: 'wx' });
  reserve();
  const confirmed = await page.evalInPage(likeControl, parent ?? null, child ?? null, who, true);
  if (!confirmed || confirmed.selected) throw Error('like control changed before dispatch');
  await press(page, confirmed);
  await delay(1800);
  const after = await getState();
  if (!after.selected) return report('unconfirmed', { countBefore: before.count, countAfter: after.count });
  return report('verified', { countBefore: before.count, countAfter: after.count });
}

async function topicCatalog(page) {
  await openBoard(page);
  const sections = await waitForWithin(page, 25000, forum => {
    const rows = [...document.querySelectorAll('.card-tab.frs-bar a.tab-item[href]')].flatMap(node => {
      if (!node.getClientRects().length) return [];
      const url = new URL(node.href, location.origin);
      const tab = url.searchParams.get('tab');
      const name = node.innerText.trim();
      return (/^[1-9][0-9]{0,18}$/.test(tab || '') && name && url.origin === location.origin &&
        url.pathname === '/f' && url.searchParams.get('kw') === forum) ? [{ name, tab }] : [];
    });
    return rows.length ? rows : null;
  }, forum);
  report('catalog_verified', { sections });
}

if (typeof forum !== 'string' || !forum.trim() || forum.length > 100 || /[\p{Cc}]/u.test(forum) ||
    !['preview', 'publish', 'readback', 'rules', 'topic_section', 'topic_catalog'].includes(mode) || !/^[a-z0-9-]{1,90}$/.test(key) ||
    !['ordinary', 'water', 'followup', 'sign', 'topic', 'like'].includes(kind) ||
    (!['sign', 'topic', 'like'].includes(kind) && (!id.test(tid) || !title || !body || body.length > 140)) ||
    (kind === 'like' && (!id.test(tid) || !title || !tiebaJob.recipient ||
        !['preview', 'publish'].includes(mode) || (child && !tiebaJob.exactChildIdRequired))) ||
    (kind === 'topic' && mode !== 'topic_catalog' && (tid || parent || child || ownParent ||
      (section != null && (typeof section !== 'string' || !section || section !== section.trim() ||
         [...section].length > 40 || /[\p{Cc}\p{Zl}\p{Zp}]/u.test(section))) ||
      (sectionTab != null && (!section || typeof sectionTab !== 'string' || !/^[1-9][0-9]{0,18}$/.test(sectionTab))) ||
      typeof title !== 'string' || typeof body !== 'string' ||
      [...title].length < 5 || [...title].length > 31 || title !== title.trim() || /[\p{Cc}\p{Zl}\p{Zp}]/u.test(title) ||
      !body || [...body].length > 4000 || body !== body.trim() || /\p{Cc}/u.test(body.replace(/\n/g, '')))) ||
    (attachment != null && (typeof attachment !== 'string' || !attachmentName.test(attachment) ||
      !['ordinary', 'water', 'followup', 'topic'].includes(kind))) ||
    (parent && !id.test(parent)) || (child && (!parent || !id.test(child) || !childName || !childText))) throw Error('invalid browser job');

if (kind==='water' && (body!=='3'||faceList.length||attachment)) throw Error('water must be plain');
if (isReply && body.includes('#(')) throw Error('invalid inline text');
const slot = autoFallback ? (tiebaJob.webReceiptAttempt ?? 1) : 1;
if (!Number.isInteger(slot) || slot < 1 || slot > 6) throw Error('invalid reply attempt');
const file = 'v2-' + key + (slot > 1 ? '.web-' + slot : '') + '.attempt.json';
let page;
let reserved = false;
const startedAt = Date.now();
try {
  page = await openIsolated();
  replyPhase='browser_account';
  await loadAccountPage(page);
  if (!await sameWebUser(page,input.profile)) throw Error('identity mismatch');
  if(isReply)page.observeReply();
  if (kind !== 'sign' && mode !== 'readback') {
    await page.call('Page.bringToFront').catch(() => {});
  }
  if (mode === 'topic_catalog' && kind === 'topic') await topicCatalog(page);
  else if (mode === 'topic_section' && kind === 'topic') { topicPhase = '分区回读'; await verifyTopicSection(page); }
  else if (mode === 'rules' && kind === 'topic') await forumPublicationRules(page);
  else if (mode === 'rules') throw Error('rules mode requires topic');
  else if (kind === 'sign') await sign(page, file);
  else if (kind === 'topic') {
    const prepare = useToolbar => topic(page, file, () => { reserved = true; }, useToolbar);
    try {
      await prepare(false);
    } catch (error) {
      // These phases precede both receipt reservation and the publish click.
      const receipt = reserved || await readFile(file).then(() => true, e => e.code !== 'ENOENT');
      const challenge = error.message === 'verification' || page.verificationStarted ||
        await page.evalInPage(verificationVisible).catch(() => true);
      if (!canReopenEditor(topicPhase, receipt, challenge, Date.now() - startedAt)) throw error;
      await page.close();
      topicPhase = '账号页';
      page = await openIsolated();
      await loadAccountPage(page);
      if (!await sameWebUser(page, input.profile)) throw Error('identity mismatch');
      await page.call('Page.bringToFront').catch(() => {});
      await prepare(true);
    }
  }
  else if (kind === 'like') await like(page, file, () => { reserved = true; });
  else await reply(page, file, () => { reserved = true; });
} catch (error) {
  const attempted = reserved || (mode !== 'preview' && await readFile(file).then(() => true, () => false));
  if (!page && !isReply) throw error;
  if(page && (page.verificationStarted || await page.evalInPage(verificationVisible).catch(()=>false))) {
    if (kind !== 'topic' && !autoFallback) page.keepOpen();
    report(attempted?'unknown':'blocked_before_click',{reason:'captcha',verification:true});
  } else {
    const reason = error.message === 'identity mismatch' ? 'account_mismatch'
      : error.message === 'same reply already visible' ? 'already_visible'
      : 'browser_operation_failed';
    report(attempted || mode === 'readback' ? 'unknown' : 'blocked_before_click', { reason, ...(kind === 'topic' ? {topicPhase} : {}) });
  }
} finally {
  if (page) await page.close();
}
