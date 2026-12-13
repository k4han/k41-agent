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
    name: 'solid-controls-test-page',
    configureServer(vite) {
      vite.middlewares.use((req, res, next) => {
        if (req.url === '/example.txt') {
          res.setHeader('Content-Type', 'text/plain');
          res.end('Example download');
          return;
        }
        if (req.url !== '/__solid-controls') return next();
        res.setHeader('Content-Type', 'text/html');
        res.end('<!doctype html><html><body><div id="root"></div><script type="module" src="/tests/fixtures/solid-controls.tsx"></script></body></html>');
      });
    },
  }],
  server: { host: '127.0.0.1', port: 0, open: false },
});
await server.listen();
const base = `http://127.0.0.1:${server.httpServer.address().port}`;
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'k41-solid-controls-'));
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
  await call('Page.navigate', { url: base + '/__solid-controls' });
  await until(() => js('!!window.solidControls && !!document.querySelector(".form-select-trigger")'), 'control fixtures');
  const applyButton = 'document.querySelector(\'button[aria-label="Apply"]\')';
  const formButton = 'document.querySelector(".btn[data-full-width-on-mobile]")';
  const appearance = element => js(`{
    const button = ${element};
    const { variant, size, iconSize, state } = button.dataset;
    [variant, size, iconSize, state, button.disabled, button.getAttribute("aria-busy"), getComputedStyle(button.querySelector("svg")).width]
  }`);
  assert.deepEqual(await appearance(applyButton), ['warning', 'sm', '18', 'idle', false, null, '18px']);
  assert.equal(await js(`getComputedStyle(${applyButton}).marginLeft`), '3px');
  const styledLink = 'document.getElementById("styled-link")';
  const linkAppearance = () => js(`{
    const link = ${styledLink};
    [link.tagName, link.dataset.variant, link.dataset.size, link.dataset.state,
      link.getAttribute("href"), link.getAttribute("aria-disabled"), link.getAttribute("aria-busy"), link.tabIndex]
  }`);
  const badge = 'document.querySelector(".test-status")';
  assert.deepEqual(await linkAppearance(), ['A', 'primary', 'sm', 'idle', '/__solid-controls?from=button', null, null, 0]);
  assert.deepEqual(await js(`[${badge}.dataset.state, ${badge}.dataset.variant, ${badge}.textContent]`), ['completed', 'success', 'completed']);
  assert.deepEqual(await js(`{
    const download = document.getElementById("download-link");
    [download.download, download.target, download.rel]
  }`), ['example.txt', '_blank', 'noopener noreferrer']);
  await call('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: profile });
  await js('document.getElementById("download-link").click()');
  const downloadFile = path.join(profile, 'example.txt');
  await until(() => fs.existsSync(downloadFile) && fs.readFileSync(downloadFile, 'utf8') === 'Example download', 'file download');
  await js('solidControls.setLoading(true)');
  assert.deepEqual(await appearance(applyButton), ['secondary', 'lg', '24', 'loading', true, 'true', '24px']);
  assert.deepEqual(await appearance(formButton), ['secondary', 'sm', '18', 'loading', true, 'true', '18px']);
  assert.deepEqual(await linkAppearance(), ['A', 'primary', 'sm', 'loading', null, 'true', 'true', -1]);
  assert.equal(await js(`${styledLink}.textContent`), 'Opening');
  assert.deepEqual(await js(`[${badge}.dataset.state, ${badge}.dataset.variant, ${badge}.firstElementChild.getAttribute("aria-hidden")]`), ['running', 'info', 'true']);
  await js(`${styledLink}.click(); solidControls.setLinkDisabled(true); solidControls.setLoading(false)`);
  assert.deepEqual(await linkAppearance(), ['A', 'primary', 'sm', 'disabled', null, 'true', null, -1]);
  await js(`${styledLink}.click()`);
  assert.equal(await js('solidControls.linkClicks()'), 0);
  assert.equal(await js('location.search'), '');
  await js(`solidControls.setLinkDisabled(false); ${styledLink}.click()`);
  await until(() => js('location.search === "?from=button"'), 'client-side link navigation');
  assert.equal(await js('solidControls.linkClicks()'), 1);
  await js('solidControls.setLoading(false); solidControls.setConfirmOpen(true)');
  const confirm = 'document.querySelector("[role=dialog][data-state=open][data-variant=danger][data-size=sm]")';
  await until(() => js(`!!${confirm}`), 'confirmation appearance');
  assert.equal(await js(`getComputedStyle(${confirm}.querySelector(".dialog-header-icon svg")).width`), '21px');
  await js(`${confirm}.querySelector("button[data-variant=danger]").click()`);
  assert.equal(await js(`${confirm}.querySelector("button[data-variant=danger][data-state=loading]").disabled`), true);
  await js('solidControls.setConfirmOpen(false); solidControls.setLoading(false)');

  const keyDown = (target, key, shiftKey = false) => js(`${target}.dispatchEvent(new KeyboardEvent("keydown", {
    key: ${JSON.stringify(key)}, shiftKey: ${shiftKey}, bubbles: true, cancelable: true,
  }))`);
  const showDialog = (id) => js(`{ const button = document.getElementById(${JSON.stringify(id)}); button.focus(); button.click(); }`);
  await showDialog("open-parent");
  await showDialog("open-typed");
  await until(() => js('document.querySelectorAll("[role=dialog]").length === 2'), 'nested confirmation');
  const nestedClose = 'document.querySelector(".dialog[data-variant=danger] .dialog-close-btn")';
  const nestedCancel = 'document.querySelector(".dialog[data-variant=danger] .dialog-footer button")';
  await until(() => js(`document.activeElement === ${nestedClose}`), 'initial focus in the nested dialog');
  await keyDown("document.activeElement", "Tab", true);
  assert.equal(await js(`document.activeElement === ${nestedCancel}`), true, 'Shift+Tab wraps within the nested dialog');
  await keyDown("document.activeElement", "Tab");
  assert.equal(await js(`document.activeElement === ${nestedClose}`), true, 'Tab wraps within the nested dialog');
  await keyDown("document.activeElement", "Escape");
  assert.equal(await js('document.querySelectorAll("[role=dialog]").length'), 1);
  assert.equal(await js("document.activeElement.id"), "open-typed");
  await showDialog("open-typed");
  const typed = 'document.querySelector("input[aria-label=Confirmation]")';
  await keyDown(typed, "Enter");
  assert.equal(await js("solidControls.confirmed()"), 0);
  await js(`{ const input = ${typed}; input.value = "research"; input.dispatchEvent(new Event("input", { bubbles: true })); }`);
  await keyDown(typed, "Enter");
  assert.equal(await js("solidControls.confirmed()"), 1);
  await keyDown("document.activeElement", "Escape");
  assert.equal(await js("document.activeElement.id"), "open-parent");

  const formInput = 'document.querySelector("#test-validation[data-size=sm]")';
  assert.equal(await js(`${formInput}.dataset.state`), 'idle');
  await js(`${formInput}.dispatchEvent(new FocusEvent("blur"))`);
  assert.deepEqual(await js(`[${formInput}.dataset.state, ${formInput}.getAttribute("aria-invalid")]`), ['error', 'true']);
  await js(`${formInput}.value = "Valid"; ${formInput}.dispatchEvent(new Event("input", { bubbles: true }))`);
  assert.deepEqual(await js(`[${formInput}.dataset.state, ${formInput}.getAttribute("aria-invalid")]`), ['valid', 'false']);

  const copy = `document.querySelector('.copy-button[data-variant=ghost][data-size=sm][data-icon-size="18"]')`;
  await js(`Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: text => new Promise(resolve => { window.copiedText = text; window.finishCopy = resolve; }) }
  }); ${copy}.click()`);
  assert.equal(await js(`${copy}.dataset.state`), 'copying');
  assert.equal(await js(`${copy}.disabled`), true);
  await js('window.finishCopy()');
  await until(() => js(`${copy}.dataset.state === "copied"`), 'clipboard success');
  assert.equal(await js('window.copiedText'), 'Example');
  await until(() => js(`${copy}.dataset.state === "idle"`), 'clipboard state reset');

  const select = `document.querySelector('.select-control[data-size=lg][data-icon-size="18"]')`;
  assert.equal(await js(`getComputedStyle(${select}).minHeight`), '42px');
  await js(`${select}.querySelector("button").click()`);
  await until(() => js(`!!document.querySelector(".select-control-menu[data-state=open] [role=option][data-state=selected]")`), 'selected option');
  assert.equal(await js(`${select}.dataset.state`), 'open');
  await js(`${select}.querySelector("button").click()`);
  assert.equal(await js(`${select}.dataset.state`), 'closed');
  await keyDown(`${select}.querySelector("button")`, "ArrowDown");
  await until(() => js('document.activeElement.dataset.value === "a"'), 'first enabled select option');
  await keyDown("document.activeElement", "End");
  assert.equal(await js("document.activeElement.dataset.value"), "b");
  await keyDown("document.activeElement", "ArrowDown");
  assert.equal(await js("document.activeElement.dataset.value"), "a");
  await keyDown("document.activeElement", "Escape");
  assert.equal(await js(`document.activeElement === ${select}.querySelector("button")`), true);

  const multiSelect = `document.querySelector('.form-select[data-variant=multiple][data-size=sm][data-icon-size="16"]')`;
  assert.equal(await js(`${multiSelect}.dataset.state`), 'closed');
  await js('document.querySelector(".form-select-trigger").click()');
  await until(() => js('document.querySelectorAll("[role=option]").length === 3'), 'multi-select options');
  assert.equal(await js(`${multiSelect}.dataset.state`), 'open');
  await js('window.originalOptions = Array.from(document.querySelectorAll("[role=option]")); originalOptions[0].click()');
  assert.deepEqual(await js('solidControls.values()'), ['a']);
  assert.deepEqual(await js('originalOptions.map(option => [option.dataset.state, option.getAttribute("aria-selected"), option.disabled])'), [
    ['selected', 'true', false], ['disabled', 'false', true], ['disabled', 'false', true],
  ]);
  assert.equal(await js('originalOptions.every((option, index) => document.querySelectorAll("[role=option]")[index] === option)'), true);
  await js('originalOptions[0].click()');
  assert.deepEqual(await js('solidControls.values()'), []);
  await js('solidControls.setValues(["b"])');
  assert.equal(await js('originalOptions[1].getAttribute("aria-selected")'), 'true');
  await js('solidControls.setLimit(2); originalOptions[0].click()');
  assert.deepEqual(await js('solidControls.values()'), ['b', 'a']);
  assert.equal(await js('document.querySelectorAll(".form-select-tag").length'), 2);
  await js(`document.querySelector('button[aria-label="Remove Beta"]').click()`);
  assert.deepEqual(await js('solidControls.values()'), ['a']);
  assert.equal(await js('originalOptions[1].disabled'), false);
  assert.equal(await js('originalOptions[2].disabled'), true);
  await js('document.querySelector(".form-select-trigger").click()');
  assert.equal(await js(`${multiSelect}.dataset.state`), 'closed');
  console.log('PASS: control variants, sizes, icon sizes, and states update in the DOM and CSS.');
  console.log('PASS: multi-select updates in place, allows deselection at its limit, and reacts to external changes.');

  await js('solidControls.openMcp()');
  await until(() => js('!!document.querySelector("input[placeholder=TOKEN_A]")'), 'first MCP target');
  await js('{ window.dialogBody = document.querySelector(".dialog-body"); const input = document.querySelector("input[placeholder=TOKEN_A]"); input.value = "old-secret"; input.dispatchEvent(new Event("input", { bubbles: true })); }');
  const targetSelect = 'document.querySelector(\'button[aria-label="Install target"]\')';
  await js(`${targetSelect}.click()`);
  await js(`document.querySelector('[role="option"][data-value="second"]').click()`);
  await until(() => js('!!document.querySelector("input[placeholder=TOKEN_B]")'), 'second MCP target');
  assert.equal(await js('!!document.querySelector("input[placeholder=TOKEN_A]")'), false);
  assert.equal(await js('document.querySelector(".dialog-body").textContent.includes("second-command")'), true);
  assert.equal(await js('document.querySelector("input[placeholder=TOKEN_B]").value'), '');
  assert.equal(await js('dialogBody === document.querySelector(".dialog-body")'), true);
  await js('{ const input = document.querySelector("input[placeholder=TOKEN_B]"); input.value = "new-secret"; input.dispatchEvent(new Event("input", { bubbles: true })); Array.from(document.querySelectorAll(".dialog-footer button")).find(button => button.textContent.trim() === "Install").click(); }');
  await until(() => js('solidControls.submissions.length === 1'), 'second MCP submission');
  assert.deepEqual(await js('({ target: solidControls.submissions[0].target_id, inputs: solidControls.submissions[0].input_values })'), {
    target: 'second', inputs: { TOKEN_B: 'new-secret' },
  });

  await js('solidControls.replaceServer()');
  await until(() => js('!!document.querySelector("input[placeholder=TOKEN_C]")'), 'replacement MCP server');
  assert.equal(await js('document.querySelector(".dialog-body").textContent.includes("Replacement description")'), true);
  assert.equal(await js('document.querySelector(".dialog-body").textContent.includes("replacement-command")'), true);
  assert.equal(await js(`${targetSelect}.dataset.value`), 'replacement');
  await js('Array.from(document.querySelectorAll(".dialog-footer button")).find(button => button.textContent.trim() === "Cancel").click(); solidControls.openMcp();');
  await until(() => js('!!document.querySelector("input[placeholder=TOKEN_C]")'), 'reopened MCP dialog');
  assert.equal(await js('document.querySelector("input[placeholder=TOKEN_C]").value'), '');
  assert.equal(exceptions.length, 0, JSON.stringify(exceptions));
  console.log('PASS: MCP target and server changes update the form and submit only the current target inputs.');
} finally {
  if (call && ws?.readyState === WebSocket.OPEN) await Promise.race([call('Browser.close'), delay(2000)]).catch(() => {});
  ws?.close();
  browser.kill();
  await server.close();
  const resolvedProfile = path.resolve(profile);
  assert.equal(path.dirname(resolvedProfile), path.resolve(os.tmpdir()));
  assert.ok(path.basename(resolvedProfile).startsWith('k41-solid-controls-'));
  fs.rmSync(resolvedProfile, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
}
