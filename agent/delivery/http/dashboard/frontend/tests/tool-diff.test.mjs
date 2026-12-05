import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { compileFunction } from 'node:vm';
import test from 'node:test';
import ts from 'typescript';

function load() {
  const source = readFileSync(new URL('../src/lib/toolDiff.ts', import.meta.url), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const exports = {};
  compileFunction(outputText, ['exports'])(exports);
  return exports;
}

const { parseToolDiff, toolDiffPath } = load();

test('parses a single replacement into aligned rows and line numbers', () => {
  const parsed = parseToolDiff([
    'Changed f.c: +1/-1; version=abc',
    '--- f.c',
    '+++ f.c',
    '@@ -1,3 +1,3 @@',
    ' int main() {',
    '-  old();',
    '+  new();',
    ' }',
    '',
  ].join('\n'));
  assert.equal(parsed.summary, 'Changed f.c: +1/-1; version=abc');
  assert.equal(parsed.path, 'f.c');
  assert.equal(parsed.hunks.length, 1);
  assert.equal(parsed.hunks[0].header, '@@ -1,3 +1,3 @@');
  assert.deepEqual(parsed.hunks[0].rows.map(row => [row.left?.number, row.right?.number]), [
    [1, 1], [2, 2], [3, 3],
  ]);
  assert.deepEqual(parsed.hunks[0].rows.map(row => [row.left?.text, row.right?.text]), [
    ['int main() {', 'int main() {'],
    ['  old();', '  new();'],
    ['}', '}'],
  ]);
  assert.deepEqual(parsed.oldText, ['int main() {', '  old();', '}']);
  assert.deepEqual(parsed.newText, ['int main() {', '  new();', '}']);
  assert.deepEqual(
    parsed.hunks[0].rows.map(row => [row.left?.index, row.right?.index]),
    [[0, 0], [1, 1], [2, 2]],
  );
});

test('unbalanced runs pair overlapping lines and leave placeholders', () => {
  const parsed = parseToolDiff([
    '--- f.ts', '+++ f.ts', '@@ -10,2 +10,1 @@',
    '-first', '-second', '+replacement',
  ].join('\n'));
  const rows = parsed.hunks[0].rows;
  assert.equal(rows.length, 2);
  assert.deepEqual([rows[0].left?.number, rows[0].right?.number], [10, 10]);
  assert.deepEqual([rows[0].left?.text, rows[0].right?.text], ['first', 'replacement']);
  assert.deepEqual([rows[1].left?.number, rows[1].right], [11, undefined]);
  assert.deepEqual(parsed.oldText, ['first', 'second']);
  assert.deepEqual(parsed.newText, ['replacement']);
});

test('new files start from zero old lines', () => {
  const parsed = parseToolDiff([
    'Created f.py', '--- /dev/null', '+++ f.py', '@@ -0,0 +1,2 @@',
    '+first', '+second',
  ].join('\n'));
  assert.equal(parsed.path, 'f.py');
  assert.deepEqual(parsed.hunks[0].rows.map(row => [row.left, row.right?.number]), [
    [undefined, 1], [undefined, 2],
  ]);
  assert.deepEqual(parsed.oldText, []);
  assert.deepEqual(parsed.newText, ['first', 'second']);
});

test('content that looks like file headers stays inside the hunk', () => {
  const parsed = parseToolDiff([
    '--- f.md', '+++ f.md', '@@ -1,2 +1,2 @@',
    '--- old comment', '+++ new comment',
  ].join('\n'));
  assert.equal(parsed.notice, '');
  assert.equal(parsed.hunks[0].rows.length, 1);
  assert.deepEqual([parsed.hunks[0].rows[0].left?.text, parsed.hunks[0].rows[0].right?.text],
    ['-- old comment', '++ new comment']);
  assert.deepEqual([parsed.hunks[0].rows[0].left?.number, parsed.hunks[0].rows[0].right?.number], [1, 1]);
});

test('multiple hunks keep their own line ranges', () => {
  const parsed = parseToolDiff([
    '--- f.go', '+++ f.go',
    '@@ -1 +1 @@', '-a', '+b',
    '@@ -10,2 +10,2 @@', ' ctx', '-c', '+d',
  ].join('\n'));
  assert.equal(parsed.hunks.length, 2);
  assert.deepEqual(parsed.hunks[1].rows.map(row => [row.left?.number, row.right?.number]), [
    [10, 10], [11, 11],
  ]);
  assert.deepEqual(parsed.oldText, ['a', 'ctx', 'c']);
  assert.deepEqual(parsed.newText, ['b', 'ctx', 'd']);
});

test('strips git prefixes, quotes and timestamps from the path', () => {
  const git = parseToolDiff(['diff --git a/src/f.c b/src/f.c', 'index 123..456 100644', '--- a/src/f.c',
    '+++ b/src/f.c', '@@ -1 +1 @@', '-x', '+y'].join('\n'));
  assert.equal(git.path, 'src/f.c');
  assert.equal(git.summary, '');
  const quoted = parseToolDiff(['--- "a/file name.ts"\t2020-01-01', '+++ "b/file name.ts"\t2020-01-01',
    '@@ -1 +1 @@', '-x', '+y'].join('\n'));
  assert.equal(quoted.path, 'file name.ts');
});

test('keeps truncation markers out of the diff rows', () => {
  const parsed = parseToolDiff([
    'Changed f.c', '--- f.c', '+++ f.c', '@@ -1,2 +1,2 @@', ' a', '-b', '+c',
    '', '[output truncated]',
  ].join('\n'));
  assert.equal(parsed.notice, '[output truncated]');
  assert.equal(parsed.hunks[0].rows.length, 2);
});

test('returns null when the content has no unified diff', () => {
  assert.equal(parseToolDiff('Fetched https://example.test'), null);
  assert.equal(parseToolDiff(''), null);
  assert.equal(parseToolDiff('@@ not a hunk'), null);
});

test('extracts the edited path from tool arguments', () => {
  assert.equal(toolDiffPath({ path: 'a/b.ts' }), 'a/b.ts');
  assert.equal(toolDiffPath({ file_path: 'c.py' }), 'c.py');
  assert.equal(toolDiffPath({ paths: ['first.md', 'second.md'] }), 'first.md');
  assert.equal(toolDiffPath('{"filename":"d.json"}'), 'd.json');
  assert.equal(toolDiffPath('not json'), '');
  assert.equal(toolDiffPath(null), '');
  assert.equal(toolDiffPath(['array']), '');
});
