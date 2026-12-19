const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { downloadAndUnzipVSCode, resolveCliPathFromVSCodeExecutablePath, runTests } = require('@vscode/test-electron');

async function main() {
  const mode = process.argv[2] ?? '--server';
  if (!['--static', '--server', '--untrusted', '--vsix'].includes(mode)) {
    throw new Error('Expected --static, --server, --untrusted or --vsix PATH');
  }
  const root = path.resolve(__dirname, '..');
  if (mode === '--server' || mode === '--untrusted') require('../scripts/stage.cjs');
  const vscodeExecutablePath = process.env.VSCODE_EXECUTABLE_PATH || await downloadAndUnzipVSCode('1.96.4');
  fs.mkdirSync(path.join(root, '.vscode-test'), { recursive: true });
  const temp = fs.mkdtempSync(fs.realpathSync(path.join(root, '.vscode-test')) + '/host-');
  try {
    const profile = [`--user-data-dir=${temp}/profile`, `--extensions-dir=${temp}/extensions`, '--no-sandbox'];
    const folders = ['蓝图 🦀', 'second'].map(name => ({ path: path.join(temp, name) }));
    for (const folder of folders) fs.mkdirSync(folder.path);
    const workspace = `${temp}/test.code-workspace`;
    fs.writeFileSync(workspace, JSON.stringify({ folders, settings: {
      'extensions.autoUpdate': false, 'extensions.autoCheckUpdates': false, 'editor.wordBasedSuggestions': 'off',
    } }));
    let extensionDevelopmentPath = root;
    if (mode === '--static') {
      // Explicitly omit bin/, even after a previous successful build.
      extensionDevelopmentPath = `${temp}/static`;
      fs.mkdirSync(extensionDevelopmentPath);
      for (const file of ['package.json', 'out', 'language-configuration.json', 'snippets', 'syntaxes']) {
        fs.cpSync(path.join(root, file), path.join(extensionDevelopmentPath, file), { recursive: true });
      }
      fs.symlinkSync(path.join(root, 'node_modules'), `${extensionDevelopmentPath}/node_modules`);
    } else if (mode === '--vsix') {
      const vsix = fs.realpathSync(process.argv[3]);
      execFileSync(resolveCliPathFromVSCodeExecutablePath(vscodeExecutablePath),
        [...profile, '--install-extension', vsix], { stdio: 'inherit' });
      // The test harness needs a development extension. The actual MW extension
      // must come from the installed VSIX, NOT the checkout or its node_modules.
      extensionDevelopmentPath = `${temp}/runner`;
      fs.mkdirSync(extensionDevelopmentPath);
      fs.writeFileSync(`${extensionDevelopmentPath}/package.json`, JSON.stringify({
        name: 'mw-test-runner', publisher: 'test', version: '0.0.1', engines: { vscode: '^1.96.0' },
      }));
    }
    const extensionTestsPath = path.join(__dirname, 'host.cjs');
    const launchArgs = [workspace, ...profile, '--disable-gpu', '--disable-telemetry', '--disable-crash-reporter'];
    if (mode === '--untrusted') {
      // test-electron's runTests always injects --disable-workspace-trust.
      fs.mkdirSync(`${temp}/profile/User`, { recursive: true });
      fs.writeFileSync(`${temp}/profile/User/settings.json`, JSON.stringify({
        'security.workspace.trust.enabled': true, 'security.workspace.trust.startupPrompt': 'never',
      }));
      execFileSync(vscodeExecutablePath, [...launchArgs, '--disable-updates', '--skip-welcome', '--skip-release-notes',
        `--extensionDevelopmentPath=${root}`, `--extensionTestsPath=${extensionTestsPath}`], {
        env: { ...process.env, MW_TEST_MODE: mode }, stdio: 'inherit', timeout: 45000,
      });
      return;
    }
    await runTests({
      vscodeExecutablePath, extensionDevelopmentPath, extensionTestsPath, launchArgs,
      extensionTestsEnv: { MW_TEST_MODE: mode },
    });
  } finally {
    fs.rmSync(temp, { recursive: true, force: true, maxRetries: 3 });
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
