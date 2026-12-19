import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { EyeOff, ShieldAlert, ShieldCheck, TriangleAlert } from 'lucide-react'
import type { components } from '../gen/api'
import type { StudioViewBundle, StudioViewSummary } from './client'
import type { StudioState } from './context'
import type { ActionPreset, ModuleSpec, TabInstance } from './schema'
import {
  bindings, own, partialArgs, prepareQuery, variableValue, warning, type ReadResource,
} from './studioData'
import { viewTrustKey } from './storage'
import { isObject, isValue, type Value } from './workbenchValues'

type CustomModuleSpec = Extract<ModuleSpec, { kind: 'custom' }>
type Done = components['schemas']['Done']

const PROTOCOL = 'meanwhile.view/1'
const CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none';"

/** Build an isolated srcDoc with mandatory CSP and channel-bound bridge helper. */
export function buildSandboxedHtml(html: string, channel: string): string {
  const safeChannel = JSON.stringify(channel)
  const bootstrap = `<meta http-equiv="Content-Security-Policy" content="${CSP}">` +
    `<script>(function(){` +
    `var CH=${safeChannel},PR=${JSON.stringify(PROTOCOL)},ls=[];` +
    `window.addEventListener('message',function(e){var d=e.data;if(!d||d.protocol!==PR||d.channel!==CH)return;` +
    `if(d.type==='sync'){if(d.theme){var r=document.documentElement;for(var k in d.theme)r.style.setProperty(k,d.theme[k]);}` +
    `for(var i=0;i<ls.length;i++)try{ls[i](d);}catch(_){}}});` +
    `window.meanwhileView={protocol:PR,channel:CH,` +
    `onSync:function(fn){ls.push(fn);},` +
    `send:function(type,payload){parent.postMessage(Object.assign({protocol:PR,channel:CH,type:type},payload||{}),'*');}};` +
    `if(document.readyState==='loading'){document.addEventListener('DOMContentLoaded',function(){window.meanwhileView.send('ready');});}` +
    `else{window.meanwhileView.send('ready');}` +
    `})();</script>`
  // The policy must precede all pack markup, even for fragments or a commented-out head.
  return `<!doctype html><html><head><meta charset="utf-8">${bootstrap}${html}`
}

export function isTrustedView(key: string, sha256: string): boolean {
  try { return localStorage.getItem(key) === sha256 } catch { return false }
}

export function setTrustedView(key: string, sha256: string | null) {
  try {
    if (sha256) localStorage.setItem(key, sha256)
    else localStorage.removeItem(key)
  } catch { /* Storage may be disabled in private browsing. */ }
}

function readTheme(): Record<string, string> {
  if (typeof window === 'undefined' || !document.documentElement) return {}
  const style = getComputedStyle(document.documentElement)
  const keys = [
    '--bg', '--bg-elev', '--bg-card', '--bg-input', '--border', '--border-strong',
    '--text', '--muted', '--dim', '--accent', '--accent-soft', '--accent-line',
    '--ok', '--ok-soft', '--danger', '--danger-soft', '--info', '--info-soft', '--mono',
  ]
  const theme: Record<string, string> = {}
  for (const key of keys) {
    const value = style.getPropertyValue(key).trim()
    if (value) theme[key] = value
  }
  return theme
}

function randomChannel() {
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  return Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
}

type SourceSnapshot =
  | { status: 'missing' | 'error'; error: string }
  | { status: 'loading' }
  | { status: 'needs_search' | 'needs_overlay' }
  | { status: 'done'; revision: number; data: Value; complete: boolean; degraded: string | null; warning?: string }

const EMPTY_SNAP = Object.freeze({ loading: false, data: undefined, error: undefined })
const NOOP_ENTRY = Object.freeze({ subscribe: () => () => {}, snapshot: () => EMPTY_SNAP })

function useSourceSubscription(read?: ReadResource) {
  const target = read?.entry ?? NOOP_ENTRY
  return useSyncExternalStore(target.subscribe, target.snapshot, target.snapshot)
}

function sameSnapshot(a?: SourceSnapshot, b?: SourceSnapshot): boolean {
  if (a === b) return true
  if (!a || !b || a.status !== b.status) return false
  if (a.status === 'missing' || a.status === 'error') return b.status === a.status && a.error === b.error
  if (a.status === 'done' && b.status === 'done') {
    return a.revision === b.revision && a.data === b.data && a.complete === b.complete && a.degraded === b.degraded
  }
  return true
}

function SourceCollector({ name, read, error, onChange }: {
  name: string; read?: ReadResource; error?: string; onChange(name: string, snap: SourceSnapshot): void
}) {
  const state = useSourceSubscription(read)
  useEffect(() => {
    if (error) {
      onChange(name, { status: 'missing', error })
    } else if (state.error) {
      onChange(name, { status: 'error', error: state.error })
    } else if (!state.data) {
      onChange(name, { status: 'loading' })
    } else if (state.data.status !== 'done') {
      onChange(name, { status: state.data.status })
    } else {
      const done: Done = state.data
      onChange(name, {
        status: 'done',
        revision: done.revision,
        data: done.data,
        complete: done.complete,
        degraded: done.degraded,
        warning: warning(done) || undefined,
      })
    }
  }, [name, error, state.error, state.data, onChange])
  return null
}

function resolveActionPreset(studio: StudioState, ref: string | ActionPreset): { op: string; preset: ActionPreset } | null {
  const preset = typeof ref === 'string' ? own(studio.config.actions, ref) : ref
  if (!preset) return null
  const info = own(studio.schema.ops.actions, preset.op)
  if (!info || own(studio.schema.ops.queries, preset.op) || own(studio.schema.views, preset.op)) return null
  return { op: preset.op, preset }
}

export function CustomViewHost({ spec, studio, tab }: {
  spec: CustomModuleSpec; studio: StudioState; tab?: TabInstance
}) {
  const summary: StudioViewSummary | undefined = studio.views?.find(v => v.id === spec.view)
  const trustKey = viewTrustKey(studio.principal ?? 'local', studio.client.id, spec.view)
  const [trustedSha, setTrustedSha] = useState<string | null>(() =>
    summary && isTrustedView(trustKey, summary.sha256) ? summary.sha256 : null,
  )
  const trusted = !!summary && trustedSha === summary.sha256

  const [bundle, setBundle] = useState<StudioViewBundle | null>(null)
  const [loadError, setLoadError] = useState('')
  const [height, setHeight] = useState<number>(summary?.height ?? 380)
  const [bridgeError, setBridgeError] = useState('')
  const [ready, setReady] = useState(false)
  const iframeRef = useRef<HTMLIFrameElement>(null)
  const channel = useMemo(() => randomChannel(), [spec.view, summary?.sha256, trusted])

  useEffect(() => {
    setTrustedSha(summary && isTrustedView(trustKey, summary.sha256) ? summary.sha256 : null)
  }, [trustKey, summary?.sha256])

  useEffect(() => {
    if (summary) setHeight(summary.height)
  }, [summary?.id, summary?.height])

  // Prepare named read-only sources.
  const preparedSources = useMemo(() => Object.entries(spec.sources ?? {}).map(([name, source]) => {
    try {
      if (!summary?.allowed_queries.includes(source.op)) throw new Error(`查询 ${source.op} 未在视图白名单中授权`)
      const req = prepareQuery(studio, source, tab)
      return { name, read: studio.reads.resource(req), error: undefined as string | undefined }
    } catch (err) {
      return { name, read: undefined as ReadResource | undefined, error: err instanceof Error ? err.message : String(err) }
    }
  }), [spec.sources, summary, studio, tab])

  const [snapshots, setSnapshots] = useState<Record<string, SourceSnapshot>>({})
  const onSourceChange = useMemo(() => (name: string, snap: SourceSnapshot) => {
    setSnapshots(prev => sameSnapshot(prev[name], snap) ? prev : { ...prev, [name]: snap })
  }, [])

  // Fetch view HTML only after user explicitly trusts this view + sha256.
  useEffect(() => {
    if (!trusted || !summary) { setBundle(null); setReady(false); return }
    if (!studio.client.view) { setLoadError('当前宿主不支持加载随包自定义视图'); return }
    const controller = new AbortController()
    setLoadError('')
    setReady(false)
    studio.client.view(studio.branch, studio.revision, summary.id, controller.signal)
      .then(result => {
        if (controller.signal.aborted) return
        if (result.manifest.id !== summary.id || result.manifest.sha256 !== summary.sha256) {
          setLoadError('视图内容摘要已变化，请刷新工作台后重新确认信任。')
          setTrustedSha(null)
          return
        }
        setBundle(result)
      })
      .catch(err => {
        if (!controller.signal.aborted) setLoadError(err instanceof Error ? err.message : String(err))
      })
    return () => controller.abort()
  }, [trusted, summary?.id, summary?.sha256, studio.client, studio.branch, studio.revision])

  const srcDoc = useMemo(() => bundle ? buildSandboxedHtml(bundle.html, channel) : '', [bundle, channel])

  // Compute resolved module params and allowed actions for the sandbox.
  const resolvedParams = useMemo(() => bindings(studio, tab, spec.params), [studio, tab, spec.params])
  const allowedActions = useMemo(() => {
    if (!summary) return []
    const manifestSet = new Set(summary.allowed_actions)
    return Object.entries(spec.actions ?? {}).flatMap(([alias, ref]) => {
      const resolved = resolveActionPreset(studio, ref)
      if (!resolved || !manifestSet.has(resolved.op)) return []
      return [{ alias, op: resolved.op, label: resolved.preset.label ?? resolved.op }]
    })
  }, [summary, spec.actions, studio])

  // Push synchronized state to sandbox whenever ready or inputs change.
  useEffect(() => {
    if (!ready || !iframeRef.current?.contentWindow) return
    iframeRef.current.contentWindow.postMessage({
      protocol: PROTOCOL,
      channel,
      type: 'sync',
      theme: readTheme(),
      context: {
        workspace: studio.client.id,
        branch: studio.branch,
        scope: studio.scope,
        revision: studio.revision,
        params: resolvedParams,
        selection: studio.selection ?? null,
      },
      sources: snapshots,
      actions: allowedActions,
    }, '*')
  }, [ready, channel, studio.client.id, studio.branch, studio.scope, studio.revision, resolvedParams, studio.selection, snapshots, allowedActions])

  // Receive tightly validated intent messages from the sandboxed iframe.
  useEffect(() => {
    if (!trusted || !summary) return
    function onMessage(event: MessageEvent) {
      if (!iframeRef.current || event.source !== iframeRef.current.contentWindow) return
      const data = event.data
      if (!isObject(data) || data.protocol !== PROTOCOL || data.channel !== channel || typeof data.type !== 'string') return
      setBridgeError('')
      switch (data.type) {
        case 'ready':
          setReady(true)
          return
        case 'resize':
          if (typeof data.height === 'number' && Number.isFinite(data.height)) {
            setHeight(Math.max(120, Math.min(1200, Math.round(data.height))))
          }
          return
        case 'select':
          if (isValue(data.value)) studio.select(data.value)
          return
        case 'set_var':
          if (typeof data.name === 'string') {
            const variable = own(studio.config.variables, data.name)
            if (!variable) { setBridgeError(`视图请求修改未声明变量：${data.name}`); return }
            try {
              studio.setVariable(data.name, variableValue(data.name, variable, data.value, studio.scope))
            } catch (err) { setBridgeError(err instanceof Error ? err.message : String(err)) }
          }
          return
        case 'open_page':
          if (typeof data.page === 'string' && own(studio.config.workspace.pages, data.page)) {
            const rawParams = isObject(data.params) ? data.params : {}
            studio.openPage(data.page, rawParams)
          }
          return
        case 'open_action':
          if (typeof data.action === 'string') {
            const ref = own(spec.actions, data.action)
            const resolved = ref ? resolveActionPreset(studio, ref) : null
            if (!resolved || !summary?.allowed_actions.includes(resolved.op)) {
              setBridgeError(`动作 ${data.action} 未在视图白名单中授权`)
              return
            }
            const info = own(studio.schema.ops.actions, resolved.op)
            if (!info) return
            const extra = isObject(data.args) ? data.args : {}
            const args = partialArgs(studio, info.params, bindings(studio, tab, resolved.preset.defaults, extra))
            studio.openAction(resolved.op, structuredClone(args), tab?.id)
          }
          return
      }
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [trusted, summary, channel, spec.actions, studio, tab])

  // Always surface degradation warnings & pending read tasks outside the iframe.
  const warnings = Object.entries(snapshots).flatMap(([name, s]) =>
    s.status === 'done' && s.warning ? [`${name}：${s.warning}`] : [])
  const pendingTasks = Object.entries(snapshots).filter(([, s]) => s.status === 'needs_search' || s.status === 'needs_overlay')

  return <div className="sw-custom">
    {preparedSources.map(item => <SourceCollector key={item.name} name={item.name} read={item.read} error={item.error} onChange={onSourceChange}/>)}
    {warnings.map((text, i) => <div key={i} role="alert" className="error sw-alert"><TriangleAlert size={14}/><span>{text}</span></div>)}
    {pendingTasks.length > 0 && <button type="button" className="sw-pending-btn" onClick={studio.showTasks}>
      自定义视图有 {pendingTasks.length} 个数据源待补资料 · 查看任务</button>}
    {!summary ? <div className="sw-missing" role="status">
      <div className="sw-missing-head"><ShieldAlert size={15}/><strong>未找到随包视图：{spec.view}</strong></div>
      <small>当前分支锁定的蓝图包未提供此自定义视图，或该视图声明未通过安全校验。</small>
    </div> : !trusted ? <div className="sw-trust-card" role="region" aria-label={`授权启用视图 ${summary.title}`}>
      <div className="sw-trust-head">
        <ShieldCheck size={15}/>
        <strong>随包沙箱视图 · {summary.title}</strong>
        <code>{summary.id}</code>
      </div>
      {summary.description && <p className="sw-trust-desc">{summary.description}</p>}
      <dl className="sw-trust-meta">
        <dt>代码摘要</dt><dd><code>{summary.sha256.slice(0, 16)}…</code>（{Math.max(1, Math.round(summary.size_bytes / 1024))} KiB）</dd>
        <dt>匹配蓝图</dt><dd>{summary.match_packs.join('、')}</dd>
        <dt>绑定源</dt><dd>{Object.keys(spec.sources ?? {}).length ? Object.keys(spec.sources ?? {}).join('、') : '无'}</dd>
        <dt>动作白名单</dt><dd>{allowedActions.length ? allowedActions.map(a => a.op).join('、') : '只读（无动作）'}</dd>
      </dl>
      <small className="sw-trust-note">
        视图在隔离沙箱中运行，可读取绑定数据和当前选择。只启用可信来源的视图；写操作只能预填右侧执行器，须由你人工核对确认。
      </small>
      <div className="row">
        <button type="button" className="primary" onClick={() => {
          setTrustedView(trustKey, summary.sha256)
          setTrustedSha(summary.sha256)
        }}><ShieldCheck size={13}/>启用此视图</button>
      </div>
      {Object.keys(snapshots).length > 0 && <details className="sw-raw"><summary>降级查看绑定源原始数据</summary>
        <pre>{JSON.stringify(snapshots, null, 2)}</pre>
      </details>}
    </div> : <div className="sw-custom-live">
      <div className="sw-custom-bar">
        <small>沙箱视图 · <code>{summary.id}</code> · <code>{summary.sha256.slice(0, 8)}</code></small>
        <button type="button" className="sw-mini-btn" onClick={() => {
          setTrustedView(trustKey, null)
          setTrustedSha(null)
          setBundle(null)
        }}><EyeOff size={12}/>停用视图</button>
      </div>
      {loadError && <div role="alert" className="error sw-alert">{loadError}</div>}
      {bridgeError && <div role="alert" className="error sw-alert">{bridgeError}</div>}
      {!bundle && !loadError && <div className="sw-loading" role="status">正在加载沙箱视图…</div>}
      {bundle && <iframe ref={iframeRef} className="sw-sandbox-frame" title={summary.title}
        sandbox="allow-scripts" referrerPolicy="no-referrer" style={{ height }} srcDoc={srcDoc}/>}
    </div>}
  </div>
}
