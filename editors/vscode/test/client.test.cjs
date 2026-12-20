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
  const bodies = new Map(Object.values(require('../' + snippets.path)).map(s => [s.prefix, [s.body].flat().join('\n')]));
  for (const prefix of ['mwaction', 'mwfn', 'mwmethod', 'mwmatch', 'mwmatchvalue', 'mwlet', 'mwnode',
    'mwedge', 'mwpatch', 'mwguard', 'mwexists', 'mwforedge']) assert.ok(bodies.has(prefix), prefix);
  assert.match(bodies.get('mwnode'), /^node \$\{1:[^}]+\}\$\{2: id .+\} \{\n\t.+ \{ .+: .+ \}/);
  assert.match(bodies.get('mwedge'), /^edge \$\{1:[^}]+\} from .+ to .+\$\{4: id .+\} \{\n\t.+ \{ .+: .+ \}/);
  assert.match(bodies.get('mwpatch'), /^patch .+:.+ \{/);
  assert.match(bodies.get('mwforedge'), /source\(\)[\s\S]+target\(\)/);
  assert.match(bodies.get('mwexists'), /-\[.*\]-> .* where /);
  assert.doesNotMatch([...bodies.values()].join('\n'), /\b(?:choose|predicate|property|capability|create|graph)\b/);
  const config = require('../' + language.configuration);
  const { pattern, flags } = config.wordPattern;
  assert.deepEqual('𠀀订单2:提现单.第3次()'.match(new RegExp(pattern, flags + 'g')), ['𠀀订单2', '提现单', '第3次']);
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
  const mw = 'component 钱包 on node indexed {} fn 审核2() -> bool { return match 状态 { 1 | 2 => 授权.target(), _ => 可用() } } ' +
    'node writer { Unit { name: "x" } Extra {} } node store {} edge publish from writer to store { Uses {} } ' +
    'let 余额 = 1 node 单 id 编号 { 单据 {} } patch 单:单据 {} ' +
    'edge door from event.a to event.b id event.route_id { Route {} } ' +
    'guard exists 人 -[许可:关系]-> 商家 where true else "拒绝" for 连接 in 人 <- 关系';
  const scopes = new Map(grammar.tokenizeLine(mw, tm.INITIAL).tokens.map(t => [mw.slice(t.startIndex, t.endIndex), t.scopes.at(-1)]));
  assert.equal(scopes.get('钱包'), 'entity.name.type.mw');
  assert.equal(scopes.get('indexed'), 'storage.modifier.mw');
  assert.equal(scopes.get('审核2'), 'entity.name.function.mw');
  for (const word of ['可用', 'target']) assert.equal(scopes.get(word), 'variable.function.mw');
  for (const word of ['node', 'edge']) assert.equal(scopes.get(word), 'support.type.mw', word);
  for (const word of ['writer', 'publish', 'store', '余额', '单', 'door', '许可', '连接']) assert.equal(scopes.get(word), 'variable.other.definition.mw', word);
  for (const word of ['let', 'match', 'from', 'to', 'id', 'patch', 'guard', 'exists', 'where', 'else', 'for', 'in']) {
    assert.equal(scopes.get(word), 'keyword.control.mw', word);
  }
  for (const op of ['=>', '|']) assert.equal(scopes.get(op), 'keyword.operator.mw');
  assert.equal(scopes.get('_'), 'keyword.control.wildcard.mw');
  const old = grammar.tokenizeLine('predicate x property y capability z graph Runtime create as name', tm.INITIAL);
  assert.ok(old.tokens.every(t => t.scopes.at(-1) === config.scopeName));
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

test('watch manifest and direct siblings, including an explicit member outside packRoots', () => {
  const config = folder('x', ['packs'], ['lib/pack.toml', 'other/call.mw', 'old/lib.json']);
  for (const dir of ['packs/story/sample', 'lib', 'other']) {
    for (const file of ['pack.toml', '模型.mw', 'blueprint.mw', 'blueprint.yaml']) {
      assert.ok(candidate(config, `${dir}/${file}`), `${dir}/${file}`);
    }
    for (const file of ['test/pack.toml', 'test/a.mw', 'not-pack.toml', 'studio.yaml', 'file.MW']) {
      assert.ok(!candidate(config, `${dir}/${file}`), `${dir}/${file}`);
    }
  }
  assert.ok(!candidate(config, 'old/pack.toml'));
  assert.ok(!candidate(config, 'packs/group/pack.toml'));
  assert.throws(() => folder('x', [], ['lib/custom.toml']));
  const pattern = new RegExp(manifest.contributes.configuration.properties['meanwhile.dependencyFiles'].items.pattern);
  assert.ok(pattern.test('pack.toml') && pattern.test('lib/pack.toml') && !pattern.test('lib/not-pack.toml'));
  assert.ok(manifest.activationEvents.includes('workspaceContains:**/pack.toml'));
});
