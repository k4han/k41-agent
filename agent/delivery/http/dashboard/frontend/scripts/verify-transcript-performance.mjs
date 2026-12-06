import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'vite';
import solidPlugin from 'vite-plugin-solid';

const root = fileURLToPath(new URL('../', import.meta.url));
const executable = process.env.BROWSER_EXECUTABLE || [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
].find(candidate => fs.existsSync(candidate));
assert.ok(executable, 'Set BROWSER_EXECUTABLE to run browser checks.');
const workspace = fs.mkdtempSync(path.join(os.tmpdir(), 'k41-transcript-check-'));
const output = path.join(workspace, 'dist');
const profile = path.join(workspace, 'browser');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
let server, browser, ws, call;

async function until(callback, label, timeout = 15000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (await callback()) return;
    await delay(25);
  }
  throw new Error(`Timeout: ${label}`);
}

try {
  await build({
    configFile: false, root, logLevel: 'error',
    resolve: { alias: { '@': path.join(root, 'src') } },
    plugins: [solidPlugin(), {
      name: 'transcript-test-harness',
      resolveId(id) { if (id === 'transcript-harness') return path.join(root, 'transcript-harness.tsx'); },
      load(id) {
        if (id !== path.join(root, 'transcript-harness.tsx')) return;
        return `
          import { createSignal } from 'solid-js';
          import { render } from 'solid-js/web';
          import { ChatTranscript } from '@/components/ChatTranscript';
          import { ToastProvider } from '@/components/Toast';
          import { setChatTranscriptDisplayMode } from '@/lib/chatTranscriptPreference';
          import { useChatScroll } from '@/lib/useChatScroll';
          import { createTranscriptItems } from '@/lib/chatStreamStore';
          import { toThreadTranscript } from '@/lib/chatThreads';
          import { CHAT_PANEL_MIN_WIDTH, WORKSPACE_EXPLORER_MIN_WIDTH } from '@/lib/chatTypes';
          import { highlightCode } from '@/lib/codeHighlight';
          import tokenStyles from '@/styles/tokens.css?inline';
          import baseStyles from '@/styles/base.css?inline';
          import chatStyles from '@/styles/chat.css?inline';
          import transcriptStyles from '@/styles/transcript.css?inline';
          import markdownStyles from '@/styles/markdown.css?inline';
          import responsiveStyles from '@/styles/responsive.css?inline';
          const style = document.createElement('style');
          style.textContent = tokenStyles + baseStyles + chatStyles + transcriptStyles + markdownStyles + responsiveStyles
            + '.chat-shell { height: 600px; --workspace-explorer-width: 480px; transition: none;'
            + '--chat-panel-min-width: ' + CHAT_PANEL_MIN_WIDTH + 'px;'
            + '--workspace-explorer-min-width: ' + WORKSPACE_EXPLORER_MIN_WIDTH + 'px; }'
            + '#app { min-height: 0; display: flex; flex: 1; }';
          document.head.appendChild(style);
          window.workerCount = 0;
          const NativeWorker = window.Worker;
          window.Worker = class extends NativeWorker {
            constructor(...args) { super(...args); window.workerCount++; }
          };
          window.highlightCode = highlightCode;
          function Harness() {
            let element;
            const scroll = useChatScroll(() => element);
            const [items, setItems, appendChunks, appendItem, , , , metadata] = createTranscriptItems(Array.from({ length: 2000 }, (_, index) => ({
              id: index, type: 'message', role: index % 2 ? 'assistant' : 'user',
              messageIndex: index, sourceCheckpointId: 'checkpoint',
              text: 'Message ' + index + '. ' + 'Variable height content. '.repeat(1 + index % 12),
            })));
            const [thread, setThread] = createSignal('large');
            const [streaming, setStreaming] = createSignal(false);
            Object.assign(window, { scroll, setItems, setThread, setStreaming, items, appendChunks, appendItem, setChatTranscriptDisplayMode });
            window.showHistory = messages => setItems(toThreadTranscript(messages, thread())
              .map((item, id) => ({ ...item, id })));
            return <ChatTranscript
              setTranscriptRef={el => { element = el; window.transcript = el; scroll.observeTranscript(el); }}
              onScroll={scroll.handleTranscriptScroll} onUserScroll={scroll.handleUserScroll}
              following={scroll.autoScroll()}
              items={items()} layoutRevision={metadata.layoutRevision()} currentThreadId={thread()}
              streaming={streaming()} backgroundLive={false} threadLoading={false}
              showScrollToBottom={scroll.showScrollToBottom()}
              turnAnchorItemId={scroll.turnAnchorItemId()}
              turnAnchorSpacerHeight={scroll.turnAnchorSpacerHeight()}
              onScrollToBottomClick={scroll.handleScrollToBottomClick}
              conversationBusy={false} agents={[]} activeAgentName="default"
              onEditMessage={() => {}} onBranchSelect={() => {}}
              onApprovePlanReview={() => {}} onRevisePlanReview={() => {}}
            />;
          }
          window.disposeTranscript = render(() => <ToastProvider><Harness /></ToastProvider>, document.getElementById('app'));
        `;
      },
    }],
    worker: { format: 'es' },
    build: { outDir: output, rollupOptions: { input: 'transcript-harness', output: { entryFileNames: 'harness.js' } } },
  });
  let toolOutputRequests = 0;
  const fullToolOutput = 'Fixture output\n'.repeat(500) + 'Final line of the full output';
  server = http.createServer((req, res) => {
    if (req.url === '/') {
      res.setHeader('Content-Type', 'text/html');
      res.end('<main class="chat-shell chat-shell-resizable workspace-closed"><section class="chat-panel"><div class="chat-column" id="layout-reference"></div><div id="app"></div></section><aside class="workspace-drawer"></aside></main><script type="module" src="/harness.js"></script>');
      return;
    }
    if (req.url === '/dashboard-api/chat-tool-output/preview-thread?checkpoint_id=saved&message_index=2') {
      toolOutputRequests++;
      res.setHeader('Content-Type', 'application/json');
      if (toolOutputRequests === 1) {
        res.writeHead(503);
        res.end(JSON.stringify({ detail: 'Temporary failure' }));
      } else {
        res.end(JSON.stringify({ content: fullToolOutput }));
      }
      return;
    }
    const target = path.resolve(output, '.' + new URL(req.url, 'http://localhost').pathname);
    if (!target.startsWith(output + path.sep)) { res.writeHead(403); res.end(); return; }
    try { res.setHeader('Content-Type', 'text/javascript'); res.end(fs.readFileSync(target)); }
    catch { res.writeHead(404); res.end(); }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  browser = spawn(executable, ['--headless=new', '--disable-gpu', '--no-first-run',
    '--disable-background-networking', '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank'],
  { windowsHide: true, stdio: 'ignore' });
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
      const entry = pending.get(message.id); pending.delete(message.id);
      if (message.error) entry?.reject(new Error(message.error.message)); else entry?.resolve(message.result);
    }
    if (message.method === 'Runtime.exceptionThrown') exceptions.push(message.params.exceptionDetails);
  });
  ws.addEventListener('close', () => {
    for (const entry of pending.values()) entry.reject(new Error('Browser closed'));
    pending.clear();
  });
  await call('Runtime.enable');
  const js = async expression => {
    const result = await call('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
    return result.result.value;
  };
  await call('Page.navigate', { url: 'http://127.0.0.1:' + server.address().port + '/' });
  await until(() => js('!!window.transcript'), 'transcript mount');
  const count = () => js('document.querySelectorAll(".transcript-virtual-row").length');
  const bottom = () => js('Math.abs(transcript.scrollHeight - transcript.clientHeight - transcript.scrollTop) < 3');
  const assertActivitySummaryLayout = async (selector) => {
    assert.equal(await js(`(() => {
      const summary = document.querySelector(${JSON.stringify(selector)});
      const icon = summary.querySelector('.activity-summary-icon').getBoundingClientRect();
      const label = summary.querySelector('.activity-summary-label').getBoundingClientRect();
      const chevron = summary.querySelector('.activity-summary-chevron').getBoundingClientRect();
      return icon.right < label.left && label.right < chevron.left
        && summary.scrollWidth <= Math.ceil(summary.getBoundingClientRect().width);
    })()`), true, `${selector} lays out the icon, label, and chevron within the control`);
  };
  const assertToolPanelLayout = async (selector, sectionCount) => {
    const layout = await js(`(() => {
      const panel = document.querySelector(${JSON.stringify(selector)});
      const sections = Array.from(panel.children);
      const bounds = sections.map(section => section.getBoundingClientRect());
      return {
        border: getComputedStyle(panel).borderTopWidth,
        separators: sections.slice(1).map(section => getComputedStyle(section).borderTopWidth),
        connected: bounds.slice(1).every((section, index) => section.top === bounds[index].bottom),
        aligned: bounds.every(section => section.left === bounds[0].left && section.width === bounds[0].width),
      };
    })()`);
    assert.deepEqual(layout, {
      border: '1px',
      separators: Array(sectionCount - 1).fill('1px'),
      connected: true,
      aligned: true,
    }, `${selector} uses one panel with full-width separators`);
  };
  const assertRowLayout = async (label) => {
    const gaps = await js(`new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => {
      const rows = Array.from(document.querySelectorAll('.transcript-virtual-row'));
      resolve(rows.slice(1).flatMap((row, index) => {
        const previous = rows[index];
        if (Number(row.dataset.index) !== Number(previous.dataset.index) + 1) return [];
        return [row.getBoundingClientRect().top - previous.getBoundingClientRect().bottom];
      }));
    })))`);
    assert.ok(gaps.length > 0 && gaps.every(gap => Math.abs(gap) <= 1), `Rows stay contiguous ${label}: ${gaps}`);
  };
  assert.ok(await count() < 40, '2000 messages must mount only a viewport and overscan');
  assert.equal(await js('workerCount'), 0, 'plain messages must not start the highlighter');
  await until(bottom, 'initial bottom following');
  await until(() => js('!!document.querySelector(\'[data-transcript-item-id="1999"]\')'), 'latest message at bottom');
  await js('scroll.pauseAutoScroll(); transcript.scrollTop = 0');
  await until(() => js('!!document.querySelector(\'[data-transcript-item-id="0"]\')'), 'oldest message');
  assert.ok(await count() < 40);
  await call('Emulation.setDeviceMetricsOverride', { width: 420, height: 820, deviceScaleFactor: 1, mobile: false });
  await until(() => js('transcript.clientWidth <= 420 && !!document.querySelector(\'[data-transcript-item-id="0"]\')'), 'narrow viewport remeasurement');
  assert.ok(await count() < 40);
  await assertRowLayout('after narrowing the viewport');
  await call('Emulation.setDeviceMetricsOverride', { width: 1280, height: 820, deviceScaleFactor: 1, mobile: false });
  await until(() => js('transcript.clientWidth > 1000'), 'wide viewport remeasurement');
  await assertRowLayout('after widening the viewport');
  const setWorkspaceOpen = open => js(`(() => {
    const shell = document.querySelector('.chat-shell');
    shell.classList.toggle('workspace-open', ${open});
    shell.classList.toggle('workspace-closed', ${!open});
  })()`);
  await setWorkspaceOpen(true);
  await assertRowLayout('after opening the workspace');
  await setWorkspaceOpen(false);
  await assertRowLayout('after closing the workspace');
  await js('document.querySelector(\'[data-transcript-item-id="0"] [aria-label="Edit and regenerate"]\').click()');
  await setWorkspaceOpen(true);
  await js('document.querySelector(".chat-shell").style.setProperty("--workspace-explorer-width", "900px")');
  await until(() => js(`(() => {
    const bubble = document.querySelector('.message-bubble.editing');
    const editor = bubble.querySelector('.message-edit');
    const input = editor.querySelector('textarea');
    return bubble.getBoundingClientRect().right >= input.getBoundingClientRect().right
      && editor.scrollWidth <= editor.clientWidth;
  })()`), 'message editor fits the narrowed chat panel');
  await js('document.querySelector(\'[aria-label="Cancel edit"]\').click(); document.querySelector(".chat-shell").style.removeProperty("--workspace-explorer-width")');
  await setWorkspaceOpen(false);
  await js('setStreaming(true); setItems(items => [...items, { id: 2000, type: "message", role: "user", text: "New turn" }]); scroll.setTurnAnchorItemId(2000); scroll.setAutoScroll(true); scroll.scrollToTurnAnchor(2000)');
  await until(() => js('(() => { const row = document.querySelector(\'[data-transcript-item-id="2000"]\'); return row && Math.abs(row.getBoundingClientRect().top - transcript.getBoundingClientRect().top) < 3; })()'), 'new turn anchor outside visible range');
  await js('setItems(items => [...items, { id: 2001, type: "message", role: "assistant", text: "Growing reply. ".repeat(700) }]); scroll.scrollToBottom()');
  await until(() => js('!!document.querySelector(\'[data-transcript-item-id="2001"]\')'), 'streamed reply');
  await js('scroll.handleScrollToBottomClick()');
  await until(bottom, 'bottom after streamed height change');
  await js('scroll.pauseAutoScroll(); transcript.scrollTop = 500');
  await delay(300);
  const readingTop = await js('transcript.scrollTop');
  await js('setItems(items => items.map(item => item.id === 2001 ? { ...item, text: item.text + "More streamed output. ".repeat(100) } : item)); scroll.scrollToBottom()');
  await delay(200);
  assert.equal(await js('transcript.scrollTop'), readingTop, 'offscreen output must not move a paused reader');
  await js(`setItems(items => items.map(item => item.id === 2001
    ? { ...item, text: item.text + 'Very long streamed text. '.repeat(11_000) } : item)); scroll.scrollToBottom()`);
  await new Promise(resolve => setTimeout(resolve, 100));
  assert.equal(await js('transcript.scrollTop'), readingTop, 'a long preview must preserve a paused scroll position');
  await js('scroll.handleScrollToBottomClick()');
  await until(() => js('!!document.querySelector(".markdown-stream-preview")'), 'long preview after following the reply');
  await js('setStreaming(false)');
  await until(() => js('!document.querySelector(".markdown-stream-preview") && document.querySelector(\'[data-transcript-item-id="2001"] .message-markdown\')?.textContent.length > 250000'), 'complete Markdown after the long stream stops');
  await js('setStreaming(false); setThread("short"); setItems([{ id: 0, type: "message", role: "assistant", text: "Short thread" }]); scroll.clearTurnAnchor(); scroll.setAutoScroll(true); scroll.scrollToBottom(true)');
  await until(() => js('document.querySelectorAll(".transcript-virtual-row").length === 1 && transcript.scrollHeight <= transcript.clientHeight'), 'thread switch resets measurements');
  await js('setItems([{ id: 3000, type: "message", role: "error", text: "Replaced history" }])');
  await until(() => js('document.querySelector(".message.error")?.textContent.includes("Replaced history")'), 'history replacement with the same row count');

  await js(`(() => {
    const row = document.querySelector('.transcript-virtual-row');
    const added = document.createElement('section');
    added.dataset.layoutCase = 'new';
    added.textContent = 'A component without a registered chat class';
    const wrapper = document.createElement('div');
    wrapper.innerHTML = '<div class="message assistant" data-layout-case="wrapped">An existing component inside another wrapper</div>';
    row.append(added, wrapper);
    const status = document.createElement('section');
    status.dataset.layoutCase = 'status';
    status.textContent = 'A new component outside the virtual list';
    transcript.append(status);
  })()`);
  for (const width of [360, 768, 1280, 1920]) {
    await call('Emulation.setDeviceMetricsOverride', { width, height: 820, deviceScaleFactor: 1, mobile: false });
    for (const workspaceOpen of [false, true]) {
      await setWorkspaceOpen(workspaceOpen);
      await js('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))');
      const dimensions = await js(`(() => {
        const row = document.querySelector('.transcript-virtual-row').getBoundingClientRect();
        const reference = document.querySelector('#layout-reference').getBoundingClientRect();
        const container = transcript.getBoundingClientRect();
        return {
          row: { left: row.left, right: row.right, width: row.width },
          referenceWidth: reference.width,
          containerWidth: transcript.clientWidth,
          leftInset: row.left - container.left,
          gutter: parseFloat(getComputedStyle(document.querySelector('.chat-shell')).getPropertyValue('--chat-column-gutter')),
          pageWidth: document.documentElement.scrollWidth,
          elements: Array.from(document.querySelectorAll('[data-layout-case]')).map(element => {
            const bounds = element.getBoundingClientRect();
            return { kind: element.dataset.layoutCase, left: bounds.left, right: bounds.right };
          }),
        };
      })()`);
      const label = `${width}px with workspace ${workspaceOpen ? 'open' : 'closed'}`;
      assert.ok(Math.abs(dimensions.row.width - Math.min(960, dimensions.containerWidth - 2 * dimensions.gutter)) < 1, `Shared column width at ${label}: ${JSON.stringify(dimensions)}`);
      assert.ok(Math.abs(dimensions.leftInset - (dimensions.containerWidth - dimensions.row.width) / 2) < 1, `Shared column centering at ${label}`);
      assert.ok(Math.abs(dimensions.referenceWidth - dimensions.row.width) <= 10, `Panel content follows the same column at ${label}`);
      assert.equal(dimensions.elements.length, 3);
      for (const element of dimensions.elements) {
        assert.ok(Math.abs(element.left - dimensions.row.left) < 1 && Math.abs(element.right - dimensions.row.right) < 1,
          `${element.kind} must follow the shared column at ${label}: ${JSON.stringify(dimensions)}`);
      }
      assert.ok(dimensions.pageWidth <= width, `No document overflow at ${label}`);
    }
  }
  await call('Emulation.setDeviceMetricsOverride', { width: 1920, height: 820, deviceScaleFactor: 1, mobile: false });
  await js(`(() => {
    const row = document.querySelector('.transcript-virtual-row');
    const wrapper = document.createElement('div');
    wrapper.innerHTML = '<section class="tool-html-preview">HTML preview</section>';
    row.append(wrapper);
    document.querySelector('.tool-html-preview').classList.add('is-fullwidth');
  })()`);
  await until(() => js('Math.abs(document.querySelector(".tool-html-preview").getBoundingClientRect().width - transcript.clientWidth) < 1'), 'full-width HTML preview inside a wrapper');
  await js('document.querySelector(".tool-html-preview").classList.remove("is-fullwidth")');
  await until(() => js('Math.abs(document.querySelector(".transcript-virtual-row").getBoundingClientRect().width - 960) < 1'), 'HTML preview restores the shared column');
  await js('document.querySelectorAll("[data-layout-case], .tool-html-preview").forEach(element => element.remove())');
  console.log('PASS: New components, extra wrappers and standalone status rows share one centered column across four widths and both workspace states; HTML previews can expand and restore.');

  const replacement = `After <ready> ${'More content. '.repeat(80).trimEnd()}`;
  const editArgs = { path: 'notes.c', old_string: 'Before', new_string: replacement };
  const editResult = `Changed notes.c\n--- notes.c\n+++ notes.c\n@@ -1 +1 @@\n-Before\n+${replacement}\n`;
  await js(`showHistory(${JSON.stringify([
    { id: 'assistant', role: 'assistant', content: '', tool_calls: [
      { id: 'search', name: 'search_tools', args: { query: 'web' } },
      { id: 'fetch', name: 'execute_tool', args: { tool_name: 'web_fetch', arguments: { url: 'https://example.test' } } },
      { id: 'read', name: 'read', args: { path: 'notes.txt' } },
      { id: 'edit', name: 'edit', args: editArgs },
    ] },
    { id: 'search-result', role: 'tool', tool_call_id: 'search', name: 'search_tools', content: JSON.stringify([
      { name: 'web_fetch', description: 'Fetch a URL.\nDetailed instructions', parameters: { type: 'object' } },
      { name: 'web_search', description: 'Search the web.' },
    ]) },
    { id: 'fetch-result', role: 'tool', tool_call_id: 'fetch', name: 'web_fetch', content: 'Fetched' },
    { id: 'read-result', role: 'tool', tool_call_id: 'read', name: 'read', content: 'Notes' },
    { id: 'edit-result', role: 'tool', tool_call_id: 'edit', name: 'edit', content: editResult },
    { id: 'separate', role: 'user', content: 'Find another tool.' },
    { id: 'another-search', role: 'assistant', content: '', tool_calls: [
      { id: 'empty', name: 'search_tools', args: { query: 'unavailable category' } },
      { id: 'error', name: 'search_tools', args: { query: 'restricted tools' } },
    ] },
    { id: 'empty-result', role: 'tool', tool_call_id: 'empty', name: 'search_tools', content: 'No matching on-demand tools.' },
    { id: 'error-result', role: 'tool', tool_call_id: 'error', name: 'search_tools', status: 'error', content: 'Access denied by tool policy.' },
  ])})`);
  await until(() => js('document.querySelectorAll(".activity-group-toggle[aria-expanded=false]").length === 2'), 'collapsed tool groups');
  assert.deepEqual(await js(`Array.from(document.querySelectorAll('.activity-group-toggle'), group => group.textContent.trim())`), [
    '4 tools: 1 read, 1 edit, 1 web, 1 tool search', '2 tools: 2 tool searches (1 failed) · 1 failed',
  ]);
  await assertActivitySummaryLayout('.activity-group-toggle');
  await js('document.querySelector(".activity-group-toggle").click()');
  await until(() => js('document.querySelectorAll(".tool-call > summary").length === 4'), 'saved tool rows');
  await assertActivitySummaryLayout('.tool-call > summary');
  const toolRows = await js(`Array.from(document.querySelectorAll('.tool-call > summary'), summary => ({
    text: summary.textContent.trim(),
    description: summary.getAttribute('aria-description'),
    icon: Array.from(summary.querySelector('.activity-summary-icon').classList).find(value => value.startsWith('lucide-')),
    chevronPaths: summary.querySelectorAll('.activity-summary-chevron path').length,
  }))`);
  assert.deepEqual(toolRows.map(({ text, description }) => [text, description]), [
    ['search_tools web', null], ['web_fetch https://example.test', 'Called through execute_tool'],
    ['read notes.txt', null], ['edit notes.c', null],
  ]);
  assert.deepEqual(toolRows.map(({ icon }) => icon), ['lucide-search', 'lucide-globe', 'lucide-file-text', 'lucide-file-pen-line']);
  assert.deepEqual(toolRows.map(({ chevronPaths }) => chevronPaths), [1, 2, 1, 1]);
  await js('document.querySelector(".tool-call.is-dispatched > summary").click()');
  await until(() => js('!!document.querySelector(".tool-call.is-dispatched .tool-call-arguments-preview")'), 'expanded dispatched tool');
  const chevronTransform = () => js('getComputedStyle(document.querySelector(".tool-call.is-dispatched .activity-summary-chevron")).transform');
  await until(async () => await chevronTransform() === 'matrix(0, 1, -1, 0, 0, 0)', 'double chevron points down');
  const [parameters, result] = await js('Array.from(document.querySelector(".tool-call.is-dispatched .tool-call-body").children, section => section.textContent)');
  assert.deepEqual(JSON.parse(parameters), { url: 'https://example.test' });
  assert.equal(result, 'Fetched');
  await assertToolPanelLayout('.tool-call.is-dispatched .tool-call-body', 2);
  await js('document.querySelector(".tool-call.is-dispatched > summary").click()');
  await until(async () => await chevronTransform() === 'none', 'double chevron points right');
  console.log('PASS: On-demand tools use a double chevron that rotates with their details.');

  await js(`
    transcript.addEventListener('k41:transcript-tool-toggle', event => { window.expandedTool = event.target; }, { once: true });
    document.querySelector(".activity-group-content > .tool-call:last-child > summary").focus();
  `);
  await call('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, text: '\r' });
  await call('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 });
  await until(() => js('!!document.querySelector(".tool-call[open] .tool-call-diff")'), 'keyboard opens the edit output');
  assert.deepEqual(await js(`(() => {
    const diff = document.querySelector('.tool-call[open] .tool-call-diff');
    const cells = Array.from(diff.querySelectorAll('.tool-call-diff-code'));
    const gutters = Array.from(diff.querySelectorAll('.tool-call-diff-lineno'), cell => cell.textContent);
    return [
      diff.querySelector('.tool-call-diff-hunk').textContent,
      gutters,
      cells.map(cell => [cell.className, cell.textContent]),
    ];
  })()`), [
    '@@ -1 +1 @@', ['1', '1'],
    [['tool-call-diff-code is-removed', 'Before'], ['tool-call-diff-code is-added', replacement]],
  ]);
  assert.equal(await js(`!!document.querySelector('.tool-call[open] .tool-call-diff-summary')`), false,
    'the diff shows only the changed content');
  await until(() => js(`document.querySelectorAll('.tool-call[open] .tool-call-diff-code.is-added span[style]').length > 0`),
    'edit diff receives syntax highlighting');
  assert.equal(await js(`document.querySelector('.tool-call[open] .tool-call-diff-code.is-removed span[style]').textContent`),
    'Before', 'removed lines keep their source text while highlighted');
  assert.equal(await js('window.expandedTool === document.querySelector(".tool-call[open]")'), true, 'the opened tool notifies the scroll controller');
  const editParameters = '.tool-call[open] .tool-call-arguments';
  await until(() => js(`!!document.querySelector('${editParameters}.is-expandable')`), 'long edit parameters offer expansion');
  assert.equal(await js(`(() => {
    const parameters = document.querySelector('${editParameters}');
    const preview = parameters.querySelector('.tool-call-arguments-preview');
    const style = getComputedStyle(preview);
    return !parameters.open && preview.scrollWidth > preview.clientWidth && style.textOverflow === 'ellipsis'
      && preview.clientHeight <= Math.ceil(parseFloat(style.lineHeight));
  })()`), true, 'long edit parameters display a single truncated line by default');
  await js(`document.querySelector('${editParameters} > summary').click()`);
  assert.equal(await js(`document.querySelector('${editParameters}[open]')?.textContent`), JSON.stringify(editArgs), 'expanded edit parameters display the full payload');
  await js(`document.querySelector('${editParameters} > summary').click()`);

  await js('document.querySelector(".tool-call > summary").click()');
  await until(() => js('!!document.querySelector(".tool-call:first-child .tool-call-arguments-preview")'), 'expanded search tool');
  const [query, discovery] = await js('Array.from(document.querySelector(".tool-call:first-child .tool-call-body").children, section => section.textContent)');
  assert.deepEqual(JSON.parse(query), { query: 'web' });
  assert.equal(discovery, 'web_fetch\nweb_search');
  await js('document.querySelectorAll(".activity-group-toggle")[1].click()');
  await js('document.querySelectorAll(".activity-group")[1].querySelectorAll(".tool-call > summary").forEach(summary => summary.click())');
  await until(() => js('document.querySelectorAll(".activity-group")[1].querySelectorAll(".tool-call-body > pre").length === 2'), 'expanded empty and failed searches');
  assert.deepEqual(await js(`Array.from(document.querySelectorAll('.activity-group')[1].querySelectorAll('.tool-call pre:last-child'), pre => pre.textContent)`), [
    'No matching on-demand tools.', 'Access denied by tool policy.',
  ]);

  await js(`setStreaming(true); setItems([{ id: 3000, type: 'tool', name: 'search_tools', args: { query: 'web' }, result: null }])`);
  await until(() => js('document.querySelector(".activity-group-toggle[aria-expanded=true] .activity-group-detail")?.textContent === "search_tools web"'), 'live search tool');
  assert.equal(await js('!!document.querySelector(".activity-group.is-live .activity-group-icon .spin-icon")'), true);
  await js('document.querySelector(".tool-call > summary").click()');
  await js('setItems(current => current.map(item => ({ ...item, result: "web_fetch" })))');
  await until(() => js('document.querySelector(".tool-call pre:last-child")?.textContent === "web_fetch"'), 'live search names');
  await js('window.liveToolGroup = document.querySelector(".activity-group"); setStreaming(false)');
  await until(() => js('!!document.querySelector(".activity-group:not(.is-live) .activity-group-completed-icon.lucide-wrench")'), 'completed group displays the tool icon');
  assert.equal(await js('window.liveToolGroup === document.querySelector(".activity-group")'), true, 'completion retains the virtual row');
  console.log('PASS: Search tools use ordinary tool rows and display only names for successful matches.');

  await js(`
    setStreaming(true);
    setItems([{ id: 4000, type: 'thinking', text: 'First line.\\nLatest line.' }]);
  `);
  await until(() => js('document.querySelector(".thinking-block-preview")?.textContent === "Latest line."'), 'thinking preview by default');
  await assertActivitySummaryLayout('.thinking-block-summary');
  await js(`
    const key = 'k41-dashboard-auto-expand-thinking';
    localStorage.setItem(key, 'true');
    window.dispatchEvent(new StorageEvent('storage', { key }));
  `);
  assert.equal(await js('document.querySelector(".thinking-block-summary").getAttribute("aria-expanded")'), 'false');
  await js(`setItems([{ id: 4001, type: 'thinking', text: 'Automatically opened.' }])`);
  await until(() => js('document.querySelector(".thinking-block.is-live .thinking-block-summary")?.getAttribute("aria-expanded") === "true"'), 'new thinking opens automatically');
  await js(`setItems(rows => [...rows, { id: 4002, type: 'message', role: 'assistant', text: 'Answer.' }])`);
  await until(() => js('document.querySelector(".thinking-block-summary")?.getAttribute("aria-expanded") === "false"'), 'automatically opened thinking closes on completion');
  await js(`setItems([{ id: 4003, type: 'thinking', text: 'Manually opened.' }])`);
  await until(() => js('document.querySelector(".thinking-block.is-live.is-open") !== null'), 'another new thinking block');
  await js('const toggle = document.querySelector(".thinking-block-summary"); toggle.click(); toggle.click(); setStreaming(false)');
  assert.equal(await js('document.querySelector(".thinking-block-summary").getAttribute("aria-expanded")'), 'true', 'manual expansion survives completion');
  console.log('PASS: thinking follows the saved default for new blocks and retains manual overrides on completion.');

  for (const width of [1920, 320]) {
    await call('Emulation.setDeviceMetricsOverride', { width, height: 820, deviceScaleFactor: 1, mobile: false });
    await until(() => js(`innerWidth === ${width} && !!document.querySelector('.thinking-markdown')`), 'expanded thinking after viewport resize');
    const { markdownWidth, availableWidth } = await js(`(() => {
      const body = document.querySelector('.thinking-block-body');
      const style = getComputedStyle(body);
      return {
        markdownWidth: body.querySelector('.thinking-markdown').getBoundingClientRect().width,
        availableWidth: body.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight),
      };
    })()`);
    assert.ok(availableWidth > 0 && Math.abs(markdownWidth - availableWidth) <= 1,
      `Expanded thinking uses ${markdownWidth}px of ${availableWidth}px available at ${width}px`);
  }
  console.log('PASS: Expanded thinking fills the available width on desktop and mobile.');

  await js(`
    setChatTranscriptDisplayMode('compact');
    setStreaming(true);
    setItems([
      { id: 4099, type: 'message', role: 'user', text: 'Check the output.' },
      { id: 4100, type: 'tool', name: 'read', args: { path: 'first.txt' }, result: 'contents' },
      { id: 4101, type: 'message', role: 'assistant', text: 'I found the logs.' },
      { id: 4102, type: 'thinking', text: 'Compare the output files.' },
      { id: 4103, type: 'tool', name: 'read', args: { path: 'second.txt' }, result: 'contents' },
      { id: 4104, type: 'tool', name: 'write', args: { path: 'out.txt' }, result: 'saved' },
      { id: 4105, type: 'message', role: 'assistant', text: 'Checking output.' },
    ]);
  `);
  const groupSelector = '.activity-group.is-compact';
  const group = expression => js(`(element => element && (${expression}))(document.querySelector(${JSON.stringify(groupSelector)}))`);
  await until(() => group('element.matches(".is-live") && element.querySelector("button").ariaExpanded === "false"'), 'compact live group starts closed');
  assert.equal(await js('!!document.querySelector(\'.message[data-transcript-item-id="4105"]\')'), true);
  const longCommand = String.raw`Select-String -Path shortener\static\app.js -Pattern '^(function |const [A-Za-z]+ = |/\*|// ---|async function |  [a-zA-Z]+:)' | Select-Object -First 120 LineNumber, Line | Format-Table -AutoSize -Wrap`;
  await js(`
    window.compactGroup = document.querySelector('.activity-group.is-compact');
    appendItem({ id: 4106, type: 'tool', name: 'bash', args: { command: ${JSON.stringify(longCommand)} }, result: null });
    appendItem({ id: 4107, type: 'message', role: 'assistant', text: 'Output checked.' });
  `);
  await until(() => group('element.querySelector(".activity-group-label").textContent === "4 tools: 2 reads, 1 command, 1 edit"'), 'compact tool breakdown updates live');
  assert.equal(await group('element === window.compactGroup'), true);
  assert.deepEqual(await group('Array.from(element.querySelectorAll(".activity-group-preview li"), row => row.textContent)'), [
    'read second.txt', 'write out.txt', 'Checking output.', `bash ${longCommand.replace(/\s+/g, ' ')}`,
  ]);
  assert.equal(await js('!!document.querySelector(\'.message[data-transcript-item-id="4105"]\')'), false);
  assert.equal(await js('!!document.querySelector(\'.message[data-transcript-item-id="4107"]\')'), true);
  assert.equal(await group('element.scrollWidth <= element.clientWidth'), true);
  await group('element.querySelector("button").focus()');
  assert.equal(await group('document.activeElement === element.querySelector("button")'), true);
  await call('Input.dispatchKeyEvent', { type: 'keyDown', key: ' ', code: 'Space', windowsVirtualKeyCode: 32, text: ' ' });
  await call('Input.dispatchKeyEvent', { type: 'keyUp', key: ' ', code: 'Space', windowsVirtualKeyCode: 32 });
  await until(() => group('element.querySelector("button").ariaExpanded === "true"'), 'keyboard opens compact activity');
  assert.deepEqual(await group('Array.from(element.querySelectorAll(".activity-group-content [data-transcript-item-id]"), row => Number(row.dataset.transcriptItemId))'), [
    4100, 4101, 4103, 4104, 4105, 4106,
  ]);
  const { thoughtGap, toolGap } = await group(`(() => {
    const thought = element.querySelector('.thinking-block:not(.is-open)');
    const firstTool = thought.nextElementSibling.getBoundingClientRect();
    const secondTool = thought.nextElementSibling.nextElementSibling.getBoundingClientRect();
    return {
      thoughtGap: firstTool.top - thought.getBoundingClientRect().bottom,
      toolGap: secondTool.top - firstTool.bottom,
    };
  })()`);
  assert.equal(thoughtGap, toolGap, 'collapsed thinking uses the same spacing as tool rows');
  assert.equal(await group(`(() => {
    const label = element.querySelector('[data-transcript-item-id="4106"] .tool-call-summary');
    const style = getComputedStyle(label);
    return style.whiteSpace === 'nowrap' && style.textOverflow === 'ellipsis'
      && style.overflowX === 'hidden' && label.scrollWidth > label.clientWidth
      && label.closest('summary').title === label.textContent;
  })()`), true, 'long commands truncate to one line and expose the full label on hover');
  const commandResult = 'FullName           Lines Length\nsrc/transcript.tsx    128  11210\n\nCommand exited with code 1.';
  await js(`setItems(rows => rows.map(row => row.id === 4106 ? { ...row, result: ${JSON.stringify(commandResult)} } : row))`);
  await until(() => group('element.querySelector(".activity-group-label").textContent === "4 tools: 2 reads, 1 command (1 failed), 1 edit"'), 'compact tool failure count updates live');
  await js('setStreaming(false)');
  await until(() => group('!!element.querySelector(".activity-group-alert-icon") && element.querySelector("button").ariaExpanded === "true"'), 'compact activity stays open and shows the failure status');
  assert.equal(await group('element.querySelectorAll(".assistant-actions").length'), 0, 'expanded activity hides answer actions');
  assert.deepEqual(await js(`Array.from(
    document.querySelectorAll('[data-transcript-item-id="4107"] .assistant-actions button'),
    button => button.getAttribute('aria-label'),
  )`), ['Copy response', 'Regenerate response']);
  assert.equal(await group('element.querySelector(".activity-group-label").textContent'), '4 tools: 2 reads, 1 command (1 failed), 1 edit · 1 failed');
  await group(`element.querySelector('[data-transcript-item-id="4106"] > summary').click()`);
  await until(() => group('!!element.querySelector(".tool-shell-outcome.is-error")'), 'expanded command output with exit status');
  assert.equal(await group('element.querySelector(".tool-call-arguments").open'), false);
  await assertToolPanelLayout('[data-transcript-item-id="4106"] .tool-call-body', 3);
  await until(() => group('!!element.querySelector(".tool-call-arguments.is-expandable")'), 'long parameters offer expansion');
  assert.equal(await group(`(() => {
    const preview = element.querySelector('.tool-call-arguments-preview');
    const style = getComputedStyle(preview);
    return preview.scrollWidth > preview.clientWidth && style.textOverflow === 'ellipsis'
      && preview.getBoundingClientRect().height <= Math.ceil(parseFloat(style.lineHeight));
  })()`), true, 'long parameters display a single truncated line');
  await group('element.querySelector(".tool-call-arguments > summary").click()');
  assert.equal(await group('element.querySelector(".tool-call-arguments").open'), true);
  assert.equal(await group('element.querySelector(".tool-call-arguments").textContent'), JSON.stringify({ command: longCommand }), 'expanded parameters are rendered once');
  assert.equal(await group(`(() => {
    const preview = element.querySelector('.tool-call-arguments-preview');
    const style = getComputedStyle(preview);
    return preview.scrollWidth <= preview.clientWidth
      && preview.getBoundingClientRect().height > Math.ceil(parseFloat(style.lineHeight));
  })()`), true, 'expanded parameters wrap in the same row');
  await group('element.querySelector(".tool-call-arguments > summary").click()');
  assert.equal(await group('element.querySelector(".tool-call-arguments").open'), false);
  await group('element.querySelector(".tool-call-arguments > summary").click()');

  const shortCommand = 'git log --oneline -10; git status --short';
  await call('Emulation.setDeviceMetricsOverride', { width: 1280, height: 820, deviceScaleFactor: 1, mobile: false });
  await js(`setItems(rows => rows.map(row => row.id === 4106 ? {
    ...row, args: { command: ${JSON.stringify(shortCommand)} },
  } : row))`);
  await until(() => group('!!element.querySelector(".tool-call-arguments:not(.is-expandable)")'), 'fitting parameters close and need no expansion');
  assert.equal(await group('element.querySelector(".tool-call-arguments-preview").textContent'), JSON.stringify({ command: shortCommand }));
  await group('element.querySelector(".tool-call-arguments > summary").click()');
  assert.equal(await group('element.querySelector(".tool-call-arguments").open'), false);
  assert.equal(await group('element.querySelector(".tool-call-arguments > summary").tabIndex'), -1);
  await call('Emulation.setDeviceMetricsOverride', { width: 320, height: 820, deviceScaleFactor: 1, mobile: false });
  await until(() => group('element.clientWidth <= 320 && !!element.querySelector(".tool-call-arguments.is-expandable")'), 'narrowing the viewport makes parameters expandable again');
  assert.equal(await group(`(() => {
    const label = element.querySelector('.activity-group-label');
    return label.getBoundingClientRect().height > parseFloat(getComputedStyle(label).lineHeight);
  })()`), true, 'long group labels wrap on narrow screens');
  await assertActivitySummaryLayout('.activity-group.is-compact .activity-group-toggle');
  await js('setChatTranscriptDisplayMode("default")');
  await until(() => js('document.querySelectorAll(".activity-group:not(.is-compact)").length === 3'), 'switching back restores detailed groups');
  console.log('PASS: Compact activity updates during streaming, previews four recent actions, and expands with the keyboard.');
  await call('Emulation.setDeviceMetricsOverride', { width: 1920, height: 820, deviceScaleFactor: 1, mobile: false });

  await js(`
    setThread('interrupted-attachment');
    setChatTranscriptDisplayMode('compact');
    setItems([
      { id: 4200, type: 'message', role: 'user', text: 'Review the draft.' },
      { id: 4201, type: 'message', role: 'assistant', text: 'Here is the draft.',
        attachments: [{ name: 'draft.txt', kind: 'file', size: 8 }] },
      { id: 4202, type: 'tool', name: 'read', args: null, result: 'done' },
    ]);
  `);
  const draftSelector = '[data-transcript-item-id="4201"]';
  await until(() => js(`!!document.querySelector('${draftSelector} .message-attachment')`), 'visible intermediate attachment');
  assert.equal(await js(`!!document.querySelector('${draftSelector} .assistant-actions')`), false, 'compact mode requires a final answer');
  await js('setChatTranscriptDisplayMode("default")');
  await until(() => js(`!!document.querySelector('${draftSelector} [aria-label="Regenerate response"]')`), 'default mode restores retry for the interrupted turn');

  await js(`
    setThread('display-scroll');
    setItems(Array.from({ length: 30 }, (_, turn) => {
      const id = 5000 + turn * 5;
      return [
        { id, type: 'message', role: 'user', text: 'Prompt ' + turn },
        { id: id + 1, type: 'tool', name: 'read', args: null, result: 'contents' },
        { id: id + 2, type: 'message', role: 'assistant', text: 'Progress update. '.repeat(40) },
        { id: id + 3, type: 'tool', name: 'write', args: null, result: 'done' },
        { id: id + 4, type: 'message', role: 'assistant', text: 'Answer ' + turn },
      ];
    }).flat());
    scroll.handleScrollToBottomClick();
  `);
  await until(bottom, 'following the end before display changes');
  await js('scroll.pauseAutoScroll(); transcript.scrollTop = transcript.scrollHeight / 2');
  const middlePrompt = `Array.from(transcript.querySelectorAll('.message.user')).find(row => {
    const id = Number(row.dataset.transcriptItemId);
    const bounds = transcript.getBoundingClientRect();
    const top = row.getBoundingClientRect().top;
    return id > 5025 && id < 5125 && top > bounds.top + 8 && top < bounds.bottom - 8;
  })`;
  await until(() => js(`!!(${middlePrompt})`), 'visible prompt in the middle of history');
  await js(`(() => {
    const offset = row => row.getBoundingClientRect().top - transcript.getBoundingClientRect().top;
    const prompt = ${middlePrompt};
    scroll.pauseAutoScroll();
    window.displayAnchor = prompt.dataset.transcriptItemId;
    transcript.scrollTop += offset(prompt.closest('.transcript-virtual-row')) + 8;
    window.displayAnchorOffset = offset(prompt);
  })()`);
  assert.equal(await js('scroll.autoScroll()'), false, 'the reader is paused before switching');
  await js('setChatTranscriptDisplayMode("compact")');
  await until(() => js(`(() => {
    const prompt = transcript.querySelector('[data-transcript-item-id="' + displayAnchor + '"]');
    return !scroll.autoScroll() && prompt && transcript.querySelector('.activity-group.is-compact')
      && Math.abs(prompt.getBoundingClientRect().top - transcript.getBoundingClientRect().top - displayAnchorOffset) < 4;
  })()`), 'display change keeps the visible history prompt in place');
  await js('scroll.handleScrollToBottomClick(); setChatTranscriptDisplayMode("default")');
  await until(bottom, 'display change keeps following the end');
  console.log('PASS: Changing chat display preserves the reading position and keeps following the end when enabled.');

  await js(`
    setStreaming(false);
    setThread('preview-thread');
    showHistory([
      { id: 'u', role: 'user', content: 'Read the sample file.' },
      { id: 'a', role: 'assistant', content: '', tool_calls: [{ id: 'call', name: 'read', args: { path: 'sample.txt' } }] },
      { id: 't', role: 'tool', tool_call_id: 'call', name: 'read', content: 'Short preview',
        tool_output: { checkpoint_id: 'saved', message_index: 2 } },
    ]);
    setChatTranscriptDisplayMode('compact');
  `);
  await until(() => js('!!document.querySelector(".activity-group.is-compact")'), 'compact group with deferred output');
  await js('document.querySelector(".activity-group-toggle").click()');
  await until(() => js('!!document.querySelector(".tool-call > summary")'), 'mount of a closed tool');
  assert.equal(toolOutputRequests, 0, 'opening the group must leave closed tool output deferred');
  await js('document.querySelector(".tool-call > summary").click()');
  await until(() => js('document.querySelector(".tool-call-body")?.textContent.includes("Full output could not be loaded")'), 'output retry');
  assert.equal(toolOutputRequests, 1);
  assert.equal(await js('document.querySelector(".tool-call-body pre").textContent'), 'Short preview');
  await js('document.querySelector(".tool-call-body button").click()');
  await until(() => js('document.querySelector(".tool-call-body pre")?.textContent.endsWith("Final line of the full output")'), 'full output rendering');
  assert.equal(toolOutputRequests, 2);
  await js('setChatTranscriptDisplayMode("default")');
  console.log('PASS: Tool output loads on detail expansion, keeps the preview on failure, and can be retried.');

  await js('setItems([])');
  await until(() => js('document.querySelectorAll(".transcript-virtual-row").length === 0'), 'empty history');
  console.log('PASS: 2000 variable-height messages mount fewer than 40 rows; scrolling, offscreen turn anchors, streaming, paused reading and thread changes work.');

  const html = await js('highlightCode("const value = 42;", "typescript", true)');
  assert.ok(html.includes('<span'), 'real worker must produce highlighted tokens');
  assert.equal(await js('workerCount'), 1);
  assert.ok(!fs.readdirSync(path.join(output, 'assets')).some(file => /wasm/i.test(file)), 'build must not include a WASM asset');
  const escaped = await js('highlightCode("<script>alert(1)</script>", "text", false)');
  assert.ok(escaped.includes('&lt;script&gt;'));
  assert.equal(await js('workerCount'), 1);
  if (process.argv.includes('--measure-updates')) {
    const metrics = await js(`(async () => {
      const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
      const p95 = samples => {
        samples.sort((left, right) => left - right);
        return Number(samples[Math.floor(samples.length * 0.95)].toFixed(2));
      };
      const metrics = [];
      for (const size of [100, 2000, 5000]) {
        setStreaming(false);
        setThread('measured-' + size);
        setItems(Array.from({ length: size }, (_, id) => ({
          id, type: 'message', role: id % 2 ? 'assistant' : 'user',
          text: 'Message ' + id + '. ' + 'Variable height content. '.repeat(5),
        })));
        setStreaming(true);
        await frame();
        scroll.scrollToBottom(true);
        await frame();
        await frame();
        const deltas = [];
        const appends = [];
        for (let index = 0; index < 42; index++) {
          await frame();
          const started = performance.now();
          appendChunks(new Map([[size - 1, ' New text.']]));
          if (index >= 2) deltas.push(performance.now() - started);
        }
        for (let index = 0; index < 42; index++) {
          await frame();
          const started = performance.now();
          appendItem({ id: size + index, type: 'message', role: 'assistant', text: 'New row ' + index });
          if (index >= 2) appends.push(performance.now() - started);
        }
        metrics.push({ size, deltaP95Ms: p95(deltas), appendP95Ms: p95(appends) });
      }
      return metrics;
    })()`);
    console.log('Transcript update timings: ' + JSON.stringify(metrics));
  }
  await js('disposeTranscript()');
  assert.equal(exceptions.length, 0, JSON.stringify(exceptions));
  console.log('PASS: Shiki highlights through a lazy module worker without WASM; plain text is escaped safely.');

} finally {
  if (call && ws?.readyState === WebSocket.OPEN) await Promise.race([call('Browser.close'), delay(2000)]).catch(() => {});
  ws?.close();
  browser?.kill();
  if (server) {
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
  const resolvedWorkspace = path.resolve(workspace);
  assert.equal(path.dirname(resolvedWorkspace), path.resolve(os.tmpdir()));
  assert.ok(path.basename(resolvedWorkspace).startsWith('k41-transcript-check-'));
  fs.rmSync(resolvedWorkspace, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
}
