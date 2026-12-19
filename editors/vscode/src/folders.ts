import { posix as path } from 'node:path';
import { realpathSync } from 'node:fs';

export interface Folder {
  uri: string;
  packRoots: string[];
  dependencyFiles: string[];
}

// Match the server's relative-path contract, not VS Code globs. A bad
// configuration must not silently turn into a smaller, apparently valid index.
export function folder(uri: string, roots: unknown, files: unknown): Folder {
  function paths(value: unknown, key: string): string[] {
    if (!Array.isArray(value)) throw new Error(`meanwhile.${key} 应为相对路径列表`);
    return [...new Set(value.map(item => {
      if (typeof item !== 'string' || !item || /[:\\\0]/.test(item) || path.isAbsolute(item)
        || item.split('/').includes('..')
        || (key === 'dependencyFiles' && !/\.(mw|yaml|yml|json)$/.test(item) && path.basename(item) !== 'pack.toml')) {
        throw new Error(`请检查 ${uri} 的 meanwhile.${key}，仅支持根内相对路径`);
      }
      return path.normalize(item).replace(/\/$/, '');
    }))];
  }
  const packRoots = paths(roots ?? ['packs'], 'packRoots');
  return {
    uri,
    packRoots: packRoots.length ? packRoots : ['packs'],
    dependencyFiles: paths(files ?? [], 'dependencyFiles'),
  };
}

export function packageInput(file: string): boolean {
  return file.endsWith('.mw') || path.basename(file) === 'pack.toml';
}

// Watch possible members even before pack.toml exists. Only the server decides
// whether a directory is a package and whether a file is importable.
export function candidate(config: Folder, relative: string): boolean {
  if (path.isAbsolute(relative) || relative.split('/').includes('..')) return false;
  if (config.dependencyFiles.includes(relative)) return true;
  if (!packageInput(relative) && path.basename(relative) !== 'blueprint.yaml') return false;
  if (config.dependencyFiles.some(file => packageInput(file) && path.dirname(file) === path.dirname(relative))) return true;
  const parts = relative.split('/');
  if (parts.length < 3) return false;
  return config.packRoots.includes(parts.slice(0, -3).join('/') || '.');
}

// Only the editor's already-open dependency buffers go through this check.
// The Rust catalog independently enforces ownership for all disk traversal.
export function contained(root: string, file: string): boolean {
  try {
    const relative = path.relative(realpathSync.native(root), realpathSync.native(file));
    return relative !== '..' && !relative.startsWith('../');
  } catch {
    return false;
  }
}
