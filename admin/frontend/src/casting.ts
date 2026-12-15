import type { Casting, CastingCatalog, CastingEntry } from './types';
import { parsePatch } from './initial.ts';

export type CastRow = { kind: 'replace' | 'add' | 'remove'; id: string; entry: CastingEntry };
export type Relationship = { from: string; to: string; text: string };
export type CastingDraft = { rows: CastRow[]; links: Relationship[]; initial: string; control?: string; packages: string[] };

// Keep incomplete rows and foreign IDs editable until the user previews or saves.
export function castingDraft(value: Casting = {}): CastingDraft {
  const rows: CastRow[] = [];
  for (const kind of ['replace', 'add'] as const) {
    for (const [id, entry] of Object.entries(value[kind] ?? {})) rows.push({ kind, id, entry });
  }
  for (const id of value.remove ?? []) rows.push({ kind: 'remove', id, entry: {} });
  const links = Object.entries(value.relationships ?? {}).map(([key, text]) => {
    const [from, to] = key.split('->');
    return { from, to, text };
  });
  return { rows, links, control: value.control, packages: value.packages ?? [], initial: JSON.stringify(value.initial, null, 2) ?? '' };
}

export function castIds(slots: string[], draft: CastingDraft, immediateOnly = false) {
  const ids = new Set(slots);
  for (const { kind, id, entry } of draft.rows) {
    if (kind === 'remove') ids.delete(id);
    if (kind === 'add' && id.trim() && (!immediateOnly || !entry.arrival || entry.arrival === 'immediate')) {
      ids.add(id.trim());
    }
  }
  return [...ids];
}

export function prepareCasting(draft: CastingDraft, catalog: CastingCatalog): Casting {
  const result: Casting = {};
  if (draft.packages.length) result.packages = draft.packages;
  const initial = parsePatch(draft.initial);
  if (initial) result.initial = initial;
  const seen = new Set<string>();
  for (const row of draft.rows) {
    const { kind, entry } = row;
    const id = row.id.trim();
    if (!/^[a-z][a-z0-9_-]{0,47}$/.test(id) || id === 'external') throw new Error('实例 ID 需以小写字母开头，可含小写字母、数字、短横线或下划线，最多 48 位，不能为 external');
    if (seen.has(id)) throw new Error(`实例 ID 重复：${id}`);
    seen.add(id);
    const exists = Object.hasOwn(catalog.slots, id);
    if (kind === 'add' && exists) throw new Error(`角色 ${id} 已存在，请改用替换`);
    if (kind !== 'add' && !exists) throw new Error(`当前故事没有角色 ${id}，请重新选择`);
    if (kind === 'remove') {
      if (catalog.slots[id].required) throw new Error(`不能移除必需角色 ${id}`);
      (result.remove ??= []).push(id);
      continue;
    }
    if (entry.pool ? entry.card || !entry.pool.length : !entry.card) {
      throw new Error(`${id}：请选择一张人物卡或一个非空随机池`);
    }
    if (kind !== 'add' && entry.arrival && entry.arrival !== 'immediate') {
      throw new Error(`${id}：只有新增角色可设置登场时机`);
    }
    if (entry.arrival === 'delayed' && (!entry.after || !Number.isInteger(entry.after) || entry.after < 1 || entry.after > 525600)) {
      throw new Error(`${id}：延迟分钟数必须为 1 到 525600 之间的整数`);
    }
    if (entry.arrival === 'trigger' && !entry.trigger?.trim()) throw new Error(`${id}：请填写触发条件`);
    const fields = Object.entries(entry).filter(([key, value]) => {
      if (key === 'after' && entry.arrival !== 'delayed') return false;
      if (key === 'trigger' && entry.arrival !== 'trigger') return false;
      return value !== undefined && (typeof value !== 'string' || value.trim());
    });
    result[kind] = { ...result[kind], [id]: Object.fromEntries(fields) };
  }
  const ids = castIds(Object.keys(catalog.slots), draft);
  if (draft.control) {
    if (!ids.includes(draft.control)) throw new Error(`玩家角色 ${draft.control} 缺席，请重新选择`);
    result.control = draft.control;
  }
  for (const { from, to, text } of draft.links) {
    if (!ids.includes(from) || !ids.includes(to) || !text.trim()) throw new Error('请选择有效的关系双方并填写关系');
    const key = `${from}->${to}`;
    if (Object.hasOwn(result.relationships ?? {}, key)) throw new Error(`关系重复：${key}`);
    (result.relationships ??= {})[key] = text.trim();
  }
  return result;
}
