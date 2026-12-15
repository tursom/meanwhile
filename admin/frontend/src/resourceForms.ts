import type { Resource, ResourceDraft, ResourceLibrary, ResourceManifest, ResourceSchema } from './types';

export function packageName(id: string, { data }: ResourceManifest) {
  return typeof data?.name === 'string' && data.name.trim() ? data.name : id;
}

export function playerPackageDraft(input: string) {
  const name = input.trim();
  const error = input && !name ? '请输入包名'
    : Array.from(name).length > 64 ? '包名不能超过 64 个字符'
    : /[\p{C}\p{Z}]/u.test(name.replaceAll(' ', '')) ? '包名只能包含可见字符和普通空格' : '';
  return { name, error, valid: !!name && !error };
}

export function visibleResources(library: ResourceLibrary, pkg: string) {
  const allowed = new Set([pkg, ...Object.keys(library.packages[pkg]?.requires ?? {})]);
  return Object.values(library.resources).filter((item) => allowed.has(item.id.split('.')[0]));
}

export function customSchemas(resources: Resource[]): Record<string, ResourceSchema> {
  return Object.fromEntries(resources
    .filter((item) => item.type === 'core.ResourceType')
    .map((item) => [item.id, item.data as unknown as ResourceSchema]));
}

export function fieldGroups(schema: ResourceSchema) {
  const remaining = new Set(Object.keys(schema.fields));
  const groups = (schema.editor ?? []).map(({ title, fields }) => ({
    title, fields: fields.filter((key) => remaining.delete(key)),
  })).filter((group) => group.fields.length);
  if (remaining.size) groups.push({ title: groups.length ? '其他字段' : '资源字段', fields: [...remaining] });
  return groups;
}

export function newResource(pkg: string, type: string, schema: ResourceSchema): ResourceDraft {
  const data = Object.fromEntries(Object.entries(schema.fields)
    .filter(([, field]) => field.default !== undefined)
    .map(([key, field]) => [key, field.default]));
  return { id: `${pkg}.`, resource_version: '1.0.0', type, data };
}

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

// Keep unfinished JSON text in the draft; never submit a previous valid value.
export function prepareResource(draft: ResourceDraft, schema: ResourceSchema): ResourceDraft {
  const data = { ...draft.data };
  for (const [key, field] of Object.entries(schema.fields)) {
    let value = data[key];
    if (value === undefined) continue;
    if (field.type === 'object' || field.type === 'objects' || field.type === 'refs') {
      const label = field.label ?? key;
      if (typeof value === 'string') {
        try {
          value = JSON.parse(value);
        } catch {
          throw new Error(`${label}：JSON 格式错误`);
        }
      }
      if (field.type === 'objects') {
        if (!Array.isArray(value) || !value.every(isObject)) throw new Error(`${label}：必须是 JSON 对象列表`);
      } else if (!isObject(value)) {
        throw new Error(`${label}：必须是 JSON 对象`);
      } else if (field.type === 'refs' && Object.values(value).some((id) => typeof id !== 'string')) {
        throw new Error(`${label}：引用值必须是资源 ID 字符串`);
      }
      data[key] = value;
    }
    if (field.type === 'integer' && !Number.isSafeInteger(value)) {
      throw new Error(`${field.label ?? key}：请输入安全整数`);
    }
  }
  return { ...draft, data };
}
