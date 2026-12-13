import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { compileFunction, runInNewContext } from 'node:vm';
import test from 'node:test';
import * as solid from 'solid-js';
import * as store from 'solid-js/store';
import ts from 'typescript';

function loadModule(path, dependencies = {}, globals = {}) {
  const source = readFileSync(new URL(path, import.meta.url), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const exports = {};
  const context = {
    exports, console, structuredClone, JSON, Error, ...globals,
    require: name => {
      if (name === 'solid-js') return solid;
      if (name === 'solid-js/store') return store;
      if (name === './storage') return loadModule('../src/lib/storage.ts');
      if (name === '@/lib/useVisiblePolling') return loadModule('../src/lib/useVisiblePolling.ts', dependencies, globals);
      if (name === '@/lib/useRefreshable') return loadModule('../src/lib/useRefreshable.ts', dependencies, globals);
      if (name === '@/lib/toolCallStatus') return toolCallStatus;
      if (name === '@/lib/transcriptActivity') return transcriptActivity;
      assert.ok(name in dependencies, `Unexpected dependency: ${name}`);
      return dependencies[name];
    },
  };
  // Keep plain object prototypes in Solid's realm while isolating module bindings.
  compileFunction(outputText, Object.keys(context))(...Object.values(context));
  return exports;
}

const toolCallStatus = loadModule('../src/lib/toolCallStatus.ts');
const transcriptActivity = loadModule('../src/lib/transcriptActivity.ts', {
  '@/lib/htmlPreview': { HTML_PREVIEW_TOOL_NAME: 'html_preview' },
});

function mount(t, callback) {
  let dispose;
  const value = solid.createRoot(cleanup => {
    dispose = cleanup;
    return callback();
  });
  t.after(() => dispose());
  return { value, dispose };
}

const tick = () => new Promise(resolve => setImmediate(resolve));

test('a failed queued draft uses the latest run or can start fresh after a server reset', async t => {
  const { API_PATHS } = loadModule('../src/lib/endpoints.ts');
  for (const lastRunId of [null, 'replacement-run']) {
    const threadId = lastRunId || 'restarted-thread';
    const previous = { thread_id: threadId, run_id: 'old-run', last_run_id: 'old-run', revision: 3,
      status: 'running', can_insert: true, messages: [] };
    const idle = { ...previous, run_id: null, last_run_id: lastRunId, revision: lastRunId ? 6 : 0,
      status: 'idle', can_insert: false };
    const uploads = [];
    const recovered = [];
    const { useChatMessageQueue } = loadModule('../src/lib/useChatMessageQueue.ts', {
      '@/lib/endpoints': { API_PATHS },
      '@/lib/api': {
        apiFetch: async () => idle,
        postJson: async (_url, body) => {
          uploads.push({ runId: body.run_id, permissionMode: body.permission_mode });
          if (body.run_id === previous.run_id) throw new Error('The active chat run changed.');
          return { ...idle, revision: idle.revision + 1, run_id: 'follow-up-run', last_run_id: 'follow-up-run', status: 'running',
            messages: [{ id: body.id, text: body.text, attachments: [], revision: 0, sending: false, priority: false }] };
        },
      },
    });
    const { value: queue } = mount(t, () => useChatMessageQueue({
      scope: () => threadId,
      onError: () => {},
      onSendDraft: draft => recovered.push(draft.text),
    }));
    queue.applySnapshot(previous);
    queue.enqueue('Follow-up', []);
    await tick();
    const draft = queue.messages()[0];
    assert.ok(draft.error);
    await queue.sendNow(draft, 'ask');
    if (lastRunId) {
      assert.deepEqual(uploads, [
        { runId: 'old-run', permissionMode: undefined }, { runId: lastRunId, permissionMode: 'ask' },
      ]);
      assert.equal(queue.state().run_id, 'follow-up-run');
      assert.equal(queue.messages()[0].text, 'Follow-up');
    } else {
      assert.deepEqual(uploads, [{ runId: 'old-run', permissionMode: undefined }]);
      assert.deepEqual(recovered, ['Follow-up']);
    }
  }
});

test('ACP options ignore late probes and separate card and workspace choices', async t => {
  const acp = loadModule('../src/lib/acp.ts');
  const { API_PATHS } = loadModule('../src/lib/endpoints.ts');
  const pending = [];
  const saved = new Map();
  const { useAcpSessionOptions } = loadModule('../src/lib/useAcpSessionOptions.ts', {
    '@/lib/acp': { ...acp, readAcpOptionChoices: key => saved.get(key) || {}, writeAcpOptionChoices: (key, value) => saved.set(key, value) },
    '@/lib/api': { apiFetch: url => new Promise(resolve => pending.push({ url, resolve })) },
    '@/lib/endpoints': { API_PATHS },
  });
  const option = (value) => ({ id: 'model', name: 'Model', category: 'model', current_value: value,
    options: [{ value, name: value }, { value: 'chosen', name: 'Chosen' }] });
  const view = mount(t, () => {
    const [card, setCard] = solid.createSignal({ name: 'card', graph_type: 'acp_agent', acp: { agent: 'antigravity-cli', agent_name: 'one', config_options: {} } });
    const [cwd, setCwd] = solid.createSignal('/workspace');
    return { hook: useAcpSessionOptions(card, cwd), card, setCard, setCwd };
  }).value;
  await tick();
  assert.equal(pending.length, 1);
  assert.equal(new URL(pending[0].url, 'http://localhost').searchParams.has('agent_name'), false);
  view.setCwd('/second');
  await tick();
  pending[1].resolve({ auth: { config_options: [option('second')] } });
  await tick();
  pending[0].resolve({ auth: { config_options: [option('first')] } });
  await tick();
  assert.equal(view.hook.options()[0].current_value, 'second');
  view.hook.setValue('model', 'chosen');
  assert.equal(view.hook.requestOptions().model, 'chosen');
  view.setCard({ ...view.card(), name: 'other-card' });
  await tick();
  assert.equal(view.hook.requestOptions().model, 'second');
  view.setCard({ ...view.card(), name: 'card' });
  await tick();
  assert.equal(view.hook.requestOptions().model, 'chosen');
  view.setCwd('/other');
  await tick();
  assert.equal(view.hook.options().length, 0);
  assert.equal(view.hook.requestOptions(), undefined);
  assert.equal(new URL(pending[2].url, 'http://localhost').searchParams.get('cwd'), '/other');
  view.setCwd('/second');
  await tick();
  assert.equal(view.hook.requestOptions().model, 'chosen');
});

test('managed ACP cards inherit legacy browser choices and ignore retired profiles', async t => {
  let stored = JSON.stringify({ card: { model: 'legacy' } });
  const acp = loadModule('../src/lib/acp.ts', {}, { window: {
    localStorage: { getItem: () => stored, setItem: (_key, value) => { stored = value; } },
  } });
  const { API_PATHS } = loadModule('../src/lib/endpoints.ts');
  const { useAcpSessionOptions } = loadModule('../src/lib/useAcpSessionOptions.ts', {
    '@/lib/acp': acp,
    '@/lib/api': { apiFetch: async () => ({ auth: { config_options: [
      { id: 'model', name: 'Model', category: 'model', current_value: 'default',
        options: [{ value: 'legacy', name: 'Legacy' }, { value: 'default', name: 'Default' }] },
    ] } }) },
    '@/lib/endpoints': { API_PATHS },
  });
  const view = mount(t, () => {
    const [card, setCard] = solid.createSignal({ name: 'card', graph_type: 'acp_agent',
      acp: { agent: 'antigravity-cli', agent_name: null, config_options: {} } });
    return { hook: useAcpSessionOptions(card, () => '/workspace'), card, setCard };
  }).value;
  await tick();
  assert.deepEqual(view.hook.requestOptions(), { model: 'legacy' });
  const scope = acp.acpOptionScope('card', view.card().acp, '/workspace');
  assert.deepEqual(JSON.parse(stored)[scope], { model: 'legacy' });
  view.setCard({ ...view.card(), acp: { ...view.card().acp, agent_name: 'reviewer' } });
  await tick();
  assert.deepEqual(view.hook.requestOptions(), { model: 'legacy' });
  view.setCard({ ...view.card(), acp: { ...view.card().acp, tools: [] } });
  await tick();
  assert.deepEqual(view.hook.requestOptions(), { model: 'legacy' });
});

test('ACP cards expose and send model and thinking options directly', async t => {
  const acp = loadModule('../src/lib/acp.ts');
  const { API_PATHS } = loadModule('../src/lib/endpoints.ts');
  const configOptions = [
    { id: 'model', name: 'Model', category: 'model', current_value: 'default', options: [{ value: 'custom', name: 'Custom' }] },
    { id: 'thinking_level', name: 'Thinking', category: 'thought_level', current_value: 'high', options: [{ value: 'low', name: 'Low' }] },
  ];
  const { useAcpSessionOptions } = loadModule('../src/lib/useAcpSessionOptions.ts', {
    '@/lib/acp': { ...acp, readAcpOptionChoices: () => ({}), writeAcpOptionChoices: () => {} },
    '@/lib/api': { apiFetch: async () => ({ auth: { config_options: configOptions } }) },
    '@/lib/endpoints': { API_PATHS },
  });
  const hook = mount(t, () => useAcpSessionOptions(() => ({
    name: 'configured', graph_type: 'acp_agent', acp: { agent: 'antigravity-cli', agent_name: 'reviewer',
      config_options: { model: 'custom', thinking_level: 'low' } },
  }))).value;
  await tick();
  assert.deepEqual(hook.options().map(option => option.id), ['model', 'thinking_level']);
  assert.deepEqual(hook.requestOptions(), { model: 'custom', thinking_level: 'low' });
});

test('OpenCode keeps submitted options through thread creation and workspace discovery', async t => {
  const saved = new Map();
  const acp = loadModule('../src/lib/acp.ts');
  const { API_PATHS } = loadModule('../src/lib/endpoints.ts');
  const pending = [];
  const { useAcpSessionOptions } = loadModule('../src/lib/useAcpSessionOptions.ts', {
    '@/lib/acp': { ...acp, readAcpOptionChoices: key => saved.get(key) || {}, writeAcpOptionChoices: (key, value) => saved.set(key, value) },
    '@/lib/api': { apiFetch: url => new Promise(resolve => pending.push({ url, resolve })) },
    '@/lib/endpoints': { API_PATHS },
  });
  const configOptions = [
    { id: 'model', name: 'Model', category: 'model', current_value: 'model-b',
      options: ['model-a', 'model-b'].map(value => ({ value, name: value })) },
    { id: 'thinking_level', name: 'Thinking', category: 'thought_level', current_value: 'low',
      options: ['low', 'high'].map(value => ({ value, name: value })) },
  ];
  const card = { name: 'opencode', graph_type: 'acp_agent', acp: { agent: 'opencode', config_options: {} } };
  const workspace = '/temporary/thread-one';
  saved.set(acp.acpOptionScope(card.name, card.acp, workspace), { model: 'model-b', thinking_level: 'low' });
  const view = mount(t, () => {
    const [cwd, setCwd] = solid.createSignal('');
    const [conversation, setConversation] = solid.createSignal('draft');
    const hook = useAcpSessionOptions(() => card, cwd, conversation);
    return { hook, setCwd, setConversation, cwd, conversation };
  }).value;
  await tick();
  pending[0].resolve({ auth: { config_options: configOptions } });
  await tick();
  view.hook.setValue('model', 'model-a');
  view.hook.setValue('thinking_level', 'high');
  const sent = view.hook.requestOptions();
  assert.deepEqual(sent, { model: 'model-a', thinking_level: 'high' });

  view.hook.bindConversation('thread-one');
  view.setConversation('thread-one');
  view.setCwd(workspace);
  await tick();
  assert.deepEqual(view.hook.values(), sent, 'keep the selection while the new workspace probe is pending');
  pending[1].resolve({ auth: { config_options: configOptions } });
  await tick();
  assert.deepEqual(view.hook.values(), sent, 'probe defaults must not replace the streaming model');
  assert.deepEqual(view.hook.requestOptions(), sent, 'the next turn must use the displayed model');

  const remounted = mount(t, () => useAcpSessionOptions(() => card, view.cwd, view.conversation)).value;
  await tick();
  pending[2].resolve({ auth: { config_options: configOptions } });
  await tick();
  assert.deepEqual(remounted.requestOptions(), sent, 'a page remount keeps the conversation selection');

  view.setConversation('thread-two');
  await tick();
  assert.deepEqual(view.hook.values(), { model: 'model-b', thinking_level: 'low' }, 'another conversation has its own choices');
  view.hook.setValue('model', 'model-b');
  view.setConversation('thread-one');
  await tick();
  assert.deepEqual(view.hook.values(), sent, 'workspace preferences from another chat cannot reset this chat');
  view.hook.setValue('model', 'model-b');
  assert.deepEqual(view.hook.requestOptions(), { model: 'model-b', thinking_level: 'high' }, 'an explicit model change still takes effect');
});

test('OpenCode preserves the submitted probe default when workspace defaults change', async t => {
  const saved = new Map();
  const acp = loadModule('../src/lib/acp.ts');
  const { API_PATHS } = loadModule('../src/lib/endpoints.ts');
  const { useAcpSessionOptions } = loadModule('../src/lib/useAcpSessionOptions.ts', {
    '@/lib/acp': { ...acp, readAcpOptionChoices: key => saved.get(key) || {}, writeAcpOptionChoices: (key, value) => saved.set(key, value) },
    '@/lib/api': { apiFetch: async url => ({ auth: { config_options: [
      { id: 'model', name: 'Model', category: 'model', current_value: url.includes('cwd=') ? 'model-b' : 'model-a',
        options: ['model-a', 'model-b'].map(value => ({ value, name: value })) },
    ] } }) },
    '@/lib/endpoints': { API_PATHS },
  });
  const view = mount(t, () => {
    const [cwd, setCwd] = solid.createSignal('');
    return { hook: useAcpSessionOptions(() => ({ name: 'opencode', graph_type: 'acp_agent', acp: { agent: 'opencode' } }), cwd, () => 'thread'), setCwd };
  }).value;
  await tick();
  const sent = view.hook.requestOptions();
  assert.deepEqual(sent, { model: 'model-a' });
  view.setCwd('/discovered');
  await tick();
  assert.deepEqual(view.hook.values(), sent);
});

test('ACP conversation choices stay isolated by card and runtime when storage is unavailable', async t => {
  const acp = loadModule('../src/lib/acp.ts');
  const { API_PATHS } = loadModule('../src/lib/endpoints.ts');
  const { useAcpSessionOptions } = loadModule('../src/lib/useAcpSessionOptions.ts', {
    '@/lib/acp': { ...acp, readAcpOptionChoices: () => ({}), writeAcpOptionChoices: () => {} },
    '@/lib/api': { apiFetch: async () => ({ auth: { config_options: [
      { id: 'model', name: 'Model', category: 'model', current_value: 'model-b',
        options: ['model-a', 'model-b'].map(value => ({ value, name: value })) },
    ] } }) },
    '@/lib/endpoints': { API_PATHS },
  });
  const original = { name: 'card', graph_type: 'acp_agent', acp: { agent: 'opencode' } };
  const view = mount(t, () => {
    const [card, setCard] = solid.createSignal(original);
    const [conversation, setConversation] = solid.createSignal('draft');
    return { hook: useAcpSessionOptions(card, () => '/workspace', conversation), setCard, setConversation };
  }).value;
  await tick();
  view.hook.setValue('model', 'model-a');
  view.hook.bindConversation('thread');
  view.setConversation('thread');
  await tick();
  assert.deepEqual(view.hook.values(), { model: 'model-a' });
  for (const card of [{ ...original, name: 'another-card' }, { ...original, acp: { agent: 'antigravity-cli' } }]) {
    view.setCard(card);
    await tick();
    assert.deepEqual(view.hook.values(), { model: 'model-b' });
    view.setCard(original);
    await tick();
    assert.deepEqual(view.hook.values(), { model: 'model-a' });
  }
});

function loadActivityView() {
  return loadModule('../src/lib/useTranscriptActivityView.ts').useTranscriptActivityView;
}

test('compact activity retains its identity when a streamed reply becomes narration', t => {
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', {
    '@/lib/utils': loadModule('../src/lib/utils.ts'),
  });
  const useTranscriptActivityView = loadActivityView();
  mount(t, () => {
    const [items, , appendChunks, appendItem, , , , metadata] = createTranscriptItems([
      { id: 1, type: 'message', role: 'user', text: 'Prompt' },
      { id: 2, type: 'tool', name: 'read', result: null },
    ]);
    const [mode, setMode] = solid.createSignal('compact');
    const [streaming, setStreaming] = solid.createSignal(true);
    const include = () => row => row.type !== 'thinking';
    const { layout, liveKey } = useTranscriptActivityView(items, streaming, metadata.layoutRevision, include, mode);
    const group = liveKey();
    assert.equal(group, 'compact-activity-1');
    appendItem({ id: 3, type: 'message', role: 'assistant', text: '' });
    appendChunks(new Map([[3, 'Progress']]));
    assert.equal(layout().keys.at(-1), 'item-3');
    const beforeDelta = layout();
    appendChunks(new Map([[3, ' update']]));
    assert.equal(layout(), beforeDelta);

    appendItem({ id: 4, type: 'thinking', text: '' });
    appendChunks(new Map([[4, 'Hidden reasoning']]));
    assert.deepEqual(layout().entries.get(group).items.map(item => item.id), [2, 3]);
    appendItem({ id: 5, type: 'tool', name: 'write', result: null });
    appendItem({ id: 6, type: 'message', role: 'assistant', text: 'Final answer' });
    assert.equal(liveKey(), group);
    assert.deepEqual(layout().entries.get(group).items.map(item => item.id), [2, 3, 5]);
    assert.equal(layout().keys.at(-1), 'item-6');
    setStreaming(false);
    assert.equal(liveKey(), null);

    setMode('default');
    assert.deepEqual(layout().keys, ['item-1', 'activity-2', 'item-3', 'activity-5', 'item-6']);
    setMode('compact');
    assert.deepEqual(layout().keys, ['item-1', group, 'item-6']);
  });
});

test('compact updates reuse earlier turns and skip layout changes for tool status', t => {
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', {
    '@/lib/utils': loadModule('../src/lib/utils.ts'),
  });
  const useTranscriptActivityView = loadActivityView();
  mount(t, () => {
    const [items, , , appendItem, , , , metadata] = createTranscriptItems([
      { id: 1, type: 'message', role: 'user', text: 'Previous prompt' },
      { id: 2, type: 'tool', name: 'read', tool_call_id: 'earlier' },
      { id: 3, type: 'message', role: 'assistant', text: 'Previous reply' },
      { id: 4, type: 'message', role: 'user', text: 'Current prompt' },
    ]);
    const { layout } = useTranscriptActivityView(items, () => true, metadata.layoutRevision, undefined, () => 'compact');
    const previous = layout().entries.get('compact-activity-1');
    appendItem({ id: 5, type: 'tool', name: 'read', tool_call_id: 'running' });
    const afterAppend = layout();
    assert.equal(afterAppend.entries.get('compact-activity-1'), previous);
    metadata.updateTool('running', item => ({ ...item, executionStatus: 'completed' }));
    assert.equal(layout(), afterAppend);
    assert.equal(items()[4].executionStatus, 'completed');
    metadata.updateTool('earlier', item => ({ ...item, name: 'html_preview' }));
    assert.equal(layout().entries.has('compact-activity-1'), false);
    assert.ok(layout().entries.has('item-2'));
  });
});

test('streamed text does not rebuild activity entries in a long transcript', t => {
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', {
    '@/lib/utils': loadModule('../src/lib/utils.ts'),
  });
  const useTranscriptActivityView = loadActivityView();
  mount(t, () => {
    const history = Array.from({ length: 1000 }, (_, index) => ({
      id: index, type: 'message', role: 'assistant', text: 'history',
    }));
    const [items, , appendChunks, appendItem, replaceMessage, , , metadata] = createTranscriptItems(history);
    const [streaming, setStreaming] = solid.createSignal(true);
    const { layout: view, liveKey } = useTranscriptActivityView(items, streaming, metadata.layoutRevision);
    let builds = 0;
    solid.createComputed(() => { view(); builds++; });
    const firstView = view();
    for (let index = 0; index < 100; index++) appendChunks(new Map([[999, 'delta']]));
    assert.equal(builds, 1);
    assert.equal(view(), firstView);
    assert.equal(view().entries.get('item-999').item.text, 'history' + 'delta'.repeat(100));

    appendItem({ id: 1000, type: 'tool', name: 'read', result: null });
    assert.equal(view().entries.get('item-0'), firstView.entries.get('item-0'));
    assert.equal(liveKey(), 'activity-1000');
    appendItem({ id: 1001, type: 'message', role: 'assistant', text: '' });
    assert.equal(liveKey(), 'activity-1000');
    appendChunks(new Map([[1001, '   ']]));
    assert.equal(view().keys.at(-1), 'activity-1000');
    appendChunks(new Map([[1001, 'answer']]));
    assert.equal(view().keys.at(-1), 'item-1001');
    assert.equal(liveKey(), null);
    const visibleView = view();
    appendChunks(new Map([[1001, ' more']]));
    assert.equal(view(), visibleView);
    replaceMessage(1001, '');
    assert.equal(liveKey(), 'activity-1000');
    const lastLayout = view();
    setStreaming(false);
    assert.equal(liveKey(), null);
    assert.equal(view(), lastLayout);
  });
});

test('activity classification tracks attachments, replacements, and rich tool boundaries', t => {
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', {
    '@/lib/utils': loadModule('../src/lib/utils.ts'),
  });
  const useTranscriptActivityView = loadActivityView();
  mount(t, () => {
    const [items, setItems, , , , , , metadata] = createTranscriptItems([
      { id: 1, type: 'tool', name: 'read', result: null },
      { id: 2, type: 'message', role: 'assistant', text: '' },
    ]);
    const { layout: view } = useTranscriptActivityView(items, () => false, metadata.layoutRevision);
    assert.equal(view().keys.join(','), 'activity-1');
    setItems(current => current.map(item => item.id === 2 ? { ...item, attachments: [{ kind: 'image' }] } : item));
    assert.equal(view().keys.join(','), 'activity-1,item-2');
    setItems(current => current.map(item => item.id === 1 ? { ...item, name: 'html_preview' } : item));
    assert.equal(view().keys.join(','), 'item-1,item-2');
    setItems([]);
    assert.equal(view().keys.length, 0);
  });
});

test('an earlier placeholder becoming visible splits the group at its original position', t => {
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', {
    '@/lib/utils': loadModule('../src/lib/utils.ts'),
  });
  const useTranscriptActivityView = loadActivityView();
  mount(t, () => {
    const [items, setItems, appendChunks, appendItem, replaceMessage, , , metadata] = createTranscriptItems([
      { id: 1, type: 'tool', name: 'read' },
      { id: 2, type: 'message', role: 'assistant', text: '' },
    ]);
    const { layout, liveKey } = useTranscriptActivityView(items, () => true, metadata.layoutRevision);
    const originalKeys = layout().keys;
    appendItem({ id: 3, type: 'tool', name: 'grep' });
    assert.equal(layout().keys, originalKeys);
    assert.deepEqual(layout().entries.get('activity-1').items.map(item => item.id), [1, 3]);
    appendChunks(new Map([[2, 'Progress']]));
    assert.deepEqual(layout().keys, ['activity-1', 'item-2', 'activity-3']);
    assert.equal(liveKey(), 'activity-3');
    solid.batch(() => {
      replaceMessage(2, '');
      appendItem({ id: 4, type: 'user_input_request', status: 'pending' });
    });
    assert.deepEqual(layout().keys, ['activity-1', 'item-4']);
    assert.deepEqual(metadata.composerItems().map(item => item.id), [4]);
    setItems(current => [current[3], current[0]]);
    assert.deepEqual(layout().keys, ['item-4', 'activity-1']);
    assert.deepEqual(metadata.composerItems().map(item => item.id), [4]);
  });
});

test('indexed tool results retain row identity and work after snapshots and legacy matching', t => {
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', {
    '@/lib/utils': loadModule('../src/lib/utils.ts'),
  });
  mount(t, () => {
    const first = { id: 1, type: 'tool', name: 'read', tool_call_id: 'first', result: null };
    const second = { id: 2, type: 'tool', name: 'read', tool_call_id: 'second', result: null };
    const [items, setItems, , appendItem, , setToolResult] = createTranscriptItems([first, second]);
    const row = items()[0];
    const payload = { output: ['done'] };
    assert.equal(setToolResult('first', 'read', payload), true);
    assert.equal(items()[0], row);
    assert.equal(store.unwrap(row.result), payload);
    assert.equal(row.result.output.length, 1);
    assert.equal(items()[1].result, null);
    assert.equal(setToolResult('', 'read', 'legacy result'), true);
    assert.equal(items()[1].result, 'legacy result');
    setItems([{ ...second, result: null }, { ...first, result: null }]);
    assert.equal(setToolResult('first', 'read', 'after reorder'), true);
    assert.equal(items()[1], row);
    assert.equal(row.result, 'after reorder');
    appendItem({ id: 3, type: 'tool', name: 'shell', tool_call_id: 'third', result: null });
    assert.equal(setToolResult('third', 'shell', 'appended'), true);
    assert.equal(items()[2].result, 'appended');
    setItems([]);
    assert.equal(setToolResult('third', 'shell', 'removed'), false);
  });
});

test('large tool snapshots share outputs and replace results without mutating previous outputs', t => {
  let resultClones = 0;
  const large = { output: [{ text: 'file contents\n'.repeat(100_000) }] };
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', {
    '@/lib/utils': { cloneValue(value) {
      if (value === large || value?.result === large) resultClones++;
      return structuredClone(value);
    } },
  });
  mount(t, () => {
    const first = { id: 1, type: 'tool', name: 'read', tool_call_id: 'first', result: large };
    const [items, setItems, , appendItem, , setToolResult] = createTranscriptItems([first]);
    assert.equal(store.unwrap(items()[0].result), large);
    appendItem({ ...first, id: 2, tool_call_id: 'second' });
    assert.equal(store.unwrap(items()[1].result), large);
    setToolResult('second', 'read', large);
    const replacement = { output: [{ text: 'replacement' }] };
    setItems([{ ...first, result: replacement }, { ...first, id: 2, tool_call_id: 'second' }]);
    assert.equal(store.unwrap(items()[0].result), replacement);
    assert.equal(store.unwrap(items()[1].result), large);
    assert.equal(large.output[0].text, 'file contents\n'.repeat(100_000));
    setToolResult('first', 'read', large);
    assert.equal(store.unwrap(items()[0].result), large);
    assert.deepEqual(replacement, { output: [{ text: 'replacement' }] });
    assert.equal(resultClones, 0);
  });
});

test('visible intervals stop while hidden, refresh on return, and clean up on disposal', async t => {
  const timers = new Map(), listeners = new Map();
  let sequence = 0, ticks = 0;
  const immediateTicks = [];
  const document = {
    visibilityState: 'visible',
    addEventListener: (name, callback) => listeners.set(name, callback),
    removeEventListener: name => listeners.delete(name),
  };
  const { useVisibleInterval } = loadModule('../src/lib/useVisibleInterval.ts', {}, { document, window: {
    setInterval(callback, delay) { const id = ++sequence; timers.set(id, { callback, delay }); return id; },
    clearInterval(id) { timers.delete(id); },
  } });
  const { dispose } = mount(t, () => useVisibleInterval(immediate => { ticks++; immediateTicks.push(immediate); }, 30_000));
  await tick();
  assert.equal(ticks, 1);
  assert.equal([...timers.values()][0].delay, 30_000);
  const staleTick = [...timers.values()][0].callback;
  staleTick();
  assert.deepEqual(immediateTicks, [true, false]);
  document.visibilityState = 'hidden';
  listeners.get('visibilitychange')();
  staleTick();
  assert.equal(ticks, 2);
  assert.equal(timers.size, 0);
  document.visibilityState = 'visible';
  listeners.get('visibilitychange')();
  assert.equal(ticks, 3);
  assert.deepEqual(immediateTicks, [true, false, true]);
  assert.equal(timers.size, 1);
  dispose();
  assert.equal(timers.size, 0);
  assert.equal(listeners.size, 0);
});

test('JSON comparisons ignore key order, preserve JSON null semantics, and detect nested changes', () => {
  const { sameJsonValue } = loadModule('../src/lib/utils.ts');
  assert.equal(sameJsonValue({ z: [1, { b: true, a: 'text' }], a: null },
    { a: null, z: [1, { a: 'text', b: true }] }), true);
  assert.equal(sameJsonValue(undefined, null), true);
  assert.equal(sameJsonValue({ optional: undefined }, {}), true);
  assert.equal(sameJsonValue([undefined, , NaN, Infinity], [null, null, null, null]), true);
  for (const [first, second] of [
    [{ a: null }, { a: undefined }], [{ a: 1 }, { b: 1 }],
    [{ a: { b: 1 } }, { a: { b: 2 } }], [[1, 2], [2, 1]],
    [[1], [1, null]], [[], {}], [null, {}], [1, '1'],
  ]) {
    assert.equal(sameJsonValue(first, second), false);
    assert.equal(sameJsonValue(second, first), false);
  }
  assert.equal(sameJsonValue(JSON.parse('{"__proto__":{"a":1}}'), {}), false);
});

test('JSON comparisons stop at the first change and reuse identical subtrees', () => {
  const { sameJsonValue } = loadModule('../src/lib/utils.ts');
  const expensive = { get contents() { throw new Error('Unchanged or unreachable subtree was traversed'); } };
  assert.equal(sameJsonValue({ version: 1, expensive }, { version: 2, expensive }), false);
  assert.equal(sameJsonValue({ expensive }, { expensive }), true);
  const largeText = 'file contents\n'.repeat(100_000);
  assert.equal(sameJsonValue({ files: [{ content: largeText }] }, { files: [{ content: largeText }] }), true);
});

test('history pagination bounds rows across workspace boundaries and retains group identities', t => {
  const { useHistoryPagination } = loadModule('../src/lib/useHistoryPagination.ts', {
    '@/lib/uiConstants': { HISTORY_PAGE_SIZE: 20 },
  });
  mount(t, () => {
    const first = { key: 'first', threads: Array.from({ length: 13 }, (_, index) => ({ thread_id: `first-${index}` })) };
    const second = { key: 'second', threads: Array.from({ length: 32 }, (_, index) => ({ thread_id: `second-${index}` })) };
    const [groups, setGroups] = solid.createSignal([first, second]);
    const [workspace, setWorkspace] = solid.createSignal('all');
    const visibleGroups = solid.createMemo(() => groups().filter(group => workspace() === 'all' || group.key === workspace()));
    const pages = useHistoryPagination(visibleGroups, workspace);
    assert.equal(pages.pageCount(), 3);
    assert.equal(pages.visibleGroups()[0], first);
    assert.equal(pages.visibleGroups()[1], second);
    assert.deepEqual(pages.threads(first), first.threads);
    assert.deepEqual(pages.threads(second), second.threads.slice(0, 7));
    pages.previous();
    assert.equal(pages.pageIndex(), 0);
    pages.next();
    assert.deepEqual(pages.visibleGroups(), [second]);
    assert.deepEqual(pages.threads(second), second.threads.slice(7, 27));
    pages.next();
    pages.next();
    assert.equal(pages.pageIndex(), 2);
    assert.deepEqual(pages.threads(second), second.threads.slice(27));
    setWorkspace('second');
    assert.equal(pages.pageIndex(), 0);
    assert.equal(pages.pageCount(), 2);
    pages.next();
    setGroups([{ ...second, threads: second.threads.slice(0, 5) }]);
    assert.equal(pages.pageIndex(), 0, 'Deleting the last page must clamp the current page');
    assert.equal(pages.total(), 5);
    setGroups([]);
    assert.equal(pages.pageCount(), 1);
    assert.deepEqual(pages.visibleGroups(), []);
  });
});

test('run history pauses hidden polling, refreshes on return, and keeps its idle cadence', async t => {
  const timers = new Map(), listeners = new Map(), requests = [];
  let sequence = 0;
  const document = {
    visibilityState: 'visible',
    addEventListener: (name, callback) => listeners.set(name, callback),
    removeEventListener: name => listeners.delete(name),
  };
  const { useVisibleInterval } = loadModule('../src/lib/useVisibleInterval.ts', {}, { document, window: {
    setInterval(callback) { const id = ++sequence; timers.set(id, callback); return id; },
    clearInterval(id) { timers.delete(id); },
  } });
  const source = readFileSync(new URL('../src/components/scheduler/RunHistoryPanel.tsx', import.meta.url), 'utf8');
  const ast = ts.createSourceFile('RunHistoryPanel.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const component = ast.statements.find(node => ts.isFunctionDeclaration(node) && node.name.text === 'RunHistoryPanel');
  const statements = component.body.statements;
  const end = statements.findIndex(node => ts.isVariableStatement(node) && node.declarationList.declarations[0].name.getText(ast) === 'clearHistory');
  const activeRun = ast.statements.find(node => ts.isVariableStatement(node) && node.declarationList.declarations[0].name.getText(ast) === 'activeRun');
  const { outputText } = ts.transpileModule(`${activeRun.getText(ast)}
  function runHistoryState(props) {
    ${statements.slice(0, end).map(node => node.getText(ast)).join('\n')}
    return { runs, loading };
  }`, { compilerOptions: { target: ts.ScriptTarget.ES2022 } });
  const createState = compileFunction(`${outputText}\nreturn runHistoryState;`, [
    ...Object.keys(solid), 'useVisibleInterval', 'useToast', 'apiFetch', 'API_PATHS',
    'PAGE_SIZE', 'POLL_INTERVAL_MS', 'IDLE_POLL_EVERY_TICKS',
  ])(...Object.values(solid), useVisibleInterval, () => ({ showToast() {} }),
    () => new Promise(resolve => requests.push(resolve)), { schedulerRuns: () => '/scheduler/runs' }, 25, 5000, 6);
  const { value, dispose } = mount(t, () => createState({ jobFilter: '', refreshToken: 0 }));
  await tick();
  assert.equal(requests.length, 1, 'Mount must not overlap the initial request');
  requests[0]({ runs: [], total: 0 });
  await tick();
  const timerTick = [...timers.values()][0];
  for (let index = 0; index < 5; index++) timerTick();
  assert.equal(requests.length, 1);
  timerTick();
  assert.equal(requests.length, 2, 'Idle polling keeps a thirty-second cadence');
  requests[1]({ runs: [{ run_id: 'running', status: 'running' }], total: 1 });
  await tick();
  timerTick();
  timerTick();
  assert.equal(requests.length, 3, 'Running history polls every tick without overlapping requests');
  requests[2]({ runs: [], total: 0 });
  await tick();
  document.visibilityState = 'hidden';
  listeners.get('visibilitychange')();
  for (let index = 0; index < 12; index++) timerTick();
  assert.equal(requests.length, 3);
  assert.equal(timers.size, 0);
  document.visibilityState = 'visible';
  listeners.get('visibilitychange')();
  assert.equal(requests.length, 4, 'Returning to an idle panel refreshes immediately');
  dispose();
  requests[3]({ runs: [{ run_id: 'stale', status: 'completed' }], total: 1 });
  await tick();
  assert.deepEqual(value.runs(), [], 'Responses after disposal must be ignored');
  assert.equal(timers.size, 0);
  assert.equal(listeners.size, 0);
});

test('tool completion updates waiting state without rebuilding groups or rematching empty results', t => {
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', {
    '@/lib/utils': loadModule('../src/lib/utils.ts'),
  });
  const { isTranscriptWaitingForModel } = transcriptActivity;
  const useTranscriptActivityView = loadActivityView();
  mount(t, () => {
    const [items, , , appendItem, , setToolResult, , metadata] = createTranscriptItems([
      { id: 1, type: 'tool', name: 'read', tool_call_id: 'first', result: null },
      { id: 2, type: 'tool', name: 'read', tool_call_id: 'second', result: null },
    ]);
    const [streaming, setStreaming] = solid.createSignal(true);
    const { layout: view, liveKey } = useTranscriptActivityView(items, streaming, metadata.layoutRevision);
    const waiting = solid.createMemo(() => isTranscriptWaitingForModel(items(), streaming()));
    const pendingTool = solid.createMemo(() => view().entries.get('activity-1').items
      .find(item => !toolCallStatus.hasToolCallResult(item)));
    const groupView = view();
    const firstRow = items()[0];
    assert.equal(waiting(), false);
    assert.equal(pendingTool(), firstRow);
    setToolResult('second', 'read', null);
    assert.equal(items()[1].resultReceived, true);
    assert.equal(waiting(), false);
    assert.equal(pendingTool(), firstRow);
    setToolResult('', 'read', 'legacy first result');
    assert.equal(firstRow.result, 'legacy first result');
    assert.equal(items()[1].result, null);
    assert.equal(waiting(), true);
    assert.equal(pendingTool(), undefined);
    assert.equal(view(), groupView);
    appendItem({ id: 3, type: 'tool', name: 'read', tool_call_id: 'third', result: null });
    assert.equal(waiting(), false);
    assert.equal(liveKey(), 'activity-1');
    assert.equal(items()[0], firstRow);
    setToolResult('third', 'read', undefined);
    assert.equal(waiting(), true);
    assert.equal(items()[2].resultReceived, true);
    setStreaming(false);
    assert.equal(waiting(), false);
  });
});

test('tool results update only their target thread and append missing calls', t => {
  const streams = loadModule('../src/lib/chatStreamStore.ts', {
    '@/lib/utils': loadModule('../src/lib/utils.ts'),
  });
  const { useChatStreams } = loadModule('../src/lib/useChatStreams.ts', {
    '@/components/Transcript': {
      createTranscriptTool: ({ toolCallId, name, result }) => ({ type: 'tool', tool_call_id: toolCallId, name, result }),
    },
    '@/lib/chatStreamStore': streams,
    '@/lib/generatedImages': { GENERATE_IMAGE_TOOL_NAME: 'generate_image' },
    '@/lib/thinkingDurations': loadModule('../src/lib/thinkingDurations.ts'),
  });
  mount(t, () => {
    let scrolls = 0;
    const chat = useChatStreams({
      scroll: { scrollToBottom: () => scrolls++ },
      getCurrentThreadId: () => 'first',
      getIsUnmounting: () => false,
    });
    const first = streams.getOrCreateStreamSignals('first', [{ id: 10, type: 'tool', tool_call_id: 'call', name: 'read', result: null }]);
    const second = streams.getOrCreateStreamSignals('second', [{ id: 20, type: 'tool', tool_call_id: 'call', name: 'read', result: null }]);
    chat.setCurrentStreamThreadId('first');
    chat.updateToolResult('call', 'read', 'background', 'second');
    assert.equal(first.items[0]()[0].result, null);
    assert.equal(second.items[0]()[0].result, 'background');
    assert.equal(scrolls, 0);
    chat.updateToolResult('call', 'read', 'visible', 'first');
    assert.equal(first.items[0]()[0].result, 'visible');
    assert.equal(scrolls, 1);
    chat.updateToolResult('missing', 'shell', 'new call', 'second');
    assert.equal(second.items[0]().length, 2);
    assert.equal(second.items[0]()[1].result, 'new call');
    assert.equal(scrolls, 1);
  });
});

function loadChatStreams(globals = {}) {
  const streams = loadModule('../src/lib/chatStreamStore.ts', {
    '@/lib/utils': loadModule('../src/lib/utils.ts'),
  });
  const { useChatStreams } = loadModule('../src/lib/useChatStreams.ts', {
    '@/components/Transcript': {
      createTranscriptTool: ({ toolCallId, name, result }) => ({ type: 'tool', tool_call_id: toolCallId, name, result }),
    },
    '@/lib/chatStreamStore': streams,
    '@/lib/generatedImages': { GENERATE_IMAGE_TOOL_NAME: 'generate_image' },
    '@/lib/thinkingDurations': loadModule('../src/lib/thinkingDurations.ts'),
  }, { window: { setTimeout, clearTimeout }, ...globals });
  return { streams, useChatStreams };
}

test('a remounted viewer retains its stream after the producer removes the registry entry', t => {
  const { streams, useChatStreams } = loadChatStreams();
  mount(t, () => {
    const entry = streams.getOrCreateStreamSignals('first', [{ id: 10, type: 'message', role: 'assistant', text: 'partial' }]);
    entry.streaming[1](true);
    const viewer = useChatStreams({ scroll: { scrollToBottom() {} }, getCurrentThreadId: () => 'first', getIsUnmounting: () => false });
    viewer.setCurrentStreamThreadId('first');
    const row = viewer.items()[0];
    let text;
    solid.createComputed(() => { text = viewer.items()[0]?.text; });
    solid.batch(() => {
      entry.items[4](10, 'completed');
      entry.streaming[1](false);
      streams.cleanupStreamSignals('first');
    });
    assert.equal(text, 'completed');
    assert.equal(viewer.items()[0], row);
    assert.equal(viewer.streaming(), false);
    viewer.setItems([{ id: 10, type: 'message', role: 'assistant', text: 'persisted completion' }], 'first');
    assert.equal(text, 'persisted completion');
    const next = streams.getOrCreateStreamSignals('first', viewer.items());
    next.streaming[1](true);
    viewer.setCurrentStreamThreadId('first');
    next.items[4](10, 'new response');
    assert.equal(text, 'new response');
    assert.equal(viewer.streaming(), true);
  });
});

test('late writes for a removed stream cannot fall through to another conversation', t => {
  const { streams, useChatStreams } = loadChatStreams();
  mount(t, () => {
    const chat = useChatStreams({ scroll: { scrollToBottom() {} }, getCurrentThreadId: () => 'second', getIsUnmounting: () => false });
    chat.setLocalItems([{ id: 10, type: 'message', role: 'assistant', text: 'second' }]);
    streams.getOrCreateStreamSignals('first');
    streams.cleanupStreamSignals('first');
    chat.appendItem({ type: 'message', role: 'assistant', text: 'late first' }, 'none', 'first');
    chat.setItems([], 'first');
    chat.replaceMessage(10, 'wrong replacement', 'first');
    chat.updateMessage(10, 'wrong delta', 'first');
    chat.updateToolResult('call', 'read', 'wrong result', 'first');
    chat.setStreaming(true, 'first');
    chat.setController(new AbortController(), 'first');
    chat.flushPendingMessageChunks();
    assert.equal(chat.items().length, 1);
    assert.equal(chat.items()[0].text, 'second');
    assert.equal(chat.streaming(), false);
    assert.equal(chat.controller(), null);
  });
});

test('closing and reopening a background stream rejects queued events from the previous connection', t => {
  const sources = [];
  class FakeEventSource {
    static CLOSED = 2;
    listeners = new Map();
    constructor() { sources.push(this); }
    addEventListener(name, callback) { this.listeners.set(name, callback); }
    close() {}
    emit(name, payload) { this.listeners.get(name)?.({ data: JSON.stringify(payload) }); }
  }
  const snapshots = [];
  const events = [];
  const { useBackgroundStream } = loadModule('../src/lib/useBackgroundStream.ts', {
    '@/lib/endpoints': { API_PATHS: { backgroundTaskStream: id => id } },
    '@/lib/protocolStreamHandler': {
      clearProtocolRetries: () => {},
      handleProtocolEvent: event => events.push(event),
    },
    '@/lib/eventConstants': { CUSTOM_DOM_EVENTS: {} },
  }, { EventSource: FakeEventSource });
  mount(t, () => {
    const background = useBackgroundStream({ applyThreadPayload: payload => snapshots.push(payload), streamCallbacks: {} });
    background.openBackgroundStream('first');
    background.closeBackgroundStream();
    background.openBackgroundStream('first');
    sources[0].emit('snapshot', { thread_id: 'first', model: 'old-model' });
    sources[0].emit('agent', { type: 'message', content: 'late' });
    sources[0].emit('task', { task: { task_id: 'old' } });
    sources[0].emit('done', { task: { task_id: 'old' } });
    sources[0].onerror();
    assert.equal(snapshots.length, 0);
    assert.equal(events.length, 0);
    assert.equal(background.backgroundTask(), null);
    assert.equal(background.backgroundLive(), true);
    assert.equal(background.backgroundStreamError(), '');
    sources[1].emit('snapshot', {
      thread_id: 'first', provider: 'test', model: 'new-model', active_checkpoint_id: 'checkpoint',
      pending_requests: [{ id: 'pending' }], resume_error: { code: 'timeout' },
    });
    assert.equal(snapshots[0].model, 'new-model');
    assert.equal(snapshots[0].provider, 'test');
    assert.equal(snapshots[0].active_checkpoint_id, 'checkpoint');
    assert.equal(snapshots[0].pending_requests[0].id, 'pending');
    assert.equal(snapshots[0].resume_error.code, 'timeout');
  });
});

test('stream updates keep message and tool rows mounted and track only changed fields', t => {
  const utils = loadModule('../src/lib/utils.ts');
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', { '@/lib/utils': utils });
  mount(t, () => {
    const [items, setItems] = createTranscriptItems([
      { id: 1, type: 'message', role: 'assistant', text: '' },
      { id: 2, type: 'tool', name: 'read', args: {}, result: null },
    ]);
    let created = 0;
    let destroyed = 0;
    let messageUpdates = 0;
    let toolUpdates = 0;
    const rows = solid.mapArray(items, item => {
      created += 1;
      solid.onCleanup(() => destroyed += 1);
      solid.createComputed(() => {
        if (item.type === 'message') { item.text; messageUpdates += 1; }
        else { item.result; toolUpdates += 1; }
      });
      return item;
    });
    const first = rows()[0];
    for (let i = 0; i < 20; i += 1) {
      setItems(current => current.map(item => item.id === 1 ? { ...item, text: item.text + 'x' } : item));
      rows();
    }
    assert.equal(rows()[0], first);
    assert.equal(created, 2);
    assert.equal(destroyed, 0);
    assert.equal(messageUpdates, 21);
    assert.equal(toolUpdates, 1);
    setItems(current => current.map(item => item.id === 2 ? { ...item, result: 'done' } : item));
    rows();
    assert.equal(toolUpdates, 2);
    assert.equal(created, 2);
    setItems(current => current.filter(item => item.id !== 1));
    rows();
    assert.equal(destroyed, 1);
  });
});

test('replacing and reordering transcript items retains identities by item ID', t => {
  const utils = loadModule('../src/lib/utils.ts');
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', { '@/lib/utils': utils });
  mount(t, () => {
    const [items, setItems] = createTranscriptItems([{ id: 1, text: 'a' }, { id: 2, text: 'b' }]);
    const first = items()[0];
    const second = items()[1];
    setItems([{ id: 2, text: 'updated' }, { id: 1, text: 'a' }]);
    assert.equal(items()[0], second);
    assert.equal(items()[1], first);
    assert.equal(items()[0].text, 'updated');
    setItems([]);
    assert.equal(items().length, 0);
  });
});

test('persisted transcripts do not share mutable data with the previous local store', t => {
  const utils = loadModule('../src/lib/utils.ts');
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', { '@/lib/utils': utils });
  mount(t, () => {
    const [local, setLocal] = createTranscriptItems([{ id: 1, type: 'message', text: 'initial', attachments: [{ name: 'original' }] }]);
    const [persisted, setPersisted] = createTranscriptItems(local());
    setPersisted(current => current.map(item => ({ ...item, text: 'streaming', attachments: [{ name: 'updated' }] })));
    assert.equal(local()[0].text, 'initial');
    assert.equal(local()[0].attachments[0].name, 'original');
    setLocal([]);
    assert.equal(persisted().length, 1);
    assert.equal(persisted()[0].text, 'streaming');
  });
});

test('message chunks update only their rows and remain correct after snapshot reordering and removal', t => {
  const utils = loadModule('../src/lib/utils.ts');
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', { '@/lib/utils': utils });
  mount(t, () => {
    const initial = [
      { id: 1, type: 'message', role: 'assistant', text: 'first' },
      { id: 2, type: 'message', role: 'assistant', text: 'second' },
      { id: 3, type: 'tool', name: 'read', args: {}, result: null },
    ];
    const [items, setItems, appendChunks] = createTranscriptItems(initial);
    const first = items()[0];
    const second = items()[1];
    let mounted = 0;
    let destroyed = 0;
    let observed = 0;
    let toolUpdates = 0;
    const rows = solid.mapArray(items, item => {
      mounted += 1;
      solid.onCleanup(() => destroyed += 1);
      return item;
    });
    solid.createComputed(() => { first.text; second.text; observed += 1; });
    solid.createComputed(() => { items()[2]?.result; toolUpdates += 1; });
    rows();
    appendChunks(new Map([[1, '-a'], [2, '-b'], [3, 'ignored'], [99, 'missing']]));
    assert.equal(first.text, 'first-a');
    assert.equal(second.text, 'second-b');
    assert.equal(observed, 2, 'multiple chunks should notify shared consumers once');
    assert.equal(toolUpdates, 1);
    assert.equal(initial[0].text, 'first', 'streaming must not mutate the source snapshot');
    assert.equal(mounted, 3);

    setItems([initial[2], { ...initial[1], text: 'replaced' }, { ...initial[0], text: 'reset' }]);
    rows();
    appendChunks(new Map([[1, '-after-reorder'], [2, '-after-reorder']]));
    assert.equal(items()[1], second);
    assert.equal(items()[2], first);
    assert.equal(first.text, 'reset-after-reorder');
    assert.equal(second.text, 'replaced-after-reorder');
    assert.equal(mounted, 3);

    setItems(current => current.filter(item => item.id !== 1));
    rows();
    appendChunks(new Map([[1, 'removed'], [2, '-after-removal']]));
    assert.equal(items().length, 2);
    assert.equal(second.text, 'replaced-after-reorder-after-removal');
    assert.equal(destroyed, 1);
    setItems([]);
    appendChunks(new Map([[2, 'stale']]));
    assert.equal(items().length, 0);
  });
});

test('direct transcript writes preserve history and maintain the ID index after snapshots', t => {
  const utils = loadModule('../src/lib/utils.ts');
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', { '@/lib/utils': utils });
  mount(t, () => {
    const [items, setItems, appendChunks, appendItem, replaceMessage] = createTranscriptItems([
      { id: 1, type: 'message', role: 'assistant', text: 'history' },
    ]);
    const first = items()[0];
    let historyUpdates = 0;
    solid.createComputed(() => { first.text; historyUpdates += 1; });
    const next = { id: 2, type: 'message', role: 'assistant', text: '', attachments: [{ name: 'original' }] };
    appendItem(next);
    const second = items()[1];
    appendChunks(new Map([[2, 'delta']]));
    replaceMessage(2, 'final');
    assert.equal(items()[0], first);
    assert.equal(items()[1], second);
    assert.equal(second.text, 'final');
    assert.equal(next.text, '');
    next.attachments[0].name = 'external mutation';
    assert.equal(second.attachments[0].name, 'original');
    assert.equal(historyUpdates, 1);

    setItems([{ ...next, text: 'snapshot' }, { id: 3, type: 'tool', name: 'read', result: null }]);
    replaceMessage(1, 'removed');
    replaceMessage(3, 'not a message');
    replaceMessage(2, 'reordered');
    appendItem({ id: 4, type: 'message', role: 'assistant', text: 'new' });
    appendChunks(new Map([[4, ' chunk']]));
    assert.equal(items()[0], second);
    assert.equal(second.text, 'reordered');
    assert.equal(items()[1].text, undefined);
    assert.equal(items()[2].text, 'new chunk');
    setItems([]);
    appendItem({ id: 5, type: 'message', role: 'assistant', text: '' });
    replaceMessage(4, 'stale');
    replaceMessage(5, 'fresh');
    assert.equal(items().length, 1);
    assert.equal(items()[0].text, 'fresh');
  });
});

test('replay text replacements update reasoning without replacing its row', t => {
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', {
    '@/lib/utils': loadModule('../src/lib/utils.ts'),
  });
  mount(t, () => {
    const [items, , , , replaceMessage] = createTranscriptItems([
      { id: 1, type: 'thinking', text: 'Saved reasoning' },
    ]);
    const row = items()[0];
    replaceMessage(1, 'Saved reasoning with more context');
    assert.equal(items()[0], row);
    assert.equal(row.text, 'Saved reasoning with more context');
  });
});

test('streaming selection notifies only the active rows in a long transcript', t => {
  const utils = loadModule('../src/lib/utils.ts');
  const { createTranscriptItems } = loadModule('../src/lib/chatStreamStore.ts', { '@/lib/utils': utils });
  const { useStreamingTranscriptItem } = loadModule('../src/lib/useStreamingTranscriptItem.ts');
  mount(t, () => {
    const [items, setItems, appendChunks, appendItem] = createTranscriptItems(
      Array.from({ length: 1000 }, (_, id) => ({ id, type: 'message', role: 'assistant', text: 'history' })),
    );
    const [streaming, setStreaming] = solid.createSignal(false);
    const selected = useStreamingTranscriptItem(items, streaming);
    const updates = new Map();
    const rows = solid.mapArray(items, item => {
      solid.createComputed(() => {
        selected(item.id);
        updates.set(item.id, (updates.get(item.id) || 0) + 1);
      });
      return item;
    });
    solid.createComputed(rows);
    setStreaming(true);
    assert.equal(selected(999), true);
    assert.equal(updates.get(999), 2);
    for (let i = 0; i < 50; i += 1) appendChunks(new Map([[999, ' delta']]));
    assert.equal(updates.get(999), 2, 'text changes must not recalculate streaming selection');
    appendItem({ id: 1000, type: 'tool', name: 'read', args: {}, result: null });
    assert.equal(selected(999), false);
    assert.equal(selected(1000), false);
    assert.equal(updates.get(999), 3);
    appendItem({ id: 1001, type: 'message', role: 'assistant', text: 'next' });
    assert.equal(selected(1001), true);
    setStreaming(false);
    assert.equal(selected(1001), false);
    for (let id = 0; id < 999; id += 1) assert.equal(updates.get(id), 1);
    assert.equal(updates.get(1000), 1);
    setItems([{ id: 2000, type: 'message', role: 'user', text: 'new thread' }]);
    setStreaming(true);
    assert.equal(selected(2000), false);
    setItems([]);
    assert.equal(selected(1001), false);
  });
});

test('buffered chunks stay isolated by thread and authoritative replacements discard pending appends', t => {
  const utils = loadModule('../src/lib/utils.ts');
  const streams = loadModule('../src/lib/chatStreamStore.ts', { '@/lib/utils': utils });
  const timers = new Map();
  let nextTimer = 0;
  const { useChatStreams } = loadModule('../src/lib/useChatStreams.ts', {
    '@/components/Transcript': {},
    '@/lib/chatStreamStore': streams,
    '@/lib/generatedImages': {},
    '@/lib/thinkingDurations': loadModule('../src/lib/thinkingDurations.ts'),
  }, {
    window: {
      setTimeout: callback => { const id = ++nextTimer; timers.set(id, callback); return id; },
      clearTimeout: id => timers.delete(id),
    },
  });
  mount(t, () => {
    let scrolls = 0;
    let unmounting = false;
    const chat = useChatStreams({
      scroll: { scrollToBottom: () => scrolls += 1 },
      getCurrentThreadId: () => 'first',
      getIsUnmounting: () => unmounting,
    });
    const localId = chat.appendItem({ type: 'message', role: 'assistant', text: '' }, 'none');
    chat.updateMessage(localId, 'buffered');
    chat.updateMessage(localId, ' text');
    assert.equal(chat.items()[0].text, '');
    assert.equal(timers.size, 1);
    chat.flushPendingMessageChunks();
    assert.equal(chat.items()[0].text, 'buffered text');
    assert.equal(timers.size, 0);

    chat.updateMessage(localId, 'discarded');
    chat.replaceMessage(localId, 'authoritative');
    chat.flushPendingMessageChunks();
    assert.equal(chat.items()[0].text, 'authoritative');
    chat.updateMessage(localId, 'removed');
    chat.removeItem(localId);
    chat.flushPendingMessageChunks();
    assert.equal(chat.items().length, 0);

    const first = streams.getOrCreateStreamSignals('first', [{ id: 10, type: 'message', text: 'A' }]);
    const second = streams.getOrCreateStreamSignals('second', [{ id: 20, type: 'message', text: 'B' }]);
    chat.setCurrentStreamThreadId('first');
    const backgroundId = chat.appendItem({ type: 'message', role: 'assistant', text: 'background' }, 'none', 'second');
    chat.replaceMessage(backgroundId, 'background final', 'second');
    assert.equal(second.items[0]()[1].text, 'background final');
    assert.equal(first.items[0]().length, 1);
    scrolls = 0;
    chat.updateMessage(10, '-one');
    chat.updateMessage(20, '-two', 'second');
    chat.flushPendingMessageChunks();
    assert.equal(first.items[0]()[0].text, 'A-one');
    assert.equal(second.items[0]()[0].text, 'B-two');
    assert.equal(scrolls, 1, 'background thread updates must not scroll the visible thread');
    unmounting = true;
    chat.updateMessage(10, '-after-navigation', 'first');
    chat.flushPendingMessageChunks();
    assert.equal(first.items[0]()[0].text, 'A-one-after-navigation');
    assert.equal(scrolls, 1);
    assert.equal(timers.size, 0);
  });
});

function loadWorkspaceGroups() {
  const threads = loadModule('../src/lib/chatThreads.ts', {
    '@/components/Transcript': {},
    '@/lib/userInputRequest': {},
    '@/lib/generatedImages': {},
    '@/lib/workspaceConstants': { NO_WORKSPACE_KEY: 'none', NO_WORKSPACE_LABEL: 'No workspace' },
    '@/lib/thinkingDurations': loadModule('../src/lib/thinkingDurations.ts'),
    '@/lib/toolCallDisplay': loadModule('../src/lib/toolCallDisplay.ts'),
    '@/lib/workspace': { isNoWorkspace: workspace => workspace?.execution?.metadata?.no_workspace === true || workspace?.execution?.metadata?.temp === true },
  });
  return loadModule('../src/lib/useThreadWorkspaceGroups.ts', {
    '@/lib/chatThreads': threads,
    '@/lib/utils': loadModule('../src/lib/utils.ts'),
  }).useThreadWorkspaceGroups;
}

test('history refreshes retain group and thread rows while updating labels, order and titles', t => {
  const useThreadWorkspaceGroups = loadWorkspaceGroups();
  mount(t, () => {
    const initial = [
      { thread_id: 'a', title: 'A', workspace_key: 'one', workspace_label: 'One' },
      { thread_id: 'b', title: 'B', workspace_key: 'one', workspace_label: 'One' },
      { thread_id: 'c', title: 'C', workspace_key: 'two', workspace_label: 'Two' },
    ];
    const [threads, setThreads] = solid.createSignal(initial);
    const groups = useThreadWorkspaceGroups(threads);
    const firstGroup = groups()[0];
    const firstThread = firstGroup.threads[0];
    const secondThread = firstGroup.threads[1];
    let groupMounts = 0;
    let groupDisposals = 0;
    let threadMounts = 0;
    let threadDisposals = 0;
    let renderedTitle;
    const rows = solid.mapArray(groups, group => {
      groupMounts += 1;
      solid.onCleanup(() => groupDisposals += 1);
      return solid.mapArray(() => group.threads, thread => {
        threadMounts += 1;
        solid.onCleanup(() => threadDisposals += 1);
        if (thread.thread_id === 'a') solid.createComputed(() => renderedTitle = thread.title);
        return thread;
      });
    });
    solid.createComputed(() => rows().forEach(groupRows => groupRows()));
    setThreads([
      { ...initial[2] },
      { ...initial[1], workspace_label: 'Renamed workspace' },
      { ...initial[0], title: 'Renamed thread', workspace_label: 'Renamed workspace' },
    ]);
    assert.equal(groups()[1], firstGroup);
    assert.equal(firstGroup.label, 'Renamed workspace');
    assert.equal(firstGroup.threads[0], secondThread);
    assert.equal(firstGroup.threads[1], firstThread);
    assert.equal(renderedTitle, 'Renamed thread');
    assert.equal(initial[0].title, 'A');
    assert.equal(groupMounts, 2);
    assert.equal(threadMounts, 3);
    assert.equal(groupDisposals, 0);
    assert.equal(threadDisposals, 0);

    setThreads([{ ...initial[0], title: 'Still here' }]);
    assert.equal(groups()[0], firstGroup);
    assert.equal(firstGroup.threads[0], firstThread);
    assert.equal(groupDisposals, 1);
    assert.equal(threadDisposals, 2);
    setThreads([]);
    assert.equal(groups().length, 0);
    assert.equal(groupDisposals, 2);
    assert.equal(threadDisposals, 3);
  });
});

test('history groups track workspace moves and repository metadata without sharing source objects', t => {
  const useThreadWorkspaceGroups = loadWorkspaceGroups();
  mount(t, () => {
    const source = { thread_id: 'a', title: 'A', workspace_key: 'one', workspace_label: 'One', workspace: { scope: { kind: 'local' } } };
    const [threads, setThreads] = solid.createSignal([source]);
    const groups = useThreadWorkspaceGroups(threads);
    const original = groups()[0];
    setThreads([{ ...source, workspace: { scope: { kind: 'github' } } }]);
    assert.equal(groups()[0], original);
    assert.equal(original.isRepo, true);
    assert.equal(source.workspace.scope.kind, 'local');
    setThreads([{ ...source, workspace_key: 'two', workspace_label: 'Two' }]);
    assert.equal(groups()[0].key, 'two');
    assert.equal(groups()[0].threads[0].thread_id, 'a');
    setThreads([source]);
    assert.notEqual(groups()[0], original, 'removed groups must be released before being reintroduced');
  });
});

function sessionFixture() {
  const connections = [];
  const events = [];
  const timers = new Map();
  let nextTimer = 0;
  class EventSource {
    static CLOSED = 2;
    readyState = 1;
    listeners = new Map();
    closed = false;
    constructor(url) { this.url = url; connections.push(this); }
    addEventListener(name, listener) { this.listeners.set(name, listener); }
    emit(name, data) { this.listeners.get(name)?.({ data: JSON.stringify(data) }); }
    close() { this.closed = true; this.readyState = 2; }
  }
  const constants = loadModule('../src/lib/eventConstants.ts');
  const module = loadModule('../src/lib/sessionStore.ts', {
    '@/lib/endpoints': { SSE_URLS: { sessions: '/sessions' } },
    '@/lib/eventConstants': constants,
    '@/lib/schedulerSessions': loadModule('../src/lib/schedulerSessions.ts'),
    '@/lib/uiConstants': { SSE_RECONNECT_DELAY_MS: 10 },
  }, {
    EventSource,
    CustomEvent: class { constructor(type, { detail }) { this.type = type; this.detail = detail; } },
    window: {
      dispatchEvent: event => events.push(event),
      setTimeout: fn => { const id = ++nextTimer; timers.set(id, fn); return id; },
      clearTimeout: id => timers.delete(id),
    },
  });
  return { ...module, connections, events, timers, ...constants };
}

test('session consumers share one connection and release it after the final cleanup', t => {
  const f = sessionFixture();
  const first = mount(t, () => f.useSessions());
  const second = mount(t, () => f.useSessions());
  assert.equal(f.connections.length, 1);
  const session = { session_id: 'a', thread_id: 'thread-a', agent_name: 'default' };
  f.connections[0].emit(f.SESSION_EVENTS.SESSION_STARTED, session);
  assert.equal(first.value.sessions()[0], second.value.sessions()[0]);
  assert.equal(f.events.filter(event => event.type === f.CUSTOM_DOM_EVENTS.SESSION_STARTED).length, 1);
  const row = first.value.sessions()[0];
  f.connections[0].emit(f.SESSION_EVENTS.SESSION_UPDATED, { ...session, agent_name: 'updated' });
  assert.equal(first.value.sessions()[0], row);
  assert.equal(row.agent_name, 'updated');
  first.dispose();
  assert.equal(f.connections[0].closed, false);
  second.dispose();
  assert.equal(f.connections[0].closed, true);
});

test('scheduler session updates do not announce sidebar threads', t => {
  const f = sessionFixture();
  const consumer = mount(t, () => f.useSessions());
  const scheduled = { session_id: 'run', thread_id: 'thread-run', platform: 'bg', agent_name: 'scheduler' };
  f.connections[0].emit(f.SESSION_EVENTS.SESSION_STARTED, scheduled);
  f.connections[0].emit(f.SESSION_EVENTS.SESSION_UPDATED, { ...scheduled, current_step: 'tool' });
  assert.equal(consumer.value.sessions().length, 1);
  assert.equal(f.events.filter(event => event.type === f.CUSTOM_DOM_EVENTS.SESSION_UPDATED).length, 1);
  assert.equal(f.events.filter(event => event.type === f.CUSTOM_DOM_EVENTS.THREAD_START_RUNNING).length, 0);
  f.connections[0].emit(f.SESSION_EVENTS.SESSION_UPDATED, { session_id: 'chat', thread_id: 'thread-chat', platform: 'dashboard', agent_name: 'default' });
  assert.equal(f.events.filter(event => event.type === f.CUSTOM_DOM_EVENTS.THREAD_START_RUNNING).length, 1);
});

test('session reconnect timers are cancelled when consumers leave', t => {
  const f = sessionFixture();
  const consumer = mount(t, () => f.useSessions());
  f.connections[0].readyState = 2;
  f.connections[0].onerror();
  assert.equal(f.timers.size, 1);
  consumer.dispose();
  assert.equal(f.timers.size, 0);
  const next = mount(t, () => f.useSessions());
  assert.equal(f.connections.length, 2);
  f.connections[0].emit(f.SESSION_EVENTS.SNAPSHOT, { sessions: [{ session_id: 'stale' }] });
  assert.equal(next.value.sessions().length, 0);
});

test('cached home sessions cannot overwrite newer live session data', t => {
  const f = sessionFixture();
  mount(t, () => f.useSessions());
  f.connections[0].emit(f.SESSION_EVENTS.SNAPSHOT, { sessions: [] });
  const home = mount(t, () => f.useSessions([{ session_id: 'stale', thread_id: 'old' }]));
  assert.equal(home.value.sessions().length, 0);
});

test('workspace runtime events and reconnect snapshots refresh shared workspace consumers', t => {
  const f = sessionFixture();
  mount(t, () => f.useSessions());
  f.connections[0].emit(f.SESSION_EVENTS.WORKSPACE_RUNTIME_CHANGED, { project_workspace_id: 8, phase: 'completed' });
  assert.equal(f.events.find(event => event.type === f.CUSTOM_DOM_EVENTS.WORKSPACE_RUNTIME_CHANGED).detail.project_workspace_id, 8);
  assert.ok(f.events.some(event => event.type === f.CUSTOM_DOM_EVENTS.THREADS_CHANGED));
  const count = f.events.length;
  f.connections[0].emit(f.SESSION_EVENTS.SNAPSHOT, { sessions: [] });
  assert.ok(f.events.slice(count).some(event => event.type === f.CUSTOM_DOM_EVENTS.WORKSPACE_RUNTIME_CHANGED));
  assert.ok(f.events.slice(count).some(event => event.type === f.CUSTOM_DOM_EVENTS.SESSIONS_RECONNECTED));
  f.connections[0].emit(f.SESSION_EVENTS.BROWSER_SESSION_CHANGED, { thread_id: 'browser-thread' });
  f.connections[0].emit(f.SESSION_EVENTS.COMPUTER_SESSION_CHANGED, { backend: 'instabox', locator: 'machine' });
  assert.equal(f.events.find(event => event.type === f.CUSTOM_DOM_EVENTS.BROWSER_SESSION_CHANGED).detail.thread_id, 'browser-thread');
  assert.equal(f.events.find(event => event.type === f.CUSTOM_DOM_EVENTS.COMPUTER_SESSION_CHANGED).detail.locator, 'machine');
  f.connections[0].emit(f.SESSION_EVENTS.WORKSPACE_FILES_CHANGED, { project_id: 7, project_workspace_id: 8 });
  assert.equal(f.events.findLast(event => event.type === f.CUSTOM_DOM_EVENTS.WORKSPACE_CHANGED).detail.project_workspace_id, 8);
});

function runtimeFixture() {
  const listeners = new Map();
  const documentListeners = new Map();
  const document = {
    visibilityState: 'visible',
    addEventListener: (name, handler) => documentListeners.set(name, handler),
    removeEventListener: name => documentListeners.delete(name),
  };
  const timers = new Map();
  const intervals = new Map();
  const applied = [], sent = [], reads = [];
  let nextTimer = 0;
  let result = { kind: 'shared', workspace: {
    project_id: 7, project_workspace_id: 8, runtime_generation: 1,
    execution: { backend: 'local', locator: '/original' },
  }, runtime: { status: 'ready', generation: 1, transition: null } };
  let read = async () => result;
  const constants = loadModule('../src/lib/eventConstants.ts');
  const refresh = loadModule('../src/lib/workspaceRefresh.ts');
  const module = loadModule('../src/lib/useWorkspaceRuntime.ts', {
    '@/lib/api': { apiFetch: (...args) => { reads.push(args); return read(...args); }, postJson: async (path, body) => {
      sent.push({ path, body });
      return { transition: { operation_id: 'switch', phase: 'saving', target_backend: body.backend } };
    } }, '@/lib/eventConstants': constants, '@/lib/workspaceRefresh': refresh,
  }, { document, AbortController, window: {
    addEventListener: (name, handler) => listeners.set(name, handler),
    removeEventListener: name => listeners.delete(name),
    setInterval: (handler, delay) => { const id = ++nextTimer; timers.set(id, handler); intervals.set(id, delay); return id; },
    clearInterval: id => { timers.delete(id); intervals.delete(id); },
    setTimeout: (handler, delay) => { const id = ++nextTimer; timers.set(id, () => { timers.delete(id); intervals.delete(id); return handler(); }); intervals.set(id, delay); return id; },
    clearTimeout: id => { timers.delete(id); intervals.delete(id); },
  } });
  return { ...module, ...constants, listeners, document, documentListeners, timers, intervals, applied, sent, reads,
    flushEvents: () => { for (const [id, handler] of [...timers]) if (intervals.get(id) === 300) handler(); },
    apply: binding => applied.push(binding), setRead: value => { read = value; }, setResult: value => { result = value; }, getResult: () => result };
}

for (const { name, threadId, projectId, detail } of [
  { name: 'thread_id', threadId: 'thread', detail: { thread_id: 'thread', project_id: 7, project_workspace_id: 8 } },
  { name: 'threadId', threadId: 'thread', detail: { threadId: 'thread', project_id: 7, project_workspace_id: 8 } },
  { name: 'draft project', threadId: '', projectId: 7, detail: { project_id: 7, project_workspace_id: 8 } },
]) {
  test(`runtime events recover a failed initial read for ${name}`, async t => {
    const f = runtimeFixture();
    f.setRead(async () => { throw new Error('Disconnected'); });
    const { value } = mount(t, () => f.useWorkspaceRuntime(() => threadId, f.apply, () => projectId));
    await tick();
    assert.equal(f.reads.length, 1);
    assert.equal(value.payload().workspace, null);
    assert.equal(f.timers.size, 0);

    f.setRead(async () => f.getResult());
    f.listeners.get(f.CUSTOM_DOM_EVENTS.WORKSPACE_RUNTIME_CHANGED)({ detail: {
      thread_id: 'other', project_id: 99, project_workspace_id: 99,
    } });
    f.flushEvents();
    await tick();
    assert.equal(f.reads.length, 1, 'unrelated events must not retry the request');

    f.listeners.get(f.CUSTOM_DOM_EVENTS.WORKSPACE_RUNTIME_CHANGED)({ detail });
    f.listeners.get(f.CUSTOM_DOM_EVENTS.WORKSPACE_FILES_CHANGED)({ detail });
    f.flushEvents();
    await tick();
    assert.equal(f.reads.length, 2, 'matching events coalesce into one recovery request');
    assert.deepEqual(value.payload().workspace, f.getResult().workspace);
    assert.equal(f.applied.length, 1);
    assert.deepEqual([...f.intervals.values()], [60000], 'polling resumes after recovery');
  });
}

test('runtime events follow the current conversation to a different workspace', async t => {
  const f = runtimeFixture();
  const { value } = mount(t, () => f.useWorkspaceRuntime(() => 'thread', f.apply));
  await tick();
  const workspace = { ...f.getResult().workspace, project_workspace_id: 9,
    execution: { backend: 'daytona', locator: 'new-sandbox' } };
  f.setResult({ ...f.getResult(), workspace });
  f.listeners.get(f.CUSTOM_DOM_EVENTS.WORKSPACE_RUNTIME_CHANGED)({ detail: {
    thread_id: 'thread', project_id: 7, project_workspace_id: 9,
  } });
  f.flushEvents();
  await tick();
  assert.equal(f.reads.length, 2);
  assert.deepEqual(value.payload().workspace, workspace);
  assert.deepEqual(f.applied.at(-1), workspace);
});

test('runtime switching retains accepted progress across a connection loss and applies the new generation', async t => {
  const f = runtimeFixture();
  const { value } = mount(t, () => f.useWorkspaceRuntime(() => 'thread', f.apply));
  await tick();
  assert.equal(value.payload().workspace.runtime_generation, 1);
  f.setRead(async () => { throw new Error('Disconnected'); });
  await value.switchBackend('daytona');
  assert.equal(value.busy(), true);
  assert.equal(f.sent[0].body.expected_generation, 1);
  assert.equal(f.timers.size, 1);
  assert.deepEqual([...f.intervals.values()], [2000]);
  const binding = { ...f.getResult().workspace, runtime_generation: 2, execution: { backend: 'daytona', locator: 'new-sandbox' } };
  f.setRead(async () => ({ workspace: binding, kind: 'shared', runtime: { status: 'ready', generation: 2,
    transition: { operation_id: 'switch', phase: 'completed', target_backend: 'daytona' } } }));
  f.listeners.get(f.CUSTOM_DOM_EVENTS.WORKSPACE_RUNTIME_CHANGED)({ detail: { project_workspace_id: 8 } });
  f.flushEvents();
  await tick();
  assert.equal(value.busy(), false);
  assert.equal(f.applied.at(-1).execution.locator, 'new-sandbox');
  assert.equal(f.timers.size, 1);
  assert.deepEqual([...f.intervals.values()], [60000]);
});

test('storage polling refreshes save state without resetting the working location', async t => {
  const f = runtimeFixture();
  const { value, dispose } = mount(t, () => f.useWorkspaceRuntime(() => 'thread', f.apply));
  await tick();
  assert.equal(f.applied.length, 1);
  assert.deepEqual([...f.intervals.values()], [60000]);
  f.setResult({ ...f.getResult(), persistence: { status: 'error', last_error: 'Disk full' },
    workspace_name: 'main', local_link: { path: '/original', status: 'pending' } });
  [...f.timers.values()][0]();
  await tick();
  assert.equal(value.payload().persistence.status, 'error');
  assert.equal(value.payload().workspace_name, 'main');
  assert.equal(value.payload().local_link.path, '/original');
  assert.equal(f.applied.length, 1);
  assert.equal(f.timers.size, 1);
  assert.deepEqual([...f.intervals.values()], [60000]);
  dispose();
  assert.equal(f.timers.size, 0);
});

test('runtime polling pauses in hidden tabs and refreshes on return and workspace events', async t => {
  const f = runtimeFixture();
  const { dispose } = mount(t, () => f.useWorkspaceRuntime(() => 'thread', f.apply));
  await tick();
  assert.equal(f.reads.length, 1);
  f.document.visibilityState = 'hidden';
  f.documentListeners.get('visibilitychange')();
  assert.equal(f.timers.size, 0);
  await tick();
  assert.equal(f.reads.length, 1);
  f.document.visibilityState = 'visible';
  f.documentListeners.get('visibilitychange')();
  await tick();
  assert.equal(f.reads.length, 2);
  f.listeners.get(f.CUSTOM_DOM_EVENTS.WORKSPACE_FILES_CHANGED)({ detail: { project_workspace_id: 8 } });
  f.flushEvents();
  await tick();
  assert.equal(f.reads.length, 3);
  dispose();
  assert.equal(f.documentListeners.size, 0);
  assert.equal(f.timers.size, 0);
});

test('runtime status responses cannot overwrite a newly selected conversation', async t => {
  const f = runtimeFixture();
  let release;
  f.setRead(() => new Promise(resolve => { release = resolve; }));
  const { value, dispose } = mount(t, () => {
    const [thread, setThread] = solid.createSignal('first');
    return { runtime: f.useWorkspaceRuntime(thread, f.apply), setThread };
  });
  const releaseFirst = release;
  value.setThread('second');
  releaseFirst(f.getResult());
  await tick();
  assert.equal(f.applied.length, 0);
  release(f.getResult());
  await tick();
  assert.equal(f.applied.length, 1);
  dispose();
  assert.equal(f.listeners.size, 0);
});

test('runtime polling slows down when the workspace closes and filters unrelated file events', async t => {
  const f = runtimeFixture();
  const { value } = mount(t, () => {
    const [visible, setVisible] = solid.createSignal(true);
    return { setVisible, runtime: f.useWorkspaceRuntime(() => 'thread', f.apply, () => undefined, visible) };
  });
  await tick();
  assert.deepEqual([...f.intervals.values()], [60000]);
  value.setVisible(false);
  assert.deepEqual([...f.intervals.values()], [120000]);
  f.listeners.get(f.CUSTOM_DOM_EVENTS.WORKSPACE_FILES_CHANGED)({ detail: { thread_id: 'other' } });
  f.listeners.get(f.CUSTOM_DOM_EVENTS.WORKSPACE_FILES_CHANGED)({ detail: { project_workspace_id: 99 } });
  f.flushEvents();
  await tick();
  assert.equal(f.reads.length, 1);
  for (let index = 0; index < 3; index++) f.listeners.get(f.CUSTOM_DOM_EVENTS.WORKSPACE_FILES_CHANGED)({ detail: { project_workspace_id: 8 } });
  f.flushEvents();
  await tick();
  assert.equal(f.reads.length, 2);
});

test('Markdown consumers share a theme observer and clean it up together', t => {
  const observers = [];
  let isDark = false;
  const theme = loadModule('../src/lib/theme.ts', {}, {
    document: { documentElement: { classList: { contains: () => isDark } } },
    MutationObserver: class {
      disconnected = false;
      constructor(callback) { this.callback = callback; observers.push(this); }
      observe() {}
      disconnect() { this.disconnected = true; }
    },
  });
  const first = mount(t, () => theme.createDarkMode());
  const second = mount(t, () => theme.getSharedDarkMode());
  assert.equal(observers.length, 1);
  isDark = true;
  observers[0].callback();
  assert.equal(first.value(), true);
  assert.equal(second.value(), true);
  first.dispose();
  assert.equal(observers[0].disconnected, false);
  second.dispose();
  assert.equal(observers[0].disconnected, true);
});

function dataFixture() {
  const cache = new Map();
  const requests = [];
  const query = (fetcher, name) => {
    const read = path => {
      if (!cache.has(read.keyFor(path))) cache.set(read.keyFor(path), fetcher(path));
      return cache.get(read.keyFor(path));
    };
    read.keyFor = path => `${name}:${path}`;
    return read;
  };
  query.delete = key => cache.delete(key);
  const module = loadModule('../src/lib/dashboardData.ts', {
    '@solidjs/router': { query },
    '@/lib/dashboardCache': { trackDashboardCacheKey: () => {} },
    '@/lib/api': { apiFetch: path => new Promise((resolve, reject) => requests.push({ path, resolve, reject })) },
  });
  return { ...module, requests, query };
}

test('route preloading and initial resource loading share the same request', async t => {
  const f = dataFixture();
  f.preloadDashboardData('/config');
  const { value } = mount(t, () => f.useDashboardData('/config', { defer: true }));
  const loading = value.load();
  assert.equal(f.requests.length, 1);
  f.requests[0].resolve({ title: 'first' });
  await loading;
  await tick();
  assert.equal(value.data().title, 'first');
  const refresh = value.load();
  assert.equal(f.requests.length, 2);
  assert.equal(value.data().title, 'first');
  f.requests[1].resolve({ title: 'second' });
  await refresh;
  assert.equal(value.data().title, 'second');
});

test('failed resource refresh keeps existing content and allows a successful retry', async t => {
  const f = dataFixture();
  const { value } = mount(t, () => f.useDashboardData('/config'));
  f.requests[0].resolve({ title: 'first' });
  await tick();
  const refresh = value.load();
  f.requests[1].reject(new Error('offline'));
  await refresh;
  assert.equal(value.data().title, 'first');
  assert.equal(value.error(), 'offline');
  const retry = value.load();
  f.requests[2].resolve({ title: 'recovered' });
  await retry;
  assert.equal(value.error(), '');
  assert.equal(value.data().title, 'recovered');
});

test('a response from an older resource path cannot overwrite the current page', async t => {
  const f = dataFixture();
  let setPath;
  const { value } = mount(t, () => {
    const [path, update] = solid.createSignal('/first');
    setPath = update;
    return f.useDashboardData(path);
  });
  setPath('/second');
  f.requests[1].resolve({ title: 'second' });
  await tick();
  f.requests[0].reject(new Error('old failure'));
  await tick();
  assert.equal(value.data().title, 'second');
  assert.equal(value.error(), '');
});

test('resource cleanup ignores delayed failures and blocks further loads', async t => {
  const f = dataFixture();
  const { value, dispose } = mount(t, () => f.useDashboardData('/config'));
  dispose();
  f.requests[0].reject(new Error('late failure'));
  await tick();
  await value.load();
  assert.equal(value.error(), '');
  assert.equal(f.requests.length, 1);
});

test('catalog refresh performs a new request after its cache has been populated', async () => {
  const f = dataFixture();
  const catalog = loadModule('../src/lib/catalogStore.ts', {
    '@solidjs/router': { query: f.query },
    '@/lib/dashboardData': f,
  });
  const initial = catalog.fetchCatalog();
  f.requests[0].resolve({ backends: [{ name: 'local' }] });
  await initial;
  const refresh = catalog.refreshCatalog();
  await tick();
  assert.equal(f.requests.length, 2);
  assert.equal(catalog.getBackends().length, 1);
  f.requests[1].resolve({ backends: [{ name: 'local' }, { name: 'cloud' }] });
  await refresh;
  assert.equal(catalog.getBackends().length, 2);
});

test('a failed catalog request can be retried without reusing a rejected promise', async () => {
  const f = dataFixture();
  const catalog = loadModule('../src/lib/catalogStore.ts', {
    '@solidjs/router': { query: f.query },
    '@/lib/dashboardData': f,
  });
  const failed = catalog.fetchCatalog();
  f.requests[0].reject(new Error('offline'));
  await assert.rejects(failed, /offline/);
  const retry = catalog.fetchCatalog();
  assert.equal(f.requests.length, 2);
  f.requests[1].resolve({ backends: [] });
  await retry;
  assert.equal(catalog.getError(), null);
});

function loadSettingsHook(dashboard) {
  const source = readFileSync(new URL('../src/lib/settingsData.ts', import.meta.url), 'utf8');
  const ast = ts.createSourceFile('settingsData.ts', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
  const functionNames = new Set(['settingDraft', 'useSettingsData']);
  const functions = ast.statements.filter(node => ts.isFunctionDeclaration(node) && functionNames.has(node.name?.text));
  const { outputText } = ts.transpileModule(functions.map(node => node.getText(ast)).join('\n'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const exports = {};
  runInNewContext(outputText, {
    exports, structuredClone, JSON, ...solid, ...store,
    ...loadModule('../src/lib/modelProfiles.ts'),
    useDashboardData: dashboard,
    useToast: () => ({ showToast: () => {} }),
    settingsFromPayload: data => data.settings,
    typedValue: (info, value) => value,
    sameValue: loadModule('../src/lib/utils.ts').sameJsonValue,
    cloneValue: loadModule('../src/lib/utils.ts').cloneValue,
    sameJsonValue: loadModule('../src/lib/utils.ts').sameJsonValue,
  });
  return exports.useSettingsData;
}

test('settings payloads initialize drafts before reactive consumers observe them', async t => {
  const f = dataFixture();
  const useSettingsData = loadSettingsHook(f.useDashboardData);
  const snapshots = [];
  const { value } = mount(t, () => {
    const settings = useSettingsData('/config');
    solid.createComputed(() => {
      const payload = settings.data();
      if (payload) snapshots.push({
        first: settings.drafts().first,
        second: settings.drafts().second,
        pending: settings.pendingChanges().length,
      });
    });
    return settings;
  });
  const loading = value.load();
  f.requests[0].resolve({ settings: { first: { value: 'one' }, second: { value: 'two' } } });
  await loading;
  await tick();
  assert.ok(snapshots.length > 0);
  for (const snapshot of snapshots) {
    assert.deepEqual(snapshot, { first: 'one', second: 'two', pending: 0 });
  }
});

test('settings refresh updates clean drafts while preserving edits and removing obsolete keys', async t => {
  const f = dataFixture();
  const useSettingsData = loadSettingsHook(f.useDashboardData);
  const { value } = mount(t, () => useSettingsData('/config'));
  const loading = value.load();
  f.requests[0].resolve({ settings: {
    clean: { value: 'old' }, edited: { value: 'original' }, removed: { value: 'obsolete' },
  } });
  await loading;
  await tick();
  value.setDraft('edited', 'local edit');
  const refresh = value.load();
  f.requests[1].resolve({ settings: {
    clean: { value: 'new' }, edited: { value: 'server edit' }, added: { value: 'added' },
  } });
  await refresh;
  await tick();
  assert.equal(value.drafts().clean, 'new');
  assert.equal(value.drafts().edited, 'local edit');
  assert.equal(value.drafts().added, 'added');
  assert.equal(value.drafts().removed, undefined);
  assert.deepEqual(Array.from(value.pendingChanges(), change => change.key), ['edited']);
});

test('nested setting drafts preserve the server baseline, remove old keys, and restore correctly', t => {
  const serverValue = { old: true, model: { effort: 'low' } };
  const payload = { settings: { profile: { value: serverValue } } };
  const useSettingsData = loadSettingsHook(() => ({ data: () => payload, error: () => '', load: async () => {} }));
  const { value } = mount(t, () => useSettingsData('/config'));
  value.setDraft('profile', { model: { effort: 'high' } });
  assert.deepEqual(serverValue, { old: true, model: { effort: 'low' } });
  assert.equal(value.drafts().profile.old, undefined);
  assert.equal(value.pendingChanges().length, 1);
  value.restoreDraft('profile');
  assert.equal(value.drafts().profile.model.effort, 'low');
  assert.equal(value.pendingChanges().length, 0);
  value.setDraft('profile', { model: { effort: 'max' } });
  value.discardAll();
  assert.equal(value.drafts().profile.model.effort, 'low');
});

test('writes invalidate dashboard queries without clearing unrelated router caches', () => {
  const keys = new Set(['dashboard-config', 'dashboard-agents', 'unrelated']);
  const cache = loadModule('../src/lib/dashboardCache.ts', {
    '@solidjs/router': { query: { delete: key => keys.delete(key) } },
  });
  cache.trackDashboardCacheKey('dashboard-config');
  cache.trackDashboardCacheKey('dashboard-agents');
  cache.invalidateDashboardCache();
  assert.deepEqual([...keys], ['unrelated']);
  cache.invalidateDashboardCache();
  assert.deepEqual([...keys], ['unrelated']);
});

function loadAgentForm() {
  return loadModule('../src/pages/settings/agents/agentForm.ts', {
    '@/lib/utils': loadModule('../src/lib/utils.ts'),
  });
}

const acpToolsFixture = {
  acp_tools: [
    { name: 'view_file', description: 'Read a file in AGY.', always_enabled: false },
    { name: 'generate_image', description: 'Generate an image in AGY.', always_enabled: false },
    { name: 'manage_task', description: 'Required AGY task helper.', always_enabled: true },
    { name: 'send_message', description: 'Required AGY helper.', always_enabled: true },
  ],
  tool_groups: [
    { category: 'file', tools: ['list_dir'] },
    { category: 'image', tools: ['generate_image'] },
  ],
};

test('ACP defaults and legacy drafts normalize without marking an opened card dirty', () => {
  const { blankForm, cardToForm, agentFormPayload, isFormDirty, isToolSelected } = loadAgentForm();
  const fresh = blankForm('acp_agent');
  assert.equal(fresh.acp.tools, null);
  assert.equal(isToolSelected(fresh, 'acp:view_file', acpToolsFixture), true);
  const card = { name: 'legacy', graph_type: 'acp_agent', acp: {
    agent: 'antigravity-cli', agent_name: 'reviewer', use_default_tools: false, config_options: { model: 'custom' },
  } };
  const current = cardToForm(card);
  assert.deepEqual(current.acp, { agent: 'antigravity-cli', tools: [], config_options: { model: 'custom' } });
  assert.equal(isFormDirty(current, cardToForm(card)), false);
  assert.equal(isToolSelected(current, 'acp:view_file', acpToolsFixture), false);
  assert.equal(isToolSelected(current, 'acp:send_message', acpToolsFixture), true);
  assert.deepEqual(agentFormPayload({ ...current, acp: card.acp }).acp, current.acp);
  assert.equal(card.acp.use_default_tools, false);
  assert.equal(cardToForm({ ...card, acp: { ...card.acp, tools: null } }).acp.tools, null);
});

test('native ACP tools have distinct catalog identities and never enter K41 tool payloads', () => {
  const { blankForm, buildToolGroups, setToolSelection, isToolSelected, agentFormPayload } = loadAgentForm();
  const groups = buildToolGroups(acpToolsFixture, [], true);
  assert.deepEqual(groups[0], { category: 'acp', tools: ['acp:view_file', 'acp:generate_image', 'acp:manage_task', 'acp:send_message'] });
  assert.equal(buildToolGroups(acpToolsFixture, [], false).some(group => group.category === 'acp'), false);
  const form = { ...blankForm('acp_agent'), tools: ['generate_image'], tool_configs: { generate_image: { model: 'custom' } } };
  const partial = setToolSelection(form, ['acp:generate_image'], false, acpToolsFixture);
  assert.deepEqual(partial.acp.tools, ['view_file']);
  assert.equal(isToolSelected(partial, 'generate_image', acpToolsFixture), true);
  assert.equal(isToolSelected(partial, 'acp:generate_image', acpToolsFixture), false);
  assert.deepEqual(partial.tool_configs, form.tool_configs);
  const cleared = setToolSelection(partial, groups[0].tools, false, acpToolsFixture);
  assert.deepEqual(cleared.acp.tools, []);
  assert.equal(isToolSelected(cleared, 'acp:send_message', acpToolsFixture), true);
  assert.deepEqual(cleared.tools, ['generate_image']);
  assert.equal(setToolSelection(cleared, groups[0].tools, true, acpToolsFixture).acp.tools, null);
  const payload = agentFormPayload({ ...partial, tools: [...partial.tools, 'acp:generate_image'] });
  assert.deepEqual(payload.tools, ['generate_image']);
  assert.deepEqual(payload.acp.tools, ['view_file']);
  const manualCleared = setToolSelection(partial, ['generate_image'], false, acpToolsFixture);
  assert.deepEqual(manualCleared.tool_configs, {});
  assert.deepEqual(manualCleared.acp, partial.acp);
  assert.equal(form.acp.tools, null);
});

test('OpenCode cards use the OpenCode native tool catalog instead of the AGY one', () => {
  const { blankForm, buildToolGroups, setToolSelection, isToolSelected, acpCatalog } = loadAgentForm();
  const payload = {
    ...acpToolsFixture,
    acp_unavailable_tools: ['ask_user'],
    acp_opencode_tools: [
      { name: 'read', description: 'Read files.', always_enabled: false, default_enabled: true },
      { name: 'shell', description: 'Run commands.', always_enabled: false, default_enabled: true },
      { name: 'execute', description: 'Code Mode.', always_enabled: false, default_enabled: false },
      { name: 'skill', description: 'Load a skill (native).', always_enabled: false, default_enabled: false },
    ],
    tool_groups: [
      { category: 'skill', tools: ['skill'] },
    ],
  };
  const groups = buildToolGroups(payload, [], true, 'opencode');
  assert.deepEqual(groups[0], { category: 'acp', tools: ['acp:read', 'acp:shell', 'acp:execute', 'acp:skill'] });
  // K41's skill tool stays selectable beside OpenCode's native skill tool.
  assert.deepEqual(groups[1], { category: 'skill', tools: ['skill'] });
  assert.deepEqual(acpCatalog(payload, 'opencode').map((tool) => tool.name), ['read', 'shell', 'execute', 'skill']);
  const bothSkills = {
    ...blankForm('acp_agent'), tools: ['skill'],
    acp: { agent: 'opencode', tools: ['skill'], config_options: {} },
  };
  assert.equal(isToolSelected(bothSkills, 'skill', payload), true);
  assert.equal(isToolSelected(bothSkills, 'acp:skill', payload), true);
  const nativeSkillOff = setToolSelection(bothSkills, ['acp:skill'], false, payload);
  assert.equal(isToolSelected(nativeSkillOff, 'acp:skill', payload), false);
  assert.equal(isToolSelected(nativeSkillOff, 'skill', payload), true);
  const k41SkillOff = setToolSelection(bothSkills, ['skill'], false, payload);
  assert.equal(isToolSelected(k41SkillOff, 'skill', payload), false);
  assert.equal(isToolSelected(k41SkillOff, 'acp:skill', payload), true);
  const form = { ...blankForm('acp_agent'), acp: { agent: 'opencode', tools: ['read'], config_options: {} } };
  assert.equal(isToolSelected(form, 'acp:read', payload), true);
  assert.equal(isToolSelected(form, 'acp:shell', payload), false);
  assert.equal(isToolSelected(form, 'acp:view_file', payload), false);
  const cleared = setToolSelection(form, ['acp:read'], false, payload);
  assert.deepEqual(cleared.acp.tools, []);
  // tools=null means the OpenCode default subset (read+shell), not everything:
  // selecting the defaults collapses back to null, selecting all stays explicit.
  const defaulted = { ...blankForm('acp_agent'), acp: { agent: 'opencode', tools: null, config_options: {} } };
  assert.equal(isToolSelected(defaulted, 'acp:read', payload), true);
  assert.equal(isToolSelected(defaulted, 'acp:execute', payload), false);
  assert.deepEqual(setToolSelection(defaulted, ['acp:read'], false, payload).acp.tools, ['shell']);
  assert.equal(setToolSelection(cleared, ['acp:read', 'acp:shell'], true, payload).acp.tools, null);
  assert.deepEqual(
    setToolSelection(cleared, ['acp:read', 'acp:shell', 'acp:execute'], true, payload).acp.tools,
    ['execute', 'read', 'shell'],
  );
});

test('legacy delegation tools are hidden without making a newly opened agent dirty', () => {
  const { cardToForm, isFormDirty, buildToolGroups } = loadAgentForm();
  const card = { name: 'parent', tools: ['delegate_task', 'read'], sub_agents: ['child'] };
  const current = cardToForm(card);
  const initial = cardToForm(card);
  assert.deepEqual(current.tools, ['read']);
  assert.deepEqual(current.sub_agents, ['child']);
  assert.equal(isFormDirty(current, initial), false);
  const payload = { tool_groups: [
    { category: 'agent', tools: ['delegate_task'] },
    { category: 'coding', tools: ['read', 'delegate_task'] },
  ] };
  assert.deepEqual(buildToolGroups(payload, [...card.tools, 'custom', 'mcp__test__read']), [
    { category: 'coding', tools: ['read'] },
    { category: 'unknown', tools: ['custom'] },
  ]);
  assert.deepEqual(card.tools, ['delegate_task', 'read']);
  assert.deepEqual(payload.tool_groups[0].tools, ['delegate_task']);
});

test('agent save payload removes automatic delegation even from an older draft', () => {
  const { blankForm, agentFormPayload } = loadAgentForm();
  const form = {
    ...blankForm('react_agent'), tools: ['read', 'delegate_task'], sub_agents: ['child'],
    tool_configs: { read: { setting: true }, delegate_task: { legacy: true }, write: { setting: false } },
  };
  const payload = agentFormPayload(form);
  assert.deepEqual(payload.tools, ['read']);
  assert.deepEqual(payload.sub_agents, ['child']);
  assert.deepEqual(payload.tool_configs, { read: { setting: true } });
  assert.deepEqual(form.tools, ['read', 'delegate_task']);
  form.sub_agents = [];
  assert.deepEqual(agentFormPayload(form).tools, ['read']);
  assert.deepEqual(agentFormPayload(form).sub_agents, []);
});

test('old call_agent configurations and drafts keep delegation hidden after the rename', () => {
  const { cardToForm, buildToolGroups, agentFormPayload } = loadAgentForm();
  const card = { name: 'parent', tools: ['read', 'call_agent', 'delegate_task'], sub_agents: ['child'] };
  const form = cardToForm(card);
  assert.deepEqual(form.tools, ['read']);
  assert.deepEqual(buildToolGroups({ tool_groups: [
    { category: 'agent', tools: ['call_agent', 'delegate_task'] },
    { category: 'coding', tools: ['read'] },
  ] }, card.tools), [{ category: 'coding', tools: ['read'] }]);
  form.tools = ['call_agent', 'delegate_task', 'read'];
  assert.deepEqual(agentFormPayload(form).tools, ['read']);
});
