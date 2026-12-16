import { api } from './api.ts';

type Fields = Record<string, unknown>;
export type Inspection = { seed: number; base: Fields; data: Fields };

export function isObject(value: unknown): value is Fields {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function parseJson(text: string) {
  return JSON.parse(text, (_, value) => {
    if (typeof value === 'number' && !Number.isFinite(value)) throw new Error('数值超出范围');
    return value;
  });
}

export function parsePatch(text: string): Fields | undefined {
  if (!text.trim()) return;
  let value: unknown;
  try {
    value = parseJson(text);
  } catch (ex) {
    throw new Error(`开局补丁 JSON 有误：${(ex as Error).message}`);
  }
  if (!isObject(value) || Object.hasOwn(value, '$delete')) throw new Error('开局补丁须为各数据段组成的 JSON 对象');
  return Object.keys(value).length ? value : undefined;
}

// Only the explicit load action may request private data. An effective snapshot alone
// cannot tell us whether reverting an existing override should remove the patch key.
export async function inspectInitial(id: string, input: Parameters<typeof api.previewCasting>[1], signal?: AbortSignal): Promise<Inspection> {
  const { initial: data, seed } = await api.previewCasting(id, { ...input, inspect: true }, signal);
  if (!isObject(data)) throw new Error('预览未返回开局数据');
  const { initial, ...casting } = input.casting ?? {};
  if (!initial) return { data, base: data, seed };
  const base = await api.previewCasting(id, { ...input, casting, seed, inspect: true }, signal);
  if (!isObject(base.initial) || base.seed !== seed) throw new Error('无法获取同一种子的开局基准数据');
  return { data, base: base.initial, seed };
}

function same(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((v, i) => same(v, b[i]));
  return isObject(a) && isObject(b) && Object.keys(a).length === Object.keys(b).length &&
    Object.keys(a).every((k) => Object.hasOwn(b, k) && same(a[k], b[k]));
}

function field(value: unknown, key: string) {
  return isObject(value) && Object.hasOwn(value, key) ? value[key] : undefined;
}

// undefined denotes absence, never JSON null. Keep untouched preset instructions
// verbatim so derived/private fields from the server don't leak into the patch.
function diff(base: unknown, current: unknown, next: unknown, patch: unknown): unknown {
  if (same(current, next)) return patch;
  // An unchanged sibling may intentionally pin a story default in a reusable preset.
  if (!(isObject(current) && isObject(next)) && same(base, next)) return undefined;
  if (next === undefined) return { $delete: true };
  if (!isObject(next)) return next;
  if (Object.keys(next).length === 1 && next.$delete === true) throw new Error('{"$delete":true} 是补丁保留值，请在上级对象中移除该键');
  // Restoring a deleted object starts from its original fields, not the deletion marker.
  if (!isObject(current)) {
    current = base;
    patch = undefined;
  }
  const entries: [string, unknown][] = [];
  const keys = new Set([base, current, next, patch].flatMap((v) => isObject(v) ? Object.keys(v) : []));
  for (const k of keys) {
    const change = diff(field(base, k), field(current, k), field(next, k), field(patch, k));
    if (change !== undefined) entries.push([k, change]);
  }
  return entries.length || !isObject(base) ? Object.fromEntries(entries) : undefined;
}

export function editInitial(view: Inspection, text: string, section: string, key: string | undefined, json: string) {
  const value = parseJson(json);
  const current = view.data[section];
  const next = key === undefined ? value : { ...(isObject(current) ? current : {}), [key]: value };
  const { [section]: previous, ...rest } = parsePatch(text) ?? {};
  const change = diff(field(view.base, section), current, next, previous);
  const patch = change === undefined ? rest : { ...rest, [section]: change };
  return {
    view: { ...view, data: { ...view.data, [section]: next } },
    text: Object.keys(patch).length ? JSON.stringify(patch, null, 2) : '',
  };
}
