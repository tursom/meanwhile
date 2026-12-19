const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const onig = require('vscode-oniguruma');
const tm = require('vscode-textmate');
const { candidate, contained, folder } = require('../out/folders');
const manifest = require('../package.json');

test('MW language, snippets, indentation and restricted workspaces', () => {
  const { languages: [language], grammars: [grammar], snippets: [snippets] } = manifest.contributes;
  assert.equal(language.id, 'meanwhile-mw');
  assert.deepEqual(language.extensions, ['.mw']);
  assert.equal(grammar.language, language.id);
  assert.equal(snippets.language, language.id);
  assert.equal(manifest.capabilities.untrustedWorkspaces.supported, 'limited');
  assert.ok(Object.values(require('../' + snippets.path)).some(s => s.prefix === 'mwaction'));
  const config = require('../' + language.configuration);
  assert.equal(config.comments.lineComment, '//');
  assert.match('action A() requires write { // x', new RegExp(config.indentationRules.increaseIndentPattern));
  assert.match('  }', new RegExp(config.indentationRules.decreaseIndentPattern));
});

test('real TextMate/Oniguruma: quotes, escapes, comments, contextual names and operators', async () => {
  const wasm = fs.readFileSync(require.resolve('vscode-oniguruma/release/onig.wasm'));
  await onig.loadWASM(wasm.buffer.slice(wasm.byteOffset, wasm.byteOffset + wasm.byteLength));
  const config = manifest.contributes.grammars[0];
  const registry = new tm.Registry({
    onigLib: Promise.resolve(onig),
    loadGrammar: async () => require('../' + config.path),
  });
  const grammar = await registry.loadGrammar(config.scopeName);
  const line = String.raw`'it\'s // ok' "say \"hi\"" item:pkg::C.at <-> end // 'no'`;
  const tokens = grammar.tokenizeLine(line, tm.INITIAL).tokens;
  const scope = text => tokens.find(t => line.slice(t.startIndex, t.endIndex) === text)?.scopes.at(-1);
  assert.equal(scope("\\'"), 'constant.character.escape.mw');
  assert.equal(scope('\\"'), 'constant.character.escape.mw');
  assert.equal(scope('s // ok'), 'string.quoted.single.mw');
  assert.equal(scope('hi'), 'string.quoted.double.mw');
  assert.equal(scope("// 'no'"), 'comment.line.double-slash.mw');
  assert.equal(scope('::'), 'punctuation.accessor.namespace.mw');
  assert.equal(scope('<->'), 'keyword.operator.direction.mw');
  for (const name of ['at', 'end']) {
    const index = line.indexOf(name);
    assert.equal(tokens.find(t => t.startIndex <= index && index < t.endIndex).scopes.at(-1), config.scopeName);
  }
  const broken = grammar.tokenizeLine('"unterminated', tm.INITIAL);
  const next = grammar.tokenizeLine('action Attack()', broken.ruleStack);
  assert.ok(next.tokens.some(t => t.scopes.includes('entity.name.function.mw')));
  registry.dispose();
});

test('only exact two-level sources or literal configured paths are candidates', () => {
  const defaults = folder('file:///repo');
  assert.deepEqual(defaults, { uri: 'file:///repo', packRoots: ['packs'], dependencyFiles: [] });
  assert.ok(candidate(defaults, 'packs/a/b/blueprint.yaml'));
  assert.ok(candidate(defaults, 'packs/a/b/blueprint.mw'));
  for (const file of ['packs/a/blueprint.yaml', 'packs/a/b/c/blueprint.yaml', 'packs/a/b/blueprint.yml',
    'packs/a/b/blueprint.json', 'packs/a/b/studio.yaml', 'package.json', 'other/a/b/blueprint.yaml']) {
    assert.equal(candidate(defaults, file), false, file);
  }
  const custom = folder('file:///repo', ['./my packs/', 'my packs'], ['辅助[1].json', './one.yml']);
  assert.deepEqual(custom.packRoots, ['my packs']);
  assert.ok(candidate(custom, 'my packs/a/b/blueprint.yaml'));
  assert.ok(candidate(custom, '辅助[1].json'));
  assert.ok(candidate(custom, 'one.yml'));
  assert.ok(!candidate(custom, '辅助1.json'));
  assert.ok(!candidate(custom, 'packs/a/b/blueprint.yaml'));
  assert.ok(candidate(folder('x', ['.']), 'a/b/blueprint.yaml'));
});

test('reject ambiguous paths and non-dependencies, including escaped symlinks', () => {
  for (const file of ['../x.json', 'a/../x.yml', '/x.yaml', 'C:\\x.mw', 'file:///x.json', 'x.txt', 42]) {
    assert.throws(() => folder('x', undefined, [file]));
  }
  assert.throws(() => folder('x', '../packs'));
  const temp = fs.mkdtempSync(path.join(__dirname, '../out/check-'));
  try {
    fs.mkdirSync(`${temp}/root`);
    fs.writeFileSync(`${temp}/x.json`, '{}');
    fs.symlinkSync('../x.json', `${temp}/root/link.json`);
    assert.ok(!contained(`${temp}/root`, `${temp}/root/link.json`));
    assert.ok(contained(temp, `${temp}/root/link.json`));
  } finally {
    fs.rmSync(temp, { recursive: true, force: true });
  }
});
