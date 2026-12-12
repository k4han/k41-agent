import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { protocolFixture } from './protocol-fixture.mjs';

const staticRoot = process.argv[2] || fileURLToPath(new URL('../../static/', import.meta.url));
const executable = process.env.BROWSER_EXECUTABLE || [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
].find(candidate => fs.existsSync(candidate));
assert.ok(executable, 'Set BROWSER_EXECUTABLE to run browser checks.');

const history = Object.fromEntries(['first', 'second'].map((id, index) => [id, {
  thread_id: id, title: `${id} conversation`, active_checkpoint_id: `${id}-checkpoint`,
  platform: 'api', user_id: 'dashboard', agent_name: 'default', provider: 'test',
  model: `model-${index ? 'b' : 'a'}`, workspace: null,
  messages: [{ id: `${id}-user`, role: 'user', content: `${id} original prompt` }],
}]));
history.legacy = {
  ...structuredClone(history.first), thread_id: 'legacy', title: 'Legacy conversation', model: '',
};
const fixtures = {
  '/dashboard-api/catalog': { backends: [] },
  '/dashboard-api/agents/cards': { cards: [
    { name: 'default', display_name: 'Default', provider: 'test', model: 'model-a', valid: true },
    { name: 'alternate', display_name: 'Alternate', provider: 'test', model: 'model-c', valid: true },
    { name: 'custom', display_name: 'Custom', provider: 'test', model: 'configured-custom-model', valid: true },
    { name: 'unavailable', display_name: 'Unavailable', provider: 'removed', model: 'removed-model', valid: true },
    { name: 'opencode', display_name: 'OpenCode', graph_type: 'acp_agent', provider: '', model: '', acp: { agent: 'opencode', config_options: {} }, valid: true },
  ] },
  '/dashboard-api/agents/providers': {
    provider_names: ['test'], default_provider: 'test', default_model: 'model-b',
    model_catalogs: [{ provider: 'test', default_model: 'model-b', models: ['a', 'b', 'c'].map(id => ({
      id: `model-${id}`, label: `Model ${id.toUpperCase()}`,
      context_window: id === 'a' ? 64000 : 128000,
      reasoning_effort_levels: ['low', 'high'], reasoning_effort_default: id === 'b' ? 'high' : 'low',
    })) },
    { provider: 'backup', default_model: 'model-a', models: [{ id: 'model-a', label: 'Backup model A' }] },
    { provider: '@pool', default_model: '', models: [{ id: 'fallback-pool', label: 'Fallback pool' }] }],
  },
  '/dashboard-api/workspace/default': { workspace: null },
};
const responses = new Map();
const sentMessages = [];
const reconnects = [];
const writes = [];
const backgroundSnapshots = [];
const pendingForks = [];
const queuePath = '/v2/api/chat/queued/message-queue';
let queueSnapshot;
let pendingQueueResponse;
let queueEditConflicts = 0;
let delayedHistory;
let holdHistory = false;
let holdProviderOptions = false;
let delayedProviderOptions;
let holdActionsFor;
let delayedActions;
const deferredActionRequests = [];
const pagedHistoryStarts = [];
let workspaceResolution;
let holdSessions = false;
const delayedSessions = [];
let scheduledSession;
let sessionEvents;
const acpProbes = [];
const acpStatus = { display_name: 'OpenCode', auth: { signed_in: true, config_options: [
  { id: 'model', name: 'Model', category: 'model', current_value: 'model-b',
    options: ['model-a', 'model-b'].map(value => ({ value, name: value })) },
] } };
function openQueueStream(res) {
  res.writeHead(200, { 'Content-Type': 'application/x-ndjson', 'X-Thread-ID': 'queued', 'X-Run-ID': queueSnapshot.run_id });
  res.flushHeaders();
  protocolFixture(res, 'queued');
  responses.set('queued', res);
  res.write(JSON.stringify({ ...queueSnapshot, type: 'chat_queue' }) + '\n');
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  if (queueSnapshot && (url.pathname === queuePath || url.pathname.startsWith(`${queuePath}/`))) {
    let body = '';
    for await (const chunk of req) body += chunk;
    const payload = body ? JSON.parse(body) : {};
    const [id, action] = url.pathname.slice(queuePath.length + 1).split('/');
    const message = queueSnapshot.messages.find(entry => entry.id === id);
    if (req.method === 'POST' && !id) {
      assert.equal(payload.run_id, queueSnapshot.run_id);
      queueSnapshot.messages.push({ ...payload, revision: 0, priority: false, sending: false });
    } else if (req.method === 'PATCH' && message) {
      if (payload.revision !== message.revision) {
        queueEditConflicts += 1;
        res.writeHead(409, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ detail: 'The queued message changed.' }));
        return;
      }
      Object.assign(message, { text: payload.text, revision: message.revision + 1 });
    } else if (action === 'send-now' && message) {
      assert.equal(payload.revision, message.revision);
      assert.equal(payload.permission_mode, sentMessages.at(-1).permission_mode);
      Object.assign(message, { priority: true, revision: message.revision + 1 });
    } else if (req.method === 'DELETE' && message) {
      queueSnapshot.messages = queueSnapshot.messages.filter(entry => entry.id !== id);
    }
    if (req.method !== 'GET') queueSnapshot.revision += 1;
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify(queueSnapshot));
    return;
  }
  if (url.pathname === '/dashboard-api/acp/agents/opencode') {
    res.setHeader('Content-Type', 'application/json');
    if (url.searchParams.has('cwd')) acpProbes.push(res);
    else res.end(JSON.stringify(acpStatus));
    return;
  }
  if (url.pathname === '/dashboard-api/workspace/runtime/acp-created') {
    const execution = history['acp-created'].workspace;
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ workspace: { execution, scope: { key: 'acp-created', kind: 'local', label: 'ACP temporary workspace', metadata: {} } }, runtime: null }));
    return;
  }
  if (req.method === 'POST' && url.pathname.endsWith('/fork')) {
    let body = '';
    for await (const chunk of req) body += chunk;
    pendingForks.push({ res, payload: JSON.parse(body), path: url.pathname });
    return;
  }
  if (url.pathname === '/dashboard-api/sessions/events') {
    res.writeHead(200, { 'Content-Type': 'text/event-stream' });
    sessionEvents = res;
    res.write(`event: snapshot\ndata: ${JSON.stringify({ sessions: scheduledSession ? [scheduledSession] : [] })}\n\n`);
    return;
  }
  if (url.pathname === '/scheduler/runs') {
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({ runs: [], total: 0 }));
    return;
  }
  if (url.pathname === '/dashboard-api/background-task-events') {
    const threadId = url.searchParams.get('thread_id');
    backgroundSnapshots.push(threadId);
    res.writeHead(200, { 'Content-Type': 'text/event-stream' });
    const snapshot = { ...history[threadId], messages: [{ role: 'assistant', content: `${threadId} background snapshot` }] };
    res.end(`event: snapshot\ndata: ${JSON.stringify(snapshot)}\n\nevent: done\ndata: {}\n\n`);
    return;
  }
  if (url.pathname.startsWith('/v2/api/chat/events')) {
    let body = '';
    for await (const chunk of req) body += chunk;
    const payload = JSON.parse(body);
    if (url.pathname.endsWith('/reconnect')) reconnects.push(payload);
    else sentMessages.push(payload);
    if (queueSnapshot && payload.new_thread && payload.message === 'Initial queue conversation prompt') {
      assert.equal(payload.enable_message_queue, true);
      pendingQueueResponse = res;
      return;
    }
    if (payload.thread_id === 'queued') {
      assert.ok(url.pathname.endsWith('/reconnect'));
      assert.equal(payload.run_id, queueSnapshot.run_id);
      openQueueStream(res);
      return;
    }
    res.writeHead(200, { 'Content-Type': 'application/x-ndjson' });
    res.flushHeaders();
    protocolFixture(res, payload.thread_id);
    responses.set(payload.thread_id || 'pending', res);
    if (payload.thread_id && payload.thread_id !== 'scheduled' && payload.thread_id !== 'github-live') {
      res.write(JSON.stringify({ type: 'message', content: `${payload.thread_id} live response` }) + '\n');
    }
    return;
  }
  if (url.pathname === '/dashboard-api/workspace/resolve') {
    workspaceResolution = res;
    res.setHeader('Content-Type', 'application/json');
    return;
  }
  if (url.pathname.startsWith('/dashboard-api/')) {
    if (req.method !== 'GET' && url.pathname !== '/dashboard-api/chat-presence') {
      writes.push({ method: req.method, path: url.pathname });
    }
    res.setHeader('Content-Type', 'application/json');
    res.setHeader('X-CSRF-Token', 'switching-test-csrf');
    if (holdSessions && url.pathname === '/dashboard-api/sessions') {
      delayedSessions.push(res);
      return;
    }
    if (url.pathname === '/dashboard-api/sessions') {
      res.end(JSON.stringify({ sessions: scheduledSession ? [scheduledSession] : [] }));
      return;
    }
    const thread = history[url.pathname.slice('/dashboard-api/chat-history/'.length)];
    if (url.pathname.startsWith('/dashboard-api/chat-history/') && thread) {
      const view = url.searchParams.get('view');
      if (view === 'actions') {
        const end = Math.min(thread.messages.length, Number(url.searchParams.get('before') ?? thread.messages.length));
        const start = Math.max(0, end - Number(url.searchParams.get('limit') || 100));
        const actions = thread.messages.slice(start, end).flatMap(({ message_index, source_checkpoint_id, parent_checkpoint_id, branch }) =>
          message_index === undefined ? [] : [{ message_index, source_checkpoint_id, parent_checkpoint_id, branch }]);
        const payload = { thread_id: thread.thread_id, active_checkpoint_id: thread.active_checkpoint_id, start, end, actions };
        if (thread.thread_id === 'deferred') deferredActionRequests.push(payload);
        if (holdActionsFor === thread.thread_id) delayedActions = { res, payload };
        else res.end(JSON.stringify(payload));
        return;
      }
      if (thread.thread_id === 'paged' && view === 'messages') {
        const end = Number(url.searchParams.get('before') ?? thread.messages.length);
        const start = Math.max(0, end - 60);
        pagedHistoryStarts.push(start);
        res.end(JSON.stringify({ ...thread, messages: thread.messages.slice(start, end),
          has_more: start > 0, next_before: start || null }));
        return;
      }
      const payload = view === 'messages' ? {
        ...thread, messages: thread.messages.map(({ message_index, source_checkpoint_id, parent_checkpoint_id, branch, ...message }) => message),
      } : thread;
      if (holdHistory && thread.thread_id === 'first') {
        delayedHistory = { res, payload: structuredClone(payload) };
        return;
      }
      res.end(JSON.stringify(payload));
    } else if (url.pathname === '/dashboard-api/chat-history') {
      res.end(JSON.stringify({ threads: Object.values(history) }));
    } else if (url.pathname === '/dashboard-api/nav-projects') {
      res.end(JSON.stringify({ projects: [{ key: 'no-workspace', label: 'No workspace', threads: Object.values(history).slice(0, 4) }], has_more: false, next_cursor: null }));
    } else if (holdProviderOptions && url.pathname === '/dashboard-api/agents/providers') {
      delayedProviderOptions = res;
    } else {
      res.end(JSON.stringify(fixtures[url.pathname] || { sessions: [], threads: [], tools: [] }));
    }
    return;
  }
  const relative = url.pathname.startsWith('/dashboard-assets/') ? url.pathname.slice('/dashboard-assets/'.length) : 'index.html';
  const target = path.resolve(staticRoot, relative);
  if (!target.startsWith(path.resolve(staticRoot) + path.sep)) { res.writeHead(403); res.end(); return; }
  try {
    res.setHeader('Content-Type', { '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html' }[path.extname(target)] || 'application/octet-stream');
    res.end(fs.readFileSync(target));
  } catch { res.writeHead(404); res.end(); }
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const base = `http://127.0.0.1:${server.address().port}`;
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'k41-chat-switching-'));
const browser = spawn(executable, ['--headless=new', '--disable-gpu', '--no-first-run', '--disable-background-networking', '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank'], { windowsHide: true, stdio: 'ignore' });
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(callback, label, timeout = 15000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (await callback()) return;
    await delay(50);
  }
  throw new Error(`Timeout: ${label}`);
}

let ws, call;
try {
  const portFile = path.join(profile, 'DevToolsActivePort');
  await until(() => fs.existsSync(portFile), 'browser debugger');
  const port = Number(fs.readFileSync(portFile, 'utf8').split('\n')[0]);
  const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  ws = new WebSocket(targets.find(target => target.type === 'page').webSocketDebuggerUrl);
  await new Promise(resolve => ws.addEventListener('open', resolve, { once: true }));
  let sequence = 0;
  const pending = new Map();
  const exceptions = [];
  call = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++sequence;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
  ws.addEventListener('message', event => {
    const message = JSON.parse(event.data);
    if (message.id) {
      const entry = pending.get(message.id);
      pending.delete(message.id);
      if (message.error) entry?.reject(new Error(message.error.message)); else entry?.resolve(message.result);
    }
    if (message.method === 'Runtime.exceptionThrown') exceptions.push(message.params.exceptionDetails);
  });
  ws.addEventListener('close', () => {
    for (const entry of pending.values()) entry.reject(new Error('Browser closed'));
    pending.clear();
  });
  const js = async expression => {
    const result = await call('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
    return result.result.value;
  };
  const navigate = async href => {
    await js(`(() => { const link = document.createElement('a'); link.href = ${JSON.stringify(href)}; document.body.append(link); link.click(); link.remove(); })()`);
    await until(() => js(`location.pathname + location.search === ${JSON.stringify(href)}`), `navigate to ${href}`);
  };
  const model = () => js('document.querySelector(".agent-model-badge-model")?.textContent');
  const threadRunning = id => js(`document.querySelector(${JSON.stringify(`a[href="/c/${id}"]`)})?.closest('.nav-history-item').classList.contains('running')`);
  const effort = () => js('document.querySelector(".agent-model-badge-effort")?.textContent');
  const loaded = () => until(() => js('document.querySelector(".chat-prompt-input")?.disabled === false && !!document.querySelector(".agent-model-picker-wrapper")'), 'conversation and chat options loaded');
  const completed = () => until(() => js('!!document.querySelector(".chat-composer-send") && document.querySelector(".chat-prompt-input")?.disabled === false'), 'response completed');
  const send = async message => {
    const count = sentMessages.length;
    await js(`(() => {
      const input = document.querySelector('.chat-prompt-input'); input.value = ${JSON.stringify(message)};
      input.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('button[aria-label="Send message"]').click();
    })()`);
    await until(() => sentMessages.length === count + 1, 'message sent');
  };
  const preference = () => js('JSON.parse(localStorage.getItem("k41.dashboard.lastChatModel"))');
  const reload = async () => {
    const previousTimeOrigin = await js('performance.timeOrigin');
    await call('Page.reload');
    await until(() => js(`performance.timeOrigin !== ${previousTimeOrigin} && document.readyState === 'complete'`), 'page reloaded');
    await loaded();
  };
  const selectModel = async (id, provider = 'test') => {
    await js('document.querySelector(".model-picker-trigger").click()');
    await until(() => js('!!document.querySelector(".model-item-select")'), 'model menu');
    const modelId = provider === 'test' ? `model-${id}` : id;
    await js(`Array.from(document.querySelectorAll('.model-item-row')).find(el => el.dataset.provider === ${JSON.stringify(provider)} && el.dataset.modelId === ${JSON.stringify(modelId)}).querySelector('.model-item-select').click()`);
  };
  const selectAgent = async name => {
    await js('document.querySelector(".agent-picker-trigger").click()');
    await until(() => js('!!document.querySelector(".agent-card-item")'), 'agent menu');
    await js(`Array.from(document.querySelectorAll('.agent-card-item')).find(el => el.textContent.trim() === ${JSON.stringify(name)}).click()`);
  };
  const selectCustomModel = async identifier => {
    await js('document.querySelector(".model-picker-trigger").click()');
    await until(() => js('!!document.querySelector(".agent-model-search-input")'), 'model search');
    await js(`(() => {
      const input = document.querySelector('.agent-model-search-input');
      input.value = ${JSON.stringify(identifier)};
      input.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);
    await until(() => js('!!document.querySelector(".model-item-custom")'), 'custom model option');
    await js('document.querySelector(".model-item-custom").click()');
  };
  const selectEffort = async label => {
    await js('document.querySelector(".model-picker-trigger").click()');
    await until(() => js('!!document.querySelector(".model-item-row.selected .model-item-effort-trigger")'), 'effort menu trigger');
    await js('document.querySelector(".model-item-row.selected .model-item-effort-trigger").click()');
    await until(() => js('!!document.querySelector(".model-effort-option")'), 'effort menu');
    await js(`Array.from(document.querySelectorAll('.model-effort-option')).find(el => el.textContent.trim() === ${JSON.stringify(label)}).click()`);
    await until(async () => await effort() === label, 'effort selected');
  };
  const finish = (id, content) => {
    history[id].messages.push({ id: `${id}-answer`, role: 'assistant', content });
    responses.get(id).end(JSON.stringify({ type: 'message', content: ` ${content}` }) + '\n');
    responses.delete(id);
  };

  await call('Page.enable');
  await call('Runtime.enable');
  holdProviderOptions = true;
  await call('Page.navigate', { url: base + '/c/legacy' });
  await until(() => delayedProviderOptions && js(`document.querySelector('.transcript .message.user')?.textContent.includes('first original prompt')`), 'history before provider options');
  const sendCountBeforeOptions = sentMessages.length;
  assert.equal(await js(`(() => {
    window.historyBeforeOptions = document.querySelector('.transcript .message.user');
    const input = document.querySelector('.chat-prompt-input');
    input.value = 'Draft while loading';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    return document.querySelector('.chat-composer-send')?.disabled;
  })()`), true, 'sending stays disabled while chat options load');
  assert.equal(sentMessages.length, sendCountBeforeOptions);
  delayedProviderOptions.statusCode = 503;
  delayedProviderOptions.end(JSON.stringify({ detail: 'Chat options are temporarily unavailable.' }));
  delayedProviderOptions = undefined;
  const retryOptions = 'document.querySelector(".chat-composer .thread-banner-error button")';
  await until(() => js(`!!${retryOptions}`), 'chat options retry');
  assert.equal(await js('window.historyBeforeOptions === document.querySelector(".transcript .message.user")'), true);
  await js(`${retryOptions}.click()`);
  await until(() => delayedProviderOptions, 'provider options retry request');
  holdProviderOptions = false;
  delayedProviderOptions.end(JSON.stringify(fixtures['/dashboard-api/agents/providers']));
  delayedProviderOptions = undefined;
  await loaded();
  assert.equal(await js('window.historyBeforeOptions === document.querySelector(".transcript .message.user")'), true);
  assert.equal(await js('document.querySelector(".chat-prompt-input").value'), 'Draft while loading');
  assert.equal(await model(), 'model-a', 'an omitted model inherits the agent model before provider defaults');
  assert.equal(await effort(), 'Low', 'effort defaults belong to the effective agent model');
  assert.equal(await js('document.querySelector(".cw-tokens-value").textContent.includes("/ 64K tokens")'), true, 'context capacity belongs to the effective agent model');
  await send('Continue without a model override');
  assert.equal(sentMessages.at(-1).model, undefined);
  assert.equal(sentMessages.at(-1).reasoning_effort, 'low');
  finish('legacy', 'legacy completed');
  await completed();
  assert.deepEqual(await preference(), { agentName: 'default', provider: 'test', model: 'model-a' }, 'remember the agent and effective model when the request omits an override');
  await navigate('/chat');
  await loaded();
  assert.equal(await model(), 'model-a');
  await reload();
  assert.equal(await model(), 'model-a', 'new chats keep the last sent model across reloads');
  await selectModel('c');
  assert.deepEqual(await preference(), { agentName: 'default', provider: 'test', model: 'model-a' }, 'an unsent selection does not change the preference');
  await navigate('/c/second');
  await loaded();
  assert.equal(await model(), 'model-b', 'history keeps its own model');
  await navigate('/chat');
  await loaded();
  assert.equal(await model(), 'model-a', 'opening history does not change the next new chat');

  await navigate('/c/first');
  await loaded();
  assert.equal(await model(), 'model-a');
  await selectModel('c');
  await navigate('/c/second');
  await loaded();
  assert.equal(await model(), 'model-b');
  await navigate('/c/first');
  await loaded();
  assert.equal(await model(), 'model-c', 'unsent model selection belongs to its conversation');
  await send('first new prompt');
  assert.equal(sentMessages.at(-1).model, 'model-c');
  assert.deepEqual(await preference(), { agentName: 'default', provider: 'test', model: 'model-c' });
  await navigate('/settings/appearance');
  await navigate('/c/first');
  await loaded();
  assert.equal(await model(), 'model-c', 'running selection survives a page remount and stale history');
  await navigate('/c/second');
  await loaded();
  await send('second new prompt');
  assert.equal(sentMessages.at(-1).model, 'model-b');
  await navigate('/chat');
  await loaded();
  assert.equal(await model(), 'model-b', 'new chats inherit the latest send while older chats are streaming');
  await navigate('/c/second');
  await loaded();
  responses.get('first').write(JSON.stringify({ type: 'error', code: 'recursion_limit_reached', message: 'First conversation limit' }) + '\n');
  await delay(150);
  assert.equal(await model(), 'model-b');
  assert.equal(await js('document.querySelector(".chat-panel").textContent.includes("First conversation limit")'), false);
  assert.equal(await js(`!!document.querySelector('button[aria-label="Retry response"], button[aria-label="Resume response"]')`), false);
  finish('first', 'first completed');
  await delay(150);
  assert.equal(await js(`!!document.querySelector('button[aria-label="Stop generating"]')`), true, 'finishing first cannot stop second');
  assert.deepEqual(await preference(), { agentName: 'default', provider: 'test', model: 'model-b' }, 'late stream completion cannot overwrite the latest send');

  for (let index = 0; index < 8; index++) {
    await navigate('/c/first');
    await loaded();
    assert.equal(await model(), 'model-c');
    await navigate('/c/second');
    await loaded();
    assert.equal(await model(), 'model-b');
    assert.equal(await js('document.querySelector(".chat-panel").textContent.includes("second live response")'), true);
  }
  assert.equal(reconnects.length, 0, 'switching must reuse running streams');

  await navigate('/settings/appearance');
  await navigate('/c/second');
  await loaded();
  assert.equal(await model(), 'model-b');
  finish('second', 'second completed after remount');
  await until(() => js(`document.querySelector('.chat-panel')?.textContent.includes('second completed after remount') && !document.querySelector('button[aria-label="Stop generating"]')`), 'remounted stream completed');
  assert.equal(await js('document.querySelector(".chat-panel").textContent.includes("first live response")'), false);

  holdHistory = true;
  await navigate('/c/first');
  await until(() => Boolean(delayedHistory), 'delayed first history');
  await navigate('/c/second');
  await loaded();
  delayedHistory.res.end(JSON.stringify(delayedHistory.payload));
  holdHistory = false;
  await delay(150);
  assert.equal(await model(), 'model-b');
  assert.equal(await js('document.querySelector(".chat-header-title").textContent'), 'second conversation');

  holdSessions = true;
  await navigate('/c/first');
  await loaded();
  await until(() => delayedSessions.length > 0, 'delayed session snapshot');
  const session = { session_id: 'external-first', thread_id: 'first', agent_name: 'default', elapsed_display: '1s' };
  await js(`window.dispatchEvent(new CustomEvent('k41:session-started', { detail: ${JSON.stringify(session)} }))`);
  await until(() => reconnects.length === 1, 'external session reconnect');
  await js(`window.dispatchEvent(new CustomEvent('k41:session-stopped', { detail: ${JSON.stringify(session)} }))`);
  for (const response of delayedSessions.splice(0)) response.end(JSON.stringify({ sessions: [session] }));
  holdSessions = false;
  finish('first', 'external session completed');
  await until(() => js(`!document.querySelector('button[aria-label="Stop generating"]')`), 'session stays stopped after stale snapshot');
  await delay(150);
  assert.equal(reconnects.length, 1, 'a delayed session snapshot cannot restart a completed session');
  assert.deepEqual(await preference(), { agentName: 'default', provider: 'test', model: 'model-b' }, 'external reconnection does not remember the reopened model');

  await navigate('/chat');
  await loaded();
  await selectModel('a');
  await js('document.querySelector(".composer-workspace-trigger").click()');
  await until(() => js('!!document.querySelector(".workspace-tab-btn")'), 'workspace picker');
  await js('Array.from(document.querySelectorAll(".workspace-tab-btn")).find(el => el.textContent.trim() === "Local Folder").click()');
  await js(`(() => {
    const input = document.querySelector('input[placeholder="Path to project directory..."]');
    input.value = '/original-project'; input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
  })()`);
  await js(`(() => {
    const input = document.querySelector('.chat-prompt-input'); input.value = 'Resolve original workspace';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('button[aria-label="Send message"]').click();
  })()`);
  await until(() => Boolean(workspaceResolution), 'workspace resolution in progress');
  assert.deepEqual(await preference(), { agentName: 'default', provider: 'test', model: 'model-a' }, 'remember the send before workspace resolution completes');
  await navigate('/c/second');
  await loaded();
  workspaceResolution.end(JSON.stringify({ kind: 'local', workspace: {
    scope: { key: 'original', label: 'original', kind: 'local' },
    execution: { backend: 'local', locator: '/original-project', metadata: {} },
  } }));
  await until(() => responses.has('pending'), 'original message sent after navigation');
  assert.equal(sentMessages.at(-1).new_thread, true);
  assert.equal(sentMessages.at(-1).thread_id, undefined);
  assert.equal(sentMessages.at(-1).model, 'model-a');
  assert.equal(sentMessages.at(-1).workspace.locator, '/original-project');
  assert.equal(await model(), 'model-b');
  assert.equal(await js('document.querySelector(".composer-workspace-label").textContent'), 'No workspace');
  await navigate('/chat');
  await loaded();
  responses.get('pending').write(JSON.stringify({ type: 'thread_created', thread_id: 'created-in-background' }) + '\n');
  responses.get('pending').end(JSON.stringify({ type: 'final', content: 'background creation completed' }) + '\n');
  responses.delete('pending');
  await delay(200);
  assert.equal(await js('location.pathname'), '/chat', 'a background creation cannot navigate the new blank chat');
  assert.equal(await js('document.querySelector(".chat-panel").textContent.includes("background creation completed")'), false);

  for (const label of ['High', 'Auto']) {
    await navigate('/chat');
    await loaded();
    assert.equal(await effort(), 'Low', 'a different conversation resets the previous effort override');
    await selectEffort(label);
    const expectedEffort = label.toLowerCase();
    await send(`New conversation with ${expectedEffort} effort`);
    assert.equal(sentMessages.at(-1).reasoning_effort, expectedEffort);
    const threadId = `effort-${expectedEffort}`;
    history[threadId] = {
      ...structuredClone(history.first), thread_id: threadId, model: 'model-a',
    };
    const response = responses.get('pending');
    responses.delete('pending');
    responses.set(threadId, response);
    response.write(JSON.stringify({ type: 'thread_created', thread_id: threadId }) + '\n');
    await until(() => js(`location.pathname === ${JSON.stringify(`/c/${threadId}`)}`), 'new conversation received its ID');
    assert.equal(await effort(), label, 'assigning a thread ID preserves the explicit effort');
    finish(threadId, 'first response completed');
    await completed();
    assert.equal(await effort(), label, 'history refresh preserves the explicit effort');
    await send('Follow-up in the same conversation');
    assert.equal(sentMessages.at(-1).reasoning_effort, expectedEffort, 'follow-up requests retain the explicit effort');
    finish(threadId, 'follow-up completed');
    await completed();
  }

  await navigate('/chat');
  await loaded();
  await selectAgent('Alternate');
  assert.equal(await model(), 'model-c', 'switching agents applies their configured model');
  assert.deepEqual(await preference(), { agentName: 'default', provider: 'test', model: 'model-a' }, 'switching agents alone does not change the preference');
  await navigate('/c/legacy');
  await loaded();
  assert.equal(await threadRunning('legacy'), false, 'an idle conversation must not be marked running');
  const requestsBeforeAgentChange = sentMessages.length;
  await selectAgent('Alternate');
  assert.equal(await threadRunning('legacy'), false, 'changing the agent must not mark an idle conversation running');
  assert.equal(sentMessages.length, requestsBeforeAgentChange, 'changing agents does not send a message');
  assert.equal(await js('document.querySelector(\'a[href="/c/legacy"]\').title.includes("alternate")'), true, 'the sidebar agent metadata updates without starting execution');
  await send('Remember the alternate agent model');
  assert.equal(await threadRunning('legacy'), true, 'sending a message marks the conversation running');
  assert.deepEqual(await preference(), { agentName: 'alternate', provider: 'test', model: 'model-c' });
  await navigate('/c/second');
  await loaded();
  assert.equal(await js('document.querySelector(".agent-model-badge-agent").textContent'), 'Default', 'existing conversations keep their own agent');
  assert.equal(await model(), 'model-b');
  await navigate('/chat');
  await loaded();
  assert.equal(await js('document.querySelector(".agent-model-badge-agent").textContent'), 'Alternate', 'new chats inherit the latest agent while its conversation is streaming');
  await navigate('/c/legacy');
  await loaded();
  assert.equal(await js('document.querySelector(".agent-model-badge-agent").textContent'), 'Alternate', 'streaming conversations retain their agent');
  finish('legacy', 'alternate agent completed');
  await completed();
  assert.equal(await threadRunning('legacy'), false, 'completed conversations clear their running indicator');
  await navigate('/chat');
  await loaded();
  assert.equal(await model(), 'model-c');
  assert.equal(await js('document.querySelector(".agent-model-badge-agent").textContent'), 'Alternate', 'new chats remember the last sent agent');
  await reload();
  assert.equal(await js('document.querySelector(".agent-model-badge-agent").textContent'), 'Alternate', 'the remembered agent survives reloads');
  assert.equal(await model(), 'model-c');
  await selectAgent('Default');
  await navigate('/c/second');
  await loaded();
  await navigate('/chat');
  await loaded();
  assert.equal(await js('document.querySelector(".agent-model-badge-agent").textContent'), 'Alternate', 'unsent agent changes do not replace the last sent agent');

  for (const platform of ['github', 'schedule', 'telegram']) {
    history[platform] = { ...structuredClone(history.second), thread_id: platform, platform, kind: 'background', model: 'model-b' };
    await navigate(`/c/${platform}`);
    await until(() => backgroundSnapshots.includes(platform), `${platform} background snapshot`);
    await until(() => js(`document.querySelector('.chat-panel')?.textContent.includes(${JSON.stringify(`${platform} background snapshot`)})`), `${platform} snapshot applied`);
    await loaded();
    assert.equal(await model(), 'model-b', 'automated conversations keep their configured model');
    assert.equal(await js('document.querySelector(".agent-model-badge-agent").textContent'), 'Default', 'automated conversations keep their configured agent');
    assert.deepEqual(await preference(), { agentName: 'alternate', provider: 'test', model: 'model-c' }, 'automated snapshots do not change the preference');
  }

  for (const [provider, modelId] of [['backup', 'model-a'], ['@pool', 'fallback-pool']]) {
    await navigate('/c/legacy');
    await loaded();
    await selectModel(modelId, provider);
    await send(`Remember ${provider}/${modelId}`);
    assert.deepEqual(await preference(), { agentName: sentMessages.at(-1).agent_name, provider, model: modelId });
    finish('legacy', `${provider} completed`);
    await completed();
    await navigate('/chat');
    await loaded();
    await reload();
    assert.equal(await model(), modelId, 'provider and pool identity survive reloads');
    assert.equal(await js('document.querySelector(".model-picker-trigger").title.startsWith("Model: " + ' + JSON.stringify(`${provider}/${modelId}`) + ')'), true);
  }

  for (const agentName of [undefined, 'removed-agent']) {
    await js(`localStorage.setItem('k41.dashboard.lastChatModel', ${JSON.stringify(JSON.stringify({ agentName, provider: 'test', model: 'model-c' }))})`);
    await reload();
    assert.equal(await js('document.querySelector(".agent-model-badge-agent").textContent'), 'Default', 'legacy preferences and removed agents fall back to the default agent');
    assert.equal(await model(), 'model-c', 'agent fallback preserves an available remembered model');
  }
  await js(`localStorage.setItem('k41.dashboard.lastChatModel', ${JSON.stringify(JSON.stringify({ agentName: 'alternate', provider: 'test', model: 'model-c' }))})`);
  await navigate('/settings/appearance');
  await navigate('/chat?agent=default');
  await loaded();
  assert.equal(await js('document.querySelector(".agent-model-badge-agent").textContent'), 'Default', 'an explicitly requested agent takes precedence over the remembered agent');
  await navigate('/c/second');
  await navigate('/chat');
  await loaded();

  for (const value of [
    '{', '{"provider":"removed","model":"model-a"}', '{"provider":"test","model":"removed-model"}',
    '{"provider":"@pool","model":"removed-pool"}', '{"provider":"removed","model":"manual-model","customModel":true}',
    '{"provider":"@pool","model":"removed-pool","customModel":true}',
  ]) {
    await js(`localStorage.setItem('k41.dashboard.lastChatModel', ${JSON.stringify(value)})`);
    await reload();
    assert.equal(await model(), 'model-a', 'invalid preferences fall back to the agent model');
  }
  await navigate('/settings/appearance');
  await navigate('/chat?agent=unavailable');
  await loaded();
  assert.equal(await model(), 'model-b', 'an unavailable agent model falls back to the system default');

  const catalog = fixtures['/dashboard-api/agents/providers'].model_catalogs[0];
  const originalModels = catalog.models;
  history.retired = {
    ...structuredClone(history.second), thread_id: 'retired', model: 'model-c',
  };
  await navigate('/c/retired');
  await loaded();
  await send('Remember a catalog model before it is removed');
  assert.deepEqual(await preference(), { agentName: 'default', provider: 'test', model: 'model-c' });
  catalog.models = originalModels.filter(option => option.id !== 'model-c');
  await navigate('/settings/appearance');
  await navigate('/c/retired');
  await loaded();
  finish('retired', 'catalog model completed');
  await completed();
  await send('Keep the original source of the selected model');
  assert.deepEqual(await preference(), { agentName: 'default', provider: 'test', model: 'model-c' }, 'a catalog selection cannot become custom after its model disappears');
  finish('retired', 'removed model follow-up completed');
  await completed();
  await navigate('/chat');
  await loaded();
  await reload();
  assert.equal(await model(), 'model-a', 'removed catalog models fall back instead of becoming custom models');
  await navigate('/c/retired');
  await loaded();
  assert.equal(await model(), 'model-a', 'history also falls back when its model was removed');
  catalog.models = originalModels;

  await js('localStorage.removeItem("k41.dashboard.lastChatModel")');
  await navigate('/settings/appearance');
  await navigate('/chat?agent=custom');
  await loaded();
  assert.equal(await model(), 'model-b', 'agent models without custom provenance still require catalog membership');
  await reload();
  assert.equal(await model(), 'model-b', 'reloads preserve the fallback for unavailable configured models');

  history.custom = {
    ...structuredClone(history.second), thread_id: 'custom', agent_name: 'custom', model: 'configured-custom-model',
  };
  await navigate('/c/custom');
  await loaded();
  assert.equal(await model(), 'model-b', 'history falls back for unavailable configured models');
  await selectAgent('Custom');
  assert.equal(await model(), 'configured-custom-model', 'explicit agent selection can use its configured custom model');
  await send('Remember the configured custom model');
  assert.equal(sentMessages.at(-1).provider, 'test');
  assert.equal(sentMessages.at(-1).model, 'configured-custom-model');
  finish('custom', 'configured custom model completed');
  await completed();
  await navigate('/chat');
  await loaded();
  await reload();
  assert.equal(await model(), 'configured-custom-model', 'new chats remember configured custom models');

  await navigate('/c/custom');
  await loaded();
  await selectCustomModel('test/manual-model');
  await send('Remember a manually entered custom model');
  assert.equal(sentMessages.at(-1).provider, 'test');
  assert.equal(sentMessages.at(-1).model, 'manual-model');
  assert.deepEqual(await preference(), { agentName: 'custom', provider: 'test', model: 'manual-model', customModel: true });
  history.custom.model = 'manual-model';
  await navigate('/settings/appearance');
  await navigate('/c/custom');
  await loaded();
  finish('custom', 'manual custom model completed');
  await completed();
  await send('Continue with the explicitly selected custom model');
  assert.deepEqual(await preference(), { agentName: 'custom', provider: 'test', model: 'manual-model', customModel: true }, 'stream restoration preserves custom model provenance');
  finish('custom', 'custom model follow-up completed');
  await completed();
  await navigate('/chat');
  await loaded();
  assert.equal(await model(), 'manual-model', 'new chats inherit the manually entered model');
  await reload();
  assert.equal(await model(), 'manual-model', 'remembered manual models survive reloads');
  assert.equal(await js('document.querySelector(".agent-model-badge-agent").textContent'), 'Custom');

  await navigate('/c/custom');
  await loaded();
  await selectCustomModel('test/manual-model');
  await selectModel('a');
  await send('Switch back to a catalog model');
  assert.deepEqual(await preference(), { agentName: 'custom', provider: 'test', model: 'model-a' }, 'selecting a catalog model clears custom model provenance');
  finish('custom', 'catalog selection completed');
  await completed();

  await js(`(() => {
    const getItem = Storage.prototype.getItem;
    const setItem = Storage.prototype.setItem;
    Storage.prototype.getItem = function(key) {
      if (key === 'k41.dashboard.lastChatModel') throw new Error('Storage blocked');
      return getItem.call(this, key);
    };
    Storage.prototype.setItem = function(key, value) {
      if (key === 'k41.dashboard.lastChatModel') throw new Error('Quota exceeded');
      return setItem.call(this, key, value);
    };
  })()`);
  await navigate('/c/legacy');
  await loaded();
  await navigate('/chat');
  await loaded();
  assert.equal(await model(), 'model-a', 'blocked preference reads fall back safely');
  await navigate('/c/legacy');
  await loaded();
  await selectModel('b');
  await send('Chat still works when preference storage fails');
  assert.equal(sentMessages.at(-1).model, 'model-b');
  finish('legacy', 'storage failure completed');
  await completed();
  assert.equal(writes.length, 0, 'remembering dashboard models must not write settings or conversation metadata');

  history.first.messages = [
    { id: 'u1', role: 'user', content: 'First prompt', message_index: 0, source_checkpoint_id: 'input-1' },
    { id: 'a1', role: 'assistant', content: 'First answer', message_index: 1, source_checkpoint_id: 'answer-1' },
    { id: 'u2', role: 'user', content: 'Second prompt', message_index: 2, source_checkpoint_id: 'input-2' },
    { id: 'a2', role: 'assistant', content: 'Second answer', message_index: 3, source_checkpoint_id: 'answer-2' },
  ];
  await navigate('/c/first');
  await loaded();
  await until(() => js(`document.querySelectorAll('button[aria-label="Branch conversation"]').length === 2`), 'branch actions on old and latest answers');
  assert.equal(await js(`document.querySelectorAll('button[aria-label="Copy response"]').length`), 2);
  assert.equal(await js(`document.querySelectorAll('button[aria-label="Regenerate response"]').length`), 1);
  await js(`(() => {
    window.forkEvents = 0;
    window.addEventListener('k41:threads-changed', () => window.forkEvents++);
    const button = document.querySelector('button[aria-label="Branch conversation"]');
    button.click(); button.click();
  })()`);
  await until(() => pendingForks.length === 1, 'one fork request despite repeated clicks');
  assert.deepEqual(pendingForks[0].payload, { source_checkpoint_id: 'answer-1', message_index: 1 });
  assert.equal(await js(`document.querySelector('button[aria-label="Branch conversation"]').disabled`), true);
  assert.equal(await js(`document.querySelector('button[aria-label="Branch conversation"]').getAttribute('aria-busy')`), 'true');
  history.fork = { ...history.first, thread_id: 'fork', title: 'first conversation (2)', messages: history.first.messages.slice(0, 2) };
  pendingForks.shift().res.writeHead(201, { 'Content-Type': 'application/json' }).end(JSON.stringify(history.fork));
  await until(() => js('location.pathname === "/c/fork"'), 'open created branch');
  await loaded();
  assert.equal(await js('document.querySelectorAll(".assistant-actions").length'), 1);
  assert.equal(await js('window.forkEvents'), 1, 'refresh navigation when the fork is created');

  await navigate('/c/first');
  await loaded();
  await until(() => js(`document.querySelector('button[aria-label="Branch conversation"]')?.disabled === false`), 'load actions before delayed fork');
  await js(`document.querySelector('button[aria-label="Branch conversation"]').click()`);
  await until(() => pendingForks.length === 1, 'start delayed fork');
  await navigate('/c/second');
  await loaded();
  const eventsBeforeLateFork = await js('window.forkEvents');
  pendingForks.shift().res.writeHead(201, { 'Content-Type': 'application/json' }).end(JSON.stringify(history.fork));
  await until(async () => (await js('window.forkEvents')) > eventsBeforeLateFork, 'publish late fork result');
  assert.equal(await js('location.pathname'), '/c/second', 'a delayed fork must not replace the current conversation');

  await navigate('/c/first');
  await loaded();
  await until(() => js(`document.querySelector('button[aria-label="Branch conversation"]')?.disabled === false`), 'load actions before rejected fork');
  await js(`document.querySelector('button[aria-label="Branch conversation"]').click()`);
  await until(() => pendingForks.length === 1, 'start rejected fork');
  pendingForks.shift().res.writeHead(409, { 'Content-Type': 'application/json' }).end(JSON.stringify({ detail: 'Conversation is busy.' }));
  await until(() => js(`document.querySelector('button[aria-label="Branch conversation"]')?.disabled === false`), 'restore actions after fork failure');
  assert.equal(await js('location.pathname'), '/c/first');
  assert.equal(await js('document.querySelectorAll(".assistant-actions").length'), 2, 'failed fork keeps the transcript');
  const sentBeforeRegenerate = sentMessages.length;
  await js(`document.querySelector('button[aria-label="Regenerate response"]').click()`);
  await until(() => sentMessages.length === sentBeforeRegenerate + 1, 'regenerate the latest response');
  assert.equal(sentMessages.at(-1).source_checkpoint_id, 'input-2', 'regeneration still uses the preceding user checkpoint');
  assert.equal(sentMessages.at(-1).message_index, 2);
  assert.equal(sentMessages.at(-1).message, 'Second prompt');
  finish('first', 'Regenerated after branching');
  await completed();
  await send('Continue after branching');
  await until(() => js(`document.querySelectorAll('button[aria-label="Branch conversation"]').length === 0`), 'hide branch actions during streaming');
  finish('first', 'Continued after branching');
  await completed();

  await navigate('/chat?agent=opencode');
  await loaded();
  await until(async () => await model() === 'model-b', 'OpenCode default model');
  await js('document.querySelector(".model-picker-trigger").click()');
  await until(() => js('!!document.querySelector(\'.model-item-row[data-model-id="model-a"]\')'), 'OpenCode model choices');
  await js('document.querySelector(\'.model-item-row[data-model-id="model-a"] .model-item-select\').click()');
  await send('Keep the selected OpenCode model while streaming');
  assert.deepEqual(sentMessages.at(-1).acp_config_options, { model: 'model-a' });
  history['acp-created'] = { ...structuredClone(history.first), thread_id: 'acp-created', agent_name: 'opencode',
    workspace: { backend: 'local', locator: 'C:/temporary/acp-created', label: 'ACP temporary workspace', metadata: {} } };
  const acpResponse = responses.get('pending');
  responses.delete('pending');
  responses.set('acp-created', acpResponse);
  acpResponse.write(JSON.stringify({ type: 'thread_created', thread_id: 'acp-created' }) + '\n');
  acpResponse.write(JSON.stringify({ type: 'message', content: 'OpenCode is streaming with model A' }) + '\n');
  await until(() => acpProbes.length === 1, 'workspace discovery triggers another OpenCode probe');
  assert.equal(await model(), 'model-a', 'workspace discovery keeps the selected model while its probe is pending');
  acpProbes.shift().end(JSON.stringify(acpStatus));
  await delay(150);
  await until(() => js('document.querySelector(".chat-panel").textContent.includes("OpenCode is streaming with model A")'), 'OpenCode streaming response');
  assert.equal(await model(), 'model-a', 'the probe default cannot replace the streaming model');
  assert.equal(await js('!!document.querySelector(\'button[aria-label="Stop generating"]\')'), true);
  finish('acp-created', 'OpenCode response completed');
  await completed();
  await reload();
  await until(() => acpProbes.length > 0, 'OpenCode probe after reload');
  acpProbes.shift().end(JSON.stringify(acpStatus));
  assert.equal(await model(), 'model-a', 'the conversation model survives a page reload');
  await send('Continue with the same OpenCode model');
  assert.deepEqual(sentMessages.at(-1).acp_config_options, { model: 'model-a' });
  finish('acp-created', 'OpenCode follow-up completed');
  await completed();

  history.queued = { ...history.first, thread_id: 'queued', title: 'Message queue', messages: [] };
  queueSnapshot = { thread_id: 'queued', run_id: null, last_run_id: null, status: 'idle', revision: 0, can_insert: false, messages: [] };
  await navigate('/chat');
  await loaded();
  await send('Initial queue conversation prompt');
  const queueTexts = () => js(`Array.from(document.querySelectorAll('.chat-queue-text'), el => el.textContent)`);
  const typePrompt = text => js(`(() => {
    const input = document.querySelector('.chat-prompt-input');
    input.focus();
    input.value = ${JSON.stringify(text)};
    input.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  const enter = (options = {}) => js(`document.querySelector('.chat-prompt-input').dispatchEvent(
    new KeyboardEvent('keydown', ${JSON.stringify({ key: 'Enter', bubbles: true, cancelable: true, ...options })}))`);
  await typePrompt('Queue first');
  assert.equal(await enter({ isComposing: true }), true, 'Enter used by an input method does not queue the message');
  assert.equal(await enter({ shiftKey: true }), true, 'Shift+Enter keeps the textarea newline behavior');
  assert.deepEqual(await queueTexts(), []);
  await enter();
  await until(async () => (await queueTexts())[0] === 'Queue first', 'Enter adds a message before the conversation receives an ID');
  assert.equal(queueSnapshot.messages.length, 0);
  Object.assign(queueSnapshot, { status: 'running', run_id: 'queue-test-run', last_run_id: 'queue-test-run', can_insert: true, revision: 1 });
  openQueueStream(pendingQueueResponse);
  await until(() => js('location.pathname === "/c/queued"'), 'temporary queue moves to the new conversation');
  await until(() => queueSnapshot.messages.length === 1, 'the temporary queue is saved on the server');
  await typePrompt('Queue with file');
  await call('Emulation.setDeviceMetricsOverride', { width: 320, height: 640, deviceScaleFactor: 1, mobile: true });
  assert.equal(await js(`(() => {
    const toolbar = document.querySelector('.chat-composer-toolbar');
    const queue = toolbar.querySelector('[aria-label="Queue message"]').getBoundingClientRect();
    const stop = toolbar.querySelector('[aria-label="Stop generating"]').getBoundingClientRect();
    const context = toolbar.querySelector('.context-window-circle-btn').getBoundingClientRect();
    const permission = toolbar.querySelector('.permission-mode-picker button').getBoundingClientRect();
    return toolbar.scrollWidth <= toolbar.clientWidth
      && (permission.right <= context.left || permission.bottom <= context.top)
      && queue.width === 44 && queue.height === 44 && stop.width === 44 && stop.height === 44
      && queue.right < stop.left && stop.right <= toolbar.getBoundingClientRect().right;
  })()`), true, 'queue and stop fit alongside the other composer controls at 320px');
  await call('Emulation.clearDeviceMetricsOverride');
  await js(`(() => {
    const clipboardData = new DataTransfer();
    clipboardData.items.add(new File(['Notes'], 'queue-note.txt', { type: 'text/plain' }));
    document.querySelector('.chat-prompt-input').dispatchEvent(new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData }));
  })()`);
  await until(() => js(`document.querySelector('.chat-attachment-name')?.textContent === 'queue-note.txt'`), 'attachment available');
  await js(`document.querySelector('button[aria-label="Queue message"]').click()`);
  await until(() => queueSnapshot.messages.length === 2, 'queue button adds message and attachment');
  assert.equal(queueSnapshot.messages[1].attachments[0].content, 'Notes');

  await typePrompt('Keep the current draft');
  await js(`document.querySelector('button[aria-label="Queued message actions"]').click()`);
  await js(`document.querySelector('[role="menuitem"]').click()`);
  await js(`(() => {
    const edit = document.querySelector('[aria-label="Edit queued message"]');
    edit.value = 'Edited queued message';
    edit.dispatchEvent(new Event('input', { bubbles: true }));
    edit.closest('form').querySelector('[type="submit"]').click();
  })()`);
  await until(() => queueSnapshot.messages[0]?.text === 'Edited queued message', 'inline edit saved');
  assert.equal(await js(`document.querySelector('.chat-prompt-input').value`), 'Keep the current draft');

  await js(`document.querySelector('button[aria-label="Queued message actions"]').click()`);
  await js(`document.querySelector('[role="menuitem"]').click()`);
  const editedMessage = queueSnapshot.messages[0];
  Object.assign(editedMessage, { text: 'Edited in another tab', revision: editedMessage.revision + 1 });
  const attachedMessage = queueSnapshot.messages[1];
  Object.assign(attachedMessage, { text: 'Queue with file updated', revision: attachedMessage.revision + 1 });
  queueSnapshot.revision += 1;
  responses.get('queued').write(JSON.stringify({ ...queueSnapshot, type: 'chat_queue' }) + '\n');
  await until(async () => (await queueTexts()).includes(attachedMessage.text), 'the queue receives edits from another tab');
  assert.equal(await js(`document.querySelector('[aria-label="Edit queued message"]').value`), 'Edited queued message');
  await js(`document.querySelector('.chat-queue-editor button[type="submit"]').click()`);
  await until(() => queueEditConflicts === 1, 'a stale edit receives a conflict');
  assert.equal(editedMessage.text, 'Edited in another tab');
  await js(`document.querySelector('.chat-queue-editor button[type="button"]').click()`);

  await js(`Array.from(document.querySelectorAll('button[aria-label="Insert before the next model call"]'))[1].click()`);
  await until(() => queueSnapshot.messages[1]?.priority, 'mark for insertion');
  await js(`document.querySelector('button[aria-label="Remove queued message"]').click()`);
  await until(() => queueSnapshot.messages.length === 1, 'remove queued message');

  await navigate('/c/second');
  assert.deepEqual(await queueTexts(), []);
  await navigate('/c/queued');
  await reload();
  await until(() => js(`!!document.querySelector('button[aria-label="Marked for insertion"]')`), 'reload restores the queued priority');
  await until(() => reconnects.some(request => request.thread_id === 'queued'), 'reload reconnects to the queued run');
  const delivered = queueSnapshot.messages[0];
  const messageId = `user-queued-${delivered.id}`;
  queueSnapshot.messages = [];
  queueSnapshot.revision += 1;
  const queueResponse = responses.get('queued');
  queueResponse.write(JSON.stringify({ ...queueSnapshot, type: 'chat_queue' }) + '\n');
  queueResponse.write(JSON.stringify({ type: 'chat_queue_delivery', message_id: messageId,
    text: delivered.text, attachments: delivered.attachments, inserted: true }) + '\n');
  const deliveredCount = () => js(`Array.from(document.querySelectorAll('.transcript .message.user')).filter(row => row.textContent.includes('Queue with file')).length`);
  await until(async () => await deliveredCount() === 1 && (await queueTexts()).length === 0, 'delivered message moved into transcript');
  history.queued.messages.push({ id: messageId, role: 'user', content: delivered.text, attachments: delivered.attachments });
  Object.assign(queueSnapshot, { run_id: null, can_insert: false, status: 'idle', revision: queueSnapshot.revision + 1 });
  queueResponse.write(JSON.stringify({ ...queueSnapshot, type: 'chat_queue' }) + '\n');
  finish('queued', 'Queue checked');
  await completed();
  await reload();
  assert.equal(await deliveredCount(), 1, 'checkpoint reload contains the delivered message once');

  history.scheduled = { ...history.first, thread_id: 'scheduled', kind: 'scheduled', platform: 'bg',
    title: 'Scheduled conversation', messages: [{ id: 'scheduled-task', role: 'user', content: 'Run a scheduled task' }] };
  fixtures['/dashboard-api/scheduler'] = { jobs: [], identities: [], scheduler_timezone: 'UTC' };
  scheduledSession = { thread_id: 'scheduled', session_id: 'scheduled-session', platform: 'bg',
    agent_name: 'default', started_at: Date.now() / 1000, current_step: 'thinking', tools_called: [], elapsed_display: '1s' };
  await navigate('/scheduler');
  sessionEvents.write(`event: session_started\ndata: ${JSON.stringify(scheduledSession)}\n\n`);
  const openScheduled = `document.querySelector('.scheduler-live-panel a[href="/c/scheduled"]')`;
  await until(() => js(`!!${openScheduled}`), 'scheduler offers to open the active conversation');
  await js(`${openScheduled}.click()`);
  const scheduledTranscript = text => js(`document.querySelector('.transcript')?.textContent.includes(${JSON.stringify(text)})`);
  await until(() => responses.has('scheduled'), 'opening the scheduled conversation reconnects to its stream');
  await until(() => js('document.querySelector(".chat-thread-badges [data-state=running]")?.textContent === "running"'), 'scheduled run shows activity before the first token');
  const scheduledResponse = responses.get('scheduled');
  scheduledResponse.write(JSON.stringify({ type: 'message', content: 'Scheduled result' }) + '\n');
  await until(() => scheduledTranscript('Scheduled result'), 'scheduled stream renders before execution finishes');
  scheduledResponse.write(JSON.stringify({ type: 'message', content: ' continues' }) + '\n');
  await until(() => scheduledTranscript('Scheduled result continues'), 'scheduled stream renders further chunks without closing');
  assert.equal(scheduledResponse.writableEnded, false);
  await typePrompt('Next message draft');
  assert.equal(await js(`!!document.querySelector('button[aria-label="Queue message"]')`), false);
  const stoppedSession = scheduledSession;
  scheduledSession = undefined;
  history.scheduled.messages.push({ id: 'scheduled-answer', role: 'assistant', content: 'Scheduled result continues' });
  scheduledResponse.end();
  responses.delete('scheduled');
  sessionEvents.write(`event: session_stopped\ndata: ${JSON.stringify(stoppedSession)}\n\n`);
  await until(() => js('!document.querySelector(".chat-composer-stop")'), 'scheduled run stops after completing');
  assert.equal(await scheduledTranscript('Scheduled result continues'), true);
  assert.equal(reconnects.filter(request => request.thread_id === 'scheduled').length, 1);

  history['github-live'] = { ...history.first, thread_id: 'github-live', kind: 'background', platform: 'task',
    title: 'Fix GitHub issue #42', messages: [{ id: 'github-task', role: 'user', content: 'Fix issue #42' }] };
  scheduledSession = { thread_id: 'github-live', session_id: 'github-live-session', platform: 'task',
    agent_name: 'github-issue-fixer', started_at: Date.now() / 1000, current_step: 'thinking', tools_called: [], elapsed_display: '2s' };
  sessionEvents.write(`event: session_started\ndata: ${JSON.stringify(scheduledSession)}\n\n`);
  await navigate('/c/github-live');
  const githubTranscript = text => js(`document.querySelector('.transcript')?.textContent.includes(${JSON.stringify(text)})`);
  await until(() => responses.has('github-live'), 'opening an active GitHub background thread reconnects to its stream');
  assert.equal(backgroundSnapshots.includes('github-live'), false, 'active background stream uses chat reconnect instead of SSE snapshot');
  await until(() => js('document.querySelector(".chat-thread-badges [data-state=running]")?.textContent === "running"'), 'active background run shows running badge');
  const githubResponse = responses.get('github-live');
  githubResponse.write(JSON.stringify({ type: 'message', content: 'Inspecting repo' }) + '\n');
  await until(() => githubTranscript('Inspecting repo'), 'background stream replays buffered output immediately');
  githubResponse.write(JSON.stringify({ type: 'message', content: ' and opening PR' }) + '\n');
  await until(() => githubTranscript('Inspecting repo and opening PR'), 'background stream continues delivering live chunks');
  assert.equal(githubResponse.writableEnded, false);
  const stoppedGithubSession = scheduledSession;
  scheduledSession = undefined;
  history['github-live'].messages.push({ id: 'github-answer', role: 'assistant', content: 'Inspecting repo and opening PR' });
  githubResponse.end();
  responses.delete('github-live');
  sessionEvents.write(`event: session_stopped\ndata: ${JSON.stringify(stoppedGithubSession)}\n\n`);
  await until(() => js('!document.querySelector(".chat-composer-stop")'), 'background run stops after completing');
  assert.equal(await githubTranscript('Inspecting repo and opening PR'), true);
  assert.equal(reconnects.filter(request => request.thread_id === 'github-live').length, 1);

  history.deferred = { ...history.first, thread_id: 'deferred', active_checkpoint_id: 'deferred-checkpoint',
    messages: [{ id: 'first-user', role: 'user', content: 'Prompt with delayed actions', message_index: 0,
      source_checkpoint_id: 'deferred-checkpoint' }] };
  const editPrompt = 'document.querySelector(\'.transcript button[aria-label="Edit and regenerate"]\')';
  holdActionsFor = 'deferred';
  await navigate('/c/deferred');
  await until(() => delayedActions && scheduledTranscript('Prompt with delayed actions'), 'messages render before actions');
  assert.equal(await js(`!!${editPrompt}`), false);
  await navigate('/c/second');
  await until(() => scheduledTranscript('second original prompt'), 'next conversation while actions are pending');
  delayedActions.res.end(JSON.stringify(delayedActions.payload));
  delayedActions = undefined;
  assert.equal(await js(`!!${editPrompt}`), false);

  await navigate('/c/deferred');
  await until(() => delayedActions && scheduledTranscript('Prompt with delayed actions'), 'deferred actions request');
  await js('window.savedPrompt = document.querySelector(".transcript .message.user")');
  holdActionsFor = undefined;
  delayedActions.res.statusCode = 503;
  delayedActions.res.end(JSON.stringify({ detail: 'Conversation actions are temporarily unavailable.' }));
  delayedActions = undefined;
  const retry = 'Array.from(document.querySelectorAll(".thread-banner")).find(banner => banner.textContent.includes("Could not load conversation actions."))?.querySelector("button")';
  await until(() => js(`!!${retry}`), 'action failure exposes retry');
  assert.equal(await scheduledTranscript('Prompt with delayed actions'), true);
  const actionRequestsBeforeRetry = deferredActionRequests.length;
  await js(`${retry}?.click()`);
  await until(() => deferredActionRequests.length > actionRequestsBeforeRetry, 'retry requests the same action page');
  assert.deepEqual(deferredActionRequests.at(-1).actions, [{ message_index: 0, source_checkpoint_id: 'deferred-checkpoint',
    parent_checkpoint_id: undefined, branch: undefined }]);
  await until(() => js(`!!${editPrompt}`), 'retry populates actions');
  assert.equal(await js('savedPrompt === document.querySelector(".transcript .message.user")'), true);

  history.paged = { ...history.first, thread_id: 'paged', active_checkpoint_id: 'paged-checkpoint',
    messages: Array.from({ length: 120 }, (_, index) => ({
      id: 'paged-' + index, role: 'user', content: 'Paged message ' + index,
    })) };
  await navigate('/c/paged');
  await until(() => js('document.querySelector(".transcript").scrollTop > 100'), 'latest page is scrolled to the bottom');
  await js('document.querySelector(".transcript").scrollTop = 32');
  await until(() => js(`Array.from(document.querySelectorAll('.message.user')).some(row => row.textContent.trim() === 'Paged message 60')`), 'first row of the latest page');
  await js(`(() => {
    const transcript = document.querySelector('.transcript');
    const row = Array.from(transcript.querySelectorAll('.message.user')).find(row => row.textContent.trim() === 'Paged message 60');
    transcript.scrollTop = 0;
    window.pagedAnchorId = row.dataset.transcriptItemId;
    window.pagedAnchorOffset = row.getBoundingClientRect().top - transcript.getBoundingClientRect().top;
    transcript.dispatchEvent(new WheelEvent('wheel', { deltaY: -120, bubbles: true }));
  })()`);
  await until(() => pagedHistoryStarts.includes(0), 'fetch the previous page');
  await until(() => js(`(() => {
    const transcript = document.querySelector('.transcript');
    const row = transcript.querySelector('[data-transcript-item-id="' + window.pagedAnchorId + '"]');
    return transcript.scrollTop > 100 && row && Math.abs(
      row.getBoundingClientRect().top - transcript.getBoundingClientRect().top - window.pagedAnchorOffset
    ) < 4;
  })()`), 'prepend preserves the reading position and ID');
  assert.deepEqual(pagedHistoryStarts, [60, 0]);

  history.display = { ...history.first, thread_id: 'display', active_checkpoint_id: 'display-checkpoint',
    messages: [
      { id: 'display-user', role: 'user', content: 'Inspect the files.' },
      { id: 'display-read', role: 'assistant', content: '', tool_calls: [{ id: 'read', name: 'read', args: { path: 'notes.txt' } }] },
      { id: 'display-update', role: 'assistant', content: 'File checked.' },
      { id: 'display-edit', role: 'assistant', content: '', tool_calls: [{ id: 'edit', name: 'edit', args: { path: 'notes.txt' } }] },
      { id: 'display-answer', role: 'assistant', content: 'Files are ready.' },
    ] };
  await navigate('/c/display');
  await until(() => js('document.querySelectorAll(".activity-group:not(.is-compact)").length === 2'), 'default activity groups');
  await js('document.querySelector(".chat-actions-trigger").click()');
  const checkedDisplay = () => js('document.querySelector(\'.chat-actions-display [aria-checked="true"]\')?.textContent.trim()');
  assert.equal(await checkedDisplay(), 'Default');
  await js('Array.from(document.querySelectorAll(".chat-actions-display button")).find(button => button.textContent === "Compact").click()');
  await until(() => js('document.querySelectorAll(".activity-group.is-compact").length === 1'), 'chat menu enables compact activity');
  await reload();
  await until(() => js('document.querySelectorAll(".activity-group.is-compact").length === 1'), 'compact activity persists after reload');
  await navigate('/settings/appearance');
  const displaySelect = 'document.querySelector("#setting-chat-display")';
  await until(() => js(`${displaySelect}?.textContent.trim() === "Compact"`), 'appearance reflects the chat menu selection');
  await js(`${displaySelect}.click()`);
  await js('document.querySelector(\'[role="listbox"][aria-label="Chat display"] [title="Default"]\').click()');
  await navigate('/c/display');
  await until(() => js('document.querySelectorAll(".activity-group:not(.is-compact)").length === 2'), 'appearance restores detailed groups');
  await js('document.querySelector(".chat-actions-trigger").click()');
  assert.equal(await checkedDisplay(), 'Default');

  assert.equal(exceptions.length, 0, JSON.stringify(exceptions));
  console.log('PASS: Chat display stays in sync between the conversation menu and Appearance and persists after reload.');
  console.log('PASS: chat history loads before chat options and preserves position when paginated. Chat switching, model preferences, branching, OpenCode options, queued messages and live task output work.');
} finally {
  pendingQueueResponse?.end();
  for (const response of responses.values()) response.end();
  workspaceResolution?.end();
  delayedHistory?.res.end();
  delayedProviderOptions?.end();
  delayedActions?.res.end();
  for (const response of delayedSessions) response.end();
  for (const fork of pendingForks) fork.res.end();
  for (const response of acpProbes) response.end();
  if (call && ws?.readyState === WebSocket.OPEN) await Promise.race([call('Browser.close'), delay(2000)]).catch(() => {});
  ws?.close();
  browser.kill();
  server.closeAllConnections();
  await new Promise(resolve => server.close(resolve));
  const resolved = path.resolve(profile);
  assert.equal(path.dirname(resolved), path.resolve(os.tmpdir()));
  assert.ok(path.basename(resolved).startsWith('k41-chat-switching-'));
  fs.rmSync(resolved, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
}
