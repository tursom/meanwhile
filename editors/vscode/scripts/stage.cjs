const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const root = path.resolve(__dirname, '..');
const source = path.resolve(root, '../../tools/mw-lsp/target/release/mw-lsp');
const bin = path.join(root, 'bin');
const target = path.join(bin, 'mw-lsp');

if (process.platform !== 'linux' || process.arch !== 'x64') throw new Error('Package on Linux x64');
if (!fs.existsSync(source)) {
  throw new Error('Build first: cargo build --locked --release --manifest-path ../../tools/mw-lsp/Cargo.toml');
}
// Reject an accidental cross-build or a script before packaging. Never obtain
// the executable from settings, PATH, a previous staging run or the network.
const bytes = fs.readFileSync(source);
if (bytes.length < 64 || bytes.toString('hex', 0, 6) !== '7f454c460201' || bytes.readUInt16LE(18) !== 62) {
  throw new Error('Expected a little-endian x86-64 ELF mw-lsp');
}
const revision = execFileSync('git', ['rev-parse', '--verify', 'HEAD'], { cwd: root, encoding: 'utf8' });
fs.mkdirSync(bin, { recursive: true });
fs.writeFileSync(`${target}.tmp`, bytes, { mode: 0o755 });
fs.chmodSync(`${target}.tmp`, 0o755);
fs.renameSync(`${target}.tmp`, target);
fs.writeFileSync(path.join(bin, 'commit'), revision);
console.log(`Staged ${source} (${revision.trim()})`);
