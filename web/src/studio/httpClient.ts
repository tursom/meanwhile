import type { QueryCache } from '../cache'
import { createSDK, routes } from '../gen/client'
import { count, list, record, text } from '../resources'
import { unwrap } from '../session'
import type { StudioClient, StudioSettings, StudioViewBundle, StudioViewSummary } from './client'
import { parseStudioConfig } from './schema'

type SDK = ReturnType<typeof createSDK>
function required<T>(value: T | undefined): T {
  if (value === undefined) throw new Error('服务未返回执行结果，请核对工作区状态。')
  return value
}

export async function readTimeline(sdk: SDK, id: string, branch: string, cursor?: string, signal?: AbortSignal) {
  const result = record(await unwrap(sdk.GET(routes.WorkspacesIdTimeline, {
    signal, params: { path: { id }, query: { branch, cursor, limit: 12 } },
  })))
  const next = result.next_cursor == null ? undefined : text(result.next_cursor)
  const rows = list(result.entries).map(item => {
    const row = record(item)
    return { revision: count(row.revision), parent: row.parent_rev == null ? null : count(row.parent_rev) }
  })
  return { rows, next }
}

function readViewSummary(raw: unknown): StudioViewSummary {
  const item = record(raw)
  return {
    id: text(item.id),
    title: text(item.title),
    description: item.description == null ? '' : text(item.description),
    match_packs: list(item.match_packs).map(text),
    allowed_queries: list(item.allowed_queries ?? []).map(text),
    allowed_actions: list(item.allowed_actions ?? []).map(text),
    height: count(item.height),
    sha256: text(item.sha256),
    size_bytes: count(item.size_bytes),
  }
}

function readViewBundle(raw: unknown): StudioViewBundle {
  const item = record(raw)
  return { manifest: readViewSummary(item.manifest), html: text(item.html) }
}

function readSettings(raw: unknown): StudioSettings {
  const result = record(raw)
  const source = text(result.source)
  if (source !== 'composed' && source !== 'fallback' && source !== 'custom') throw new Error('未知的工作台配置来源')
  const warnings = list(result.warnings).map(text)
  const configs = list(result.configs).flatMap(item => {
    try { return [parseStudioConfig(item)] } catch (error) { warnings.push(String(error)); return [] }
  })
  const views = list(result.views ?? []).flatMap(item => {
    try { return [readViewSummary(item)] } catch (error) { warnings.push(String(error)); return [] }
  })
  return {
    instance_id: result.instance_id == null ? null : text(result.instance_id),
    branch: text(result.branch), at: count(result.at), lock_id: text(result.lock_id),
    config_revision: text(result.config_revision), source, configs, views, warnings,
  }
}

/** Reuse the account's SDK and event stream. No per-panel connection or credentials. */
export function httpStudioClient(id: string, sdk: SDK, cache: QueryCache): StudioClient {
  const path = { id }
  const params = { path }
  return {
    id, capabilities: { author: true, timeline: true, graph: true },
    async snapshot(target, signal) {
      const schema = await unwrap(sdk.GET(routes.WorkspacesIdStudio, {
        signal, params: { path, query: { branch: target.branch, at: target.lock.revision } },
      }))
      return { ...target, schema: required(schema) }
    },
    query: (body, signal) => unwrap(sdk.POST(routes.WorkspacesIdQuery, { params, body, signal })).then(required),
    apply: body => unwrap(sdk.POST(routes.WorkspacesIdApply, { params, body })).then(required),
    resume: body => unwrap(sdk.POST(routes.WorkspacesIdResume, { params, body })).then(required),
    authorPreview: body => unwrap(sdk.POST(routes.WorkspacesIdStoryAuthorPreview, { params, body })),
    authorApply: body => unwrap(sdk.POST(routes.WorkspacesIdStoryAuthorApply, { params, body })).then(required),
    timeline: (branch, cursor, signal) => readTimeline(sdk, id, branch, cursor, signal),
    subscribe: listener => cache.observe(event => {
      if (!event || event.workspace_id === id) listener(event)
    }),
    async settings(branch, at, signal) {
      const result = readSettings(await unwrap(sdk.GET(routes.WorkspacesIdStudioConfig, {
        signal, params: { path, query: { branch, at } },
      })))
      if (result.branch !== branch || result.at !== at) throw new Error('工作台配置目标不匹配')
      return result
    },
    async saveSettings(body) {
      return readSettings(await unwrap(sdk.PUT(routes.WorkspacesIdStudioConfig, { params, body })))
    },
    async view(branch, at, viewId, signal) {
      return readViewBundle(await unwrap(sdk.GET(routes.WorkspacesIdStudioViewsViewId, {
        signal, params: { path: { id, view_id: viewId }, query: { branch, at } },
      })))
    },
    graph: (body, signal) => unwrap(sdk.POST(routes.WorkspacesIdGraph, { params, body, signal })).then(required),
    editGraph: body => unwrap(sdk.POST(routes.WorkspacesIdGraphEdit, { params, body })).then(required),
  }
}
