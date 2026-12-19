import { useMemo, useState } from 'react'
import { Filter, GitBranch, X } from 'lucide-react'
import type { StudioState } from './context'
import type { DagViz as DagVizSpec, TabInstance } from './schema'
import { bindings, canonical, display, own, partialArgs, variableValue, type Cell, type Row } from './studioData'
import type { Value } from './workbenchValues'

export interface DagInputItem {
  id: string
  parents: string[]
}

export interface DagCurve {
  fromCol: number
  toCol: number
  half: 'top' | 'bottom'
  color: string
}

export interface DagPass {
  col: number
  color: string
}

export interface DagLaneRow {
  id: string
  col: number
  color: string
  passThrough: DagPass[]
  curves: DagCurve[]
  isRoot: boolean
  isMerge: boolean
}

const LANE_COLORS = ['#d4a36a', '#6ea8fe', '#52c48c', '#c792ea', '#f78c6c', '#7fdbca']

/** Single-pass lane allocator producing per-row slice SVG instructions. */
export function layoutDagLanes(items: DagInputItem[]): { rows: DagLaneRow[]; maxCols: number } {
  const lanes: Array<{ expect: string; color: string } | null> = []
  let nextColor = 0
  let maxCols = 1

  const allocColor = () => LANE_COLORS[nextColor++ % LANE_COLORS.length]
  const firstFree = () => {
    const idx = lanes.indexOf(null)
    return idx >= 0 ? idx : lanes.length
  }
  const trim = () => {
    while (lanes.length > 0 && lanes[lanes.length - 1] === null) lanes.pop()
  }

  const rows: DagLaneRow[] = items.map(item => {
    const curves: DagCurve[] = []
    const matchingCols: number[] = []
    lanes.forEach((lane, idx) => {
      if (lane && lane.expect === item.id) matchingCols.push(idx)
    })

    let col: number
    let color: string
    if (matchingCols.length > 0) {
      col = matchingCols[0]
      color = lanes[col]!.color
      // Incoming branch lanes expecting this same commit converge from the top half.
      for (const other of matchingCols.slice(1)) {
        curves.push({ fromCol: other, toCol: col, half: 'top', color: lanes[other]!.color })
        lanes[other] = null
      }
    } else {
      col = firstFree()
      color = allocColor()
      lanes[col] = { expect: item.id, color }
    }

    // Active pass-through lanes that are neither the current commit nor converging into it.
    const passThrough: DagPass[] = []
    lanes.forEach((lane, idx) => {
      if (lane && idx !== col) passThrough.push({ col: idx, color: lane.color })
    })
    if (matchingCols.length > 0) {
      // Top vertical entry into this commit from the matching lane above.
      curves.push({ fromCol: col, toCol: col, half: 'top', color })
    }

    // Advance lane expectations to this commit's parent(s).
    const parents = item.parents.filter(Boolean)
    if (parents.length === 0) {
      lanes[col] = null
    } else {
      const [first, ...rest] = parents
      const existingFirst = lanes.findIndex((l, idx) => idx !== col && l?.expect === first)
      if (existingFirst >= 0 && existingFirst < col) {
        // Merge downward into an existing lane on the left.
        curves.push({ fromCol: col, toCol: existingFirst, half: 'bottom', color })
        lanes[col] = null
      } else {
        lanes[col] = { expect: first, color }
        curves.push({ fromCol: col, toCol: col, half: 'bottom', color })
      }
      for (const parent of rest) {
        const existing = lanes.findIndex(l => l?.expect === parent)
        if (existing >= 0) {
          curves.push({ fromCol: col, toCol: existing, half: 'bottom', color: lanes[existing]!.color })
        } else {
          const slot = firstFree()
          const pColor = allocColor()
          lanes[slot] = { expect: parent, color: pColor }
          curves.push({ fromCol: col, toCol: slot, half: 'bottom', color: pColor })
        }
      }
    }

    trim()
    maxCols = Math.max(maxCols, lanes.length, col + 1, ...curves.flatMap(c => [c.fromCol + 1, c.toCol + 1]))
    return {
      id: item.id,
      col,
      color,
      passThrough,
      curves,
      isRoot: parents.length === 0,
      isMerge: parents.length > 1,
    }
  })

  return { rows, maxCols }
}

function stringList(cell?: Cell): string[] {
  if (!cell) return []
  const raw = cell.raw
  if (raw.t === 'null') return []
  if (raw.t === 'list' && Array.isArray(raw.v)) {
    return raw.v.filter((v): v is Value => !!v && typeof v === 'object' && 't' in v && (v as Value).t !== 'null')
      .map(v => display(v)).filter(Boolean)
  }
  return cell.display ? [cell.display] : []
}

const ROW_H = 30
const COL_W = 14
const PAD_X = 9

export function DagViz({ viz, rows, studio, tab }: {
  viz: DagVizSpec; rows: Row[]; studio: StudioState; tab?: TabInstance
}) {
  const [chipFilter, setChipFilter] = useState('')
  const [collapseUnmatched, setCollapseUnmatched] = useState(false)
  const [clickError, setClickError] = useState('')

  const records = useMemo(() => rows.map(row => {
    const idCell = own(row, viz.id_field)
    const id = idCell ? (idCell.display || canonical(idCell.raw)) : ''
    const parents = stringList(own(row, viz.parent_field))
    const label = viz.label_field ? own(row, viz.label_field)?.display : undefined
    const branches = viz.branch_field ? stringList(own(row, viz.branch_field)) : []
    const chips = viz.chips_field ? stringList(own(row, viz.chips_field)) : []
    const meta = (viz.meta_fields ?? []).map(f => ({ field: f, value: own(row, f)?.display ?? '' })).filter(m => m.value)
    return { row, idCell, id, parents, label, branches, chips, meta }
  }).filter(r => r.id), [rows, viz])

  const layout = useMemo(() => layoutDagLanes(records.map(r => ({ id: r.id, parents: r.parents }))), [records])

  if (!records.length) {
    return <p className="sw-hint">{viz.empty_text || '暂无可展示的历史记录'}</p>
  }

  const svgWidth = layout.maxCols * COL_W + PAD_X * 2
  const matchedCount = chipFilter ? records.filter(r => r.chips.includes(chipFilter)).length : records.length

  function onRowClick(record: (typeof records)[number]) {
    setClickError('')
    try {
      if (viz.click_set_var && record.idCell) {
        const variable = own(studio.config.variables, viz.click_set_var)
        if (!variable) throw new Error(`未知变量 ${viz.click_set_var}`)
        studio.setVariable(viz.click_set_var, variableValue(viz.click_set_var, variable, record.idCell.raw, studio.scope))
        return
      }
      if (viz.click_open_page) {
        const page = own(studio.config.workspace.pages, viz.click_open_page.page)
        if (!page) throw new Error(`未知页面 ${viz.click_open_page.page}`)
        const params = Object.fromEntries(Object.entries(page.params ?? {}).map(([k, v]) => [k, v.type]))
        const args = partialArgs(studio, params, bindings(studio, tab, undefined, viz.click_open_page.bind, record.row))
        studio.openPage(viz.click_open_page.page, args)
        return
      }
      if (record.idCell?.ref) studio.select(record.idCell.raw)
    } catch (err) {
      setClickError(err instanceof Error ? err.message : String(err))
    }
  }

  // Group skipped rows when chip focus + collapse mode are active.
  type Entry = { kind: 'row'; index: number; matched: boolean } | { kind: 'skip'; count: number }
  const entries: Entry[] = []
  let skipped = 0
  records.forEach((record, index) => {
    const matched = !chipFilter || record.chips.includes(chipFilter)
    if (chipFilter && collapseUnmatched && !matched) {
      skipped++
      return
    }
    if (skipped > 0) { entries.push({ kind: 'skip', count: skipped }); skipped = 0 }
    entries.push({ kind: 'row', index, matched })
  })
  if (skipped > 0) entries.push({ kind: 'skip', count: skipped })

  return <div className="sw-dag">
    {chipFilter && <div className="sw-dag-filter">
      <Filter size={12}/>
      <span>轨迹聚焦：<strong>{chipFilter}</strong>（{matchedCount} / {records.length}）</span>
      <label className="sw-dag-toggle">
        <input type="checkbox" checked={collapseUnmatched} onChange={e => setCollapseUnmatched(e.target.checked)}/>
        折叠无关提交
      </label>
      <button type="button" className="sw-clear-inline" aria-label="清除轨迹聚焦" onClick={() => setChipFilter('')}>
        <X size={12}/>清除
      </button>
    </div>}
    {clickError && <div role="alert" className="error sw-alert">{clickError}</div>}
    <div className="sw-dag-list" role="list">
      {entries.map((entry, idx) => {
        if (entry.kind === 'skip') {
          return <div key={`skip-${idx}`} className="sw-dag-skip">··· 跳过 {entry.count} 条无关提交 ···</div>
        }
        const record = records[entry.index]
        const lane = layout.rows[entry.index]
        const xOf = (c: number) => PAD_X + c * COL_W
        const cy = ROW_H / 2
        const selected = record.idCell && canonical(studio.selection) === canonical(record.idCell.raw)
        return <div key={`${record.id}-${entry.index}`} role="listitem"
          className={`sw-dag-row${entry.matched ? '' : ' sw-dag-muted'}${selected ? ' sw-dag-selected' : ''}`}
          onClick={() => onRowClick(record)}>
          <svg className="sw-dag-lanes" width={svgWidth} height={ROW_H} viewBox={`0 0 ${svgWidth} ${ROW_H}`} aria-hidden>
            {lane.passThrough.map(p => <line key={`p-${p.col}`} x1={xOf(p.col)} y1={0} x2={xOf(p.col)} y2={ROW_H} stroke={p.color}/>)}
            {lane.curves.map((c, i) => {
              const x1 = xOf(c.fromCol), x2 = xOf(c.toCol)
              const d = c.half === 'top'
                ? (x1 === x2 ? `M ${x1} 0 V ${cy}` : `M ${x1} 0 C ${x1} ${cy * 0.65}, ${x2} ${cy * 0.35}, ${x2} ${cy}`)
                : (x1 === x2 ? `M ${x1} ${cy} V ${ROW_H}` : `M ${x1} ${cy} C ${x1} ${cy + cy * 0.65}, ${x2} ${cy + cy * 0.35}, ${x2} ${ROW_H}`)
              return <path key={`c-${i}`} d={d} stroke={c.color}/>
            })}
            <circle cx={xOf(lane.col)} cy={cy} r={lane.isMerge ? 4.2 : 3.5}
              fill={lane.isRoot ? 'var(--bg-input)' : lane.color}
              stroke={lane.color} strokeWidth={lane.isRoot || lane.isMerge ? 1.8 : 1}/>
          </svg>
          <div className="sw-dag-info">
            <code className="sw-dag-id">{record.id}</code>
            {record.branches.map(b => <span key={b} className="sw-dag-branch"><GitBranch size={10}/>{b}</span>)}
            {record.label && <span className="sw-dag-label" title={record.label}>{record.label}</span>}
            {record.chips.map(chip => <button key={chip} type="button"
              className={`sw-dag-chip${chipFilter === chip ? ' sw-dag-chip-active' : ''}`}
              title={`按 ${chip} 聚焦轨迹`}
              onClick={e => { e.stopPropagation(); setChipFilter(cur => cur === chip ? '' : chip) }}>
              {chip}
            </button>)}
            {record.meta.map(m => <small key={m.field} className="sw-dag-meta">{m.value}</small>)}
          </div>
        </div>
      })}
    </div>
  </div>
}
