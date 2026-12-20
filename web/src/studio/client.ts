import type { components } from '../gen/api'
import type { Scope } from '../cache'
import type { StudioConfig } from './schema'

type S = components['schemas']
export type QueryOutcome = S['Done'] | S['NeedsOverlay'] | S['NeedsSearch']
export type ApplyOutcome = S['Committed'] | S['Suspended']
export interface StudioCapabilities { readonly author: boolean; readonly timeline: boolean; readonly graph?: boolean }
export interface StudioTarget { branch: string; lock: S['Blueprints']; scopes: string[] }
export interface StudioSnapshot extends StudioTarget { schema: S['CompiledSummary'] }
export interface StudioViewSummary {
  id: string
  title: string
  description: string
  match_packs: string[]
  allowed_queries: string[]
  allowed_actions: string[]
  height: number
  sha256: string
  size_bytes: number
}
export interface StudioViewBundle {
  manifest: StudioViewSummary
  html: string
}
export interface StudioSettings {
  instance_id?: string | null
  branch: string
  at: number
  lock_id: string
  config_revision: string
  source: 'custom' | 'composed' | 'fallback'
  configs: StudioConfig[]
  views?: StudioViewSummary[]
  warnings: string[]
}
export interface SaveSettings {
  branch: string
  expected_lock_id: string
  expected_config_revision: string
  config: StudioConfig | null
}
export interface TimelinePage {
  rows: { revision: number; parent: number | null }[]
  next?: string
}

/** Bound to one authenticated workspace. A null event means the host may have missed changes. */
export interface StudioClient {
  readonly id: string
  readonly capabilities: StudioCapabilities
  snapshot(target: StudioTarget, signal?: AbortSignal): Promise<StudioSnapshot>
  query(body: S['Query'], signal?: AbortSignal): Promise<QueryOutcome>
  apply(body: S['Apply']): Promise<ApplyOutcome>
  resume(body: S['Resume']): Promise<ApplyOutcome | QueryOutcome>
  authorPreview(body: S['Apply']): Promise<unknown>
  authorApply(body: S['AuthorApply']): Promise<ApplyOutcome>
  timeline(branch: string, cursor?: string, signal?: AbortSignal): Promise<TimelinePage>
  subscribe(listener: (event: Scope | null) => void): () => void
  settings(branch: string, at: number, signal?: AbortSignal): Promise<StudioSettings>
  saveSettings(body: SaveSettings): Promise<StudioSettings>
  view?(branch: string, at: number, viewId: string, signal?: AbortSignal): Promise<StudioViewBundle>
  graph?(body: S['WorldGraphQuery'], signal?: AbortSignal): Promise<S['WorldGraphResult']>
  editGraph?(body: S['GraphEditRequest']): Promise<S['GraphEditResult']>
}

export class StudioError extends Error {
  readonly detail: S['ErrorEnvelope']['error']
  constructor(error: S['ErrorEnvelope']['error']) {
    const span = error.span
    const where = span ? ` · ${span.pack_id} ${span.rule} (${span.line}, ${span.col})` : ''
    const warning = error.written === false ? '' : ' 请核对工作区状态，勿重复提交。'
    super(`${error.code} · ${error.detail}${where}${warning}`)
    this.detail = error
  }
}
