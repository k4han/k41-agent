import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import ts from 'typescript';

function loadModule(path, dependencies = {}) {
  const source = readFileSync(new URL(path, import.meta.url), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const exports = {};
  runInNewContext(outputText, {
    exports,
    require: name => {
      assert.ok(name in dependencies, `Unexpected dependency: ${name}`);
      return dependencies[name];
    },
  });
  return exports;
}

const toolCallStatus = loadModule('../src/lib/toolCallStatus.ts');
const activity = loadModule(
  '../src/lib/transcriptActivity.ts',
  {
    '@/lib/htmlPreview': { HTML_PREVIEW_TOOL_NAME: 'html_preview' },
    '@/lib/toolCallStatus': toolCallStatus,
  },
);
const { buildCompactTranscriptActivityLayout, buildTranscriptActivityView, findTranscriptAnswerId, findTranscriptCompletedAnswerIds, isTranscriptActivityBoundary, isTranscriptWaitingForModel, transcriptRowKind } = activity;
const { sumChangeCounts, workspaceRunEvidence } = loadModule('../src/lib/workspaceRunEvidence.ts', {
  '@/lib/shellToolResult': loadModule('../src/lib/shellToolResult.ts'),
  '@/lib/toolCallStatus': toolCallStatus,
  '@/lib/toolDiff': loadModule('../src/lib/toolDiff.ts'),
  '@/lib/transcriptActivity': activity,
});

const userMessage = (id, text = 'hello') => ({ id, type: 'message', role: 'user', text });
const assistantMessage = (id, text = 'answer', extra = {}) => ({
  id, type: 'message', role: 'assistant', text, ...extra,
});
const toolCall = (id, name = 'read', args = {}, result = null) => ({
  id, type: 'tool', name, args, result,
});
const planReview = (id, status = 'pending') => ({ id, type: 'plan_review', plan: 'plan', status });
const userInputRequest = (id) => ({
  id, type: 'user_input_request', questions: [], status: 'pending',
});

const groupIds = (view, key) =>
  Array.from(view.entries.get(key).items, item => item.id);

test('workspace results follow the user turn across approvals and process polling', () => {
  const process = (state, exit_code) => ({ kind: 'process', process_id: 'p', state, exit_code });
  const items = [
    userMessage(1),
    { ...toolCall(2, 'edit', { path: 'value.py' }, 'Changed'), workEvidence: { kind: 'file', path: 'value.py' } },
    { ...userMessage(3, 'Allow once'), controlReply: true },
    { ...toolCall(4, 'bash', { command: 'pytest' }, 'Starting'), workEvidence: process('running', null) },
    { ...toolCall(5, 'read_process_output', {}, 'Failed'), workEvidence: process('completed', 1) },
    toolCall(6, 'write_todos', { todos: [
      { content: 'Apply patch', status: 'completed' }, { content: 'Fix failing check', status: 'in_progress' },
    ] }, 'Updated'),
    assistantMessage(7),
    userMessage(8),
    toolCall(9, 'bash', { command: 'pytest' }, 'Passed\n\nCommand exited with code 0.'),
    assistantMessage(10),
  ];
  const summaries = workspaceRunEvidence(items, item => item.name !== 'write_todos', true);
  assert.deepEqual(JSON.parse(JSON.stringify(summaries.get(7))), {
    files: [{ path: 'value.py', edits: [{ content: 'Changed' }] }],
    commands: [{ id: 4, command: 'pytest', outcome: 'Exit code 1' }],
    remaining: ['Fix failing check'],
  });
  assert.equal(summaries.get(10).commands[0].outcome, 'Command exited with code 0.');
  assert.deepEqual(Array.from(workspaceRunEvidence(items, () => true, false).keys()), [7]);
});

test('workspace results count each file once and retain its edits for review', () => {
  const receipt = toolCall(2, 'edit', { path: 'src/value.py' }, 'Changed src/value.py: +6/-2; version=first');
  const diff = toolCall(3, 'edit', { path: 'src/value.py' }, [
    '--- a/src/value.py', '+++ b/src/value.py', '@@ -1 +1 @@', '-before', '+after',
  ].join('\n'));
  diff.workEvidence = { kind: 'file', path: 'src\\value.py' };
  const remote = toolCall(4, 'write', { path: 'src/value.py' }, 'Changed src/value.py: +1/-0; version=remote');
  remote.workEvidence = { kind: 'file', path: 'src/value.py', target: 'box' };
  remote.resultReference = { checkpoint_id: 'checkpoint', message_index: 4 };
  const failed = { ...receipt, id: 5, executionStatus: 'failed' };
  const items = [userMessage(1), receipt, diff, remote, failed, assistantMessage(6)];

  const { files } = workspaceRunEvidence(items, () => true, true).get(6);
  assert.deepEqual(Array.from(files, file => file.path), ['src/value.py', 'box/src/value.py']);
  assert.deepEqual({ ...files[0].counts }, { additions: 7, deletions: 3 });
  assert.deepEqual({ ...sumChangeCounts(files) }, { additions: 8, deletions: 3 });
  assert.equal(files[0].edits.length, 2);
  assert.deepEqual(files[1].edits[0].reference, remote.resultReference);
  assert.equal(sumChangeCounts([...files, { counts: undefined }]), undefined);
});

test('a process result in a later turn updates the original command', () => {
  const command = {
    ...toolCall(2, 'bash', { command: 'pytest' }, 'Starting'),
    workEvidence: { kind: 'process', process_id: 'p', state: 'running', exit_code: null },
  };
  const poll = {
    ...toolCall(5, 'read_process_output', { process_id: 'p' }, 'Failed'),
    workEvidence: { kind: 'process', process_id: 'p', state: 'completed', exit_code: 1 },
  };
  const items = [userMessage(1), command, assistantMessage(3), userMessage(4), poll, assistantMessage(6)];

  const summaries = workspaceRunEvidence(items, () => true, true);
  assert.equal(summaries.get(3).commands[0].outcome, 'Exit code 1');
  assert.equal(summaries.has(6), false);
});

test('compact activity groups progress once per turn while exposing answers, rich results and controls', () => {
  const view = buildCompactTranscriptActivityLayout([
    userMessage(1),
    toolCall(2),
    assistantMessage(3, 'Progress update'),
    toolCall(4, 'html_preview'),
    assistantMessage(5, '', { attachments: [{ name: 'chart.png' }] }),
    toolCall(6, 'delegate_task'),
    planReview(7),
    toolCall(8, 'write'),
    { id: 9, type: 'thinking', text: 'Check the result.' },
    assistantMessage(10, 'Done'),
    assistantMessage(11, ' '),
    { id: 12, type: 'async_wakeup', wakeup_id: 'wake', agentNames: [] },
    assistantMessage(13, 'Background update'),
    toolCall(14),
    { id: 15, type: 'message', role: 'error', text: 'Timed out' },
    userMessage(16),
    assistantMessage(17),
  ]);
  assert.deepEqual(Array.from(view.keys), [
    'item-1', 'compact-activity-1', 'item-4', 'item-5', 'item-6', 'item-7', 'item-10',
    'item-12', 'compact-activity-12', 'item-15', 'item-16', 'item-17',
  ]);
  assert.deepEqual(groupIds(view, 'compact-activity-1'), [2, 3, 8, 9]);
  assert.deepEqual(groupIds(view, 'compact-activity-12'), [13, 14]);
  assert.equal(view.compactLiveKey, null);
});

test('hidden progress still ends a compact answer candidate', () => {
  const classify = item => item.type === 'thinking' || item.type === 'user_input_request'
    ? 'hidden' : transcriptRowKind(item);
  const view = buildCompactTranscriptActivityLayout([
    userMessage(1),
    assistantMessage(2, 'Waiting for input'),
    { id: 3, type: 'thinking', text: 'Determine what to ask.' },
    userInputRequest(4),
  ], classify);
  assert.deepEqual(Array.from(view.keys), ['item-1', 'compact-activity-1']);
  assert.deepEqual(groupIds(view, 'compact-activity-1'), [2]);
});

test('delegated activity stays visible outside collapsed tool groups', () => {
  assert.equal(isTranscriptActivityBoundary(toolCall(1, 'delegate_task')), true);
});

test('wakeup dividers remain standalone and preserve answer actions for earlier completed runs', () => {
  const items = [assistantMessage(1, 'Waiting for the worker'),
    { id: 2, type: 'async_wakeup', wakeup_id: 'wake-1', agentNames: ['Browser'] },
    toolCall(3), assistantMessage(4, 'Final answer')];
  const view = buildTranscriptActivityView(items, false);
  assert.deepEqual(Array.from(view.keys), ['item-1', 'item-2', 'activity-3', 'item-4']);
  assert.deepEqual(Array.from(findTranscriptCompletedAnswerIds(items)), [1, 4]);
});
const rowKeys = (view) => Array.from(view.keys);

test('tool runs are independent groups and assistant messages retain chronological order', () => {
  const view = buildTranscriptActivityView([
    userMessage(1),
    toolCall(2),
    toolCall(3),
    assistantMessage(4, 'I checked the files.'),
    toolCall(5, 'edit'),
    toolCall(6, 'write'),
    assistantMessage(7, 'All done.'),
  ], false);
  assert.deepEqual(rowKeys(view), ['item-1', 'activity-2', 'item-4', 'activity-5', 'item-7']);
  assert.deepEqual(groupIds(view, 'activity-2'), [2, 3]);
  assert.deepEqual(groupIds(view, 'activity-5'), [5, 6]);
  assert.equal(view.entries.get('item-4').item.text, 'I checked the files.');
  assert.equal(view.entries.get('item-7').item.text, 'All done.');
  assert.equal(view.liveKey, null);
});

test('narration splits two tool runs into separate groups', () => {
  const view = buildTranscriptActivityView([
    toolCall(1, 'read'),
    assistantMessage(2, 'Now I will edit the file.'),
    toolCall(3, 'edit'),
    assistantMessage(4, 'File updated.'),
    toolCall(5, 'test'),
  ], false);
  assert.deepEqual(rowKeys(view), ['activity-1', 'item-2', 'activity-3', 'item-4', 'activity-5']);
  assert.equal(view.entries.get('item-2').item.text, 'Now I will edit the file.');
  assert.equal(view.entries.get('item-4').item.text, 'File updated.');
});

test('empty assistant messages do not split tools or appear inside groups', () => {
  const view = buildTranscriptActivityView([
    assistantMessage(1, ''),
    userMessage(2),
    toolCall(3),
    assistantMessage(4, ''),
    assistantMessage(5, ' \n\t ', { attachments: [] }),
    toolCall(6),
    assistantMessage(7, 'Done.'),
    assistantMessage(8, ''),
  ], false);
  assert.deepEqual(rowKeys(view), ['item-2', 'activity-3', 'item-7']);
  assert.deepEqual(groupIds(view, 'activity-3'), [3, 6]);
  assert.equal(view.liveKey, null);
});

test('an empty streaming message keeps the tool group live until visible text arrives', () => {
  const message = assistantMessage(3, ' \n ');
  const items = [toolCall(1), toolCall(2), message];
  let view = buildTranscriptActivityView(items, true);
  assert.deepEqual(rowKeys(view), ['activity-1']);
  assert.deepEqual(groupIds(view, 'activity-1'), [1, 2]);
  assert.equal(view.liveKey, 'activity-1');

  message.text += 'I checked the files.';
  view = buildTranscriptActivityView(items, true);
  assert.deepEqual(rowKeys(view), ['activity-1', 'item-3']);
  assert.equal(view.entries.get('item-3').item.id, 3);
  assert.equal(view.liveKey, null);

  view = buildTranscriptActivityView([...items, toolCall(4)], true);
  assert.deepEqual(rowKeys(view), ['activity-1', 'item-3', 'activity-4']);
  assert.equal(view.liveKey, 'activity-4');
});

test('image placeholders and attachments still split tools without message text', () => {
  const view = buildTranscriptActivityView([
    toolCall(1),
    assistantMessage(2, '', { generatedImagePending: true }),
    toolCall(3),
    assistantMessage(4, ' \n ', { attachments: [{ name: 'chart.png' }] }),
    toolCall(5),
  ], true);
  assert.deepEqual(rowKeys(view), ['activity-1', 'item-2', 'activity-3', 'item-4', 'activity-5']);
  assert.equal(view.liveKey, 'activity-5');
});

test('empty user messages still separate turns', () => {
  const view = buildTranscriptActivityView([
    toolCall(1), userMessage(2, ''), toolCall(3),
  ], false);
  assert.deepEqual(rowKeys(view), ['activity-1', 'item-2', 'activity-3']);
});

test('every turn keeps its narration and answer visible', () => {
  const view = buildTranscriptActivityView([
    userMessage(1),
    toolCall(2),
    assistantMessage(3, 'first answer'),
    userMessage(4),
    assistantMessage(5, 'second answer'),
  ], false);
  assert.deepEqual(rowKeys(view), ['item-1', 'activity-2', 'item-3', 'item-4', 'item-5']);
  assert.equal(view.entries.get('item-3').item.text, 'first answer');
  assert.equal(view.entries.get('item-5').item.text, 'second answer');
});

test('while streaming only the trailing tool run is live', () => {
  const items = [userMessage(1), toolCall(2), toolCall(3)];
  let view = buildTranscriptActivityView(items, true);
  assert.deepEqual(rowKeys(view), ['item-1', 'activity-2']);
  assert.equal(view.liveKey, 'activity-2');

  // Narration arrives in a fresh trailing message: the run is done.
  const withNarration = [...items, assistantMessage(4, 'partial')];
  view = buildTranscriptActivityView(withNarration, true);
  assert.deepEqual(rowKeys(view), ['item-1', 'activity-2', 'item-4']);
  assert.equal(view.entries.get('item-4').item.text, 'partial');
  assert.equal(view.liveKey, null);

  // The next tool run opens a new group instead of reusing the old one.
  view = buildTranscriptActivityView([...withNarration, toolCall(5, 'grep')], true);
  assert.deepEqual(rowKeys(view), ['item-1', 'activity-2', 'item-4', 'activity-5']);
  assert.equal(view.liveKey, 'activity-5');
  assert.deepEqual(groupIds(view, 'activity-2'), [2, 3]);
  assert.deepEqual(groupIds(view, 'activity-5'), [5]);
});

test('interactive and rich items stay visible and break the group', () => {
  const view = buildTranscriptActivityView([
    userMessage(1),
    toolCall(2),
    planReview(3),
    toolCall(4, 'html_preview'),
    assistantMessage(5, '', { attachments: [{ name: 'chart.png' }] }),
    toolCall(6, 'write'),
  ], false);
  assert.deepEqual(rowKeys(view), ['item-1', 'activity-2', 'item-3', 'item-4', 'item-5', 'activity-6']);
});

test('a group that is no longer at the tail is not live', () => {
  const view = buildTranscriptActivityView([userMessage(1), toolCall(2), planReview(3)], true);
  assert.deepEqual(rowKeys(view), ['item-1', 'activity-2', 'item-3']);
  assert.equal(view.liveKey, null);
});

test('appending a follow-up tool keeps the same group key', () => {
  const first = buildTranscriptActivityView([userMessage(1), toolCall(2)], true);
  const second = buildTranscriptActivityView([userMessage(1), toolCall(2), toolCall(3)], true);
  assert.deepEqual(rowKeys(first), ['item-1', 'activity-2']);
  assert.deepEqual(rowKeys(second), ['item-1', 'activity-2']);
  assert.deepEqual(groupIds(second, 'activity-2'), [2, 3]);
  assert.equal(second.liveKey, 'activity-2');
});

test('completed tools wait for the model while their group stays available for follow-up calls', () => {
  const items = [userMessage(1), toolCall(2, 'read', {}, 'contents')];
  const view = buildTranscriptActivityView(items, true);
  assert.equal(view.liveKey, 'activity-2');
  assert.equal(isTranscriptWaitingForModel(items, true), true);
  assert.equal(isTranscriptWaitingForModel([...items, assistantMessage(3, ' \n ')], true), true);
  const withNextTool = [...items, toolCall(3, 'read')];
  assert.equal(buildTranscriptActivityView(withNextTool, true).liveKey, view.liveKey);
  assert.equal(isTranscriptWaitingForModel(withNextTool, true), false);
  assert.equal(isTranscriptWaitingForModel([...items, assistantMessage(3, 'Answer')], true), false);
  assert.equal(isTranscriptWaitingForModel(items, false), false);
});

test('parallel tools must all return results before the model waiting indicator appears', () => {
  const first = toolCall(1, 'read');
  const second = toolCall(2, 'read', {}, 'second result');
  assert.equal(isTranscriptWaitingForModel([first, second], true), false);
  first.result = 'first result';
  assert.equal(isTranscriptWaitingForModel([first, second], true), true);
});

test('empty results are completed only after a result event has been received', () => {
  const tool = toolCall(1);
  assert.equal(toolCallStatus.hasToolCallResult(tool), false);
  assert.equal(isTranscriptWaitingForModel([tool], true), false);
  tool.resultReceived = true;
  assert.equal(toolCallStatus.hasToolCallResult(tool), true);
  assert.equal(isTranscriptWaitingForModel([tool], true), true);
  for (const result of ['', false, 0, {}]) {
    assert.equal(isTranscriptWaitingForModel([toolCall(1, 'read', {}, result)], true), true);
  }
});

test('waiting uses the full transcript and respects interactive and rich boundaries', () => {
  const completed = toolCall(1, 'read', {}, 'done');
  for (const boundary of [
    userMessage(2), assistantMessage(2), planReview(2), userInputRequest(2),
    assistantMessage(2, '', { generatedImagePending: true }),
    assistantMessage(2, '', { attachments: [{ name: 'image.png' }] }),
    { id: 2, type: 'message', role: 'error', text: 'Failed' },
  ]) {
    assert.equal(isTranscriptWaitingForModel([completed, boundary], true), false);
  }
  assert.equal(isTranscriptWaitingForModel([completed, toolCall(2, 'write_todos')], true), false);
  assert.equal(isTranscriptWaitingForModel([toolCall(1, 'html_preview', {}, '')], true), true);
  assert.equal(isTranscriptWaitingForModel([], true), false);
  assert.equal(isTranscriptWaitingForModel([assistantMessage(1, 'Thinking...')], true), false);
});

test('empty transcripts produce an empty view', () => {
  const view = buildTranscriptActivityView([], false);
  assert.deepEqual(rowKeys(view), []);
  assert.equal(view.liveKey, null);
  const emptyMessages = buildTranscriptActivityView([
    assistantMessage(1, ''), assistantMessage(2, ' \n '),
  ], true);
  assert.deepEqual(rowKeys(emptyMessages), []);
  assert.equal(emptyMessages.liveKey, null);
});

test('the answer id points at the last assistant message only', () => {
  assert.equal(findTranscriptAnswerId([]), null);
  assert.equal(findTranscriptAnswerId([userMessage(1), toolCall(2)]), null);
  const answerId = findTranscriptAnswerId([
    userMessage(1),
    toolCall(2),
    assistantMessage(3, 'first answer'),
    userMessage(4),
    assistantMessage(5, 'final answer'),
  ]);
  assert.equal(answerId, 5);
});

test('completed turns keep actions on their final answers without exposing tool commentary', () => {
  const items = [
    userMessage(1), assistantMessage(2, 'First answer'),
    userMessage(3), assistantMessage(4, 'Checking'), toolCall(5),
    assistantMessage(6, 'Second answer'), assistantMessage(7, ''),
  ];
  assert.deepEqual(Array.from(findTranscriptCompletedAnswerIds(items)), [2, 6]);
  assert.equal(findTranscriptAnswerId(items), 6, 'regeneration still belongs to the latest answer');
  assert.deepEqual(Array.from(findTranscriptCompletedAnswerIds([...items, userMessage(8), toolCall(9)])), [2, 6]);
  assert.deepEqual(Array.from(findTranscriptCompletedAnswerIds([userMessage(1), assistantMessage(2), toolCall(3)])), []);
  assert.deepEqual(Array.from(findTranscriptCompletedAnswerIds([userMessage(1), assistantMessage(2), planReview(3)])), []);
});

test('empty assistant messages do not take answer actions from the visible answer', () => {
  assert.equal(findTranscriptAnswerId([
    assistantMessage(1, 'Answer.'),
    assistantMessage(2, ''),
    assistantMessage(3, ' \n '),
  ]), 1);
  assert.equal(findTranscriptAnswerId([assistantMessage(1, '')]), null);
  assert.equal(findTranscriptAnswerId([
    assistantMessage(1, '', { attachments: [{ name: 'chart.png' }] }),
  ]), 1);
});

test('boundary classification keeps messages, interactions and rich results visible', () => {
  assert.equal(isTranscriptActivityBoundary(userMessage(1)), true);
  assert.equal(isTranscriptActivityBoundary({ id: 2, type: 'message', role: 'error', text: 'boom' }), true);
  assert.equal(isTranscriptActivityBoundary({ id: 3, type: 'message', role: 'system', text: 'note' }), true);
  assert.equal(isTranscriptActivityBoundary(planReview(4)), true);
  assert.equal(isTranscriptActivityBoundary(userInputRequest(5)), true);
  assert.equal(isTranscriptActivityBoundary(toolCall(6, 'html_preview')), true);
  assert.equal(
    isTranscriptActivityBoundary(assistantMessage(7, '', { generatedImagePending: true })),
    true,
  );
  assert.equal(isTranscriptActivityBoundary(assistantMessage(8, 'hello')), true);
  assert.equal(isTranscriptActivityBoundary(toolCall(9)), false);
  assert.equal(isTranscriptActivityBoundary(assistantMessage(10, '')), false);
  assert.equal(isTranscriptActivityBoundary(assistantMessage(11, ' \n ')), false);
});
