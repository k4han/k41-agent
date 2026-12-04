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
    messages: [{ id: 'other-answer', role: 'assistant', content: 'Other conversation answer' }],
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
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  if (url.pathname === '/v2/api/chat/events') {
    let body = '';
    for await (const chunk of req) body += chunk;
    const payload = JSON.parse(body);
    sentMessages.push(payload);
    res.writeHead(200, { 'Content-Type': 'application/x-ndjson' });
    res.flushHeaders();
    protocolFixture(res, payload.thread_id);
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
  const continueButton = `document.querySelector('button[aria-label="Continue response"]')`;
  const clickContinue = () => js(`${continueButton}.click()`);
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
  await js(`(() => {
    const input = document.querySelector('.chat-prompt-input');
    input.value = 'Finish the original task';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('button[aria-label="Send message"]').click();
  })()`);
  await until(() => historyRefreshes >= 2, 'failed checkpoint refreshed');
  await until(() => js(`${continueButton}?.disabled === false`), 'inline continuation action after refresh');
  assert.equal(await js('document.querySelectorAll(".message.user").length'), 1);
  assert.equal(await js('document.querySelector(".message.error .message-text").textContent'), friendlyErrorText);
  assert.equal(await js('document.body.textContent.includes("BadRequestError")'), false, 'raw diagnostics must not appear in the transcript or toast');
  await call('Page.reload', { ignoreCache: true });
  await until(() => js(`${continueButton}?.disabled === false`), 'continuation restored after page reload');
  assert.equal(await js('document.querySelectorAll(".message.error").length'), 1, 'restoring must not duplicate the error');
  assert.equal(await js('document.querySelector(".message.error .message-text").textContent'), friendlyErrorText, 'page reload must show only the friendly message');
  await until(() => js(`!!document.querySelector('a[href="/c/other-turn"]')`), 'other conversation link');
  await js(`document.querySelector('a[href="/c/other-turn"]').click()`);
  await until(() => js('document.body.textContent.includes("Other conversation answer")'), 'other conversation loaded');
  assert.equal(await js(`!!${continueButton}`), false, 'completed conversations must not inherit the failed action');
  await js(`document.querySelector('a[href="/c/failed-turn"]').click()`);
  await until(() => js(`${continueButton}?.disabled === false`), 'continuation restored after switching conversations');
  assert.equal(await js('document.querySelector(".message.error .message-text").textContent'), friendlyErrorText, 'reopening must show only the friendly message');
  assert.equal(sentMessages.length, 1, 'reopening must not automatically restart the failed run');
  await js(`(() => {
    const input = document.querySelector('.chat-prompt-input');
    input.value = 'Keep this unsent draft';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    const transfer = new DataTransfer();
    transfer.items.add(new File(['draft'], 'draft.txt', { type: 'text/plain' }));
    const files = document.querySelector('.chat-composer input[type=file]');
    files.files = transfer.files;
    files.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
  await until(() => js('document.querySelectorAll(".chat-attachment-chip").length === 1'), 'unsent draft attachment');
  assert.deepEqual(await js('JSON.parse(localStorage.getItem("k41.dashboard.lastChatModel"))'), { agentName: 'default', provider: 'test', model: 'demo-model' }, 'failed sends still remember their agent and model');
  const rememberedModel = { agentName: 'other-agent', provider: 'other', model: 'last-sent-model' };
  await js(`localStorage.setItem('k41.dashboard.lastChatModel', ${JSON.stringify(JSON.stringify(rememberedModel))})`);
  await clickContinue();
  await until(() => Boolean(resumeResponse), 'checkpoint continuation request');
  assert.equal(sentMessages.at(-1).resume, true);
  assert.equal(sentMessages.at(-1).message, '');
  assert.equal(sentMessages.at(-1).thread_id, 'failed-turn');
  assert.equal(sentMessages.at(-1).checkpoint_id, undefined, 'resume uses the latest failed checkpoint');
  assert.equal(sentMessages.at(-1).attachments, undefined, 'draft attachments must not be resent');
  assert.equal(await js('document.querySelector(\'a[href="/c/failed-turn"]\')?.closest(".nav-history-item").classList.contains("running")'), true, 'resuming a checkpoint marks the conversation running');
  assert.deepEqual(await js('JSON.parse(localStorage.getItem("k41.dashboard.lastChatModel"))'), rememberedModel, 'resuming a checkpoint must not change the last sent model');
  assert.equal(await js(`${continueButton}.disabled`), true);
  assert.equal(await js('document.querySelectorAll(".message.user").length'), 1, 'resume must not create a user message');
  const modeForActiveRequest = sentMessages.at(-1).permission_mode;
  await choosePermissionMode('ask');
  assert.equal(sentMessages.at(-1).permission_mode, modeForActiveRequest);
  const requestCount = sentMessages.length;
  await clickContinue();
  assert.equal(sentMessages.length, requestCount, 'busy continuation cannot start another run');
  const beforeSecondFailureRefresh = historyRefreshes;
  history.resume_error.content = 'TimeoutError("Raw provider diagnostics for the second failure")';
  history.resume_error.code = 'timeout';
  history.resume_error.message = 'Provider timed out again. Please try again.';
  resumeResponse.end(JSON.stringify({ type: 'error', code: 'timeout', content: history.resume_error.content, message: history.resume_error.message }) + '\n');
  resumeResponse = null;
  await until(() => historyRefreshes > beforeSecondFailureRefresh, 'second failure refreshed');
  await until(() => js(`${continueButton}?.disabled === false
    && document.querySelectorAll('.message.error').length === 1
    && document.querySelector('.message.error').textContent.includes('Provider timed out again')`), 'continuation enabled after another failure');
  await clickContinue();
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
  assert.equal(await js('document.querySelector(".chat-prompt-input").value'), 'Keep this unsent draft');
  assert.equal(await js('document.querySelectorAll(".chat-attachment-chip").length'), 1);
  assert.deepEqual(await js('JSON.parse(localStorage.getItem("k41.dashboard.lastChatModel"))'), rememberedModel, 'repeated continuation and completion preserve the preference');
  await call('Page.reload', { ignoreCache: true });
  await until(() => js('document.body.textContent.includes("Task recovered successfully")'), 'completed conversation reloaded');
  assert.equal(await js(`!!${continueButton}`), false, 'completed runs must stay completed after reload');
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
  assert.equal(exceptions.length, 0, JSON.stringify(exceptions));
  console.log('PASS: continuation survives reloads and conversation switches, and the permission picker works during streaming and approval.');
} finally {
  resumeResponse?.end();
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
