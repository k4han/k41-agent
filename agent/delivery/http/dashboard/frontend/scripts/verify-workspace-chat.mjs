import { protocolFixture } from './protocol-fixture.mjs';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const staticRoot = fileURLToPath(new URL('../../static/', import.meta.url));
const draftOnly = process.argv.includes('--draft-only');
const gitOnly = process.argv.includes('--git-only');
const executable = process.env.BROWSER_EXECUTABLE || [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
].find(candidate => fs.existsSync(candidate));
assert.ok(executable, 'Set BROWSER_EXECUTABLE to run browser checks.');
assert.ok(fs.existsSync(path.join(staticRoot, 'index.html')), 'Run pnpm build before checking the production chat.');

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'k41-workspace-chat-'));
const filePath = path.join(root, 'source.txt');
fs.writeFileSync(filePath, 'initial content');
const repositoryRoot = draftOnly ? fs.mkdtempSync(path.join(os.tmpdir(), 'k41-workspace-chat-repository-')) : null;
const repositoryFile = 'repository-source.txt';
if (repositoryRoot) fs.writeFileSync(path.join(repositoryRoot, repositoryFile), 'repository content');
const workspace = { backend: 'local', locator: root, metadata: {} };
const requests = [];
const sentMessages = [];
const workspaceResolutions = [];
let composerScenario = false;
let failRepositories = false;
let runtimeScenario = false;
let switchFailure = false;
const runtimeRequests = [];
const hostSyncRequests = [];
const localSyncRequests = [];
const skillSuggestionsRequests = [];
const projectSettingsPath = '/dashboard-api/projects/41';
const projectSkill = {
  id: 'project-skill', name: 'repo-workflow', description: 'Run the checks for this repository.',
  shadowed: false, diagnostics: [],
  source: { scope: 'project', root, directory: '.agent/skills/repo-workflow', workspace },
};
let projectSkillMode = 'inherit';
let projectSecrets = [];
let runtimeStatusRequests = 0;
let runtimePayload = { kind: 'shared', workspace: { project_id: 41, project_workspace_id: 51, runtime_generation: 1,
  scope: { key: 'shared-project', kind: 'local', label: 'Shared project', metadata: {} }, execution: { ...workspace, label: 'Shared project' } },
  runtime: { status: 'ready', generation: 1, transition: null }, workspace_name: 'main',
  persistence: { status: 'clean', last_saved_at: '2026-01-01T00:00:00Z', last_error: '' },
  local_link: { path: root, revision: 'a'.repeat(64), status: 'active' } };
let chatResponse;
let gitPhase = 'clean';
let gitBranch = 'kai/topic';
let gitRepository = 'team/project';
let gitReads = 0;
const gitActions = [];
const changedFiles = ['source.txt', 'another.txt'];
const stagedFiles = () => changedFiles.slice(0, gitPhase === 'staged' ? 2 : gitPhase === 'selected' ? 1 : 0);
const unstagedFiles = () => gitPhase === 'unstaged' ? changedFiles : gitPhase === 'selected' ? changedFiles.slice(1) : [];
const modelName = 'demo-model-with-a-long-unabridged-name';
const fixtures = {
  '/dashboard-api/nav-projects': { projects: [], has_more: false, next_cursor: null },
  '/dashboard-api/catalog': { backends: [
    { name: 'local', title: 'Local', enabled: true },
    { name: 'daytona', title: 'Daytona', enabled: true, capabilities: ['sandbox_inventory'] },
    { name: 'modal', title: 'Modal', enabled: false },
  ] },
  '/dashboard-api/github': { repositories: [{ repository_id: 42, full_name: 'team/composer-project', default_branch: 'main' }] },
  [projectSettingsPath]: {
    id: 41, key: 'shared-project', label: 'Shared project', status: 'active',
    workspace: structuredClone(runtimePayload.workspace), runtime: { status: 'ready', generation: 1 },
  },
  [`${projectSettingsPath}/instructions`]: { path: 'AGENTS.md', exists: true, content: '# Project guide\nUse uv.', version: 'project-guide-version' },
  '/dashboard-api/browser/profiles': { profiles: [{ profile_id: 'work-profile', name: 'Work', is_builtin: true }] },
  '/dashboard-api/browser/projects/41/profile': { mode: 'inherit', profile_id: null, default_profile_id: 'work-profile', effective_profile_id: 'work-profile' },
  '/dashboard-api/sandboxes': { sandboxes: [{ sandbox_id: 'composer-sandbox', label: 'Composer sandbox', backend: 'daytona', root: '/workspace' }] },
  '/dashboard-api/workspace/browse': { path: root, parent: path.dirname(root), entries: [], roots: [], truncated: false },
  '/dashboard-api/agents/cards': { cards: [{ name: 'default', display_name: 'Default agent with a long display name', provider: 'test', model: modelName, valid: true }] },
  '/dashboard-api/agents/providers': { provider_names: ['test'], default_provider: 'test', default_model: modelName, model_catalogs: [{
    provider: 'test', provider_type: 'openai', default_model: modelName,
    models: [{ id: modelName, label: 'Demo model', source: 'config', reasoning_effort_levels: ['low', 'high'], reasoning_effort_default: 'high' }],
  }] },
  '/dashboard-api/chat-history/workspace-chat': {
    thread_id: 'workspace-chat',
    messages: Array.from({ length: 30 }, (_, index) => ({
      id: `history-${index}`,
      role: index % 2 ? 'assistant' : 'user',
      content: `History message ${index}\n\n${'Conversation content for scroll preservation. '.repeat(12)}`,
    })),
    platform: 'api', user_id: 'dashboard', channel_id: '', agent_name: 'default', workspace: { execution: workspace },
  },
  '/dashboard-api/workspace/default': { workspace },
  '/dashboard-api/chat-history/lazy-tools': {
    thread_id: 'lazy-tools', platform: 'api', user_id: 'dashboard', agent_name: 'default',
    messages: [
      { id: 'call', role: 'assistant', content: '', tool_calls: [{ id: 'history-tool', name: 'read', args: { path: 'source.txt' } }] },
      { id: 'result', role: 'tool', tool_call_id: 'history-tool', name: 'read', content: 'Historical result' },
      { id: 'answer', role: 'assistant', content: 'Historical answer' },
    ],
  },
};
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  if (url.pathname === '/v2/api/chat/events') {
    let body = '';
    for await (const chunk of req) body += chunk;
    sentMessages.push(JSON.parse(body));
    if (composerScenario) {
      res.setHeader('Content-Type', 'application/x-ndjson');
      res.end();
      return;
    }
    chatResponse = res;
    res.setHeader('Content-Type', 'application/x-ndjson');
    res.setHeader('Cache-Control', 'no-cache');
    protocolFixture(res, sentMessages.at(-1).thread_id);
    res.write(JSON.stringify({ type: 'tool_call', id: 'write-source', name: 'shell', args: { command: 'write source.txt' } }) + '\n');
    return;
  }
  if (url.pathname.startsWith('/dashboard-api/') || url.pathname === '/health') {
    res.setHeader('Content-Type', 'application/json');
    res.setHeader('X-CSRF-Token', 'workspace-test-csrf');
    const reply = value => res.end(JSON.stringify(value));
    const readJson = async () => {
      let raw = '';
      for await (const chunk of req) raw += chunk;
      return JSON.parse(raw);
    };
    if (url.pathname === projectSettingsPath && req.method === 'PATCH') {
      const { label } = await readJson();
      const project = fixtures[projectSettingsPath];
      project.label = label;
      project.workspace.scope.label = label;
      if (runtimePayload.workspace.project_id === project.id) runtimePayload.workspace.scope.label = label;
      return reply(project);
    }
    if (url.pathname === `${projectSettingsPath}/skills`) {
      return reply({ project_scan_error: null, packages: [
        { ...projectSkill, enabled: projectSkillMode !== 'disabled', default_enabled: true, mode: projectSkillMode },
        { id: 'global-skill', name: 'code-review', description: 'Review a change and surface actionable feedback.',
          enabled: true, default_enabled: true, mode: 'inherit', shadowed: false, diagnostics: [],
          source: { scope: 'global', root: '/home/user/.k41-agent/skills', directory: 'code-review' } },
      ] });
    }
    if (url.pathname === `${projectSettingsPath}/skills/project-skill` && req.method === 'PUT') {
      projectSkillMode = (await readJson()).mode;
      res.writeHead(204); res.end(); return;
    }
    if (url.pathname === '/dashboard-api/skill-packages/project-skill') {
      const body = '# Repository workflow';
      return reply({ package: { ...projectSkill, enabled: projectSkillMode !== 'disabled',
        valid: true, body, content: body, frontmatter: {}, file_version: 'project-skill-version' } });
    }
    if (url.pathname === '/dashboard-api/skill-packages/project-skill/files') {
      return reply({ entries: [], next_offset: null });
    }
    if (url.pathname === `${projectSettingsPath}/secrets`) {
      if (req.method === 'POST') {
        const body = await readJson();
        assert.equal(body.value, 'workspace-test-value');
        const secret = { name: body.name, enabled: true, updated_at: '2026-01-01T00:00:00Z' };
        projectSecrets = [secret];
        res.statusCode = 201;
        return reply(secret);
      }
      return reply({ secrets: projectSecrets });
    }
    if (url.pathname === '/dashboard-api/workspace/host-sync') {
      let raw = '';
      for await (const chunk of req) raw += chunk;
      hostSyncRequests.push(JSON.parse(raw));
      runtimePayload.host_mirror = { ...runtimePayload.host_mirror, status: 'synced', conflicts: [], resolution_token: null };
      return reply(runtimePayload.host_mirror);
    }
    if (url.pathname === '/dashboard-api/projects/41/local-sync') {
      let raw = '';
      for await (const chunk of req) raw += chunk;
      const body = JSON.parse(raw);
      localSyncRequests.push(body);
      return reply({ path: root, revision: 'b'.repeat(64), preview_token: 'd'.repeat(64),
        changes: [{ path: 'output.txt', action: 'add' }], conflicts: [], applied: Boolean(body.preview_token) });
    }
    if (url.pathname.startsWith('/dashboard-api/workspace/runtime/')) {
      runtimeStatusRequests += 1;
      return reply(runtimeScenario ? runtimePayload : { workspace: null, runtime: null });
    }
    if (url.pathname === '/dashboard-api/workspace/git/status') {
      gitReads += 1;
      if (!gitOnly) return reply({ is_git_repo: false, work_pending: false, read_only_reason: '' });
      if (gitPhase === 'uninitialized') return reply({ is_git_repo: false, work_pending: false, read_only_reason: '',
        data_source: 'live', can_init: true, revision: 'git-uninitialized' });
      return reply({ is_git_repo: true, data_source: 'live', read_only_reason: '', work_pending: gitPhase !== 'clean',
        revision: `git-${gitPhase}`, branch: gitBranch, head: gitPhase === 'committed' ? 'after' : gitPhase === 'initialized' ? '' : 'before',
        staged_count: stagedFiles().length, unstaged_count: unstagedFiles().length, ahead: 1, behind: 0,
        remote_names: gitRepository ? ['origin'] : [], remote: gitRepository ? 'origin' : '', can_push: gitBranch !== 'main' && !!gitRepository,
        can_commit: gitPhase === 'initialized' || gitBranch !== 'main', can_pull: !!gitRepository, can_fetch: !!gitRepository,
        default_branch: gitPhase === 'initialized' ? '' : 'main', remote_branches: gitRepository ? ['main'] : [],
        local_branches: gitPhase === 'initialized' ? [] : ['main', 'kai/topic'], tracking_branches: gitRepository ? ['main', 'other'] : [],
        author_configured: true, commit_attribution: 'user_and_bot', bot_coauthor: 'Kai Agent <bot@example.invalid>',
        pr_mode: gitRepository ? 'app' : '', repository: gitRepository, published: false });
    }
    if (url.pathname === '/dashboard-api/workspace/git/github-owners' && gitOnly) {
      assert.equal(url.searchParams.get('thread_id'), 'workspace-chat');
      return reply({ owners: [{ installation_id: 7, login: 'team', account_type: 'Organization' }], reason: '' });
    }
    if (url.pathname === '/dashboard-api/workspace/git/actions' && gitOnly) {
      const action = await readJson();
      assert.equal(action.thread_id, 'workspace-chat');
      assert.equal(action.revision, `git-${gitPhase}`);
      gitActions.push(action);
      if (action.action === 'stage') gitPhase = 'selected';
      if (action.action === 'stage_all') gitPhase = 'staged';
      if (action.action === 'unstage_all') gitPhase = 'unstaged';
      if (action.action === 'commit') gitPhase = 'committed';
      if (action.action === 'init') gitPhase = 'initialized';
      if (action.action === 'switch_branch') gitBranch = action.branch;
      if (action.action === 'pull') return reply({ head: 'after' });
      if (action.action === 'create_pr') return reply({ published: true, number: 42, url: 'https://github.com/team/project/pull/42' });
      if (action.action === 'create_repo') {
        gitRepository = 'team/' + action.name;
        return reply({ repository_created: true, remote: 'origin', repository: gitRepository, url: 'https://github.com/' + gitRepository });
      }
      return reply({});
    }
    if (url.pathname === '/dashboard-api/skill-packages') {
      skillSuggestionsRequests.push({
        effective: url.searchParams.get('effective'),
        workspace: JSON.parse(url.searchParams.get('workspace')),
        threadId: url.searchParams.get('thread_id'),
      });
      return reply({ packages: [
        { id: 'available-skill', name: 'available-skill', description: 'Available', enabled: true, shadowed: false },
        { id: 'inactive-skill', name: 'inactive-skill', description: 'Disabled', enabled: false, shadowed: false },
      ] });
    }
    if (url.pathname === '/dashboard-api/projects/41/runtime/switch') {
      let raw = '';
      for await (const chunk of req) raw += chunk;
      const body = JSON.parse(raw);
      runtimeRequests.push(body);
      if (switchFailure) {
        res.statusCode = 409;
        return reply({ detail: { code: 'workspace_busy', message: 'Another conversation is running.' } });
      }
      runtimePayload.runtime.transition = { operation_id: 'switch-browser', phase: 'saving', target_backend: body.backend };
      res.statusCode = 202;
      return reply({ operation_id: 'switch-browser', transition: runtimePayload.runtime.transition });
    }
    if (url.pathname === '/dashboard-api/github' && failRepositories) {
      res.statusCode = 503;
      return reply({ detail: 'Repository service unavailable' });
    }
    if (url.pathname === '/dashboard-api/workspace/resolve') {
      let body = '';
      for await (const chunk of req) body += chunk;
      const selection = JSON.parse(body);
      workspaceResolutions.push(selection);
      const backend = selection.backend || selection.workspace?.backend || 'local';
      const isDraftRepository = Boolean(repositoryRoot && selection.kind === 'github' && selection.repository_id === 42);
      const execution = {
        backend,
        locator: isDraftRepository ? repositoryRoot : selection.workspace?.locator || (backend === 'local' ? root : 'composer-sandbox'),
        label: selection.kind === 'github' ? 'team/composer-project' : 'Composer project',
        metadata: selection.kind === 'github' ? { source: 'github', repository_id: 42, repository_full_name: 'team/composer-project' } : {},
      };
      return reply({ workspace: isDraftRepository
        ? { ...runtimePayload.workspace, scope: { ...runtimePayload.workspace.scope, label: execution.label }, execution }
        : { execution } });
    }
    if (fixtures[url.pathname]) return reply(fixtures[url.pathname]);
    if (url.pathname.startsWith('/dashboard-api/workspace/')) {
      const locator = url.searchParams.get('locator');
      if (runtimeScenario && locator !== root) {
        if (url.pathname.endsWith('/tree')) return reply({ root: '/workspace', path: '/workspace', entries: [], truncated: false });
        if (url.pathname.endsWith('/changes')) return reply({ root: '/workspace', is_git_repo: false, changes: [] });
        return reply({ root: '/workspace', path: '/workspace/source.txt', content: fs.readFileSync(filePath, 'utf8'), size: fs.statSync(filePath).size, mime_type: 'text/plain' });
      }
      requests.push({
        kind: url.pathname.split('/').pop(), path: url.searchParams.get('path'),
        backend: url.searchParams.get('backend'), locator, mode: url.searchParams.get('mode'),
      });
      assert.ok(locator === root || (repositoryRoot && locator === repositoryRoot));
      if (url.pathname.endsWith('/tree')) return reply({ root: locator, path: locator, entries: fs.readdirSync(locator).map(name => ({ name, path: path.join(locator, name), kind: 'file', size: fs.statSync(path.join(locator, name)).size, modified_at: 1 })), truncated: false });
      if (url.pathname.endsWith('/changes')) {
        if (!gitOnly) return reply({ root: locator, is_git_repo: false, changes: [], message: 'Workspace is not a Git repository.' });
        const staged = stagedFiles();
        const unstaged = unstagedFiles();
        const changes = [...new Set([...staged, ...unstaged])].map(name => ({
          path: path.join(locator, name), git_path: name, status: 'modified', index_status: staged.includes(name) ? 'M' : ' ',
          working_tree_status: unstaged.includes(name) ? 'M' : ' ',
        }));
        return reply({ root: locator, is_git_repo: gitPhase !== 'uninitialized', changes });
      }
      if (url.pathname.endsWith('/diff') && gitOnly) return reply({ root: locator, path: filePath, diff: '+updated' });
      if (url.pathname.endsWith('/file')) {
        const fixtureFile = locator === repositoryRoot ? path.join(locator, repositoryFile) : filePath;
        return reply({ root: locator, path: fixtureFile, content: fs.readFileSync(fixtureFile, 'utf8'), mime_type: 'text/plain', size: fs.statSync(fixtureFile).size, binary: false, truncated: false, message: '' });
      }
    }
    return reply({ tools: [], agents: [], sessions: [], threads: [], packages: [], settings: {}, by_category: {}, backends: [], providers: [], current_version: 'test' });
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
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'k41-workspace-chat-browser-'));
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
  await call('Page.enable');
  await call('Runtime.enable');
  await call('Page.addScriptToEvaluateOnNewDocument', { source: `(() => {
    const timers = new Map();
    const nativeSet = window.setTimeout.bind(window);
    const nativeClear = window.clearTimeout.bind(window);
    window.setTimeout = (handler, delay, ...args) => {
      let id;
      const callback = () => { timers.delete(id); if (typeof handler === 'function') handler(...args); };
      id = nativeSet(callback, delay);
      if (delay === 60000 || delay === 120000) timers.set(id, { delay, callback });
      return id;
    };
    window.clearTimeout = id => { timers.delete(id); nativeClear(id); };
    window.workspacePolling = { poll(delay) {
      for (const [id, timer] of [...timers]) if (!delay || timer.delay === delay) { nativeClear(id); timer.callback(); }
    } };
  })();` });
  composerScenario = true;
  await call('Emulation.setDeviceMetricsOverride', { width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false });
  await call('Page.navigate', { url: base + '/chat' });
  await until(() => js('!!document.querySelector(".composer-workspace-trigger")'), 'composer project picker');
  assert.equal(await js('!!document.querySelector(".workspace-explorer")'), false, 'the unopened workspace must not mount');
  assert.equal(await js('performance.getEntriesByType("resource").some(entry => /\\/WorkspaceExplorer-[^/]+\\.js$/.test(entry.name))'), false,
    'chat must not download the unopened workspace chunk');
  await js(`document.querySelector('button[aria-label="Collapse workspace"]')?.click()`);
  await delay(300);
  assert.equal(await js('document.querySelector(".composer-workspace-label").textContent'), 'No workspace');
  assert.equal(await js('!!document.querySelector(".chat-welcome-hero .workspace-selector")'), false, 'welcome must not duplicate project selection');
  const click = async selector => {
    await js('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))');
    const point = await js(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      el.scrollIntoView({ block: 'nearest' });
      const r = el.getBoundingClientRect();
      const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
      if (!el.contains(hit)) throw new Error('Covered target: ' + ${JSON.stringify(selector)} + ', hit=' + hit?.className);
      return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
    })()`);
    await call('Input.dispatchMouseEvent', { type: 'mousePressed', button: 'left', clickCount: 1, ...point });
    await call('Input.dispatchMouseEvent', { type: 'mouseReleased', button: 'left', clickCount: 1, ...point });
  };
  const escape = () => call('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  const openPicker = async () => {
    await click('.composer-workspace-trigger');
    await until(() => js('!!document.querySelector(".composer-workspace-popover .workspace-selector")'), 'project popover');
  };
  const screenshot = async name => {
    const directory = process.env.COMPOSER_SCREENSHOT_DIR;
    if (!directory) return;
    fs.mkdirSync(directory, { recursive: true });
    const { data } = await call('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(path.join(directory, `${name}.png`), Buffer.from(data, 'base64'));
  };
  const source = title => js(`Array.from(document.querySelectorAll('.workspace-tab-btn')).find(el => el.textContent.trim() === ${JSON.stringify(title)}).click()`);
  const send = async text => {
    const count = sentMessages.length;
    await js(`(() => {
      const input = document.querySelector('.chat-prompt-input');
      input.value = ${JSON.stringify(text)};
      input.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('button[aria-label="Send message"]').click();
    })()`);
    await until(() => sentMessages.length === count + 1, 'composer message sent');
    await until(() => js(`!!document.querySelector('button[aria-label="Send message"]')`), 'composer stream completed');
  };
  if (gitOnly) {
    composerScenario = false;
    const gitButton = (label, clickButton = false) => js(`(() => {
      const button = Array.from(document.querySelectorAll('.workspace-git-panel button')).find(el =>
        el.textContent.replace(/\\s+/g, ' ').trim() === ${JSON.stringify(label)} && !el.disabled);
      if (button && ${clickButton}) button.click();
      return Boolean(button);
    })()`);
    const keyboardSelectAll = async mode => {
      const query = `input[aria-label="Select all ${mode} files"]`;
      await until(() => js(`!!document.querySelector(${JSON.stringify(query + ':enabled')})`), `select all ${mode} enabled`);
      await js(`document.querySelector(${JSON.stringify(query)}).focus()`);
      const key = { key: ' ', code: 'Space', windowsVirtualKeyCode: 32 };
      await call('Input.dispatchKeyEvent', { type: 'keyDown', ...key });
      await call('Input.dispatchKeyEvent', { type: 'keyUp', ...key });
      assert.equal(await js(`document.querySelector(${JSON.stringify(query)}).checked`), true);
    };
    await call('Page.navigate', { url: base + '/c/workspace-chat' });
    await until(() => gitReads > 0, 'initial clean Git status');
    assert.equal(await js('!!document.querySelector(".chat-workspace-git-indicator")'), false);
    await js(`(() => {
      const input = document.querySelector('.chat-prompt-input');
      input.value = 'Update source.txt';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('button[aria-label="Send message"]').click();
    })()`);
    await until(() => Boolean(chatResponse), 'Git conversation is running');
    gitPhase = 'unstaged';
    await delay(400);
    assert.equal(await js('!!document.querySelector(".chat-workspace-git-indicator")'), false, 'Git discovery waits for the turn');
    chatResponse.write(JSON.stringify({ type: 'final', content: 'Done.' }) + '\n');
    chatResponse.end();
    await until(() => js('!!document.querySelector(".chat-workspace-git-indicator")'), 'Git indicator after turn completion');
    assert.equal(await js('!!document.querySelector(".workspace-explorer")'), false, 'background Git discovery keeps the drawer closed');
    await click('button[aria-label="Open workspace"]');
    await until(() => js('!!document.querySelector(\'[role="tab"][title="Git"]\')'), 'background Git tab');
    assert.equal(await js('document.querySelector(\'[role="tab"][title="Git"]\').getAttribute("aria-selected")'), 'false');
    await click('[role="tab"][title="Git"]');
    await until(() => js('!!document.querySelector(\'[aria-label="Select source.txt"]:enabled\')'), 'unstaged file');
    await click('[aria-label="Select source.txt"]');
    assert.equal(await js('document.querySelector(\'[aria-label="Select all unstaged files"]\').indeterminate'), true);
    await until(() => gitButton('Stage selected (1)', true), 'stage selected file');
    await until(() => js('document.querySelector(\'[aria-label="Staged changes"] span\')?.textContent === "1"'), 'staged file count');
    assert.deepEqual(gitActions[0].paths, ['source.txt']);
    await click('[aria-label="Staged changes"]');
    await until(() => js('!!document.querySelector(".workspace-change-row")'), 'staged file row');
    await click('.workspace-change-row');
    await until(() => requests.some(request => request.kind === 'diff' && request.mode === 'staged'), 'staged diff request');
    await keyboardSelectAll('staged');
    assert.equal(await gitButton('Unstage all (1)', true), true);
    await until(() => js('document.querySelector(\'[aria-label="Staged changes"] span\')?.textContent === "0"'), 'empty index');
    await click('[aria-label="Unstaged changes"]');
    await keyboardSelectAll('unstaged');
    await screenshot('workspace-git-selection');
    assert.equal(await gitButton('Stage all (2)', true), true);
    await until(() => gitButton('Commit'), 'commit enabled after staging');
    assert.equal(gitActions.find(action => action.action === 'stage_all').paths, undefined);
    assert.equal(gitActions.find(action => action.action === 'unstage_all').paths, undefined);
    assert.equal(await gitButton('Commit', true), true);
    await until(() => js('!!document.querySelector(".workspace-git-form textarea")'), 'commit dialog');
    const attribution = '.workspace-git-form button[aria-label="Commit attribution"]';
    assert.equal(await js(`document.querySelector('${attribution}').value`), 'user_and_bot');
    assert.equal(await js('document.querySelector(".workspace-git-form").textContent.includes("Kai Agent <bot@example.invalid>")'), true);
    await js(`(() => {
      document.querySelector('${attribution}').click();
      document.querySelector('[role=option][data-value="user_only"]').click();
      const input = document.querySelector('.workspace-git-form textarea');
      input.value = 'Commit the selected edit';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('.workspace-git-form button[type="submit"]').click();
    })()`);
    await until(() => gitActions.some(action => action.action === 'commit'), 'commit request');
    assert.equal(gitActions.find(action => action.action === 'commit').message, 'Commit the selected edit');
    assert.equal(gitActions.find(action => action.action === 'commit').attribution, 'user_only');
    await until(() => js('!document.querySelector(".workspace-git-form")'), 'commit dialog closes');
    assert.equal(await gitButton('Create pull request', true), true);
    await until(() => js('!!document.querySelector(".workspace-git-form input[required]:enabled")'), 'pull request dialog');
    await js(`(() => {
      const input = document.querySelector('.workspace-git-form input[required]');
      input.value = 'Review the edit';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('.workspace-git-form button[type="submit"]').click();
    })()`);
    await until(() => js('!!document.querySelector(\'a[href="https://github.com/team/project/pull/42"]\')'), 'open pull request link');
    assert.equal(gitActions.find(action => action.action === 'create_pr').base, 'main');

    await until(() => gitButton('Fetch', true), 'fetch enabled');
    await until(() => gitActions.some(action => action.action === 'fetch'), 'fetch request');
    await until(() => gitButton('Pull', true), 'pull enabled');
    await until(() => gitActions.some(action => action.action === 'pull'), 'pull request sent');
    await until(() => js('!!document.querySelector(\'[aria-label="Switch branch"]:enabled\')'), 'switch branch ready');
    await click('[aria-label="Switch branch"]');
    await until(() => js('!!document.querySelector(".workspace-git-form select")'), 'switch branch dialog');
    await js(`(() => {
      const select = document.querySelector('.workspace-git-form select');
      select.value = 'local:main';
      select.dispatchEvent(new Event('change', { bubbles: true }));
      document.querySelector('.workspace-git-form button[type="submit"]').click();
    })()`);
    await until(() => js('document.querySelector(\'[aria-label="Switch branch"]\')?.title === "main"'), 'selected branch shown');
    assert.equal(gitActions.find(action => action.action === 'switch_branch').branch, 'main');

    gitPhase = 'uninitialized';
    gitRepository = '';
    await call('Emulation.setDeviceMetricsOverride', { width: 375, height: 844, deviceScaleFactor: 1, mobile: true });
    await until(() => js('!!document.querySelector(\'[aria-label="Refresh Git status"]:enabled\')'), 'refresh ready on mobile');
    await click('[aria-label="Refresh Git status"]');
    await until(() => gitButton('Initialize Git', true), 'initialize an untracked workspace');
    await until(() => gitButton('Create GitHub repository', true), 'create a repository before the first commit');
    await until(() => js('document.querySelector(".workspace-git-form select")?.value === "7"'), 'GitHub owner selected');
    assert.equal(await js('document.querySelector(\'.workspace-git-form input[value="private"]\').checked'), true);
    await screenshot('workspace-git-create-mobile');
    await js(`(() => {
      const form = document.querySelector('.workspace-git-form');
      const input = form.querySelector('input[placeholder="my-project"]');
      input.value = 'new-project';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      form.querySelector('input[value="public"]').click();
      form.querySelector('button[type="submit"]').click();
    })()`);
    await until(() => js('!!document.querySelector(\'.workspace-git-repository[href="https://github.com/team/new-project"]\')'), 'created repository shown');
    const create = gitActions.find(action => action.action === 'create_repo');
    assert.equal(create.visibility, 'public');
    assert.equal(create.installation_id, 7);
    assert.equal(gitActions.some(action => action.action === 'push'), false);
    assert.equal(await js(`(() => {
      const panel = document.querySelector('.workspace-git-panel');
      return panel.clientWidth > 0 && panel.scrollWidth <= panel.clientWidth + 1;
    })()`), true, 'Git controls fit the mobile drawer');
    assert.equal(exceptions.length, 0, JSON.stringify(exceptions));
    console.log('PASS: Git discovery, keyboard staging, commit, pull request, Fetch, Pull, branch switching and repository creation on mobile.');
  } else if (draftOnly) {
    await openPicker();
    await source('GitHub');
    await until(() => js('!!document.querySelector(".workspace-item-card")'), 'GitHub repository list');
    await click('.workspace-item-card');
    assert.equal(await js('document.querySelector(".composer-workspace-label").textContent'), 'team/composer-project');
    assert.match(await js('document.querySelector(".composer-workspace-backend").textContent'), /Local/);
    await escape();
    await click('button[aria-label="Open workspace"]');
    await until(() => workspaceResolutions.some(request => request.repository_id === 42), 'resolve the selected project before sending a message');
    await until(() => requests.some(request => request.kind === 'tree' && request.backend === 'local' && request.locator === repositoryRoot), 'load the selected project tree before sending a message');
    await until(() => js(`[...document.querySelectorAll('.workspace-tree-row')].some(row => row.textContent.includes(${JSON.stringify(repositoryFile)}))`), 'render the selected project file before sending a message');
    assert.equal(sentMessages.length, 0);
    await send('Use the selected workspace');
    assert.equal(sentMessages[0].workspace.project_id, 41);
    assert.equal(sentMessages[0].workspace.execution.locator, repositoryRoot);
    assert.equal(sentMessages[0].workspace.execution.backend, 'local');
    assert.equal(workspaceResolutions.length, 1, 'sending must reuse the resolved project workspace');
    assert.equal(exceptions.length, 0, JSON.stringify(exceptions));
    console.log('PASS: selecting a GitHub project loads its workspace before the first message.');
  } else {
  if (!process.argv.includes('--runtime-only')) {
  if (!process.argv.includes('--workspace-only')) {
  for (const dark of [false, true]) {
    await js(`document.documentElement.classList.toggle('dark', ${dark})`);
    for (const width of [320, 375, 399, 400, 480, 559, 560, 960]) {
      await js(`document.querySelector('.chat-composer').style.width = '${width}px'`);
      await delay(50);
      const bounds = await js(`(() => {
        const composer = document.querySelector('.chat-composer');
        const bar = composer.querySelector('.chat-composer-toolbar');
        const outer = bar.getBoundingClientRect();
        const controls = ['.chat-composer-more-wrapper > button', '.agent-picker-trigger', '.model-picker-trigger', '.chat-composer-send'];
        const rects = controls.map(selector => composer.querySelector(selector)).filter(el => getComputedStyle(el).display !== 'none').map(el => el.getBoundingClientRect());
        return {
          fits: rects.every(r => r.left >= outer.left && r.right <= outer.right + 1 && r.width >= 40 && r.height >= 40),
          row: rects.every(r => Math.abs((r.top + r.height / 2) - (rects[0].top + rects[0].height / 2)) < 1),
          sendSize: rects.at(-1).width === 44 && rects.at(-1).height === 44,
          overflow: bar.scrollWidth > bar.clientWidth,
          separateEffort: !!composer.querySelector('.chat-effort-button'),
          namesClipped: ['.agent-model-badge-agent', '.agent-model-badge-model'].map(selector => {
            const label = composer.querySelector(selector);
            return label.scrollWidth > label.clientWidth;
          }),
          projectInHeader: !!document.querySelector('.chat-header-right .composer-workspace-trigger') && !composer.querySelector('.composer-workspace-trigger'),
          settingsFontSize: ['.agent-picker-trigger', '.agent-model-badge-agent', '.agent-model-badge-model', '.agent-model-badge-effort'].every(selector => {
            const element = composer.querySelector(selector);
            return !element || getComputedStyle(element).fontSize === (selector === '.agent-model-badge-effort' ? '10px' : '12px');
          }),
          plainEffort: (() => {
            const model = composer.querySelector('.agent-model-badge-model');
            const effort = composer.querySelector('.agent-model-badge-effort');
            if (!effort) return false;
            const modelRect = model.getBoundingClientRect();
            const effortRect = effort.getBoundingClientRect();
            return model.parentElement.textContent === model.textContent + ' High'
              && modelRect.width > 0 && effortRect.left >= modelRect.right
              && effortRect.width > 0 && effort.scrollWidth <= effort.clientWidth
              && effortRect.right <= rects[2].right;
          })(),
          dividers: (() => {
            const permission = composer.querySelector('.permission-mode-picker .select-control-trigger').getBoundingClientRect();
            const neighbors = [[rects[1], rects[2]], [rects[2], permission]];
            const dividers = Array.from(composer.querySelectorAll('.agent-model-divider'));
            return dividers.length === neighbors.length && dividers.every((element, index) => {
              const divider = element.getBoundingClientRect();
              const [previous, next] = neighbors[index];
              return divider.width === 1 && divider.height === 16 && divider.left >= previous.right && divider.right <= next.left;
            });
          })(),
          noPickerCarets: Array.from(bar.querySelectorAll('.agent-picker-trigger svg, .model-picker-trigger svg, .permission-mode-picker .select-control-trigger svg'))
            .every(icon => !icon.classList.contains('lucide-chevron-down') || getComputedStyle(icon).display === 'none'),
          contentWidth: composer.clientWidth,
          grouped: composer.querySelector('.agent-picker-trigger').parentElement === composer.querySelector('.model-picker-trigger').parentElement,
          packed: rects.slice(1, -1).every((r, index) => r.left >= rects[index].right && r.left - rects[index].right <= 20),
          sendRight: outer.right - rects.at(-1).right <= 12,
          contextBesideSend: (() => {
            const context = composer.querySelector('.context-window-circle-btn')?.getBoundingClientRect();
            const send = rects.at(-1);
            return !context || (context.right <= send.left && send.left - context.right <= 6);
          })(),
        };
      })()`);
      assert.equal(bounds.fits && bounds.row && bounds.sendSize && !bounds.overflow, true, `single-row composer with 44px send at ${width}px, dark=${dark}: ${JSON.stringify(bounds)}`);
      assert.equal(bounds.grouped && bounds.packed && bounds.sendRight && bounds.contextBesideSend, true, `grouped left controls and right send at ${width}px: ${JSON.stringify(bounds)}`);
      assert.equal(bounds.separateEffort, false);
      assert.equal(bounds.plainEffort, true, `plain effort label fits next to the model at ${width}px: ${JSON.stringify(bounds)}`);
      assert.equal(await js('document.querySelector(".agent-model-badge-model").textContent'), modelName, 'model name must not be shortened before layout');
      if (width === 960) assert.deepEqual(bounds.namesClipped, [false, false], 'wide composer shows full agent and model names');
      if (width === 320) assert.ok(bounds.namesClipped.some(Boolean), 'narrow composer truncates names to keep controls visible');
      assert.equal(bounds.projectInHeader && bounds.settingsFontSize && bounds.dividers && bounds.noPickerCarets, true, `header project and compact settings at ${width}px: ${JSON.stringify(bounds)}`);
      await click('.agent-picker-trigger');
      await until(() => js('!!document.querySelector(".agent-card-item")'), 'independent agent menu');
      assert.equal(await js('!!document.querySelector(".model-item-row")'), false);
      await click('.model-picker-trigger');
      await until(() => js('!!document.querySelector(".model-item-row")'), 'independent model menu');
      assert.equal(await js('!!document.querySelector(".agent-card-item")'), false);
      await escape();
      assert.equal(await js('document.activeElement === document.querySelector(".model-picker-trigger")'), true);
      await openPicker();
      assert.equal(await js(`(() => {
        const r = document.querySelector('.composer-workspace-popover').getBoundingClientRect();
        return r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight
          && Math.abs(r.left + r.width / 2 - innerWidth / 2) <= 1
          && Math.abs(r.top + r.height / 2 - innerHeight / 2) <= 1;
      })()`), true, 'project dialog stays centered within the viewport');
      await escape();
      await until(() => js('!document.querySelector(".composer-workspace-popover")'), 'Escape closes project popover');
      assert.equal(await js('document.activeElement === document.querySelector(".composer-workspace-trigger")'), true, 'Escape restores project trigger focus');
    }
  }
  await js('document.querySelector(".chat-composer").style.removeProperty("width")');
  await js(`(() => {
    const transfer = new DataTransfer();
    for (let i = 0; i < 10; i++) transfer.items.add(new File(['Test attachment'], 'attachment-with-a-long-name-' + i + '.txt', { type: 'text/plain' }));
    const input = document.querySelector('.chat-composer input[type=file]');
    input.files = transfer.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
  await until(() => js('document.querySelectorAll(".chat-attachment-chip").length === 10'), 'multiple pending attachments');
  assert.equal(await js(`(() => {
    const list = document.querySelector('.chat-attachment-list');
    return list.getBoundingClientRect().height <= 96 && list.scrollHeight > list.clientHeight;
  })()`), true, 'pending attachment list must stay bounded and scrollable');
  await js('Array.from(document.querySelectorAll(".chat-attachment-remove")).forEach(button => button.click())');
  await send('Use an automatic temporary workspace');
  assert.equal(workspaceResolutions.length, 0, 'unselected project must preserve automatic temporary provisioning');
  assert.equal(sentMessages.at(-1).workspace ?? null, null);
  await openPicker();
  await source('No workspace');
  assert.equal(await js('document.querySelector(".composer-workspace-label").textContent'), 'No workspace');
  await source('Local Folder');
  await js(`(() => {
    const input = document.querySelector('.workspace-path-input');
    input.value = '/unapplied-project';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  await click('.chat-header-title');
  assert.equal(await js('!!document.querySelector(".composer-workspace-popover")'), false);
  assert.equal(await js('document.querySelector(".composer-workspace-label").textContent'), 'No workspace', 'closing must not commit a typed path');
  await openPicker();
  await source('Local Folder');
  await click('.workspace-browse-btn');
  await until(() => js('!!document.querySelector(".dialog-backdrop") && !!document.querySelector(".workspace-browser-path-val")'), 'nested folder browser');
  await escape();
  assert.equal(await js('!!document.querySelector(".dialog-backdrop")'), false);
  assert.equal(await js('!!document.querySelector(".composer-workspace-popover")'), true, 'nested Escape must preserve project popover');
  await click('.workspace-browse-btn');
  await until(() => js('document.querySelector(".workspace-browser-path-val")?.textContent !== "(none)"'), 'folder browse result');
  await click('.workspace-browser-actions [data-variant=primary]');
  assert.equal(await js('!!document.querySelector(".composer-workspace-popover")'), true, 'choosing a folder must preserve the project popover');
  await escape();
  await send('Use the selected local project');
  assert.equal(workspaceResolutions.at(-1).kind, 'local');
  assert.equal(sentMessages.at(-1).workspace.execution.locator, root);
  await openPicker();
  await source('GitHub');
  await until(() => js('!!document.querySelector(".workspace-item-card")'), 'GitHub repository list');
  await click('.workspace-item-card');
  assert.equal(await js('document.querySelector(".composer-workspace-label").textContent'), 'team/composer-project');
  await screenshot('project-popover');
  await escape();
  await send('Use the selected repository');
  assert.equal(workspaceResolutions.at(-1).repository_id, 42);
  assert.equal(workspaceResolutions.at(-1).backend, 'local');
  await openPicker();
  await click('.workspace-backend-control .select-control-trigger');
  assert.equal(await js('document.querySelectorAll(".workspace-selector [role=option]").length'), 2, 'disabled backend must not be selectable');
  const menuBounds = await js(`(() => {
    const menu = document.querySelector('.workspace-selector .select-control-menu[data-state=open]');
    return menu ? menu.getBoundingClientRect().toJSON() : null;
  })()`);
  const triggerBounds = await js(`(() => {
    return document.querySelector('.workspace-backend-control .select-control-trigger').getBoundingClientRect().toJSON();
  })()`);
  const popoverBounds = await js(`(() => {
    return document.querySelector('.composer-workspace-popover').getBoundingClientRect().toJSON();
  })()`);
  assert.ok(menuBounds, 'backend menu renders while open');
  const anchored = Math.abs(menuBounds.top - (triggerBounds.bottom + 6)) <= 2
    || Math.abs((menuBounds.bottom + 6) - triggerBounds.top) <= 2;
  assert.ok(anchored, `backend menu must stay anchored to its trigger (menu top=${menuBounds.top}, trigger bottom=${triggerBounds.bottom})`);
  assert.ok(
    menuBounds.top >= popoverBounds.top - 1 && menuBounds.bottom <= popoverBounds.bottom + 1
      && menuBounds.left >= popoverBounds.left - 1 && menuBounds.right <= popoverBounds.right + 1,
    `backend menu must not be displaced or clipped by the project popover (menu=${JSON.stringify(menuBounds)}, popover=${JSON.stringify(popoverBounds)})`,
  );
  await screenshot('project-popover-backend-menu');
  await escape();
  assert.equal(await js('!!document.querySelector(".composer-workspace-popover") && !document.querySelector(".workspace-selector [role=listbox]")'), true, 'backend Escape must preserve project popover');
  await escape();
  assert.equal(await js('!!document.querySelector(".composer-workspace-popover")'), false, 'a second Escape closes the project popover');
  await openPicker();
  await click('.workspace-backend-control .select-control-trigger');
  await click('.workspace-selector [role=option]:last-child');
  assert.equal(await js('!!document.querySelector(".composer-workspace-popover")'), true, 'backend selection must not dismiss the project popover');
  await source('Cloud Sandbox');
  await until(() => js('!!document.querySelector(".workspace-panel-sandbox .workspace-item-card")'), 'sandbox inventory');
  await click('.workspace-panel-sandbox .workspace-item-card');
  await escape();
  await send('Use the selected sandbox');
  assert.equal(workspaceResolutions.at(-1).kind, 'daytona');
  assert.equal(sentMessages.at(-1).workspace.execution.backend, 'daytona');
  failRepositories = true;
  await openPicker();
  await source('GitHub');
  await until(() => js('!!document.querySelector(".workspace-panel-github .error")'), 'repository error feedback');
  await escape();
  failRepositories = false;
  console.log('PASS: composer container widths, themes, project popover, nested folder browser, backend selection, temporary/local/GitHub/sandbox sends, and repository errors.');
  }
  composerScenario = false;
  await call('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });
  await call('Page.navigate', { url: base + '/c/workspace-chat' });
  await until(() => js('!!document.querySelector(".chat-prompt-input") && !document.querySelector(".chat-prompt-input").disabled'), 'existing conversation');
  await js(`document.querySelector('button[aria-label="Open workspace"]')?.click()`);
  await until(() => js('!!document.querySelector(".workspace-tree-row") && !!document.querySelector(".chat-prompt-input") && !document.querySelector(".chat-prompt-input").disabled'), 'production chat and local workspace');
  assert.equal(await js('!!document.querySelector(".workspace-header-actions [aria-label=\'Project settings\']")'), false, 'project settings require a bound project');
  assert.equal(await js('performance.getEntriesByType("resource").filter(entry => /\\/WorkspaceExplorer-[^/]+\\.js$/.test(entry.name)).length'), 1,
    'opening the workspace loads its separate chunk once');
  await js('window.workspaceElement = document.querySelector(".workspace-explorer"); document.querySelector(\'button[aria-label="Collapse workspace"]\').click()');
  assert.equal(await js('workspaceElement === document.querySelector(".workspace-explorer")'), true, 'closing retains the mounted workspace');
  await js('document.querySelector(\'button[aria-label="Open workspace"]\').click()');
  assert.equal(await js('workspaceElement === document.querySelector(".workspace-explorer")'), true, 'reopening retains workspace state');
  await call('Emulation.setDeviceMetricsOverride', { width: 1200, height: 1000, deviceScaleFactor: 1, mobile: false });
  await js('document.querySelector(\'[aria-label="Unpin navigation panel"]\')?.click()');
  await until(() => js('document.querySelector(".chat-shell").clientWidth === 1148'), 'collapsed navigation layout');
  const workspaceEdge = await js('document.querySelector(".workspace-resize-handle").getBoundingClientRect().left + 4');
  await call('Input.dispatchMouseEvent', { type: 'mousePressed', x: workspaceEdge, y: 200, button: 'left', clickCount: 1 });
  await call('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 560, y: 200, button: 'left', buttons: 1 });
  await call('Input.dispatchMouseEvent', { type: 'mouseReleased', x: 560, y: 200, button: 'left', clickCount: 1 });
  const workspaceWidth = () => js('document.querySelector(".workspace-drawer").getBoundingClientRect().width');
  await until(async () => Math.abs(await workspaceWidth() - 640) < 1, 'resized workspace width');
  const setDraft = text => js(`(() => {
    const input = document.querySelector('.chat-prompt-input');
    input.value = ${JSON.stringify(text)};
    input.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  const draftLayout = () => js(`(() => {
    const input = document.querySelector('.chat-prompt-input');
    return { height: input.clientHeight, clipped: input.scrollHeight > input.clientHeight + 1 && getComputedStyle(input).overflowY === 'hidden' };
  })()`);
  await setDraft('A draft should stay visible as the chat width changes. '.repeat(6));
  const wideDraft = await draftLayout();
  await click('[aria-label="Pin navigation panel"]');
  await until(() => js('document.querySelector(".chat-shell").clientWidth === 910'), 'expanded navigation layout');
  const chatWidth = await js('document.querySelector(".chat-panel").getBoundingClientRect().width');
  assert.ok(chatWidth >= 379, `The workspace must leave room for chat after the sidebar expands (chat: ${chatWidth}px)`);
  await until(async () => (await draftLayout()).height > wideDraft.height, 'draft grows as text wraps');
  const narrowDraft = await draftLayout();
  assert.equal(narrowDraft.clipped, false, 'draft text stays visible after the sidebar expands');
  await click('[aria-label="Unpin navigation panel"]');
  await until(async () => Math.abs(await workspaceWidth() - 640) < 1, 'restored workspace width');
  await until(async () => (await draftLayout()).height === wideDraft.height, 'restored draft height');
  await setDraft('');
  await click('[aria-label="Pin navigation panel"]');
  await call('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });
  await until(async () => Math.abs(await workspaceWidth() - 640) < 1, 'workspace width returns after widening the viewport');
  console.log('PASS: The workspace and draft adapt when the navigation sidebar changes the chat width.');
  await openPicker();
  assert.equal(await js('!!document.querySelector(".workspace-selector.locked") && !document.querySelector(".workspace-tab-btn")'), true, 'existing conversation project must remain locked');
  await escape();
  await js(`window.chatTranscript = document.querySelector('.transcript');
    chatTranscript.dispatchEvent(new WheelEvent('wheel', { bubbles: true, deltaY: -100 }));
    chatTranscript.scrollTop = Math.floor((chatTranscript.scrollHeight - chatTranscript.clientHeight) / 2);
    new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));`);
  await js(`
    window.chatScrollTop = chatTranscript.scrollTop;
    window.chatWasDetached = false;
    window.chatObserver = new MutationObserver(records => {
      if (records.some(record => Array.from(record.removedNodes).some(node => node === chatTranscript || node.contains?.(chatTranscript)))) {
        chatWasDetached = true;
      }
    });
    chatObserver.observe(document.body, { childList: true, subtree: true });`);
  assert.ok(await js('chatScrollTop') > 0, 'history must be scrollable before opening a file');
  await js('document.querySelector(".workspace-tree-row").click();');
  await until(() => js('document.querySelector(".workspace-file-panel")?.textContent.includes("initial content")'), 'initial file preview');
  await until(() => js('!!document.querySelector(".workspace-file-view-shiki")'), 'initial code rendering');
  assert.equal(await js('chatWasDetached'), false, 'opening a file must not detach the chat while highlighting loads');
  assert.equal(await js('document.querySelector(".transcript") === chatTranscript && chatTranscript.scrollTop === chatScrollTop'), true, 'opening a file must preserve the chat scroll position');
  await js('document.documentElement.classList.toggle("dark");');
  await delay(100);
  assert.equal(await js('!chatWasDetached && chatTranscript.scrollTop === chatScrollTop'), true, 'changing preview theme must preserve the chat scroll position');
  await js('document.querySelector(".workspace-file-tab.active .workspace-tab-close").click();');
  await until(() => js('!!document.querySelector(".workspace-tree-row")'), 'file tab closed');
  await js('document.querySelector(".workspace-tree-row").click();');
  await until(() => js('!!document.querySelector(".workspace-file-view-shiki")'), 'file preview reopened');
  assert.equal(await js('!chatWasDetached && chatTranscript.scrollTop === chatScrollTop'), true, 'closing and reopening a file must preserve the chat scroll position');
  await js('chatObserver.disconnect();');
  console.log('PASS: opening, closing, reopening, and changing the theme of a workspace file preserve chat scroll without detaching the chat.');
  const desktopSelectors = ['.chat-header-title', '.chat-prompt-input', '.workspace-tab', '.workspace-file-view-shiki .shiki code'];
  const fontSizes = selectors => js(`(${JSON.stringify(selectors)}).map(selector => getComputedStyle(document.querySelector(selector)).fontSize)`);
  assert.deepEqual(await fontSizes(desktopSelectors), desktopSelectors.map(() => '14px'), 'chat and workspace use 14px text on desktop');
  await js('document.documentElement.style.fontSize = "20px"');
  assert.deepEqual(await fontSizes(desktopSelectors), desktopSelectors.map(() => '17.5px'), 'chat and workspace scale with the root font size');
  await js('document.documentElement.style.removeProperty("font-size")');
  await js(`document.querySelector('button[aria-label="New tab"]').click();
    Array.from(document.querySelectorAll('.workspace-plus-menu-item')).find(item => item.textContent.includes('Git')).click();
    Array.from(document.querySelectorAll('.workspace-tab')).find(tab => tab.title.endsWith('source.txt')).click();`);
  await until(() => js('!!document.querySelector(".workspace-file-view-shiki")'), 'cached code rendering');
  if (process.argv.includes('--workspace-only')) {
    await js('Array.from(document.querySelectorAll(".workspace-tab")).find(tab => tab.title === "Files Explorer").click()');
    await delay(400);
    await js(`(() => {
      const input = document.querySelector('.chat-prompt-input');
      input.value = 'Update source.txt';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      document.querySelector('button[aria-label="Send message"]').click();
    })()`);
    await until(() => Boolean(chatResponse), 'workspace chat stream starts');
    await js('window.workspaceCode = document.querySelector(".workspace-file-view-shiki").firstChild');
    const quietReads = requests.filter(request => request.kind === 'tree').length;
    for (let index = 1; index <= 2; index++) {
      await js('workspacePolling.poll(60000)');
      await until(() => requests.filter(request => request.kind === 'tree').length >= quietReads + index, 'running workspace poll');
      await delay(150);
    }
    assert.equal(await js('document.querySelector(".workspace-file-view-shiki").firstChild === workspaceCode'), true, 'unchanged polls retain the preview DOM');
    fs.writeFileSync(filePath, 'written while tool is running');
    fs.writeFileSync(path.join(root, 'created.txt'), 'new file');
    await js('workspacePolling.poll(60000)');
    await until(() => js('document.querySelector(".workspace-file-panel")?.textContent.includes("written while tool is running")'), 'fallback updates external writes during streaming');
    assert.equal(chatResponse.writableEnded, false);
    fs.writeFileSync(filePath, 'written at tool completion');
    chatResponse.write(JSON.stringify({ type: 'tool_result', tool_call_id: 'write-source', name: 'shell', content: 'Command exited with code 0.' }) + '\n');
    await until(() => js('document.querySelector(".workspace-file-panel")?.textContent.includes("written at tool completion")'), 'tool events update the preview immediately');
    assert.equal(await js('Array.from(document.querySelectorAll(".workspace-tree-row")).some(row => row.textContent.includes("created.txt"))'), true);
    chatResponse.write(JSON.stringify({ type: 'final', content: 'Done.' }) + '\n');
    chatResponse.end();
    await until(() => js(`!!document.querySelector('button[aria-label="Send message"]')`), 'workspace stream finishes');
    console.log('PASS: production workspace preserves chat scroll and cached previews, polls external writes at 60 seconds, and applies tool events during streaming.');
  } else {
  await js(`(() => {
    const input = document.querySelector('.chat-prompt-input');
    input.value = 'Update source.txt';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('button[aria-label="Send message"]').click();
  })()`);
  await until(() => Boolean(chatResponse), 'chat stream starts');
  assert.equal(await js(`(() => {
    const bar = document.querySelector('.chat-composer-toolbar').getBoundingClientRect();
    const stop = document.querySelector('.chat-composer-stop').getBoundingClientRect();
    const context = document.querySelector('.context-window-circle-btn').getBoundingClientRect();
    return bar.right - stop.right <= 12 && context.right <= stop.left && stop.left - context.right <= 6;
  })()`), true, 'stop stays at the right edge beside context while streaming');

  const scrollMetrics = () => js(`(() => {
    const transcript = document.querySelector('.transcript');
    return { top: transcript.scrollTop, height: transcript.scrollHeight, viewport: transcript.clientHeight };
  })()`);
  const toolOutput = 'Command exited with code 0.\n' + 'Expanded tool output.\n'.repeat(40);
  const shortToolHeight = await js('document.querySelector(".activity-group-body").getBoundingClientRect().height');
  assert.ok(shortToolHeight > 0 && shortToolHeight < 280, 'a short tool run must only occupy the height of its content');
  assert.equal(await js('document.querySelector(".activity-group-label").textContent'), '1 tool call · Running', 'a live tool group has its own count and running status');
  chatResponse.write(JSON.stringify({ type: 'tool_result', tool_call_id: 'write-source', name: 'shell', content: toolOutput }) + '\n');
  await until(() => requests.some(request => request.kind === 'tree'), 'workspace refresh after tool output');
  assert.equal(await js('document.querySelector(".tool-call-body")'), null, 'closed tool details are not mounted');
  await delay(100);
  const collapsed = await scrollMetrics();
  await click('.tool-call > summary');
  await until(() => js('document.querySelector(".tool-call-body")?.textContent.includes("Expanded tool output.")'), 'opening a tool mounts its latest output');
  await delay(100);
  const expanded = await scrollMetrics();
  assert.ok(expanded.height >= collapsed.height, 'tool content can grow until reaching the height cap');
  assert.ok(Math.abs(expanded.top - collapsed.top) <= 1, 'expanding a tool must preserve the reading position');
  assert.equal(await js('document.querySelector(".activity-group-body").getBoundingClientRect().height'), 280, 'long tool output stops growing at the height cap');

  for (let index = 0; index < 2; index++) {
    const id = `scroll-tool-${index}`;
    chatResponse.write(JSON.stringify({ type: 'tool_call', id, name: 'shell', args: { command: `inspect output ${index}` } }) + '\n');
    chatResponse.write(JSON.stringify({ type: 'tool_result', tool_call_id: id, name: 'shell', content: toolOutput }) + '\n');
  }
  await until(() => js('document.querySelectorAll(".tool-call").length === 3'), 'more tools arrive while paused');
  await js('document.querySelectorAll(".tool-call:not([open]) > summary").forEach(summary => summary.click())');
  await until(() => js('document.querySelectorAll(".tool-call[open]").length === 3'), 'expanded tool rows');
  assert.equal((await scrollMetrics()).height, expanded.height, 'new tools must only grow the inner scroll range');
  assert.ok(Math.abs((await scrollMetrics()).top - expanded.top) <= 1, 'more streamed tools must not move the reading position');
  const toolsAtBottom = () => js(`(() => {
    const body = document.querySelector('.activity-group-body');
    return body.scrollTop > 0 && Math.abs(body.scrollHeight - body.clientHeight - body.scrollTop) <= 1;
  })()`);
  await until(toolsAtBottom, 'new tools and expanded results automatically scroll the tool viewport to the bottom');
  const toolBounds = await js(`(() => {
    const body = document.querySelector('.activity-group-body');
    window.firstToolRow = body.querySelector('.tool-call');
    return body.getBoundingClientRect().toJSON();
  })()`);
  await call('Input.dispatchMouseEvent', {
    type: 'mouseWheel', x: toolBounds.left + 4, y: toolBounds.top + 40,
    deltaX: 0, deltaY: -160,
  });
  await until(async () => !await toolsAtBottom(), 'scrolling up leaves the bottom of the tool viewport');
  await delay(150);
  const pausedToolTop = await js('document.querySelector(".activity-group-body").scrollTop');
  chatResponse.write(JSON.stringify({ type: 'tool_call', id: 'scroll-paused', name: 'read', args: { path: 'paused.txt' } }) + '\n');
  await until(() => js('document.querySelectorAll(".tool-call").length === 4'), 'a new tool arrives while the user reads earlier output');
  await delay(150);
  assert.equal(await js('document.querySelector(".activity-group-body").scrollTop'), pausedToolTop, 'new tools must preserve the inner reading position after scrolling up');
  const beforeInnerScroll = await scrollMetrics();
  for (let index = 0; index < 2; index++) {
    await call('Input.dispatchMouseEvent', {
      type: 'mouseWheel', x: toolBounds.left + 4, y: toolBounds.top + 40,
      deltaX: 0, deltaY: 100000,
    });
    await delay(150);
  }
  assert.equal(await js(`(() => {
    const body = document.querySelector('.activity-group-body');
    return body.scrollTop > 0 && Math.abs(body.scrollHeight - body.clientHeight - body.scrollTop) <= 1;
  })()`), true, 'the tool viewport scrolls independently to its bottom');
  assert.equal((await scrollMetrics()).top, beforeInnerScroll.top, 'inner wheel scrolling must not chain to the main transcript at its boundary');
  const resumedToolTop = await js('document.querySelector(".activity-group-body").scrollTop');
  chatResponse.write(JSON.stringify({ type: 'tool_call', id: 'scroll-resumed', name: 'read', args: { path: 'resumed.txt' } }) + '\n');
  await until(() => js('document.querySelectorAll(".tool-call").length === 5'), 'a new tool arrives after returning to the bottom');
  await until(async () => await toolsAtBottom()
    && await js('document.querySelector(".activity-group-body").scrollTop') > resumedToolTop, 'returning to the bottom resumes automatic following for new tools');
  assert.equal((await scrollMetrics()).height, expanded.height, 'automatic inner scrolling keeps the main scroll range unchanged once capped');
  await js('document.querySelector(".transcript").scrollTop = 0');
  await until(() => js('!!document.querySelector(".scroll-to-bottom-btn")'), 'scroll back through history before checking main wheel navigation');
  const transcriptBounds = await js(`(() => {
    const transcript = document.querySelector('.transcript');
    return { ...transcript.getBoundingClientRect().toJSON(), scrollbarWidth: transcript.offsetWidth - transcript.clientWidth };
  })()`);
  await call('Input.dispatchMouseEvent', {
    type: 'mouseWheel', x: transcriptBounds.left + 4, y: transcriptBounds.top + 40,
    deltaX: 0, deltaY: 100000,
  });
  const atBottom = async () => {
    const metrics = await scrollMetrics();
    return Math.abs(metrics.height - metrics.viewport - metrics.top) <= 1;
  };
  await until(atBottom, 'mouse wheel reaches the expanded conversation bottom');
  assert.equal(await js('!!document.querySelector(".transcript-anchor-spacer")'), false, 'reaching the content bottom releases blank anchor space');

  await js('document.querySelector(".transcript").scrollTop = 0');
  await until(() => js('!!document.querySelector(".scroll-to-bottom-btn")'), 'scroll back through history');
  const metrics = await scrollMetrics();
  const thumbCenter = transcriptBounds.top + metrics.viewport * metrics.viewport / metrics.height / 2;
  const scrollbarX = transcriptBounds.right - transcriptBounds.scrollbarWidth / 2;
  await call('Input.dispatchMouseEvent', { type: 'mouseMoved', x: scrollbarX, y: thumbCenter });
  await call('Input.dispatchMouseEvent', { type: 'mousePressed', x: scrollbarX, y: thumbCenter, button: 'left', buttons: 1, clickCount: 1 });
  await call('Input.dispatchMouseEvent', { type: 'mouseMoved', x: scrollbarX, y: transcriptBounds.bottom - 2, button: 'left', buttons: 1 });
  await delay(100);
  await call('Input.dispatchMouseEvent', { type: 'mouseReleased', x: scrollbarX, y: transcriptBounds.bottom - 2, button: 'left', clickCount: 1 });
  await until(atBottom, 'dragging the main scrollbar reaches the expanded conversation bottom');
  console.log('PASS: tool runs grow up to their height cap, follow new tools, pause when scrolling up, and resume at the bottom without chaining to the main transcript.');

  chatResponse.write(JSON.stringify({ type: 'message', content: 'I wrote and read the files.' }) + '\n');
  await until(() => js('document.querySelector(".activity-group + .message.assistant")?.textContent.includes("I wrote and read the files.")'), 'narration stays after its preceding tools');
  assert.equal(await js('document.querySelector(".activity-group-body").hidden'), true, 'narration automatically collapses the preceding tools');
  assert.equal(await js('document.querySelector(".activity-group-label").textContent'), '5 tool calls · Finished', 'the settled group retains its own count and status');
  assert.equal(await js('document.querySelectorAll(".activity-group .message").length'), 0, 'assistant text is never nested inside a tool group');
  assert.equal(await js('document.querySelector(".activity-group-body .tool-call") === firstToolRow'), true, 'receiving narration preserves the existing tool DOM');
  await click('.activity-group + .message.assistant .message-markdown p');
  assert.equal(await js('document.querySelector(".activity-group-body").hidden'), true, 'clicking standalone narration must not toggle a tool group');
  await click('.activity-group-toggle');
  assert.equal(await js('document.querySelector(".activity-group-body").hidden'), false, 'clicking the group header expands its tools below it');
  assert.equal(await js(`(() => {
    const group = document.querySelector('.activity-group');
    return group.querySelector('.activity-group-body').getBoundingClientRect().top
      >= group.querySelector('.activity-group-summary').getBoundingClientRect().bottom;
  })()`), true, 'expanded tools appear below their own header');
  await click('.activity-group-toggle');
  assert.equal(await js('document.querySelector(".activity-group-body").hidden'), true, 'the chevron collapses the same tools');
  await js('document.querySelector(".activity-group-toggle").focus()');
  await call('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, text: '\r' });
  await call('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 });
  assert.equal(await js('document.querySelector(".activity-group-toggle").getAttribute("aria-expanded")'), 'true', 'the collapse control supports the keyboard');
  chatResponse.write(JSON.stringify({ type: 'tool_call', id: 'verify-source', name: 'read', args: { path: 'source.txt' } }) + '\n');
  await until(() => js('document.querySelectorAll(".activity-group").length === 2'), 'a new tool run starts after narration');
  assert.equal(await js('document.querySelectorAll(".activity-group.is-open").length'), 2, 'a new tool group preserves the manual state of the earlier group');
  assert.equal(await js(`(() => {
    const firstGroup = document.querySelector('.activity-group');
    const narration = firstGroup.nextElementSibling;
    return narration.classList.contains('message')
      && narration.textContent.includes('I wrote and read the files.')
      && narration.nextElementSibling.classList.contains('activity-group');
  })()`), true, 'the transcript preserves tools, narration, then the next tool run in chronological order');
  const nextToolHeight = await js('document.querySelectorAll(".activity-group-body")[1].getBoundingClientRect().height');
  assert.ok(nextToolHeight > 0 && nextToolHeight < 280, 'a new short tool run starts at its natural content height');
  console.log('PASS: tool groups have independent count and status headers, open downward with mouse and keyboard, and preserve narration between runs.');

  await js(`window.previewNode = document.querySelector('.workspace-file-view-shiki').firstChild;
    window.backgroundMutations = [];
    window.backgroundObserver = new MutationObserver(records => backgroundMutations.push(...records));
    backgroundObserver.observe(document.querySelector('.workspace-explorer'), {
      childList: true, subtree: true, attributes: true, attributeFilter: ['class', 'disabled', 'title'],
    });`);
  const quietReads = requests.filter(request => request.kind === 'tree').length;
  for (let index = 1; index <= 2; index++) {
    await js('workspacePolling.poll(60000)');
    await until(() => requests.filter(request => request.kind === 'tree').length >= quietReads + index, 'unchanged running poll');
    await delay(150);
  }
  await delay(150);
  assert.equal(await js('backgroundMutations.length'), 0, 'unchanged running polls must not flash loading states or rebuild content');
  assert.equal(await js('document.querySelector(".workspace-file-view-shiki").firstChild === previewNode'), true, 'unchanged polling must preserve code DOM');
  await js('backgroundObserver.disconnect();');
  const readsBeforeWrite = requests.filter(request => request.kind === 'tree').length;
  fs.writeFileSync(filePath, 'written while tool is running');
  fs.writeFileSync(path.join(root, 'created.txt'), 'new file');
  await js('workspacePolling.poll(60000)');
  await until(() => js('document.querySelector(".workspace-file-panel")?.textContent.includes("written while tool is running")'), 'live preview before tool_result', 18000);
  assert.equal(chatResponse.writableEnded, false, 'chat must still be streaming');
  assert.ok(requests.filter(request => request.kind === 'tree').length > readsBeforeWrite, 'running chat refreshes the tree');

  fs.writeFileSync(filePath, 'written at tool completion');
  const event = JSON.stringify({ type: 'tool_result', tool_call_id: 'write-source', name: 'shell', content: 'Command exited with code 0.' }) + '\n';
  chatResponse.write(event.slice(0, 20));
  chatResponse.write(event.slice(20));
  await until(() => js('document.querySelector(".workspace-file-panel")?.textContent.includes("written at tool completion")'), 'tool_result updates preview during the stream');
  await js('Array.from(document.querySelectorAll(".workspace-tab")).find(tab => tab.title === "Files Explorer").click();');
  assert.equal(await js('Array.from(document.querySelectorAll(".workspace-tree-row")).some(row => row.textContent.includes("created.txt"))'), true, 'newly written files appear during chat');
  const finalAnswer = 'Done.\n\n```text\nUpdated files\n```\n\n| File | Status |\n| --- | --- |\n| source.txt | Updated |';
  chatResponse.write(JSON.stringify({ type: 'final', content: finalAnswer }) + '\n');
  await until(() => js('!!document.querySelector(".message-markdown .markdown-code-frame pre code") && !!document.querySelector(".message-markdown td")'), 'formatted assistant response');
  assert.equal(await js('document.querySelectorAll(".activity-group-body")[1].hidden'), true, 'the final answer collapses its own preceding tool run');
  assert.equal(await js(`(() => {
    const groups = document.querySelectorAll('.activity-group');
    const answer = groups[groups.length - 1].nextElementSibling;
    return answer.classList.contains('message') && answer.textContent.includes('Done.');
  })()`), true, 'the final answer is an independent message after the tools');
  const messageSelectors = ['.message.user .message-text', '.message-markdown', '.message-markdown .markdown-code-frame pre code', '.message-markdown td', '.workspace-tree-row'];
  assert.deepEqual(await fontSizes(messageSelectors), messageSelectors.map(() => '14px'), 'messages, code, tables, and file rows use 14px text');
  await call('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await delay(300);
  const mobileDrawerBounds = await js(`(() => {
    const drawer = document.querySelector('.workspace-drawer').getBoundingClientRect();
    return { left: drawer.left, width: drawer.width, viewport: innerWidth };
  })()`);
  assert.equal(
    mobileDrawerBounds.left <= 1 && Math.abs(mobileDrawerBounds.width - mobileDrawerBounds.viewport) <= 1,
    true,
    `workspace drawer fills the mobile viewport: ${JSON.stringify(mobileDrawerBounds)}`,
  );
  assert.deepEqual(await fontSizes(messageSelectors), messageSelectors.map(() => '14px'), 'mobile retains readable message and workspace text');
  assert.deepEqual(await fontSizes(['.chat-prompt-input']), ['16px'], 'mobile input prevents automatic zoom');
  fixtures['/dashboard-api/chat-history/workspace-chat'].messages.push(
    { role: 'user', content: 'Update source.txt' },
    { role: 'assistant', content: '', tool_calls: [
      { id: 'write-source', name: 'shell', args: { command: 'write source.txt' } },
      { id: 'scroll-tool-0', name: 'shell', args: { command: 'inspect output 0' } },
      { id: 'scroll-tool-1', name: 'shell', args: { command: 'inspect output 1' } },
      { id: 'scroll-paused', name: 'read', args: { path: 'paused.txt' } },
      { id: 'scroll-resumed', name: 'read', args: { path: 'resumed.txt' } },
    ] },
    { role: 'tool', tool_call_id: 'write-source', name: 'shell', content: toolOutput },
    { role: 'assistant', content: 'I wrote and read the files.', tool_calls: [
      { id: 'verify-source', name: 'read', args: { path: 'source.txt' } },
    ] },
    { role: 'assistant', content: finalAnswer },
  );
  chatResponse.end();
  await until(() => js(`!!document.querySelector('button[aria-label="Send message"]')`), 'chat completes');
  await until(() => js('document.querySelectorAll(".transcript > .message.assistant .assistant-actions").length === 1'), 'the standalone final answer exposes its actions after streaming and history refresh');
  assert.equal(await js('document.querySelectorAll(".transcript > .message.assistant .assistant-actions").length'), 1, 'only the final message has answer actions');
  assert.equal(await js(`(() => {
    const groups = document.querySelectorAll('.activity-group');
    return groups.length === 2
      && groups[0].nextElementSibling.textContent.includes('I wrote and read the files.')
      && groups[0].nextElementSibling.nextElementSibling === groups[1]
      && groups[1].nextElementSibling.textContent.includes('Done.');
  })()`), true, 'history refresh preserves chronological groups and independent assistant messages');
  await js(`document.querySelector('button[aria-label="Collapse workspace"]')?.click()`);
  await delay(300);
  for (const width of [320, 375, 480, 560, 960]) {
    await call('Emulation.setDeviceMetricsOverride', { width, height: 844, deviceScaleFactor: 1, mobile: width < 768 });
    await delay(100);
    assert.equal(await js(`(() => {
      const composer = document.querySelector('.chat-composer');
      const toolbar = composer.querySelector('.chat-composer-toolbar');
      const bounds = composer.getBoundingClientRect();
      const context = composer.querySelector('.context-window-circle-btn').getBoundingClientRect();
      const send = composer.querySelector('.chat-composer-send').getBoundingClientRect();
      const agent = composer.querySelector('.agent-picker-trigger').getBoundingClientRect();
      const model = composer.querySelector('.model-picker-trigger').getBoundingClientRect();
      return toolbar.scrollWidth <= toolbar.clientWidth && context.width >= 40 && send.width === 44 && send.height === 44
        && agent.width >= 40 && model.width >= 40 && model.left >= agent.right
        && context.right <= send.left && send.left - context.right <= 6 && bounds.right - send.right <= 12
        && send.right <= bounds.right && Math.abs((context.top + context.height / 2) - (send.top + send.height / 2)) < 1;
    })()`), true, `context and send remain visible at ${width}px`);
    await openPicker();
    if (width === 375 || width === 960) await screenshot(`locked-project-${width}`);
    await escape();
    if (width === 375 || width === 960) await screenshot(`composer-${width}`);
  }
  await js('document.querySelector(".transcript > .message.assistant .assistant-actions .message-action-btn").click()');
  assert.equal(await js('document.querySelectorAll(".activity-group-body")[1].hidden'), true, 'copying the closing answer must not toggle tools');
  await call('Page.navigate', { url: base + '/c/lazy-tools' });
  await until(() => js('document.body.textContent.includes("Historical answer")'), 'historical tool group');
  assert.equal(await js('document.querySelectorAll(".activity-group .tool-call").length'), 0, 'unvisited historical groups do not mount tool rows');
  await click('.activity-group-toggle');
  await until(() => js('!!document.querySelector(".tool-call")'), 'historical group expanded');
  assert.equal(await js('document.querySelector(".tool-call-body")'), null, 'historical tool output stays deferred until its own details open');
  await click('.tool-call > summary');
  await until(() => js('document.querySelector(".tool-call-body")?.textContent.includes("Historical result")'), 'historical result mounted');
  await js('window.historicalTool = document.querySelector(".tool-call")');
  await click('.activity-group-toggle');
  await click('.activity-group-toggle');
  assert.equal(await js('historicalTool === document.querySelector(".tool-call") && historicalTool.open'), true, 'group toggles preserve visited tool state');
  }
  }
  runtimeScenario = true;
  await call('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await call('Page.navigate', { url: base + '/c/workspace-chat' });
  await until(() => js('document.querySelector(".composer-workspace-label")?.textContent.includes("Shared project")'), 'shared runtime binding');
  await click('.composer-workspace-trigger');
  await until(() => js('!!document.querySelector(".composer-runtime-picker")'), 'runtime switch picker');
  assert.match(await js('document.querySelector(".composer-runtime-picker").textContent'), /this session's backend/i);
  const chooseBackend = async name => {
    await click('.composer-runtime-picker button[aria-label="Execution backend"]');
    await js(`Array.from(document.querySelectorAll('[role="option"]')).find(el => el.textContent.trim() === ${JSON.stringify(name)}).click()`);
  };
  await chooseBackend('Daytona');
  assert.equal(await js('!!document.querySelector(".composer-runtime-picker")'), true, 'backend menu remains inside the project popover');
  const beforeStoragePoll = runtimeStatusRequests;
  await js('workspacePolling.poll()');
  await until(() => runtimeStatusRequests > beforeStoragePoll, 'idle storage status refresh');
  assert.equal(await js(`document.querySelector('.composer-runtime-picker button[aria-label="Execution backend"]').textContent.includes('Daytona')`), true,
    'storage polling keeps the selected destination backend');
  await click('.composer-runtime-picker button[data-variant=primary]');
  await until(() => runtimeRequests.length === 1, 'switch API accepted');
  assert.deepEqual(runtimeRequests[0], { thread_id: 'workspace-chat', backend: 'daytona', project_workspace_id: 51, expected_generation: 1 });
  await until(() => js('document.querySelector(".composer-runtime-picker button[data-variant=primary]")?.disabled'), 'switch progress disables duplicate requests');
  assert.equal(await js('document.querySelector(".chat-prompt-input").disabled'), true, 'workspace switch blocks new messages');
  runtimePayload = { ...runtimePayload, workspace: { ...runtimePayload.workspace, runtime_generation: 2,
    execution: { backend: 'daytona', locator: 'switched-sandbox', label: 'Shared project', metadata: { root: '/workspace' } } },
    runtime: { status: 'ready', generation: 2, transition: { operation_id: 'switch-browser', phase: 'completed', target_backend: 'daytona' } } };
  fixtures['/dashboard-api/chat-history/workspace-chat'].workspace = { execution: runtimePayload.workspace.execution };
  await js(`window.dispatchEvent(new CustomEvent('k41:workspace-runtime-changed', { detail: { project_workspace_id: 51 } }))`);
  await until(() => js('document.querySelector(".composer-workspace-backend")?.textContent.includes("Daytona")'), 'other consumers receive switched runtime');
  assert.equal(await js('document.querySelector(".chat-prompt-input").disabled'), false);
  await call('Page.reload');
  await until(() => js('document.querySelector(".composer-workspace-backend")?.textContent.includes("Daytona")'), 'runtime persists after reloading')
    .catch(async error => { throw new Error(`${error.message}: ${await js('JSON.stringify({url: location.href, text: document.body.innerText.slice(0, 1500)})')} ${JSON.stringify(exceptions)}`); });
  await js(`(() => {
    const transcript = document.querySelector('.transcript');
    transcript.dispatchEvent(new WheelEvent('wheel', { bubbles: true, deltaY: -100 }));
    transcript.scrollTop = 0;
  })()`);
  await until(() => js('document.body.textContent.includes("History message 0")'), 'switch preserves conversation history');
  await click('.composer-workspace-trigger');
  await until(() => js('!!document.querySelector(".composer-runtime-picker")'), 'runtime picker after reload');
  runtimePayload.host_mirror = { path: root, status: 'conflict', revision: 'a'.repeat(64), remote_revision: 'b'.repeat(64),
    generation: 2, last_synced_at: '2026-01-01T00:00:00Z', last_error: '', conflicts: ['source.txt'], resolution_token: 'c'.repeat(64) };
  await js(`window.dispatchEvent(new CustomEvent('k41:workspace-files-changed', { detail: { project_workspace_id: 51 } }))`);
  await until(() => js('document.querySelector(".workspace-host-mirror")?.textContent.includes("source.txt")'), 'background file events refresh host conflicts');
  await js(`Array.from(document.querySelectorAll('.workspace-host-mirror button')).find(el => el.textContent.trim() === 'Keep host changes').click()`);
  await until(() => hostSyncRequests.length === 1, 'host conflict resolution request');
  assert.equal(hostSyncRequests[0].action, 'keep_host');
  assert.equal(hostSyncRequests[0].expected_generation, 2);
  assert.equal(hostSyncRequests[0].resolution_token, 'c'.repeat(64));
  await until(() => js('document.querySelector(".workspace-host-mirror")?.textContent.includes("Synchronized")'), 'resolved host status refreshes');
  await chooseBackend('Local');
  switchFailure = true;
  await click('.composer-runtime-picker button[data-variant=primary]');
  await until(() => js('document.querySelector(".composer-runtime-picker [role=alert]")?.textContent.includes("Another conversation")'), 'busy workspace error shown');
  assert.equal(await js('document.querySelector(".composer-workspace-backend").textContent.includes("Daytona")'), true, 'failed switch retains current backend');
  runtimePayload.sync_policy = 'manual_apply';
  runtimePayload.local_link = { ...runtimePayload.local_link, status: 'pending' };
  const beforeManualPreview = fs.readFileSync(filePath, 'utf8');
  await js(`window.dispatchEvent(new CustomEvent('k41:workspace-files-changed', { detail: { project_workspace_id: 51 } }))`);
  await until(() => js(`Array.from(document.querySelectorAll('.composer-runtime-picker button')).some(el => el.textContent === 'Sync to local')`), 'manual policy exposes preview');
  assert.equal(await js('!!document.querySelector(".workspace-host-mirror")'), false, 'manual workspaces hide automatic host mirror controls');
  await js(`Array.from(document.querySelectorAll('.composer-runtime-picker button')).find(el => el.textContent === 'Sync to local').click()`);
  await until(() => localSyncRequests.length === 1, 'manual local preview requested');
  assert.equal(localSyncRequests[0].preview_token, undefined, 'preview does not apply files');
  assert.equal(fs.readFileSync(filePath, 'utf8'), beforeManualPreview, 'preview preserves original local data');
  await until(() => js(`Array.from(document.querySelectorAll('.composer-runtime-picker button')).some(el => el.textContent === 'Apply and continue locally')`), 'manual local continuation requires reviewed preview');
  await js(`Array.from(document.querySelectorAll('.composer-runtime-picker button')).find(el => el.textContent === 'Apply and continue locally').click()`);
  await until(() => runtimeRequests.length === 3, 'reviewed local switch requested');
  assert.equal(runtimeRequests.at(-1).preview_token, 'd'.repeat(64), 'local switch is bound to the reviewed preview');
  await until(() => js(`document.querySelector('.composer-runtime-picker').textContent.includes('Another conversation')`), 'manual switch retains busy error');
  await escape();
  runtimePayload = { ...runtimePayload, runtime: { status: 'unavailable', generation: 2, transition: null,
    decision: { reason: 'sandbox_lost', backend: 'daytona' } } };
  await js(`window.dispatchEvent(new CustomEvent('k41:workspace-runtime-changed', { detail: { project_workspace_id: 51 } }))`);
  await until(() => js(`document.querySelector('.thread-banner')?.textContent.includes('restored automatically')`), 'lost runtime describes deferred execution');
  assert.equal(await js('document.querySelector(".chat-prompt-input").disabled'), false, 'lost sandbox must not block conversation input');
  composerScenario = true;
  const resolutionsBeforeQuestion = workspaceResolutions.length;
  await send('Explain this project without running commands.');
  assert.equal(sentMessages.at(-1).thread_id, 'workspace-chat');
  assert.equal(sentMessages.at(-1).workspace.execution.locator, 'switched-sandbox');
  assert.equal(sentMessages.at(-1).workspace.project_workspace_id, 51);
  assert.equal(workspaceResolutions.length, resolutionsBeforeQuestion, 'a resumed question must not resolve execution');
  await js(`(() => {
    const input = document.querySelector('.chat-prompt-input');
    input.focus();
    input.value = '/';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  await until(() => js(`document.getElementById('chat-skill-option-0')?.textContent.includes('available-skill')`), 'effective project skill suggestions');
  assert.equal(await js(`!!document.getElementById('chat-skill-option-1')`), false);
  assert.equal(skillSuggestionsRequests.at(-1).effective, 'true');
  assert.equal(skillSuggestionsRequests.at(-1).threadId, 'workspace-chat');
  assert.equal(skillSuggestionsRequests.at(-1).workspace.project_id, 41);
  await escape();
  runtimePayload = { ...runtimePayload, workspace: structuredClone(fixtures[projectSettingsPath].workspace),
    runtime: { status: 'ready', generation: 1, transition: null } };
  fixtures['/dashboard-api/chat-history/workspace-chat'].workspace = runtimePayload.workspace;
  const projectSettingsButton = '.workspace-header-actions [aria-label="Project settings"]';
  const settingsPanel = '.workspace-project-settings';
  const settingsTab = '.workspace-primary-tabs [aria-label="Settings"]';
  const settingsSection = name => `.workspace-settings-sections [id$="-${name}"]`;
  const settingsName = `${settingsPanel} [aria-label="General project settings"] input`;
  const skillCard = `${settingsPanel} .project-skill-card:first-child`;
  const skillName = `${skillCard} h2 button`;
  const skillSwitch = `${skillCard} [role="switch"]`;
  const skillIsChecked = checked => js(`!!document.querySelector('${skillSwitch}[aria-checked="${checked}"]:not(:disabled)')`);
  const fill = (selector, value) => js(`(() => {
    const input = document.querySelector(${JSON.stringify(selector)});
    input.value = ${JSON.stringify(value)};
    input.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  const clickSettingsAction = text => js(`[...document.querySelectorAll('${settingsPanel} button')]
    .find(button => button.textContent.trim() === ${JSON.stringify(text)}).click()`);
  const checkSettingsFit = () => js(`(() => {
    const pane = document.querySelector('.workspace-settings-content');
    return pane.clientWidth > 0 && pane.scrollWidth <= pane.clientWidth + 1;
  })()`);
  for (const mobile of [false, true]) {
    await call('Emulation.setDeviceMetricsOverride', { width: mobile ? 390 : 1280, height: 900, deviceScaleFactor: 1, mobile });
    await call('Page.navigate', { url: base + '/c/workspace-chat' });
    await until(() => js(`document.querySelector('.composer-workspace-label')?.textContent.includes(${JSON.stringify(fixtures[projectSettingsPath].label)})`), 'project bound to workspace');
    await js(`document.querySelector('button[aria-label="Open workspace"]')?.click()`);
    await until(() => js(`!!document.querySelector(${JSON.stringify(projectSettingsButton)})`), 'project settings entry in workspace');
    if (!mobile) {
      await until(() => js(`!![...document.querySelectorAll('.workspace-tree-row')].find(row => row.textContent.includes('source.txt'))`), 'project workspace source file');
      await js(`[...document.querySelectorAll('.workspace-tree-row')].find(row => row.textContent.includes('source.txt')).click()`);
      await until(() => js(`!!document.querySelector('.workspace-file-panel')?.textContent.trim()`), 'source file open before settings');
      await js(`window.settingsTestFilePane = document.querySelector('.workspace-file-panel')`);
    }
    await js(`window.settingsTestTranscript = document.querySelector('.transcript')`);
    await click(projectSettingsButton);
    await until(() => js(`document.querySelector('${settingsName}')?.value === ${JSON.stringify(fixtures[projectSettingsPath].label)}`), 'workspace opens general project settings');
    assert.equal(await js(`location.pathname === '/c/workspace-chat' && location.search === ''
      && document.querySelector('.transcript') === window.settingsTestTranscript`), true, 'opening settings preserves chat and location');
    assert.equal(await js(`document.querySelector('${settingsTab}').getAttribute('aria-selected')`), 'true');
    assert.equal(await checkSettingsFit(), true);
    if (!mobile) {
      await fill(settingsName, 'Workspace project');
      await js(`[...document.querySelectorAll('.workspace-primary-tabs [role="tab"]')].find(tab => tab.title === 'Files Explorer').click()`);
      assert.equal(await js(`!window.settingsTestFilePane.hidden && document.querySelector('.workspace-file-panel') === window.settingsTestFilePane`), true, 'settings preserves the open file');
      await click(settingsTab);
      assert.equal(await js(`document.querySelector('${settingsName}').value`), 'Workspace project', 'switching to another workspace tab keeps the name draft');
      await clickSettingsAction('Save name');
      await until(() => js(`document.querySelector('.workspace-settings-title p')?.textContent === 'Workspace project'`), 'project rename updates the settings header');
      await until(() => js(`document.querySelector('.composer-workspace-label')?.textContent.includes('Workspace project')`), 'project rename updates the chat workspace label');
      assert.equal(fixtures[projectSettingsPath].label, 'Workspace project');
      await click('.workspace-header-actions [aria-label="Expand workspace"]');
      await until(() => js(`document.querySelector('.workspace-settings-sections').getAttribute('aria-orientation') === 'vertical'`), 'expanded workspace settings use a sidebar');
    } else {
      assert.equal(await js(`document.querySelector('.workspace-settings-sections').getAttribute('aria-orientation')`), 'horizontal', 'mobile settings use horizontal navigation');
    }
    await click(settingsSection('skills'));
    await until(() => js(`document.querySelectorAll('${settingsPanel} .project-skill-card [role="switch"]').length === 2`), 'project and global skill switches in the workspace');
    assert.equal(await skillIsChecked(true), true, 'the switch reflects inherited availability');
    assert.equal(await checkSettingsFit(), true);
    assert.equal(await js(`(() => {
      const name = document.querySelector('${skillName}').getBoundingClientRect();
      const control = document.querySelector('${skillSwitch}').getBoundingClientRect();
      return name.right <= control.left && name.top < control.bottom && control.top < name.bottom;
    })()`), true, 'the skill name and switch share a row');
    assert.equal(await js(`[...document.querySelectorAll('${settingsPanel} .project-skill-card button')]
      .some(button => button.textContent.trim() === 'View skill')`), false, 'the skill name replaces the separate view button');
    await screenshot(mobile ? 'workspace-skills-mobile' : 'workspace-skills-expanded');
    await click(skillName);
    await until(() => js(`document.querySelector('[aria-label="Skill instructions"] h1')?.textContent === 'Repository workflow'`), 'the skill name opens its instructions');
    await click('[role="dialog"] .dialog-close-btn');
    assert.equal(projectSkillMode, 'inherit', 'opening the skill does not change its availability');
    await click(skillSwitch);
    await until(() => skillIsChecked(false), 'workspace skill disabled');
    assert.equal(projectSkillMode, 'disabled');
    assert.equal(await checkSettingsFit(), true);
    if (!mobile) {
      await click(skillSwitch);
      await until(() => skillIsChecked(true), 'workspace skill enabled');
      assert.equal(projectSkillMode, 'enabled');
    }
    await clickSettingsAction('Use default');
    await until(() => projectSkillMode === 'inherit' && skillIsChecked(true), 'workspace skill default restored');
    if (!mobile) {
      await click(settingsSection('instructions'));
      await until(() => js(`document.querySelector('${settingsPanel} [aria-label="Project instructions"] h1')?.textContent === 'Project guide'`), 'instruction preview stays in workspace');
      await click(settingsSection('browser'));
      const profileSelect = `${settingsPanel} button[aria-label="Profile for conversations"]`;
      await until(() => js(`document.querySelector('${profileSelect}')?.disabled === false`), 'browser settings stay in workspace');
      await click(profileSelect);
      assert.equal(await js(`Array.from(document.querySelectorAll('[role=option]')).some(option => option.textContent.includes('Work'))`), true);
      await click(profileSelect);
    }
    await click(settingsSection('secrets'));
    await until(() => js(`!!document.querySelector('${settingsPanel} [aria-label="Project secrets"]')`), 'secrets stay in workspace');
    assert.equal(await checkSettingsFit(), true);
    if (mobile) {
      await clickSettingsAction('Add secret');
      await fill(`${settingsPanel} [aria-label="Secret name"]`, 'WORKSPACE_TOKEN');
      await fill(`${settingsPanel} [aria-label="Secret value"]`, 'workspace-test-value');
      await js(`window.workspaceSettingsConfirm = window.confirm;
        window.confirm = message => { window.workspaceSettingsPrompt = message; return false; };
        document.querySelector('${settingsTab} [aria-label="Close Settings"]').click();`);
      assert.match(await js('window.workspaceSettingsPrompt'), /unsaved changes/);
      assert.equal(await js(`document.querySelector('${settingsPanel} [aria-label="Secret value"]').value`), 'workspace-test-value');
      await js('window.confirm = window.workspaceSettingsConfirm');
      await clickSettingsAction('Save secret');
      await until(() => js(`document.querySelector('${settingsPanel} .project-secret-list')?.textContent.includes('WORKSPACE_TOKEN')`), 'secret saved from the mobile workspace');
      assert.equal(await js(`!!document.querySelector('${settingsPanel} [aria-label="Secret value"]')`), false);
    }
    await js(`document.querySelector('${settingsTab} [aria-label="Close Settings"]').click()`);
    assert.equal(await js(`!!document.querySelector('${settingsPanel}')`), false);
    assert.equal(await js('location.pathname'), '/c/workspace-chat');
  }
  console.log('PASS: project skill suggestions and opening project settings from desktop and mobile workspaces.');
  assert.equal(exceptions.length, 0, JSON.stringify(exceptions));
  console.log(process.argv.includes('--runtime-only')
    ? 'PASS: shared workspace backend switching, progress, preserved history, reload, and busy workspace errors.'
    : 'PASS: production Chat workspace updates and shared backend switching.');
  }
} finally {
  chatResponse?.end();
  if (call && ws?.readyState === WebSocket.OPEN) await Promise.race([call('Browser.close'), delay(2000)]).catch(() => {});
  ws?.close();
  browser.kill();
  server.closeAllConnections();
  await new Promise(resolve => server.close(resolve));
  for (const directory of [profile, root, repositoryRoot].filter(Boolean)) {
    const resolved = path.resolve(directory);
    assert.equal(path.dirname(resolved), path.resolve(os.tmpdir()));
    assert.ok(path.basename(resolved).startsWith('k41-workspace-chat-'));
    fs.rmSync(resolved, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
  }
}
