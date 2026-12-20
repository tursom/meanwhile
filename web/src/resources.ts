import { routes } from './gen/client'
import { unwrap, useResource, useSession } from './session'

// Some administrative endpoints return a dictionary without a response_model.
// Validate that boundary before using ids, revision tokens or branch heads.
export function record(value: unknown): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) throw new Error('服务端数据格式有误')
  return value as Record<string, unknown>
}
export function text(value: unknown) {
  if (typeof value !== 'string') throw new Error('缺少文本字段')
  return value
}
export function count(value: unknown) {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) throw new Error('无效的修订号')
  return value
}
export function list(value: unknown): unknown[] {
  if (!Array.isArray(value)) throw new Error('服务端未返回列表')
  return value
}
function revisions(value: unknown) {
  return Object.fromEntries(Object.entries(record(value)).map(([key, rev]) => [key, count(rev)]))
}
function pack(value: unknown) {
  const row = record(value)
  return { id: text(row.id), version: count(row.version) }
}
export function useLibrary() {
  const { sdk } = useSession()
  return useResource({ resource: 'library', topics: ['library.packs'] }, async signal => {
    const data = record(await unwrap(sdk.GET(routes.LibraryPacks, { signal })))
    const packs = list(data.packs).map(p => {
      const row = record(p)
      const origin: 'builtin' | 'user' = row.origin === 'builtin' ? 'builtin' : 'user'
      return {
        ...pack(p),
        digest: text(row.digest),
        requires: list(row.requires).map(pack),
        origin,
        editable: typeof row.editable === 'boolean' ? row.editable : origin === 'user',
        has_mw_source: Boolean(row.has_mw_source),
        title: typeof row.title === 'string' && row.title.trim() ? row.title : undefined,
      }
    })
    return { revision: text(data.revision), packs }
  })
}
export function useWorkspaces() {
  const { sdk } = useSession()
  return useResource({ resource: 'workspaces', topics: ['workspace.created', 'workspace.deleted'] }, async signal => {
    const data = record(await unwrap(sdk.GET(routes.Workspaces, { signal })))
    return list(data.workspaces).map(text)
  })
}
export const commits = ['workspace.commit', 'collab.changes', 'collab.reviews']
// This response includes all branch heads. Individual timelines are branch-scoped.
export function useWorkspace(id: string) {
  const { sdk } = useSession()
  return useResource({ resource: 'workspace', workspace: id,
    topics: [...commits, 'workspace.tags', 'workspace.branches', 'workspace.deleted', 'workspace.created'] }, async signal => {
    const data = record(await unwrap(sdk.GET(routes.WorkspacesId, { params: { path: { id } }, signal })))
    if (data.id !== id) throw new Error('工作区不匹配')
    return { id, instanceId: data.instance_id == null ? null : text(data.instance_id),
      branches: revisions(data.branches), delete_token: text(data.delete_token), scopes: list(data.scopes).map(text),
      tags: revisions(data.tags), locks: record(data.branch_locks) }
  })
}
export type Workspace = NonNullable<ReturnType<typeof useWorkspace>['data']>
