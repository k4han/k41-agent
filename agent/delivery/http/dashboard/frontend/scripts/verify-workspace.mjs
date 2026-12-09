import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';

const frontendRoot = fileURLToPath(new URL('..', import.meta.url));
const executable = process.env.BROWSER_EXECUTABLE || [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
].find(candidate => fs.existsSync(candidate));
assert.ok(executable, 'Set BROWSER_EXECUTABLE to run browser checks.');

const server = await createServer({
  root: frontendRoot,
  configFile: path.join(frontendRoot, 'vite.config.ts'),
  base: '/',
  plugins: [{
    name: 'workspace-test-page',
    configureServer(vite) {
      vite.middlewares.use((req, res, next) => {
        if (req.url.startsWith('/dashboard-api/workspace/preview?')) {
          const file = new URL(req.url, 'http://localhost').searchParams.get('path');
          if (file === 'image.svg' || file === 'src/image.svg') {
            res.setHeader('Content-Type', 'image/svg+xml');
            const revision = new URL(req.url, 'http://localhost').searchParams.get('revision');
            const width = file === 'src/image.svg' && revision !== '1:20' ? 90 : 80;
            res.end(`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="40"><rect width="${width}" height="40" fill="green"/></svg>`);
          } else {
            res.setHeader('Content-Type', 'application/pdf');
            res.end('%PDF-1.1\n%%EOF');
          }
          return;
        }
        if (req.url.split('?')[0] !== '/__workspace') return next();
        res.setHeader('Content-Type', 'text/html');
        res.end('<!doctype html><html><body><div id="root"></div><script type="module" src="/tests/fixtures/workspace.tsx"></script></body></html>');
      });
    },
  }],
  server: { host: '127.0.0.1', port: 0, open: false },
});
await server.listen();
const base = `http://127.0.0.1:${server.httpServer.address().port}`;
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'k41-workspace-'));
const browser = spawn(executable, ['--headless=new', '--disable-gpu', '--no-first-run',
  '--disable-background-networking', '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank'],
{ windowsHide: true, stdio: 'ignore' });
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(callback, label, timeout = 30000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (await callback()) return;
    await delay(100);
  }
  if (call) console.error(await call('Runtime.evaluate', { expression: `JSON.stringify({
    text: document.body.innerText.slice(0, 1000),
    visibility: document.visibilityState, visible: window.workspaceTest?.isVisible(),
    polls: window.workspaceTest?.pollCount(),
    requests: window.workspaceTest?.requests,
    tree: Array.from(document.querySelectorAll('.workspace-tree, .workspace-virtual-content, #root')).map(element => ({
      class: element.className, height: element.clientHeight, size: element.scrollHeight, style: element.getAttribute('style')
    }))
  })`, returnByValue: true }));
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
    if (message.method === 'Runtime.exceptionThrown') {
      exceptions.push(message.params.exceptionDetails);
      console.error(JSON.stringify(message.params.exceptionDetails));
    }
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
  const row = path => `Array.from(document.querySelectorAll('.workspace-tree-row')).find(row => row.title === ${JSON.stringify(path)})`;
  const tab = title => `Array.from(document.querySelectorAll('.workspace-tab')).find(tab => tab.title === ${JSON.stringify(title)})`;
  const servicesOnly = process.argv.includes('--services-only');
  const terminalsOnly = process.argv.includes('--terminals-only');
  if (!servicesOnly && !terminalsOnly) {
  await call('Page.navigate', { url: base + '/__workspace?large=1' });
  await until(() => js('document.querySelectorAll(".workspace-tree-row").length > 0'), 'large workspace');
  assert.ok(await js('document.querySelectorAll(".workspace-tree-row").length < 100'), '5000 files must have bounded DOM');
  await js('document.querySelector(".workspace-tree").scrollTop = 1e9');
  await until(() => js(`!!(${row('file-4999.txt')})`), 'last virtual file');
  assert.ok(await js('document.querySelectorAll(".workspace-tree-row").length < 100'));
  await js(`${row('file-4999.txt')}.click()`);
  await until(() => js('document.querySelector(".workspace-file-panel")?.textContent.includes("file-4999.txt")'), 'virtual file opens');
  await js(`${tab('Git')}.click()`);
  await until(() => js('document.querySelectorAll(".workspace-change-row").length > 0'), 'large Git list');
  assert.ok(await js('document.querySelectorAll(".workspace-change-row").length < 100'), '5000 changes must have bounded DOM');
  await js('document.querySelector(".workspace-change-list").scrollTop = 4995 * 39');
  await until(() => js('!!document.querySelector(\'.workspace-change-row[title="file-4995.txt"]\')'), 'far virtual change');
  await js('document.querySelector(\'.workspace-change-row[title="file-4995.txt"]\').click()');
  await until(() => js('!!document.querySelector(".workspace-change-diff .d2h-wrapper")'), 'virtual diff rendered');
  await until(() => js(`(() => {
    const current = document.querySelector('.workspace-change-row[title="file-4995.txt"]').closest('.workspace-virtual-row');
    const next = document.querySelector('.workspace-change-row[title="file-4996.txt"]').closest('.workspace-virtual-row');
    return next.getBoundingClientRect().top >= current.getBoundingClientRect().bottom;
  })()`), 'expanded diff measurement');
  await js('document.querySelector(".workspace-change-list").scrollTop = 0');
  await until(() => js('!document.querySelector(".workspace-change-diff")'), 'offscreen diff unmounted');
  await js('document.querySelector(".workspace-change-list").scrollTop = 4995 * 39');
  await until(() => js('!!document.querySelector(".workspace-change-diff .d2h-wrapper")'), 'diff restored after scrolling');
  assert.ok(await js('document.querySelectorAll(".workspace-change-row").length < 100'));
  console.log('PASS: 5000 files and 5000 changes keep bounded DOM, support far-row actions and measure lazy diffs after scrolling.');

  await call('Page.navigate', { url: base + '/__workspace' });

  await until(() => js('!!window.workspaceTest && document.querySelectorAll(".workspace-tree-row").length > 0'), 'initial workspace tree');
  await until(() => js('!workspaceTest.refreshing()'), 'initial workspace load');
  const refreshDone = () => js('!workspaceTest.refreshing()');

  const initialReads = await js('workspaceTest.requests.length');
  await js('window.dispatchEvent(new Event("focus"));');
  await delay(400);
  assert.equal(await js('workspaceTest.requests.length'), initialReads, 'focus must not repeat the initial workspace load');

  await js(`${row('src')}.click()`);
  await until(() => js(`!!(${row('src/nested.txt')})`), 'expanded directory');
  await js(`window.nestedRow = ${row('src/nested.txt')};
    window.treeBody = document.querySelector('.workspace-tree'); treeBody.style.maxHeight = '240px'; treeBody.scrollTop = 120;`);
  await delay(150);
  await js(`
    window.visualMutations = [];
    window.visualObserver = new MutationObserver(records => visualMutations.push(...records.filter(record => record.type === 'childList')));
    visualObserver.observe(document.querySelector('.workspace-explorer'), { childList: true, subtree: true });
    workspaceTest.hold('tree:src'); workspaceTest.refresh();`);
  await until(() => js('workspaceTest.pendingCount("tree:src") === 1'), 'expanded folder background refresh');
  assert.equal(await js('document.querySelector(".workspace-tree-status")?.textContent.includes("Loading") || false'), false, 'cached folders must not insert a loading row');
  assert.equal(await js(`document.querySelector('button[aria-label="Refresh workspace"]').classList.contains('is-refreshing')`), false, 'background refresh must not animate the refresh button');
  assert.equal(await js('visualMutations.length'), 0, 'unchanged background reads must not rebuild visible content');
  assert.equal(await js('treeBody.scrollTop'), 120, 'background loading must preserve tree scroll');
  await js('workspaceTest.release("tree:src");');
  await until(refreshDone, 'expanded folder background refresh completes');
  assert.equal(await js(`${row('src/nested.txt')} === nestedRow`), true);
  assert.equal(await js('visualMutations.length'), 0, 'unchanged responses must preserve rendered content');
  await js('visualObserver.disconnect();');

  await js(`workspaceTest.hold('tree:'); document.querySelector('button[aria-label="Refresh workspace"]').click();`);
  await until(() => js('workspaceTest.pendingCount("tree:") === 1'), 'manual refresh');
  assert.equal(await js(`document.querySelector('button[aria-label="Refresh workspace"]').classList.contains('is-refreshing')`), true, 'manual refresh keeps visible feedback');
  await js('workspaceTest.release("tree:");');
  await until(() => js(`!document.querySelector('button[aria-label="Refresh workspace"]').classList.contains('is-refreshing')`), 'manual refresh completes');
  await js(`window.originalRows = new Map(Array.from(document.querySelectorAll('.workspace-tree-row'), row => [row.title, row]));
    workspaceTest.hold('tree:'); workspaceTest.hold('changes:'); workspaceTest.updateEntries(); workspaceTest.refresh();`);
  await until(() => js('workspaceTest.pendingCount("tree:") === 1'), 'refresh in flight');
  assert.equal(await js('Array.from(document.querySelectorAll(".workspace-tree-row")).every(row => originalRows.get(row.title) === row)'), true, 'refresh must not remount rows while loading');
  await js(`${row('src')}.click(); workspaceTest.release('tree:'); workspaceTest.release('changes:');`);
  await until(refreshDone, 'refreshed tree');
  assert.equal(await js(`!!(${row('src/nested.txt')})`), false, 'refresh must not reopen a folder collapsed during loading');
  assert.equal(await js('Array.from(document.querySelectorAll(".workspace-tree-row")).filter(row => originalRows.has(row.title)).every(row => originalRows.get(row.title) === row)'), true, 'reordered snapshots must preserve visible row identity');
  assert.equal(await js(`${row('file-0.txt')}.querySelector('.workspace-tree-meta').textContent`), '4.0 KB');
  assert.equal(await js('document.querySelectorAll(".workspace-tree-row")[1].title'), 'file-199.txt');
  await js('workspaceTest.removeEntry(); workspaceTest.refresh();');
  await until(() => js(`!(${row('file-199.txt')})`), 'removed tree entry');
  assert.equal(await js(`!!(${row('file-199.txt')})`), false);
  await until(refreshDone, 'removal refresh');
  console.log('PASS: virtual tree rows survive refresh and reorder, changed metadata updates, and removals and folder toggles remain correct.');

  const countBefore = await js('workspaceTest.requests.length');
  await js('workspaceTest.replaceWorkspaceObject(); workspaceTest.refresh("another-thread");');
  await delay(100);
  assert.equal(await js('workspaceTest.requests.length'), countBefore, 'equivalent workspace props and unrelated events must not refetch');
  await js(`workspaceTest.hold('file:file-0.txt'); ${row('file-0.txt')}.click();`);
  await until(() => js('workspaceTest.pendingCount("file:file-0.txt") === 1'), 'pending file preview');
  assert.notEqual(await js('getComputedStyle(document.querySelector(".workspace-tree-section")).display'), 'none',
    'the current layout keeps the tree available while a file preview is loading');
  const rootsBefore = await js('workspaceTest.requests.filter(request => request.kind === "tree" && !request.path).length');
  await js('workspaceTest.refresh(); workspaceTest.refresh();');
  await until(() => js(`workspaceTest.requests.filter(request => request.kind === "tree" && !request.path).length === ${rootsBefore + 1}`), 'coalesced refresh starts');
  await until(refreshDone, 'coalesced refresh');
  assert.equal(await js('workspaceTest.requests.filter(request => request.kind === "tree" && !request.path).length'), rootsBefore + 1);
  await js('workspaceTest.release("file:file-0.txt")');
  await until(() => js('document.querySelector(".workspace-file-panel").textContent.includes("Preview of file-0.txt")'), 'file preview after refresh');
  await js('workspaceTest.updateContent(); workspaceTest.toolResult(); workspaceTest.toolResult();');
  await until(() => js('document.querySelector(".workspace-file-panel").textContent.includes("revision 1")'), 'tool result updates active preview');
  await until(() => js('workspaceTest.pollCount() === 1'), 'tool refresh completed');
  const beforeUnrelatedTool = await js('workspaceTest.requests.length');
  await js('workspaceTest.toolResult("another-thread")');
  await delay(400);
  assert.equal(await js('workspaceTest.requests.length'), beforeUnrelatedTool, 'unrelated tool results must not refresh');
  await js(`${tab('Files Explorer')}.click()`);
  assert.equal(await js(`${row('file-0.txt')} === originalRows.get('file-0.txt')`), true, 'switching tabs must preserve the tree');
  assert.notEqual(await js('getComputedStyle(document.querySelector(".workspace-tree-section")).display'), 'none');
  const cachedReads = await js('workspaceTest.requests.length');
  await js(`${tab('file-0.txt')}.click();`);
  await delay(100);
  await js(`${tab('Files Explorer')}.click();`);
  assert.equal(await js('workspaceTest.requests.length'), cachedReads, 'clean file tabs must use cached previews');
  console.log('PASS: tab switches retain the tree; duplicate events coalesce and pending file previews complete across refresh.');

  await js(`document.querySelector('button[aria-label="New tab"]').click();
    Array.from(document.querySelectorAll('.workspace-plus-menu-item')).find(item => item.textContent.includes('Git')).click();`);
  await until(() => js('!!document.querySelector(".workspace-change-row")'), 'changes tab measured');
  await js(`workspaceTest.hold('diff:file-0.txt'); document.querySelector('.workspace-change-row').click();`);
  await until(() => js('workspaceTest.pendingCount("diff:file-0.txt") === 1'), 'pending diff');
  await js(`window.originalChange = document.querySelector('.workspace-change-row');
    workspaceTest.hold('changes:'); workspaceTest.refresh();`);
  await until(() => js('workspaceTest.pendingCount("changes:") === 1'), 'changes refresh');
  assert.equal(await js('document.querySelector(".workspace-change-row") === originalChange'), true, 'changes must remain mounted while refreshing');
  await js('workspaceTest.release("changes:"); workspaceTest.release("diff:file-0.txt");');
  await until(() => js('document.querySelector(".workspace-change-diff").textContent.includes("Diff of file-0.txt")'), 'diff after refresh');
  assert.equal(await js('document.querySelector(".workspace-change-row") === originalChange'), true);
  assert.equal(await js('document.querySelector(".workspace-change-additions").textContent.trim()'), '+5');
  await js('workspaceTest.updateContent(); workspaceTest.toolResult();');
  await until(() => js('document.querySelector(".workspace-change-diff").textContent.includes("revision 2")'), 'tool result updates expanded diff');
  await until(() => js('workspaceTest.pollCount() === 1'), 'diff refresh completed');
  const cachedDiffReads = await js('workspaceTest.requests.length');
  await js(`${tab('Files Explorer')}.click();`);
  await js(`${tab('Git')}.click();`);
  await delay(100);
  assert.equal(await js('workspaceTest.requests.length'), cachedDiffReads, 'clean changes tab must use cached diff');
  await js(`${tab('file-0.txt')}.click()`);
  await until(() => js('document.querySelector(".workspace-file-panel").textContent.includes("revision 2")'), 'inactive preview refreshes on activation');
  await js('workspaceTest.updateContent(); workspaceTest.poll();');
  await until(() => js('document.querySelector(".workspace-file-panel").textContent.includes("revision 3")'), 'fallback poll updates external changes');
  await until(() => js('workspaceTest.pollCount() === 1'), 'fallback poll rearmed');

  const beforeFocus = await js('workspaceTest.requests.length');
  await js('window.dispatchEvent(new Event("focus"));');
  await delay(400);
  assert.equal(await js('workspaceTest.requests.length'), beforeFocus, 'focus must not refetch a fresh workspace');

  await js('workspaceTest.setRunning(true); workspaceTest.updateContent(); workspaceTest.poll();');
  await until(() => js('document.querySelector(".workspace-file-panel").textContent.includes("revision 4")'), 'running tools refresh before a result arrives', 18000);
  await js('workspaceTest.setRunning(false);');
  await until(() => js('workspaceTest.pollCount() === 1'), 'idle polling restored');

  await js(`${tab('Git')}.click();`);
  await until(() => js('document.querySelector(".workspace-change-diff").textContent.includes("revision 4")'), 'dirty diff reloads on activation');
  // Let the activation refresh settle before holding the next invalidation.
  await delay(400);
  await until(() => js('workspaceTest.pollCount() === 1'), 'diff activation refresh completed');
  await js('workspaceTest.hold("diff:file-0.txt"); workspaceTest.toolResult();');
  await until(() => js('workspaceTest.pendingCount("diff:file-0.txt") === 1'), 'background diff request');
  await js('document.querySelector(".workspace-change-row").click(); workspaceTest.release("diff:file-0.txt");');
  await until(() => js('workspaceTest.pollCount() === 1'), 'collapsed diff refresh completed');
  assert.equal(await js('!!document.querySelector(".workspace-change-diff")'), false, 'late diff response must not reopen a collapsed row');
  await js('document.querySelector(".workspace-change-row").click();');
  await until(() => js('document.querySelector(".workspace-change-diff").textContent.includes("revision 4")'), 'diff reopens after cancellation');
  await js(`${tab('file-0.txt')}.click();`);

  for (const setter of ['setVisible', 'setDocumentVisible']) {
    await js(`workspaceTest.${setter}(false); workspaceTest.updateContent();`);
    const beforeHidden = await js('workspaceTest.requests.length');
    await js('workspaceTest.toolResult(); workspaceTest.poll();');
    await delay(400);
    assert.equal(await js('workspaceTest.requests.length'), beforeHidden, 'hidden explorer must not refresh');
    assert.equal(await js('workspaceTest.pollCount()'), 0, 'hidden explorer must stop polling');
    await js(`workspaceTest.${setter}(true);`);
    await until(() => js(`workspaceTest.requests.length > ${beforeHidden}`), 'visible explorer refreshes');
    await until(() => js('workspaceTest.pollCount() === 1'), 'visible explorer resumes polling');
  }
  console.log('PASS: tool results refresh previews and diffs; fallback polling and visibility resume cover external changes.');

  // Events arriving during a slow refresh must produce one follow-up read.
  await js(`${tab('Files Explorer')}.click();`);
  await delay(400);
  await js('workspaceTest.hold("tree:"); workspaceTest.toolResult();');
  await until(() => js('workspaceTest.pendingCount("tree:") === 1'), 'slow refresh');
  const slowRoots = await js('workspaceTest.requests.filter(request => request.kind === "tree" && !request.path).length');
  await js('workspaceTest.toolResult(); workspaceTest.toolResult();');
  await delay(400);
  assert.equal(await js('workspaceTest.requests.filter(request => request.kind === "tree" && !request.path).length'), slowRoots, 'refresh batches must not overlap');
  await js('workspaceTest.release("tree:")');
  await until(() => js(`workspaceTest.requests.filter(request => request.kind === "tree" && !request.path).length === ${slowRoots + 1}`), 'queued follow-up refresh');
  await until(refreshDone, 'follow-up completes');
  console.log('PASS: Git changes retain their DOM and expanded diff during background refresh.');

  await call('Emulation.setDeviceMetricsOverride', { width: 600, height: 900, deviceScaleFactor: 1, mobile: false });
  await until(() => js('document.querySelector(".workspace-explorer").classList.contains("is-compact")'), 'compact preview layout');
  await js(`workspaceTest.addPreviewEntries(); workspaceTest.refresh();`);
  await until(refreshDone, 'preview entries refresh');
  await js(`${tab('Files Explorer')}.click();`);
  await until(() => js(`!!(${row('readme.md')})`), 'preview entries');
  const openPreview = async (path, selector) => {
    await js(`${tab('Files Explorer')}.click(); document.querySelector('.workspace-tree').scrollTop = 0;`);
    await until(() => js(`!!(${row(path)}) || (() => {
      const tree = document.querySelector('.workspace-tree');
      tree.scrollTop += tree.clientHeight;
      return false;
    })()`), `${path} tree entry`);
    await js(`${row(path)}.click();`);
    await until(() => js(`!!document.querySelector(${JSON.stringify(selector)})`), `${path} preview`);
    const download = await js('document.querySelector(".workspace-preview-actions a").getAttribute("href")');
    assert.equal(new URL(download, base).searchParams.get('path'), path);
    assert.equal(new URL(download, base).searchParams.get('locator'), '/project');
  };
  await openPreview('readme.md', '.workspace-rendered-preview h1');
  assert.equal(await js('document.querySelector(".workspace-rendered-preview strong").textContent'), 'Formatted text');
  assert.equal(await js('!!document.querySelector(".workspace-rendered-preview style, .workspace-rendered-preview [style]")'), false);
  assert.equal(await js('getComputedStyle(document.body).getPropertyValue("--workspace-injected-style").trim()'), '');
  await js('document.querySelector(".workspace-preview-actions button").click()');
  await until(() => js('!!document.querySelector(".workspace-file-view")'), 'markdown source');
  assert.ok(await js('document.querySelector(".workspace-file-view").textContent.includes("# Workspace document")'));
  await openPreview('data.csv', '.workspace-table-preview td');
  assert.equal(await js('document.querySelectorAll(".workspace-table-preview tr")[1].children[0].textContent'), 'one,two');
  assert.equal(await js('!!document.querySelector(".workspace-table-preview script")'), false);
  await openPreview('large.csv', '.workspace-table-preview td');
  const tableCellCount = () => js('document.querySelectorAll(".workspace-table-preview td").length');
  assert.ok(await tableCellCount() < 4000, '200 by 100 table must have bounded DOM');
  assert.equal(await js('document.querySelector(".workspace-table-preview td").textContent'), '0:0');
  assert.ok(await js('document.querySelector(".workspace-file-panel").textContent.includes("Showing up to 200 rows and 100 columns")'));
  await call('Emulation.setDeviceMetricsOverride', { width: 1200, height: 900, deviceScaleFactor: 1, mobile: false });
  await until(() => js('!document.querySelector(".workspace-explorer").classList.contains("is-compact")'), 'wide table layout');
  assert.ok(await tableCellCount() < 4000, 'resizing must keep table DOM bounded');
  await js('document.querySelector(".workspace-table-preview").scrollTop = 3000');
  await until(() => js('!Array.from(document.querySelectorAll(".workspace-table-preview td")).some(cell => cell.textContent === "0:0")'), 'offscreen table rows removed');
  assert.ok(await tableCellCount() < 4000);
  await js('document.querySelector(".workspace-table-preview").scrollTop = 1e9; document.querySelector(".workspace-table-preview").scrollLeft = 1e9');
  await until(() => js('Array.from(document.querySelectorAll(".workspace-table-preview td")).some(cell => cell.textContent === "199:99")'), 'last preview row and column');
  assert.ok(await tableCellCount() < 4000);
  await js('document.querySelector(".workspace-preview-actions button").click()');
  await until(() => js('!!document.querySelector(".workspace-file-view")'), 'CSV source');
  await js('document.querySelector(".workspace-preview-actions button").click()');
  await until(() => js('document.querySelector(".workspace-table-preview td")?.textContent === "0:0"'), 'CSV preview remount');
  await js('document.querySelector(".workspace-table-preview").scrollTop = 1e9');
  await until(() => js('Array.from(document.querySelectorAll(".workspace-table-preview td")).some(cell => cell.textContent === "199:99")'), 'CSV scrolled before switching files');
  await call('Emulation.setDeviceMetricsOverride', { width: 600, height: 900, deviceScaleFactor: 1, mobile: false });
  await until(() => js('document.querySelector(".workspace-explorer").classList.contains("is-compact")'), 'compact table layout');
  await openPreview('multiline.tsv', '.workspace-table-preview td');
  await until(() => js('document.querySelector(".workspace-table-preview td")?.textContent === "0\\nsecond line\\nthird line"'), 'new table resets scroll');
  assert.equal(await js('document.querySelector(".workspace-table-preview").scrollTop'), 0);
  await js('document.querySelector(".workspace-table-preview").scrollTop = 1e9');
  await until(() => js('Array.from(document.querySelectorAll(".workspace-table-preview td")).some(cell => cell.textContent === "value-199")'), 'multiline last row');
  assert.ok(await js(`(() => {
    const rows = Array.from(document.querySelectorAll('.workspace-table-preview tr:not([aria-hidden])'));
    return rows.length > 1 && rows.every((row, index) => !index || row.getBoundingClientRect().top >= rows[index - 1].getBoundingClientRect().bottom - 1);
  })()`), 'measured multiline rows must not overlap');
  await openPreview('empty.csv', '.workspace-table-preview .empty');
  assert.equal(await tableCellCount(), 0);
  console.log('PASS: CSV/TSV previews bound DOM size, reach the last row and column, measure multiline cells and reset on file/source changes.');
  await openPreview('page.html', 'iframe.workspace-document-preview');
  assert.equal(await js('document.querySelector("iframe.workspace-document-preview").getAttribute("sandbox")'), '');
  await delay(150);
  assert.equal(await js('!!window.workspaceCompromised'), false);
  await openPreview('image.svg', '.workspace-media-preview img');
  await until(() => js('document.querySelector(".workspace-media-preview img").naturalWidth === 80'), 'loaded SVG');
  await openPreview('song.mp3', '.workspace-media-preview audio');
  await openPreview('movie.mp4', '.workspace-media-preview video');
  await openPreview('report.pdf', 'iframe.workspace-document-preview');
  assert.ok(await js('document.querySelector("iframe.workspace-document-preview").src.includes("/workspace/preview?")'));
  await openPreview('archive.zip', '.workspace-file-panel .empty');
  assert.ok(await js('document.querySelector(".workspace-file-panel .empty").textContent.includes("No preview is available")'));
  console.log('PASS: Markdown/source, sandboxed HTML, escaped CSV cells, SVG, PDF, media and unsupported file downloads.');
  await call('Emulation.clearDeviceMetricsOverride');
  await until(() => js('!document.querySelector(".workspace-explorer").classList.contains("is-compact")'), 'restore workspace layout');

  await js(`${tab('Files Explorer')}.click(); ${row('src')}.click();`);
  await until(() => js(`!!(${row('src/image.svg')})`), 'nested preview entry');
  await js(`${row('src/image.svg')}.click();`);
  await until(() => js('document.querySelector(".workspace-media-preview img")?.naturalWidth === 80'), 'nested image loaded');
  await js(`${tab('Files Explorer')}.click(); ${row('src')}.click(); ${tab('src/image.svg')}.click();`);
  const nestedTrees = await js('workspaceTest.requests.filter(request => request.kind === "tree" && request.path === "src").length');
  for (const manual of [false, true]) {
    const previousUrl = await js('document.querySelector(".workspace-media-preview img").src');
    await js('workspaceTest.updateNestedImage();');
    await js(manual ? `document.querySelector('button[aria-label="Refresh workspace"]').click()` : 'workspaceTest.refresh();');
    await until(() => js(`document.querySelector(".workspace-media-preview img").src !== ${JSON.stringify(previousUrl)}`), 'nested image revision refreshed');
    await until(() => js('document.querySelector(".workspace-media-preview img").naturalWidth === 90'), 'updated image loaded');
    await until(() => js(`!workspaceTest.refreshing() && !document.querySelector('button[aria-label="Refresh workspace"]').classList.contains("is-refreshing")`), 'nested refresh completes');
    assert.equal(await js('workspaceTest.requests.filter(request => request.kind === "tree" && request.path === "src").length'), nestedTrees);
  }
  const unchangedImageUrl = await js('document.querySelector(".workspace-media-preview img").src');
  const nestedReads = await js('workspaceTest.requests.filter(request => request.kind === "file" && request.path === "src/image.svg").length');
  await js('workspaceTest.refresh();');
  await until(() => js(`workspaceTest.requests.filter(request => request.kind === "file" && request.path === "src/image.svg").length > ${nestedReads}`), 'unchanged image read');
  await until(refreshDone, 'unchanged image refresh completes');
  assert.equal(await js('document.querySelector(".workspace-media-preview img").src'), unchangedImageUrl);
  console.log('PASS: nested images refresh with collapsed folders on automatic and manual refresh; unchanged files keep their URL.');

  await js(`${tab('Files Explorer')}.click(); ${row('src')}.click();`);
  await until(() => js(`!!(${row('src/nested.txt')})`), 'expanded directory before workspace change');
  await js('document.querySelector(".workspace-tree").scrollTop = 1e9');
  await until(() => js(`!!(${row('file-1.txt')})`), 'far file before workspace change');
  await js(`workspaceTest.hold('tree:'); workspaceTest.hold('file:file-1.txt'); workspaceTest.refresh(); ${row('file-1.txt')}.click();`);
  await until(() => js('workspaceTest.pendingCount("tree:") === 1 && workspaceTest.pendingCount("file:file-1.txt") === 1'), 'old workspace requests');
  // Allow new root requests through without completing the old response yet.
  await js('workspaceTest.setLocator("/next");');
  await until(() => js('workspaceTest.pendingCount("tree:") === 2'), 'new workspace request');
  await js('workspaceTest.release("tree:"); workspaceTest.release("file:file-1.txt");');
  await until(() => js('document.querySelectorAll(".workspace-tree-row").length === 1 && document.querySelector(".workspace-tree-row").title === "next.txt"'), 'new workspace tree');
  await until(refreshDone, 'new workspace load');
  assert.ok(await js('workspaceTest.aborted()') >= 2, 'workspace changes must abort old requests');
  assert.equal(await js('workspaceTest.requests.some(request => request.locator === "/next" && request.path === "src")'), false, 'expanded paths must not leak across workspaces');
  assert.equal(await js('document.querySelectorAll(".workspace-tab").length'), 2, 'existing changes add their background tab in the new workspace');
  assert.equal(await js('!!document.querySelector(".workspace-file-panel")'), false);

  await js('workspaceTest.emptyWorkspace(); workspaceTest.refresh();');
  await until(() => js('document.querySelector(".workspace-tree-section").textContent.includes("No files in workspace.")'), 'empty tree loaded');
  await until(refreshDone, 'empty workspace load');
  await js(`document.querySelector('button[aria-label="New tab"]').click();
    Array.from(document.querySelectorAll('.workspace-plus-menu-item')).find(item => item.textContent.includes('Git')).click();
    window.emptyTree = document.querySelector('.workspace-empty-tree-actions');
    window.emptyChanges = document.querySelector('.workspace-explorer-body > section:not([hidden]) .empty');
    window.gitHint = document.querySelector('.workspace-hint');
    window.emptyMutations = [];
    window.emptyObserver = new MutationObserver(records => emptyMutations.push(...records));
    emptyObserver.observe(document.querySelector('.workspace-explorer-body'), { childList: true, subtree: true });
    workspaceTest.hold('tree:'); workspaceTest.hold('changes:'); workspaceTest.poll();`);
  await until(() => js('workspaceTest.pendingCount("changes:") === 1'), 'empty changes background refresh');
  assert.equal(await js('workspaceTest.pendingCount("tree:")'), 0, 'the hidden file tree must not poll');
  assert.equal(await js('document.querySelector(".workspace-explorer-body").textContent.includes("Loading")'), false, 'empty states must remain visible during background reads');
  assert.equal(await js('document.querySelector(".workspace-empty-tree-actions") === emptyTree && emptyChanges.isConnected && gitHint.isConnected'), true, 'empty states and Git hint must retain their DOM');
  assert.equal(await js('emptyMutations.length'), 0, 'empty workspace must not flash while polling');
  await js('workspaceTest.release("tree:"); workspaceTest.release("changes:");');
  await until(refreshDone, 'empty workspace refresh completes');
  assert.equal(await js('emptyMutations.length'), 0, 'unchanged empty responses must not rebuild content');
  await js('emptyObserver.disconnect();');
  console.log('PASS: background refresh preserves content, empty states, folder layout and scroll; only manual refresh animates.');
  const beforeUnmount = await js('workspaceTest.requests.length');
  await js('workspaceTest.refresh(); workspaceTest.unmount();');
  await delay(100);
  assert.equal(await js('workspaceTest.requests.length'), beforeUnmount, 'queued refresh must stop after unmount');
  assert.equal(await js('workspaceTest.pollCount()'), 0, 'polling must stop after unmount');
  assert.equal(exceptions.length, 0, JSON.stringify(exceptions));
  console.log('PASS: workspace changes cancel obsolete reads, reset tabs and expansion, and disposed explorers ignore queued refresh.');
  }

  if (!terminalsOnly) {
  await call('Page.navigate', { url: base + '/__workspace?services=1' });
  await until(() => js('!!window.workspaceTest && document.querySelectorAll(".workspace-tree-row").length > 0 && workspaceTest.serviceRequests.length >= 2'), 'service discovery fixture');
  await delay(400);
  assert.equal(await js('document.querySelectorAll(".workspace-primary-tabs .workspace-tab").length'), 1, 'an idle workspace starts with Files only');
  assert.equal(await js('workspaceTest.serviceRequests.every(request => request.method === "GET")'), true, 'service discovery must never start a service');
  await js(`${row('file-0.txt')}.click(); workspaceTest.setBrowser('first'); workspaceTest.setComputer(true); workspaceTest.setChanges(true); workspaceTest.refresh();`);
  await until(() => js('document.querySelectorAll(".workspace-primary-tabs .workspace-tab").length === 4'), 'service tabs added in the background');
  assert.equal(await js(`${tab('Files Explorer')}.getAttribute('aria-selected')`), 'true');
  assert.equal(await js(`${tab('file-0.txt')}.getAttribute('aria-selected')`), 'true');
  assert.equal(await js('!!document.querySelector(".workspace-browser-panel, .workspace-desktop-panel")'), false, 'background tabs do not mount viewers');
  for (const title of ['Browser', 'Desktop', 'Git']) await js(`${tab(title)}.querySelector('.workspace-tab-close').click()`);
  await js(`workspaceTest.setBrowser('first'); workspaceTest.setComputer(true); workspaceTest.refresh();`);
  await delay(500);
  assert.equal(await js('document.querySelectorAll(".workspace-primary-tabs .workspace-tab").length'), 1, 'dismissed tabs stay closed for the same episode');
  await js(`workspaceTest.setBrowser('second'); workspaceTest.setComputer(false); workspaceTest.setChanges(false); workspaceTest.refresh();`);
  await delay(500);
  await js('workspaceTest.setComputer(true); workspaceTest.setChanges(true); workspaceTest.refresh();');
  await until(() => js('document.querySelectorAll(".workspace-primary-tabs .workspace-tab").length === 4'), 'new service episodes reopen tabs');
  await js('workspaceTest.setBrowser(null); workspaceTest.setComputer(false);');
  await delay(500);
  assert.equal(await js('document.querySelectorAll(".workspace-primary-tabs .workspace-tab").length'), 4, 'tabs survive service shutdown');
  await js(`${tab('Browser')}.click();`);
  await until(() => js('!!document.querySelector(".browser-panel")'), 'browser panel lazily mounted');
  await delay(400);
  const hiddenContentReads = await js('workspaceTest.requests.filter(request => ["tree", "file", "diff"].includes(request.kind)).length');
  await js('workspaceTest.setRunning(true); workspaceTest.advanceTime(120000); workspaceTest.poll(); workspaceTest.toolResult();');
  await delay(500);
  assert.equal(await js('workspaceTest.requests.filter(request => ["tree", "file", "diff"].includes(request.kind)).length'), hiddenContentReads,
    'Browser polling and file events must not load hidden trees, files or diffs');
  await js('workspaceTest.setVisible(false); workspaceTest.setBrowser(null, true);');
  await until(() => js('workspaceTest.isVisible() && document.querySelector(".browser-handoff")'), 'handoff reopens a collapsed workspace');
  await js('workspaceTest.unmount();');
  await delay(100);
  assert.equal(await js('workspaceTest.pollCount()'), 0);
  assert.equal(exceptions.length, 0, JSON.stringify(exceptions));
  console.log('PASS: idle Files default, background service tabs, manual dismissals, new episodes, inactive polling, lazy viewers and collapsed-workspace handoffs.');
  }

  if (!servicesOnly) {
    await call('Page.navigate', { url: base + '/__workspace?terminals=1' });
    await until(() => js('window.workspaceTest?.terminalRequests.length >= 1'), 'terminal discovery');
    const terminalPanel = 'document.querySelector(".workspace-terminal-panel")';
    const output = 'document.querySelector(".xterm-rows")?.textContent';
    const button = label => `Array.from(${terminalPanel}.querySelectorAll("button")).find(button => button.textContent.trim() === ${JSON.stringify(label)})`;
    const sessionTab = name => `Array.from(${terminalPanel}.querySelectorAll('.workspace-terminal-tab-select')).find(button => button.textContent.trim() === ${JSON.stringify(name)})`;
    const closeSession = name => `${sessionTab(name)}.parentElement.querySelector('.workspace-terminal-tab-close')`;
    const newTerminal = `${terminalPanel}.querySelector('button[aria-label="New terminal"]')`;
    const openTerminal = `document.querySelector('button[aria-label="New tab"]').click();
      Array.from(document.querySelectorAll('[role="menuitem"]')).find(item => item.textContent.includes('Terminal')).click();`;
    assert.equal(await js('workspaceTest.terminalRequests[0].query.includes("runtime_generation=7")'), true);
    const command = 'echo first\necho second';
    await js(`workspaceTest.setRunning(true); workspaceTest.addAgentTerminal("agent-one", true, ${JSON.stringify(command)});`);
    await until(() => js(`!!(${tab('Terminal')})`), 'running agent terminal is discovered');
    assert.equal(await js(`${tab('Files Explorer')}.getAttribute('aria-selected')`), 'true');
    assert.equal(await js(`Boolean(${terminalPanel})`), false, 'background terminal viewer stays unloaded');

    await js(`${tab('Terminal')}.click()`);
    await until(() => js(`${output}?.includes("Agent command") && document.querySelector('input[aria-label="Standard input"]')`), 'pipe output and input');
    assert.equal(await js('document.querySelector(".workspace-terminal-command figcaption").textContent'), 'Command');
    assert.equal(await js('document.querySelector(".workspace-terminal-command code").textContent'), command);
    await js(`const stdin = document.querySelector('input[aria-label="Standard input"]');
      stdin.value = 'yes'; stdin.dispatchEvent(new Event('input', { bubbles: true }));
      ${button('Send')}.click();`);
    assert.deepEqual(await js('workspaceTest.terminalInputs[0]'), { id: 'agent-one', data: 'yes\n' });

    await js('workspaceTest.addAgentTerminal("protected", false);');
    await until(() => js(`Boolean(${sessionTab('Protected agent command')})`), 'read-only agent session is listed');
    await js(`${sessionTab('Protected agent command')}.click()`);
    await until(() => js(`${output}?.includes("Protected agent command")`), 'read-only replay');
    assert.equal(await js('document.querySelector(".workspace-terminal-command code").textContent'), 'echo ready');
    assert.equal(await js('!!document.querySelector(\'input[aria-label="Standard input"]\')'), false);
    await js(`${closeSession('Protected agent command')}.click()`);
    await until(() => js(`!${sessionTab('Protected agent command')} && ${output}?.includes("Agent command")`), 'closing a read-only tab detaches its viewer');

    assert.equal(await js(`${newTerminal}.previousElementSibling.matches('.workspace-terminal-sessions')`), true);
    assert.equal(await js(`${newTerminal}.textContent.trim()`), '');
    assert.equal(await js(`getComputedStyle(${newTerminal}).borderTopWidth`), '0px');
    assert.equal(await js(`getComputedStyle(${newTerminal}).borderRadius`), '0px');
    await js(`${newTerminal}.click()`);
    await until(() => js(`${output}?.includes("User shell") && workspaceTest.terminalInputs.some(input => input.id === "user-1" && input.data.includes('resize'))`), 'PTY output and resize');
    assert.equal(await js('Boolean(document.querySelector(".workspace-terminal-command"))'), false);
    assert.equal(await js(`${sessionTab('User shell')}.firstElementChild.tagName`), 'svg');
    assert.equal(await js(`Boolean(${button('Stop terminal')})`), false);
    assert.equal(await js('workspaceTest.terminalInputs.some(input => input.id === "user-1" && input.data.startsWith("\\x1b"))'), false, 'replayed query must not send input');
    await js('document.querySelector(".xterm-helper-textarea").focus()');
    await call('Input.dispatchKeyEvent', { type: 'keyDown', key: 'c', code: 'KeyC', windowsVirtualKeyCode: 67, modifiers: 2 });
    await until(() => js('workspaceTest.terminalInputs.some(input => input.id === "user-1" && input.data === "\\x03")'), 'PTY sends Ctrl+C');
    await js('workspaceTest.disconnectTerminals()');
    await until(() => js(`${output}?.includes("User shell") && workspaceTest.terminalSocketCount() === 1
      && workspaceTest.terminalRequests.filter(request => request.path.endsWith("/user-1/ticket")).length === 2`), 'PTY reconnects and replays without creating a shell');
    await js(`${tab('Terminal')}.querySelector('.workspace-tab-close').click()`);
    assert.equal(await js('workspaceTest.terminalSocketCount()'), 0, 'closing the tab detaches the viewer');
    assert.equal(await js('workspaceTest.terminalRequests.some(request => request.path.endsWith("/stop"))'), false);
    await js(openTerminal);
    await until(() => js(`Boolean(${sessionTab('User shell')})`), 'detached shell can be listed');
    assert.equal(await js(`Boolean(${sessionTab('Protected agent command')})`), false);
    if (await js('matchMedia("(hover: hover)").matches')) {
      assert.equal(await js(`getComputedStyle(${closeSession('User shell')}).opacity`), '0');
      const point = await js(`(() => {
        const rect = ${sessionTab('User shell')}.getBoundingClientRect();
        return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 };
      })()`);
      await call('Input.dispatchMouseEvent', { type: 'mouseMoved', ...point });
      await until(() => js(`getComputedStyle(${closeSession('User shell')}).opacity === '1'`), 'hover reveals close button');
    }
    await js(`${closeSession('User shell')}.click()`);
    await until(() => js(`workspaceTest.terminalRequests.some(request => request.path.endsWith("/user-1/stop"))
      && !${sessionTab('User shell')}`), 'closing the shell tab stops the process and removes the tab');

    await js('workspaceTest.setBackend("modal");');
    await js(openTerminal);
    await until(() => js(`${terminalPanel}.textContent.includes("unavailable for this workspace backend")`), 'unsupported backend state');
    assert.equal(await js(`${newTerminal}.disabled`), true);
    assert.equal(await js('workspaceTest.terminalSocketCount()'), 0, 'workspace scope change detaches the old viewer');
    assert.equal(exceptions.length, 0, JSON.stringify(exceptions));
    console.log('PASS: terminal discovery, shared pipe input, read-only agent output, PTY resize and keyboard, reconnect, detach, session close, and unsupported backends.');
  }
} finally {
  if (call && ws?.readyState === WebSocket.OPEN) await Promise.race([call('Browser.close'), delay(2000)]).catch(() => {});
  ws?.close();
  browser.kill();
  await server.close();
  const resolvedProfile = path.resolve(profile);
  assert.equal(path.dirname(resolvedProfile), path.resolve(os.tmpdir()));
  assert.ok(path.basename(resolvedProfile).startsWith('k41-workspace-'));
  fs.rmSync(resolvedProfile, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
}
