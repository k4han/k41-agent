import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import * as solid from 'solid-js/dist/solid.js';
import ts from 'typescript';

const source = readFileSync(new URL('../src/lib/skillSuggestions.ts', import.meta.url), 'utf8');
const exports = {};
runInNewContext(ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText, { exports });
const { getSkillQuery, filterSkillOptions, insertSkillSuggestion, insertWorkspaceCommandSuggestion } = exports;

test('slash suggestions accept skill searches and lifecycle commands', () => {
  for (const [prompt, action, search] of [
    ['/', 'load', ''], ['/demo', 'load', 'demo'], ['/skill', 'load', ''],
    ['/skill DEM', 'load', 'dem'], ['/skill refresh ', 'refresh', ''],
    ['/skill unload demo', 'unload', 'demo'],
    ['/skill load ', 'load', ''], ['/skill load de', 'load', 'de'],
    ['/SKILL demo', 'load', 'demo'], ['/SKILL LOAD de', 'load', 'de'],
    ['/Skill ReFresh de', 'refresh', 'de'], ['/SKILL UNLOAD de', 'unload', 'de'],
  ]) {
    const query = getSkillQuery(prompt, prompt.length);
    assert.ok(query, prompt);
    assert.equal(query.action, action);
    assert.equal(query.search, search);
  }
});

test('ordinary text, paths, selections and task lines do not open suggestions', () => {
  for (const prompt of ['https://example.com', 'Please use /demo', '/usr/local', '/skill demo task', 'Task\n/', '\n/']) {
    assert.equal(getSkillQuery(prompt, prompt.length), null, prompt);
  }
  assert.equal(getSkillQuery('/demo', 1, 3), null);
  assert.equal(getSkillQuery('', 5), null);
});

test('multiple leading skill commands can be completed without changing the task', () => {
  const prompt = '/skill first\n/skill refresh de\nKeep the task';
  const caret = prompt.indexOf('\nKeep');
  const query = getSkillQuery(prompt, caret);
  const result = insertSkillSuggestion(prompt, query, 'demo');
  assert.equal(result.prompt, '/skill first\n/skill refresh demo \nKeep the task');
  assert.equal(result.caret, result.prompt.indexOf('\nKeep'));
});

test('uppercase leading commands allow subsequent skill suggestions', () => {
  const prompt = '/SKILL LOAD first\n/Skill Unload de';
  const query = getSkillQuery(prompt, prompt.length);
  assert.equal(query.action, 'unload');
  assert.equal(query.search, 'de');
  assert.equal(insertSkillSuggestion(prompt, query, 'demo').prompt, '/SKILL LOAD first\n/skill unload demo ');
});

test('completion replaces the whole token at the caret and preserves surrounding text', () => {
  const prompt = '/skill demo-existing Keep this task';
  const query = getSkillQuery(prompt, '/skill de'.length);
  const result = insertSkillSuggestion(prompt, query, 'demo');
  assert.equal(result.prompt, '/skill demo Keep this task');
  assert.equal(result.caret, '/skill demo '.length);
});

test('workspace commands complete the first slash token and retain arguments', () => {
  const prompt = '/speckit.pl "two words"\nnext line';
  const query = getSkillQuery(prompt, '/speckit.pl'.length);
  assert.equal(query.workspaceCommands, true);
  const result = insertWorkspaceCommandSuggestion(prompt, query, 'speckit.plan');
  assert.equal(result.prompt, '/speckit.plan "two words"\nnext line');
  assert.equal(result.caret, '/speckit.plan '.length);
  assert.equal(getSkillQuery('/skill refresh ', 15).workspaceCommands, false);
  assert.equal(getSkillQuery('/skill first\n/', 14).workspaceCommands, false);
});

test('suggestions filter unavailable packages and prioritize name matches over descriptions', () => {
  const option = (name, extra = {}) => ({ id: name, name, description: '', enabled: true, shadowed: false, ...extra });
  const options = [
    option('alpha', { description: 'Demo resources' }), option('demo'),
    option('demo-disabled', { enabled: false }), option('demo-shadowed', { shadowed: true }),
    option('demo-invalid', { diagnostics: [{ severity: 'error' }] }),
    option('demo-warning', { diagnostics: [{ severity: 'warning' }] }),
  ];
  assert.equal(Array.from(filterSkillOptions(options, getSkillQuery('/DEM', 4)), item => item.name).join(','), 'demo,demo-warning,alpha');
});

test('an already focused input opens suggestions and late workspace responses are ignored', async (t) => {
  const requests = [];
  const input = { selectionStart: 1, selectionEnd: 1 };
  const hook = {};
  const hookSource = readFileSync(new URL('../src/lib/useSkillSuggestions.ts', import.meta.url), 'utf8');
  runInNewContext(ts.transpileModule(hookSource, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, {
    exports: hook, AbortController, URLSearchParams,
    document: { activeElement: input, getElementById: () => null },
    require: (name) => {
      if (name === 'solid-js') return solid;
      if (name === '@/lib/skillSuggestions') return exports;
      assert.equal(name, '@/lib/api');
      return { apiFetch: (url, init) => new Promise(resolve => requests.push({ url, init, resolve })) };
    },
  });
  let suggestions;
  let setWorkspace;
  solid.createRoot(dispose => {
    t.after(dispose);
    const [workspace, updateWorkspace] = solid.createSignal({ backend: 'local', locator: 'D:/old', metadata: {} });
    setWorkspace = updateWorkspace;
    suggestions = hook.useSkillSuggestions({
      prompt: '/', get workspace() { return workspace(); },
      currentThreadId: '', inputDisabled: false, onPromptChange: () => {},
    }, () => input);
  });
  suggestions.syncSelection(true);
  assert.equal(suggestions.open(), true);
  assert.equal(requests.length, 2);
  const previousRequests = requests.slice();
  setWorkspace({ backend: 'local', locator: 'D:/other', metadata: {} });
  assert.equal(suggestions.open(), false);
  assert.ok(previousRequests.every(request => request.init.signal.aborted));
  suggestions.syncSelection(true);
  const currentRequest = requests.slice(2).find(request => request.url.includes('/skill-packages'));
  const commandRequest = requests.slice(2).find(request => request.url.includes('/workspace/commands'));
  const params = new URL(currentRequest.url, 'http://localhost').searchParams;
  assert.equal(params.get('effective'), 'true');
  assert.equal(JSON.parse(params.get('workspace')).locator, 'D:/other');
  assert.equal(JSON.parse(new URL(commandRequest.url, 'http://localhost').searchParams.get('workspace')).locator, 'D:/other');
  const option = name => ({ id: name, name, description: '', enabled: true, shadowed: false });
  currentRequest.resolve({ packages: [option('current')] });
  commandRequest.resolve({ commands: [{ name: 'outline', description: 'Outline a change' }] });
  await new Promise(resolve => setImmediate(resolve));
  for (const request of previousRequests) {
    request.resolve({ packages: [option('stale')], commands: [{ name: 'stale', description: '' }] });
  }
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(Array.from(suggestions.matches(), item => `${item.kind}:${item.name}`).join(','), 'skill:current,command:outline');
  assert.equal(suggestions.loading(), false);
});
