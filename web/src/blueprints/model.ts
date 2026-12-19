import type { components } from '../gen/api'

type S = components['schemas']
export type Lock = S['Blueprints']
export type Updates = S['BlueprintUpdates']
export type Candidate = S['BlueprintCandidate']
export type Resolution = S['BlueprintResolution']
export type Preview = S['BlueprintReport']
export type Receipt = S['BlueprintCommit']
export type Submission = S['BlueprintApply']
export type Approved = { body: Submission; target: string; digest: string }
export type Draft = S['BlueprintDraft']
type Mode = S['BlueprintInstallation']['mode']
export type Entity = { scope: string; kind: 'node' | 'edge'; id: string; generation: string }
export type Choice = {
  candidate: Candidate; mode: Mode; entities: Entity[]; params: string; migrations: string; path: string
}
export function choose(candidate: Candidate): Choice {
  return { candidate, mode: 'rules_only', entities: [], params: '', migrations: '', path: '' }
}

export function sameCandidate(c: Candidate, candidate: Candidate) {
  return c.id === candidate.id && c.op === candidate.op && c.version === candidate.version && c.digest === candidate.digest
}

export function currentChoices(choices: Choice[], updates: Updates, preview?: Preview) {
  if (!choices.every(({ candidate }) => updates.candidates.some(c => sameCandidate(c, candidate)))) return false
  // The resolver may include new dependencies that were not explicitly selected.
  const dependencies = preview?.diff.dependencies
  return !Array.isArray(dependencies) || dependencies.every(row => !row?.after ||
    updates.candidates.some(c => c.id === row.after.id && c.digest === row.after.digest && c.version === row.after.version))
}

function parse(raw: string, field: string): unknown {
  try { return JSON.parse(raw) }
  catch { throw new Error(`${field}需要有效的 JSON`) }
}
function object(value: unknown, field: string) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`${field}需要 JSON 对象`)
  return Object.entries(value)
}
function params(value: unknown, field: string) {
  return Object.fromEntries(object(value, field).map(([key, v]) => {
    if (typeof v === 'string' || typeof v === 'boolean') return [key, v]
    // These scalars are untagged: don't silently round an integer before approval.
    if (typeof v === 'number' && Math.abs(v) < 2 ** 53) return [key, v === 0 ? 0 : v]
    throw new Error(`${field} · ${key} 只能填写文本、布尔值、安全整数或有限小数，大数请用字符串`)
  }))
}

export function makeDraft(branch: string, lock: Lock, choices: Choice[] | 'undo'): Draft {
  if (!lock.supported) throw new Error('此工作区不支持蓝图变更')
  const base = { branch, expected_rev: lock.revision, source_lock_id: lock.lock_id,
    request_id: Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('') }
  if (choices === 'undo') {
    if (!lock.undo_available) throw new Error('当前没有可跨锁撤销的变更')
    return { ...base, changes: [{ op: 'undo_blueprint' }] }
  }
  if (!choices.length || new Set(choices.map(c => c.candidate.id)).size !== choices.length) {
    throw new Error('请至少选择一个蓝图，且每个包只能变更一次')
  }
  const paths: NonNullable<Draft['paths']> = Object.create(null)
  const migration_params: NonNullable<Draft['migration_params']> = Object.create(null)
  const installation: NonNullable<Draft['installation']> = []
  const changes = choices.map(({ candidate, mode, entities, params: raw, migrations, path }) => {
    const { id, version, op, digest } = candidate
    if (path.trim()) {
      const value = parse(path, `${id} 迁移路径`)
      if (!Array.isArray(value) || !value.length || value.some(s => typeof s !== 'string' || !s.trim())) {
        throw new Error(`${id} 迁移路径需要非空字符串数组`)
      }
      paths[id] = value
    }
    if (migrations.trim()) {
      const field = `${id} 迁移参数`
      const steps = object(parse(migrations, field), field)
      if (steps.length) migration_params[id] = Object.fromEntries(steps.map(([step, values]) =>
        [step, params(values, `${field} · ${step}`)]))
    }
    if (mode === 'selected' && !entities.length) throw new Error(`${id} 请添加要初始化的对象`)
    if (mode !== 'rules_only' || (op === 'add' && !lock.packages.some(p => p.id === id))) {
      installation.push({ id, mode,
        params: mode !== 'rules_only' && raw.trim() ? params(parse(raw, `${id} 初始化参数`), `${id} 初始化参数`) : {},
        entities: mode === 'selected' ? entities.map(e => {
          const generation = Number(e.generation)
          if (!e.scope.trim() || !e.id.trim() || !/^\d+$/.test(e.generation) || !Number.isSafeInteger(generation)) {
            throw new Error(`${id} 请填写对象的作用域、标识和实际代次`)
          }
          return { ...e, generation }
        }) : [],
      })
    }
    return { id, op, version, candidate_digest: digest }
  })
  return { ...base, changes, paths, migration_params, installation, accepted_losses: [] }
}

export function selectionFor(result: Resolution) {
  return result.status === 'resolved' && !result.blockers.length && result.target_lock_id && result.selection || undefined
}

// Keep credentials in memory. Only the report and the exact draft may be displayed.
export function confirmation(draft: Draft, resolution: Resolution, preview: Preview): Submission | undefined {
  const selection = selectionFor(resolution)
  if (!selection || preview.status !== 'ready' || preview.blockers.length || !preview.approval || !preview.effects ||
    !preview.plan_digest || !preview.result_digest || !preview.report_digest || preview.revision !== draft.expected_rev ||
    preview.source_lock_id !== draft.source_lock_id || preview.target_lock_id !== resolution.target_lock_id) return
  return { draft, selection, approval: preview.approval, confirm: true }
}

export function matchesReceipt({ body: { draft }, target, digest }: Approved, receipt: Receipt) {
  return receipt.status === 'committed' && receipt.request_id === draft.request_id && receipt.branch === draft.branch &&
    receipt.source_lock_id === draft.source_lock_id && receipt.target_lock_id === target && receipt.report_digest === digest &&
    Number.isSafeInteger(receipt.revision) && receipt.revision > draft.expected_rev
}
