const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const { setTimeout: sleep } = require('node:timers/promises');
const vscode = require('vscode');
const { commands, languages, window, workspace } = vscode;
const execute = (...args) => commands.executeCommand(...args);
const check = (...args) => execute('meanwhile.checkCurrent', ...args);

async function eventually(description, condition) {
  for (let i = 0; i < 100; ++i) {
    if (await condition()) return;
    await sleep(75);
  }
  assert.fail(`Timed out: ${description}`);
}

async function write(file, text) {
  await fs.mkdir(path.dirname(file), { recursive: true });
  await fs.writeFile(file, text);
}

async function edit(doc, text) {
  const edits = new vscode.WorkspaceEdit();
  edits.replace(doc.uri, new vscode.Range(doc.positionAt(0), doc.positionAt(doc.getText().length)), text);
  assert.ok(await workspace.applyEdit(edits));
}

function position(doc, prefix) {
  const index = doc.getText().indexOf(prefix);
  assert.notEqual(index, -1);
  return doc.positionAt(index + prefix.length);
}

async function definition(doc, prefix) {
  const results = await execute('vscode.executeDefinitionProvider', doc.uri, position(doc, prefix));
  assert.equal(results.length, 1, prefix);
  return results[0];
}

async function staticFeatures(doc) {
  assert.equal(doc.languageId, 'meanwhile-mw');
  const editor = await window.showTextDocument(doc);
  await execute('editor.action.commentLine');
  assert.match(doc.lineAt(0).text, /^\/\//);
  await execute('editor.action.commentLine');
  editor.selection = new vscode.Selection(2, 0, 2, 0);
  await execute('editor.action.insertSnippet', { langId: 'meanwhile-mw', name: '动作' });
  assert.match(doc.getText(), /action Act\(actor: node\) requires write/);
  await execute('leaveSnippet');
  for (const [name, expected] of [
    ['创建节点', /node room id roomId \{\s+Name \{ label: "Hall" \}/],
    ['创建边', /edge door from origin to room id doorId \{\s+Passage \{ open: true \}/],
  ]) {
    await execute('editor.action.insertSnippet', { langId: 'meanwhile-mw', name });
    assert.match(doc.getText(), expected);
    await execute('leaveSnippet');
  }
  console.log('PASS: MW association, line comments, contributed snippets');
}

async function providers(root, main) {
  const member = 'pack demo.app @1\nuse demo.library @1\nfn test(物品: node) -> bool { return 物品:demo.library::Placement.';
  await edit(main, member);
  const completion = await execute('vscode.executeCompletionItemProvider', main.uri, position(main, member), '.');
  const labels = completion.items.map(item => item.label.label ?? item.label);
  for (const field of ['at', 'relation', 'worn']) assert.ok(labels.includes(field), labels.join(', '));
  await edit(main, member + 'worn }');
  const location = await definition(main, 'Placement.wo');
  assert.equal(location.uri.fsPath, `${root}/packs/demo/lib/blueprint.mw`);
  const hover = await execute('vscode.executeHoverProvider', main.uri, position(main, 'Placement.wo'));
  assert.ok(hover.some(h => h.contents.some(c => /bool/.test(c.value ?? c))));
  const symbols = await execute('vscode.executeDocumentSymbolProvider', main.uri);
  assert.ok(symbols.some(s => s.name.includes('test') || s.children?.some(c => c.name.includes('test'))));
  const call = `${member}worn and demo.library::owns(物品, `;
  await edit(main, call);
  const signature = await execute('vscode.executeSignatureHelpProvider', main.uri, position(main, call));
  assert.match(signature.signatures[0].label, /item: node/);
  assert.equal(signature.activeParameter, 1);
  await edit(main, call + '物');
  const args = await execute('vscode.executeCompletionItemProvider', main.uri, position(main, call + '物'));
  assert.ok(args.items.some(item => (item.label.label ?? item.label) === '物品'));
  assert.ok(!args.items.some(item => item.label === 'item:'));

  const battle = 'pack demo.fight @1\n' + ['Warrior', 'Mage'].map(owner =>
    `component ${owner} on node {}\naction Attack(target: node) on ${owner} requires write {}\n` +
    `action Use${owner}(a: node) requires write { call a:${owner}.Attack(a) }\n`).join('');
  await edit(main, battle);
  for (const owner of ['Warrior', 'Mage']) {
    const target = await definition(main, `a:${owner}.Att`);
    assert.equal(target.uri.fsPath, main.uri.fsPath);
    assert.ok(main.lineAt(target.range.start).text.includes(`on ${owner}`));
  }
  console.log('PASS: completion, cross-package definition, hover, outline, signature and scoped Attack');
}

async function directoryPackage(root) {
  const dir = `${root}/local`;
  const header = "[package]\nname='local'\nversion=1\n[dependencies]\n'demo.library'=1";
  await write(`${dir}/pack.toml`, header);
  await write(`${dir}/model.mw`, 'component Wallet on node { amount: int }\nnode seed { Wallet { amount: 1 } }');
  await write(`${dir}/read.mw`, 'fn read(a: node) -> int { return a:Wallet.amount }\nnode copy { Wallet { amount: read(seed) } }');
  const manifest = await workspace.openTextDocument(`${dir}/pack.toml`);
  const read = await workspace.openTextDocument(`${dir}/read.mw`);
  await window.showTextDocument(manifest, { preview: false });
  assert.notEqual(manifest.languageId, 'meanwhile-mw');
  assert.match(await check(), /检查通过/);
  const target = await definition(read, 'Wallet.am');
  assert.equal(target.uri.fsPath, `${dir}/model.mw`);
  const seed = await definition(read, 'read(se');
  assert.equal(seed.uri.fsPath, `${dir}/model.mw`);
  assert.equal(seed.range.start.line, 1);
  const dependency = await definition(manifest, "'demo.li");
  assert.equal(dependency.uri.fsPath, `${root}/packs/demo/lib/blueprint.mw`);
  await edit(manifest, header.replace('demo.library', 'demo.missing'));
  assert.match(await check(read.uri), /未保存.*missing dependency/);
  await eventually('diagnostic on dependency key', () => languages.getDiagnostics(manifest.uri)
    .some(d => d.source === 'mw' && d.range.start.line === 4));
  await edit(manifest, header);
  assert.match(await check(read.uri), /检查通过/);
  const bad = vscode.Uri.file(`${dir}/bad.mw`);
  await write(bad.fsPath, 'pack old @1');
  await eventually('new direct member invalidates package', () => languages.getDiagnostics(bad).some(d => d.source === 'mw'));
  await fs.rename(bad.fsPath, `${dir}/bad.txt`);
  await eventually('renamed member clears diagnostic', () => !languages.getDiagnostics(bad).some(d => d.source === 'mw'));
  // Outside workspace folders there is no dependency catalog, but selecting
  // the member should still watch for its own package boundary changing.
  const external = `${path.dirname(root)}/standalone`;
  await write(`${external}/one.mw`, 'fn one() -> int { return 1 }');
  const standalone = await workspace.openTextDocument(`${external}/one.mw`);
  assert.match(await check(standalone.uri), /未通过/);
  await eventually('initial standalone diagnostic', () => languages.getDiagnostics(standalone.uri).some(d => d.source === 'mw'));
  // VS Code installs a RelativePattern watch asynchronously on first open.
  await sleep(500);
  await write(`${external}/pack.toml`, "[package]\nname='external'\nversion=1");
  await eventually('new external manifest', () => !languages.getDiagnostics(standalone.uri).some(d => d.source === 'mw'));
  await fs.unlink(`${external}/pack.toml`);
  await eventually('removed external manifest', () => languages.getDiagnostics(standalone.uri).some(d => d.source === 'mw'));
  console.log('PASS: manifest synchronization, package definition, local and external sibling changes');
}

async function dependencies(root, main) {
  const json = '{"format":"meanwhile.blueprint/2","pack":{"id":"base","version":1}}';
  const yaml = 'format: meanwhile.blueprint/2\npack: {id: lib, version: 1}\nrequires: [{id: base, version: 1}]';
  const file = `${root}/custom/demo/lib/blueprint.yaml`;
  await write(file, yaml);
  await write(`${root}/辅助.json`, json);
  await edit(main, 'pack demo.app @1\nuse lib @1');
  assert.match(await check(), /未通过/);
  const config = workspace.getConfiguration('meanwhile', main.uri);
  await config.update('packRoots', ['custom'], vscode.ConfigurationTarget.WorkspaceFolder);
  await config.update('dependencyFiles', ['辅助.json'], vscode.ConfigurationTarget.WorkspaceFolder);
  await eventually('configuration restarted server', async () => /检查通过/.test(await check()));
  for (const [fileName, source] of [[file, yaml], [`${root}/辅助.json`, json]]) {
    const dep = await workspace.openTextDocument(fileName);
    await edit(dep, source.replace('meanwhile.blueprint/2', 'broken'));
    assert.match(await check(main.uri.toString()), /未通过/);
    await eventually('dependency diagnostic', () => languages.getDiagnostics(dep.uri).some(d => d.source === 'mw'));
    await edit(dep, source);
    assert.match(await check(), /检查通过/);
    await eventually('clear dependency diagnostic', () => !languages.getDiagnostics(dep.uri).some(d => d.source === 'mw'));
  }
  // If an unrelated JSON overlay leaked, its canonical path would shadow
  // the configured file in the server's snapshot.
  await fs.symlink('辅助.json', `${root}/unrelated.json`);
  const unrelated = await workspace.openTextDocument(`${root}/unrelated.json`);
  await edit(unrelated, '{}');
  assert.match(await check(), /检查通过/);
  console.log('PASS: folder configuration restart, unsaved YAML and JSON dependencies, routed diagnostics');
}

exports.run = async () => {
  const mode = process.env.MW_TEST_MODE;
  const ext = vscode.extensions.getExtension('tursom.meanwhile-language-tools');
  assert.ok(ext);
  const [root, other] = workspace.workspaceFolders.map(f => f.uri.fsPath);
  if (mode === '--vsix') {
    assert.equal(path.dirname(ext.extensionPath), path.join(path.dirname(root), 'extensions'));
    await fs.access(path.join(ext.extensionPath, 'bin/mw-lsp'), fs.constants.X_OK);
  }
  const file = `${root}/main.mw`;
  const dependency = `${root}/packs/demo/lib/blueprint.mw`;
  const lib = 'pack demo.library @1\ncomponent Placement on node { at: node, relation: str, worn: bool }\n' +
    'fn owns(actor: node, item: node) -> bool { return actor == item }';
  await write(dependency, lib);
  // Ensure the file watcher sees the file event itself, not a coalesced
  // creation of an entire parent directory.
  const later = `${root}/packs/demo/later/blueprint.mw`;
  await fs.mkdir(path.dirname(later));
  const changed = lib.replace('item: node', 'item: node, other: node');
  await write(`${other}/packs/demo/lib/blueprint.mw`, changed);
  await write(file, 'pack demo.app @1\n\n');
  const main = await workspace.openTextDocument(file);
  await staticFeatures(main);
  await eventually('extension activation on MW', () => ext.isActive);
  if (mode === '--untrusted') {
    assert.equal(workspace.isTrusted, false);
    assert.match(await check(), /未受信任/);
    await execute('meanwhile.restartServer');
    assert.match(await check(), /未受信任/);
    console.log('PASS: restricted workspace cannot start the built-in server');
    return;
  }
  if (mode === '--static') {
    assert.match(await check(), /未检查/);
    await execute('meanwhile.restartServer');
    assert.match(await check(), /未检查/);
    console.log('PASS: missing binary leaves static functionality available');
    return;
  }
  const source = 'pack demo.app @1\nuse demo.library @1\nfn test(a: node) -> bool { return demo.library::owns(a, a) }';
  await edit(main, source);
  assert.match(await check(), /检查通过/);
  const dep = await workspace.openTextDocument(dependency);
  await edit(dep, changed);
  assert.match(await check(main.uri.toString()), /未保存.*expects 3 arguments/);
  await eventually('diagnostic on caller', () => languages.getDiagnostics(main.uri).some(d => d.range.start.line === 2));
  await edit(dep, lib);
  assert.match(await check(), /检查通过/);
  await eventually('clear diagnostics', () => !languages.getDiagnostics(main.uri).length);
  await execute('meanwhile.restartServer');
  assert.match(await check(), /检查通过/);
  console.log('PASS: isolated roots, command, unsaved MW dependency, restart');
  await providers(root, main);
  await edit(main, 'pack demo.app @1\nuse later @1');
  assert.ok(await main.save());
  await eventually('missing dependency', () => languages.getDiagnostics(main.uri).length);
  await write(later, 'pack later @1');
  await eventually('file create notification', () => !languages.getDiagnostics(main.uri).length);
  await fs.unlink(later);
  await eventually('file delete notification', () => languages.getDiagnostics(main.uri).length);
  console.log('PASS: save, watched file create/delete');
  await directoryPackage(root);
  await window.showTextDocument(main);
  await dependencies(root, main);
  const draft = await workspace.openTextDocument({ language: 'meanwhile-mw', content: 'pack draft @1' });
  assert.match(await check(draft.uri.toString()), /检查通过/);
  console.log('PASS: untitled MW draft');
};
