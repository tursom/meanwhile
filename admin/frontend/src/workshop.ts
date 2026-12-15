import type { WorkshopProfile, WorkshopProfiles } from './types';

export function parseRoot(root: string, fallback: string) {
  const match = /^(?:([^\s/:@]+):)?([^\s/:@]+\/[^\s/:@]+)@([^\s/:@]+)$/.exec(root);
  if (!match) return;
  return { source: match[1] ?? fallback, name: match[2], version: match[3] };
}

export function bundleTarget(profile: WorkshopProfile, sources: WorkshopProfiles['sources']) {
  const { source, packages, roots, overrides } = profile;
  const aliases = new Set([
    ...roots.map((root) => parseRoot(root, source)?.source ?? source),
    ...Object.values(overrides ?? {}),
    ...(packages ?? []).map((pkg) => pkg.source ?? source),
  ]);
  const sites = sources.filter((s) => aliases.has(s.name));
  if (sites.length !== aliases.size) return { error: '锁内有未配置的工坊源' };
  if (new Set(sites.map((s) => s.url)).size !== 1) return { error: '跨源组合不能发布为整合包' };
  return { source: aliases.has(source) ? source : sites[0].name };
}

export function parseOverrides(text: string, sources: string[]) {
  const entries = new Map<string, string>();
  for (const line of text.split('\n')) {
    if (!line.trim()) continue;
    const match = /^([a-z][a-z0-9_]{0,63})\s*=\s*([^\s=]+)$/.exec(line.trim());
    if (!match) return { error: '依赖源格式：包 ID=源别名' };
    const [, id, source] = match;
    if (!sources.includes(source)) return { error: `未配置工坊源「${source}」` };
    if (entries.has(id)) return { error: `重复指定依赖「${id}」` };
    entries.set(id, source);
  }
  return { overrides: entries.size ? Object.fromEntries(entries) : undefined };
}
