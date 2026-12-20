import { createContext, useContext } from 'react'
import type { ReadQueries } from './studioData'
import type { components } from '../gen/api'
import type { StudioClient, StudioViewSummary } from './client'
import type { StudioConfig } from './schema'
import type { Value } from './workbenchValues'

export interface InspectedEntity {
  kind: 'node' | 'edge'
  id: Value
  comps: string[]
  props: Record<string, Record<string, Value>>
  src?: Value
  dst?: Value
}

export interface StudioState {
  client: StudioClient
  reads: ReadQueries
  showTasks(): void
  branch: string
  scope: string
  scopes?: string[]
  revision: number
  lock: string
  schema: components['schemas']['CompiledSummary']
  config: StudioConfig
  principal?: string
  views?: StudioViewSummary[]
  variables: Record<string, unknown>
  setVariable(name: string, value: unknown): void
  selection?: Value
  inspected?: InspectedEntity
  select(value: Value, details?: InspectedEntity): void
  graphNonce?: number
  knownNodes?: components['schemas']['WorldGraphNode'][]
  setKnownNodes?(nodes: components['schemas']['WorldGraphNode'][]): void
  committed?(): void
  notifyGraphMutated?(revision: number, selectAfter?: Value): void
  openCreateEdge?(srcNodeId: string, scope: string): void
  openPage(page: string, params?: Record<string, unknown>): void
  openAction(op: string, defaults: Record<string, unknown>, source?: string): void
  memory: Map<string, unknown>
  dirty: Set<string>
}

export const StudioContext = createContext<StudioState | null>(null)
export function useStudio() {
  const studio = useContext(StudioContext)
  if (!studio) throw new Error('工作台上下文未就绪')
  return studio
}
