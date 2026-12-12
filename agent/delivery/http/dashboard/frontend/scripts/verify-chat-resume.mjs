import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { protocolFixture } from './protocol-fixture.mjs';

const staticRoot = fileURLToPath(new URL('../../static/', import.meta.url));
const executable = process.env.BROWSER_EXECUTABLE || [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
].find(candidate => fs.existsSync(candidate));
assert.ok(executable, 'Set BROWSER_EXECUTABLE to run browser checks.');
const originalErrorText = 'BadRequestError("Error code: 400 - {\'error\': {\'message\': \'The selected model cannot read images.\'}}")\nRequest ID: original-request-123';
const friendlyErrorText = 'The selected model cannot read images.';

const history = {
  thread_id: 'failed-turn', active_checkpoint_id: 'before-failure', messages: [],
  platform: 'api', user_id: 'dashboard', agent_name: 'default',
  resume_error: null,
};
const fixtures = {
  '/dashboard-api/catalog': { backends: [] },
  '/dashboard-api/agents/cards': { cards: [{ name: 'default', display_name: 'Default', provider: 'test', model: 'demo-model', valid: true }] },
  '/dashboard-api/agents/providers': { provider_names: ['test'], default_provider: 'test', default_model: 'demo-model', model_catalogs: [{ provider: 'test', default_model: 'demo-model', models: [{ id: 'demo-model', label: 'Demo model' }] }] },
  '/dashboard-api/workspace/default': { workspace: null },
  '/dashboard-api/chat-history': { threads: [
    { thread_id: 'failed-turn', title: 'Failed conversation', platform: 'api', user_id: 'dashboard', agent_name: 'default' },
    { thread_id: 'other-turn', title: 'Other conversation', platform: 'api', user_id: 'dashboard', agent_name: 'default' },
  ] },
  '/dashboard-api/chat-history/other-turn': {
    thread_id: 'other-turn', active_checkpoint_id: 'other-checkpoint',
    platform: 'api', user_id: 'dashboard', agent_name: 'default',
    messages: [{ id: 'other-answer', role: 'assistant', content: 'Other conversation answer', model_name: 'saved-response-model' }],
    resume_error: null,
  },
};
const sentMessages = [];
fixtures['/dashboard-api/nav-projects'] = {
  projects: [{ key: 'no-workspace', label: 'No workspace', threads: fixtures['/dashboard-api/chat-history'].threads }],
  has_more: false, next_cursor: null,
};
let resumeResponse;
let historyRefreshes = 0;
let childHistoryRequests = 0;
let controlledRuns = false;
let holdHeaders = false;
let liveRun;
let pendingStop;
let queueSnapshot;
const stopRequests = [];
const partialReply = 'Partial response before stopping';

async function readJson(req) {
  let body = '';
  for await (const chunk of req) body += chunk;
  return JSON.parse(body);
}

function openStream(res, threadId, runId) {
  res.writeHead(200, { 'Content-Type': 'application/x-ndjson', 'X-Thread-ID': threadId, 'X-Run-ID': runId });
  res.flushHeaders();
  protocolFixture(res, threadId);
}

function updateQueue(status, run) {
  queueSnapshot = {
    thread_id: history.thread_id, run_id: status === 'running' ? run.id : null, last_run_id: run.id,
    revision: (queueSnapshot?.revision || 0) + 1, status, can_insert: false,
    messages: [{ id: 'queued', revision: 1, text: 'Already queued', attachments: [], priority: false, sending: false }],
  };
  run.response.write(JSON.stringify({ ...queueSnapshot, type: 'chat_queue' }) + '\n');
}

function openControlledRun() {
  openStream(liveRun.response, history.thread_id, liveRun.id);
  updateQueue('running', liveRun);
  liveRun.response.write(JSON.stringify({ type: 'message', content: partialReply }) + '\n');
}

function completeControlledRun(reply) {
  history.active_checkpoint_id = liveRun.id + '-completed';
  history.resume_error = null;
  history.messages.push({ id: liveRun.id + '-answer', role: 'assistant', content: reply });
  updateQueue('idle', liveRun);
  liveRun.response.end(JSON.stringify({ type: 'final', content: reply }) + '\n');
  liveRun = undefined;
}

function acknowledgeStop(canResume) {
  history.active_checkpoint_id = liveRun.id + '-stopped';
  history.resume_error = canResume ? {
    checkpoint_id: history.active_checkpoint_id, code: 'execution_stopped', content: 'Chat execution stopped.',
  } : null;
  updateQueue('paused', liveRun);
  liveRun.response.end(JSON.stringify({ type: 'error', code: 'execution_stopped', content: 'Chat execution stopped.' }) + '\n');
  liveRun = undefined;
  pendingStop.end(JSON.stringify({ success: true }));
  pendingStop = undefined;
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  if (url.pathname === '/v2/api/chat/events') {
    const payload = await readJson(req);
    sentMessages.push(payload);
    const runId = 'run-' + sentMessages.length;
    if (controlledRuns) {
      liveRun = { id: runId, response: res };
      if (!payload.resume) history.messages.push({ id: runId + '-user', role: 'user', content: payload.message });
      if (!holdHeaders) openControlledRun();
      holdHeaders = false;
      return;
    }
    openStream(res, payload.thread_id, runId);
    if (payload.resume) {
      resumeResponse = res;
    } else {
      history.active_checkpoint_id = 'failed-checkpoint';
      history.resume_error = {
        checkpoint_id: 'failed-checkpoint', code: 'unknown', content: originalErrorText, message: friendlyErrorText,
      };
      history.messages = [
        { id: 'original-user', role: 'user', content: payload.message },
        { id: 'completed-call', role: 'assistant', content: '', tool_calls: [{ id: 'completed-tool', name: 'read', args: { path: 'source.txt' } }] },
        { id: 'completed-result', role: 'tool', tool_call_id: 'completed-tool', name: 'read', content: 'Already read' },
      ];
      res.end(JSON.stringify({ type: 'error', code: 'unknown', content: originalErrorText, message: friendlyErrorText }) + '\n');
    }
    return;
  }
  if (url.pathname === '/dashboard-api/sessions/stop' && req.method === 'POST') {
    stopRequests.push(await readJson(req));
    pendingStop = res;
    res.setHeader('Content-Type', 'application/json');
    return;
  }
  if (url.pathname === '/v2/api/chat/failed-turn/message-queue' && queueSnapshot) {
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify(queueSnapshot));
    return;
  }
  if (url.pathname === '/v2/api/chat/failed-turn/subagents/child') {
    childHistoryRequests += 1;
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({ messages: [{ id: 'child-answer', role: 'assistant', content: 'Saved child answer' }] }));
    return;
  }
  if (url.pathname.startsWith('/dashboard-api/') || url.pathname === '/health') {
    res.setHeader('Content-Type', 'application/json');
    res.setHeader('X-CSRF-Token', 'resume-test-csrf');
    if (url.pathname === '/dashboard-api/chat-history/failed-turn') {
      historyRefreshes += 1;
      res.end(JSON.stringify(history));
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
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'k41-chat-resume-'));
const browser = spawn(executable, ['--headless=new', '--disable-gpu', '--no-first-run', '--disable-background-networking', '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank'], { windowsHide: true, stdio: 'ignore' });
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(callback, label, timeout = 15000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (await callback()) return;
    await delay(100);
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
  const composerButton = label => `document.querySelector('.chat-composer button[aria-label="${label}"]')`;
  const retryButton = composerButton('Retry response');
  const resumeButton = composerButton('Resume response');
  const sendButton = composerButton('Send message');
  const stopButton = composerButton('Stop generating');
  const stoppingButton = composerButton('Stopping response');
  const click = button => js(`${button}.click()`);
  const typeDraft = text => js(`(() => {
    const input = document.querySelector('.chat-prompt-input');
    input.value = ${JSON.stringify(text)};
    input.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  const pressEnter = () => js(`document.querySelector('.chat-prompt-input').dispatchEvent(
    new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))`);
  async function attachDraft() {
    await js(`(() => {
      const transfer = new DataTransfer();
      transfer.items.add(new File(['draft'], 'draft.txt', { type: 'text/plain' }));
      const files = document.querySelector('.chat-composer input[type=file]');
      files.files = transfer.files;
      files.dispatchEvent(new Event('change', { bubbles: true }));
    })()`);
    await until(() => js('document.querySelectorAll(".chat-attachment-chip").length === 1'), 'draft attachment');
  }
  const permissionButton = `document.querySelector('button[aria-label="Permission mode"]')`;
  async function choosePermissionMode(mode) {
    await until(() => js(`${permissionButton}?.disabled === false`), 'permission mode picker enabled');
    await js(`${permissionButton}.click()`);
    const option = `document.querySelector('[role="listbox"][aria-label="Permission mode"] [data-value="${mode}"]')`;
    await until(() => js(`!!${option}`), `permission mode ${mode} visible`);
    await js(`${option}.click()`);
    await until(() => js(`document.querySelector('.permission-mode-picker')?.dataset.mode === '${mode}'`), `permission mode ${mode} selected`);
  }
  await call('Page.enable');
  await call('Runtime.enable');
  await call('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await call('Page.navigate', { url: base + '/chat?thread_id=failed-turn' });
  await until(() => js(`document.querySelector('.chat-prompt-input')?.disabled === false && !!document.querySelector('.agent-model-picker-wrapper')`), 'loaded conversation and chat options');
  await typeDraft('Finish the original task');
  await click(sendButton);
  await until(() => historyRefreshes >= 2, 'failed checkpoint refreshed');
  await until(() => js(`${retryButton}?.disabled === false`), 'composer retries the failed checkpoint');
  assert.equal(await js('document.querySelectorAll(".message.user").length'), 1);
  assert.equal(await js('document.querySelector(".message.error .message-text").textContent'), friendlyErrorText);
  assert.equal(await js('document.body.textContent.includes("BadRequestError")'), false, 'raw diagnostics must not appear in the transcript or toast');
  assert.equal(await js(`!!document.querySelector('.message.error[role="alert"] .message-error-icon')`), true);
  assert.equal(await js(`document.querySelector('.message.error button') === null && document.querySelectorAll('.toast[data-variant=danger]').length === 0`), true);
  await call('Emulation.setDeviceMetricsOverride', { width: 360, height: 780, deviceScaleFactor: 1, mobile: true });
  for (const dark of [false, true]) {
    assert.equal(await js(`(() => {
      document.documentElement.classList.toggle('dark', ${dark});
      const error = document.querySelector('.message.error .message-bubble');
      const button = ${retryButton};
      return error.getBoundingClientRect().right <= innerWidth && error.scrollWidth <= error.clientWidth
        && button.offsetWidth >= 40 && button.offsetHeight >= 40;
    })()`), true, 'the alert and Retry fit a narrow viewport');
  }
  await call('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await call('Page.reload', { ignoreCache: true });
  await until(() => js(`${retryButton}?.disabled === false`), 'retry restored after page reload');
  assert.equal(await js('document.querySelectorAll(".message.error").length'), 1, 'restoring must not duplicate the error');
  assert.equal(await js('document.querySelector(".message.error .message-text").textContent'), friendlyErrorText, 'page reload must show only the friendly message');
  await until(() => js(`!!document.querySelector('a[href="/c/other-turn"]')`), 'other conversation link');
  await js(`document.querySelector('a[href="/c/other-turn"]').click()`);
  await until(() => js('document.body.textContent.includes("Other conversation answer")'), 'other conversation loaded');
  const modelButton = 'document.querySelector(\'.assistant-actions button[aria-label="Response model: saved-response-model"]\')';
  await until(async () => {
    const center = await js(`(() => {
      const button = ${modelButton};
      if (!button) return null;
      button.scrollIntoView({ block: 'nearest' });
      const bounds = button.getBoundingClientRect();
      const x = bounds.x + bounds.width / 2;
      const y = bounds.y + bounds.height / 2;
      return button.contains(document.elementFromPoint(x, y)) ? { x, y } : null;
    })()`);
    if (!center) return false;
    await call('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 0, y: 0 });
    await call('Input.dispatchMouseEvent', { type: 'mouseMoved', ...center });
    await delay(180);
    return js('document.querySelector(\'[role="tooltip"]\')?.textContent === "saved-response-model"');
  }, 'saved response model on hover');
  assert.equal(await js(`!!${retryButton}`), false, 'completed conversations must not inherit the failed action');
  await js(`document.querySelector('a[href="/c/failed-turn"]').click()`);
  await until(() => js(`${retryButton}?.disabled === false`), 'retry restored after switching conversations');
  assert.equal(await js('document.querySelector(".message.error .message-text").textContent'), friendlyErrorText, 'reopening must show only the friendly message');
  assert.equal(sentMessages.length, 1, 'reopening must not automatically restart the failed run');
  await typeDraft('New draft takes precedence over retry');
  await until(() => js(`${sendButton}?.disabled === false`), 'draft replaces Retry with Send');
  await attachDraft();
  await typeDraft('');
  await until(() => js(`${sendButton}?.disabled === false`), 'attachment alone replaces Retry with Send');
  await js(`document.querySelector('.chat-attachment-remove').click()`);
  await until(() => js(`${retryButton}?.disabled === false`), 'empty draft restores Retry');
  await pressEnter();
  assert.equal(sentMessages.length, 1, 'Enter in the empty input does not restart the run');
  assert.deepEqual(await js('JSON.parse(localStorage.getItem("k41.dashboard.lastChatModel"))'), { agentName: 'default', provider: 'test', model: 'demo-model' }, 'failed sends still remember their agent and model');
  const rememberedModel = { agentName: 'other-agent', provider: 'other', model: 'last-sent-model' };
  await js(`localStorage.setItem('k41.dashboard.lastChatModel', ${JSON.stringify(JSON.stringify(rememberedModel))})`);
  await click(retryButton);
  await until(() => Boolean(resumeResponse), 'checkpoint continuation request');
  assert.equal(sentMessages.at(-1).resume, true);
  assert.equal(sentMessages.at(-1).message, '');
  assert.equal(sentMessages.at(-1).thread_id, 'failed-turn');
  assert.equal(sentMessages.at(-1).checkpoint_id, undefined, 'resume uses the latest failed checkpoint');
  assert.equal(sentMessages.at(-1).attachments, undefined, 'draft attachments must not be resent');
  assert.equal(await js('document.querySelector(\'a[href="/c/failed-turn"]\')?.closest(".nav-history-item").classList.contains("running")'), true, 'resuming a checkpoint marks the conversation running');
  assert.deepEqual(await js('JSON.parse(localStorage.getItem("k41.dashboard.lastChatModel"))'), rememberedModel, 'resuming a checkpoint must not change the last sent model');
  assert.equal(await js(`!${retryButton} && !!${stopButton}`), true);
  assert.equal(await js('document.querySelectorAll(".message.user").length'), 1, 'resume must not create a user message');
  const modeForActiveRequest = sentMessages.at(-1).permission_mode;
  await choosePermissionMode('ask');
  assert.equal(sentMessages.at(-1).permission_mode, modeForActiveRequest);
  const requestCount = sentMessages.length;
  await pressEnter();
  assert.equal(sentMessages.length, requestCount, 'busy continuation cannot start another run');
  const beforeSecondFailureRefresh = historyRefreshes;
  history.resume_error.content = 'TimeoutError("Raw provider diagnostics for the second failure")';
  history.resume_error.code = 'timeout';
  history.resume_error.message = 'Provider timed out again. Please try again.';
  resumeResponse.end(JSON.stringify({ type: 'error', code: 'timeout', content: history.resume_error.content, message: history.resume_error.message }) + '\n');
  resumeResponse = null;
  await until(() => historyRefreshes > beforeSecondFailureRefresh, 'second failure refreshed');
  await until(() => js(`${retryButton}?.disabled === false
    && document.querySelectorAll('.message.error').length === 1
    && document.querySelector('.message.error').textContent.includes('Provider timed out again')`), 'continuation enabled after another failure');
  await click(retryButton);
  await until(() => Boolean(resumeResponse), 'second continuation request');
  resumeResponse.write(JSON.stringify({
    type: 'model_retry', retry: 1, max_retries: 2, delay_seconds: 1, reason: 'connection',
  }) + '\n');
  const retryStatus = `Array.from(document.querySelectorAll('[role="status"]'))
    .some(row => row.textContent.includes('Retrying model (1/2) · 1s delay · Connection lost'))`;
  await until(() => js(retryStatus), 'retry status visible before the model responds');
  resumeResponse.write(JSON.stringify({ type: 'message', content: 'Task recovered successfully' }) + '\n');
  await until(() => js(`document.body.textContent.includes('Task recovered successfully') && !(${retryStatus})`),
    'model output replaces the retry status before the stream ends');
  const beforeSuccessRefresh = historyRefreshes;
  history.resume_error = null;
  history.messages.push({ id: 'recovered-answer', role: 'assistant', content: 'Task recovered successfully' });
  resumeResponse.end(JSON.stringify({ type: 'final', content: 'Task recovered successfully' }) + '\n');
  resumeResponse = null;
  await until(() => historyRefreshes > beforeSuccessRefresh, 'recovered checkpoint refreshed');
  await until(() => js('document.body.textContent.includes("Task recovered successfully") && !document.querySelector(".message.error")'), 'success clears continuation action');
  assert.equal(await js('document.querySelector(\'a[href="/c/failed-turn"]\')?.closest(".nav-history-item").classList.contains("running")'), false, 'completed continuation clears the running indicator');
  assert.equal(await js('document.querySelectorAll(".message.user").length'), 1);
  assert.deepEqual(await js('JSON.parse(localStorage.getItem("k41.dashboard.lastChatModel"))'), rememberedModel, 'repeated continuation and completion preserve the preference');
  await call('Page.reload', { ignoreCache: true });
  await until(() => js('document.body.textContent.includes("Task recovered successfully")'), 'completed conversation reloaded');
  assert.equal(await js(`!!${retryButton}`), false, 'completed runs must stay completed after reload');
  history.messages.push(
    { id: 'delegation-call', role: 'assistant', content: '', tool_calls: [
      { id: 'delegate-tool', name: 'delegate_task', args: { sub_agent: 'Researcher' } },
    ] },
    { id: 'delegation-result', role: 'tool', name: 'delegate_task', tool_call_id: 'delegate-tool', content: 'Summary',
      subagent: { delegation_id: 'child', agent_name: 'Researcher', parent_thread_id: 'failed-turn',
        thread_id: 'child-thread', tool_call_id: 'delegate-tool', status: 'completed' } },
  );
  await call('Page.reload', { ignoreCache: true });
  await until(() => js('!!document.querySelector(".subagent-details")'), 'saved subagent activity');
  assert.equal(await js('document.querySelector(".subagent-details").open'), false);
  await until(() => js('document.querySelector(".subagent-tool-summary")?.textContent.includes("0 tools")'), 'collapsed subagent tool summary');
  assert.equal(childHistoryRequests, 1, 'collapsed history loads the tool summary in the background');
  assert.equal(await js('document.querySelector(".subagent-transcript")'), null, 'collapsed transcripts remain unmounted');
  assert.equal(await js('Array.from(document.querySelectorAll(".tool-call-summary")).some(row => row.textContent.includes("delegate_task"))'), false);
  await js('document.querySelector(".subagent-details").open = true');
  await until(() => js('document.querySelector(".subagent-details").textContent.includes("Saved child answer")'), 'expanded child history');
  assert.equal(childHistoryRequests, 1);
  await js('document.querySelector(".subagent-details").open = false');
  await js('document.querySelector(".subagent-details").open = true');
  assert.equal(childHistoryRequests, 1, 'reopening reuses the loaded child transcript');

  const shellApproval = {
    type: 'user_input_request', tool_call_id: 'shell-call', interrupt_id: 'shell-interrupt', title: 'Tool permission approval',
    questions: [{ id: 'permission:shell-request', question: 'shell: git status --short', required: true,
      selection_mode: 'single', free_text: { enabled: false }, options: [
        { id: 'allow_once', label: 'Allow once' },
        { id: 'allow_thread', label: 'Allow this exact request in this conversation' },
        { id: 'allow_command_family', label: 'Allow the git status command family in this conversation' },
        { id: 'deny', label: 'Deny' },
      ] }],
    submit_label: 'Apply decision',
  };
  history.pending_requests = [shellApproval];
  await call('Page.reload', { ignoreCache: true });
  await until(() => js(`document.querySelector('.user-input-request-card')?.contains(${permissionButton})`), 'picker on the pending approval');
  assert.equal(await js(`document.querySelector('.chat-prompt-input').disabled`), true);
  const responsesBeforeApproval = sentMessages.length;
  await choosePermissionMode('full_access');
  assert.equal(sentMessages.length, responsesBeforeApproval);
  await call('Page.reload', { ignoreCache: true });
  await until(() => js(`document.querySelector('.user-input-request-card .permission-mode-picker')?.dataset.mode === 'full_access'`), 'pending permission mode restored');
  await js(`Array.from(document.querySelectorAll('.user-input-option')).find(option => option.textContent.includes('git status command family')).click()`);
  await js(`document.querySelector('.user-input-submit-btn').click()`);
  await until(() => Boolean(resumeResponse), 'scoped approval submitted');
  assert.equal(sentMessages.at(-1).permission_mode, 'full_access');
  assert.equal(sentMessages.at(-1).interrupt_id, 'shell-interrupt');
  assert.deepEqual(sentMessages.at(-1).resume_payload, { action: 'permission', request_id: 'shell-request', decision: 'allow_command_family' });
  history.pending_requests = [];
  resumeResponse.end(JSON.stringify({ type: 'final', content: 'Approval applied' }) + '\n');
  resumeResponse = null;
  await until(() => js(`!document.querySelector('.user-input-request-card')`), 'permission request settled');

  controlledRuns = true;
  await until(() => js(`${sendButton}?.disabled === true`), 'composer idle before stopping scenarios');
  await typeDraft('Stop a response with a checkpoint');
  await click(sendButton);
  await until(() => js(`!!${stopButton} && document.querySelector('.chat-panel').textContent.includes(${JSON.stringify(partialReply)})`),
    'partial response is visible');
  await js(`(() => { const button = ${stopButton}; button.click(); button.click(); })()`);
  await until(() => Boolean(pendingStop), 'stop targets the current run');
  assert.deepEqual(stopRequests, [{ thread_id: history.thread_id, run_id: liveRun.id }]);
  assert.equal(await js(`${stoppingButton}?.disabled`), true);
  acknowledgeStop(true);
  await until(() => js(`${resumeButton}?.disabled === false`), 'resume becomes available after stop');
  assert.equal(await js(`document.querySelector('.chat-panel').textContent.includes(${JSON.stringify(partialReply)})`), true);
  assert.equal(await js(`document.querySelectorAll('.message.error').length`), 0);
  history.resume_error.code = 'unknown';
  await call('Page.reload', { ignoreCache: true });
  await until(() => js(`${resumeButton}?.disabled === false`), 'legacy stopped checkpoint restored after reload');
  const userCount = await js(`document.querySelectorAll('.message.user').length`);
  await click(resumeButton);
  await until(() => Boolean(liveRun), 'resume request after stopping');
  assert.equal(sentMessages.at(-1).resume, true);
  assert.equal(sentMessages.at(-1).message, '');
  assert.equal(sentMessages.at(-1).attachments, undefined);
  assert.equal(await js(`document.querySelectorAll('.message.user').length`), userCount);
  completeControlledRun('Continued after stopping');
  await until(() => js(`${sendButton}?.disabled === true && document.body.textContent.includes('Continued after stopping')`), 'resume completes');

  holdHeaders = true;
  await typeDraft('Stop while the run ID is pending');
  await click(sendButton);
  await until(() => Boolean(liveRun), 'server received the request without returning its run ID');
  await click(stopButton);
  await typeDraft('Send this as a new turn');
  await pressEnter();
  assert.equal(await js(`${stoppingButton}?.disabled`), true);
  assert.equal(stopRequests.length, 1, 'stop waits for the run ID');
  const requestsDuringStop = sentMessages.length;
  openControlledRun();
  await until(() => Boolean(pendingStop), 'stop sent after receiving run ID');
  assert.deepEqual(stopRequests.at(-1), { thread_id: history.thread_id, run_id: liveRun.id });
  assert.equal(sentMessages.length, requestsDuringStop);
  acknowledgeStop(true);
  await until(() => js(`${sendButton}?.disabled === false && document.querySelector('.chat-queue-status')?.textContent === 'Queue paused'`),
    'draft can send normally after a paused queue settles');
  await pressEnter();
  await until(() => Boolean(liveRun), 'Enter submits the draft as a new run');
  assert.equal(sentMessages.at(-1).message, 'Send this as a new turn');
  assert.equal(sentMessages.at(-1).resume, undefined);
  assert.equal(sentMessages.at(-1).checkpoint_id, history.active_checkpoint_id);

  await click(stopButton);
  await until(() => Boolean(pendingStop), 'stop a run without a resumable checkpoint');
  acknowledgeStop(false);
  await until(() => js(`${sendButton}?.disabled === true`), 'ordinary Send returns when continuation is unavailable');
  assert.equal(await js(`!!${resumeButton} || !!${retryButton}`), false);
  await attachDraft();
  await click(sendButton);
  await until(() => Boolean(liveRun), 'attachment-only draft starts a new turn');
  assert.equal(sentMessages.at(-1).attachments[0].name, 'draft.txt');
  assert.equal(sentMessages.at(-1).resume, undefined);

  await typeDraft('Keep this draft if the stop fails');
  await click(stopButton);
  await until(() => Boolean(pendingStop), 'stop request that will fail');
  pendingStop.statusCode = 409;
  pendingStop.end(JSON.stringify({ detail: 'The response is still stopping. Try again.' }));
  pendingStop = undefined;
  await until(() => js(`!!${stopButton} && document.querySelector('.toast[data-variant=danger]')?.textContent.includes('Try again.')`),
    'failed stop restores the current action and reports the reason');
  assert.equal(await js(`document.querySelector('.chat-prompt-input').value`), 'Keep this draft if the stop fails');
  completeControlledRun('Processed the attachment');
  await until(() => js(`${sendButton}?.disabled === false && document.body.textContent.includes('Processed the attachment')`), 'attachment turn completes');

  const work = fixtures['/dashboard-api/chat-history/other-turn'];
  const editedPaths = [
    'src/components/nested/folder/with-a-very-long-directory-name/and-another-long-directory-for-the-workspace-file/value.py',
    'tests/test_value.py', 'README.md', 'config.toml',
  ];
  const edits = editedPaths.map((path, index) => {
    const receipt = 'Changed ' + path + ': +1/-1; version=edited';
    const diff = [receipt, '--- a/' + path, '+++ b/' + path, '@@ -1 +1 @@', '-before', '+after'].join('\n');
    return { path, receipt, diff, callId: 'workspace-edit-' + index };
  });
  fixtures['/dashboard-api/chat-tool-output/other-turn'] = { content: edits[3].diff };
  work.messages = [
    { id: 'workspace-user', role: 'user', content: 'Fix the test' },
    { id: 'workspace-tools', role: 'assistant', content: '', tool_calls: [
      ...edits.map(edit => ({ id: edit.callId, name: 'edit', args: { path: edit.path } })),
      { id: 'workspace-check', name: 'bash', args: { command: 'python -m pytest' } },
    ] },
    ...edits.map((edit, index) => ({
      id: 'edit-result-' + index, role: 'tool', name: 'edit', tool_call_id: edit.callId,
      content: index === 3 ? edit.receipt + '\n…' : edit.diff,
      tool_output: index === 3 ? { checkpoint_id: work.active_checkpoint_id, message_index: index + 2 } : undefined,
      work_evidence: { kind: 'file', path: edit.path },
    })),
    { id: 'check-result', role: 'tool', name: 'bash', tool_call_id: 'workspace-check', content: 'Tests passed',
      work_evidence: { kind: 'process', process_id: 'check-process', state: 'completed', exit_code: 0 } },
    { id: 'work-answer', role: 'assistant', content: 'Fixed the test' },
  ];
  const workPage = base + '/chat?thread_id=other-turn';
  const appearancePage = base + '/settings/appearance';
  const workspaceResultsSwitch = `document.querySelector('button[aria-labelledby="appearance-workspace-results-label"]')`;
  const workspaceResults = `document.querySelector('.workspace-run-evidence')`;
  const moreFiles = `${workspaceResults}.querySelector('.workspace-run-more')`;
  const review = `document.querySelector('[role="dialog"]:has(.workspace-run-review)')`;
  const reviewSelect = `${review}.querySelector('select')`;
  const waitForWorkAnswer = () => until(() => js(`document.body?.textContent.includes('Fixed the test')`), 'workspace answer loaded');

  await call('Page.navigate', { url: workPage });
  await waitForWorkAnswer();
  assert.equal(await js(`!!${workspaceResults}`), false, 'workspace results are hidden by default');

  await call('Page.navigate', { url: appearancePage });
  await until(() => js(`${workspaceResultsSwitch}?.getAttribute('aria-checked') === 'false'`), 'workspace results switch defaults to off');
  await click(workspaceResultsSwitch);
  await until(() => js(`${workspaceResultsSwitch}.getAttribute('aria-checked') === 'true'`), 'workspace results switch is on');

  await call('Page.navigate', { url: workPage });
  for (const phase of ['history load', 'page reload']) {
    if (phase === 'page reload') {
      await call('Emulation.setDeviceMetricsOverride', { width: 360, height: 780, deviceScaleFactor: 1, mobile: true });
      await call('Page.reload');
    }
    await until(() => js(`!!${workspaceResults}`), `workspace results after ${phase}`);
    assert.match(await js(`${workspaceResults}.querySelector('.workspace-run-header').textContent`), /Edited 4 files.*\+4-4/);
    assert.equal(await js(`${workspaceResults}.querySelectorAll('.workspace-run-file').length`), 3);
    assert.equal(await js(`${workspaceResults}.nextElementSibling.classList.contains('assistant-actions')`), true);
    assert.equal(await js(`(() => {
      const row = ${workspaceResults}.querySelector('.workspace-run-file');
      const directory = row.querySelector('.workspace-run-directory');
      const filename = row.querySelector('.workspace-run-filename');
      return row.scrollWidth === row.clientWidth && filename.scrollWidth === filename.clientWidth
        && (${phase === 'history load'} || directory.scrollWidth > directory.clientWidth);
    })()`), true, `a long path keeps its filename visible after ${phase}`);
    await click(moreFiles);
    assert.equal(await js(`${workspaceResults}.querySelectorAll('.workspace-run-file').length`), 4);
    await click(`${workspaceResults}.querySelectorAll('.workspace-run-file')[3]`);
    await until(() => js(`${review}?.querySelector('.tool-call-diff-code.is-added')?.textContent === 'after'`), 'deferred file diff loaded');
    assert.equal(await js(`${reviewSelect}.value`), 'config.toml');
    await js(`${reviewSelect}.selectedIndex = 1; ${reviewSelect}.dispatchEvent(new Event('change', { bubbles: true }))`);
    assert.equal(await js(`${reviewSelect}.value`), 'tests/test_value.py');
    await click(`${review}.querySelector('.dialog-close-btn')`);
    await click(moreFiles);
    assert.equal(await js(`${workspaceResults}.querySelectorAll('.workspace-run-file').length`), 3);
    await click(`${workspaceResults}.querySelector('.workspace-run-actions button:last-child')`);
    await until(() => js(`!!${review}`), 'change review opened');
    assert.equal(await js(`${reviewSelect}.value`), editedPaths[0]);
    await click(`${review}.querySelector('.dialog-close-btn')`);
    await click(`${workspaceResults}.querySelector('summary')`);
    const evidence = await js(`${workspaceResults}.querySelector('details[open]').textContent`);
    assert.match(evidence, /python -m pytest/);
    assert.match(evidence, /Exit code 0/);
  }

  await call('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await call('Page.navigate', { url: appearancePage });
  await until(() => js(`${workspaceResultsSwitch}?.getAttribute('aria-checked') === 'true'`), 'workspace results preference persisted');
  await click(workspaceResultsSwitch);
  await until(() => js(`${workspaceResultsSwitch}.getAttribute('aria-checked') === 'false'`), 'workspace results switch is off');
  await call('Page.navigate', { url: workPage });
  await waitForWorkAnswer();
  assert.equal(await js(`!!${workspaceResults}`), false, 'workspace results are hidden after switching off');

  assert.equal(exceptions.length, 0, JSON.stringify(exceptions));
  console.log('PASS: the composer recovers from checkpoints and the workspace results preference survives a reload.');
} finally {
  resumeResponse?.end();
  liveRun?.response.end();
  pendingStop?.end();
  if (call && ws?.readyState === WebSocket.OPEN) await Promise.race([call('Browser.close'), delay(2000)]).catch(() => {});
  ws?.close();
  browser.kill();
  server.closeAllConnections();
  await new Promise(resolve => server.close(resolve));
  const resolved = path.resolve(profile);
  assert.equal(path.dirname(resolved), path.resolve(os.tmpdir()));
  assert.ok(path.basename(resolved).startsWith('k41-chat-resume-'));
  fs.rmSync(resolved, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
}
