import { useMemo, useState, type KeyboardEvent } from 'react'
import { Check, CheckCircle2, Copy, RotateCcw, Wand2 } from 'lucide-react'
import { parseDocument, stringify } from 'yaml'
import type { StudioSettings } from './client'
import { Dialog } from './Canvas'
import { composeStudio, exportStudioConfig, parseStudioConfig, type StudioConfig } from './schema'
import { useStudio } from './context'

function parse(source: string) {
  if (source.length > 524288) throw new Error('配置过大')
  const document = parseDocument(source, { schema: 'core', uniqueKeys: true })
  if (document.errors.length || document.warnings.length) throw document.errors[0] ?? document.warnings[0]
  return parseStudioConfig(document.toJS({ maxAliasCount: 0 }))
}

export default function ConfigEditor({ settings, close, saved }: {
  settings: StudioSettings; close: () => void; saved: () => void
}) {
  const { config, client, branch, lock, schema } = useStudio()
  // Keep the version paired with the initial text. A remote save must not rebase a local draft.
  const [base] = useState(settings)
  const [original] = useState(() => {
    const source = base.source === 'custom' && base.configs.length === 1 ? base.configs[0] : exportStudioConfig(config)
    return stringify(source, { aliasDuplicateObjects: false })
  })
  const [text, edit] = useState(original)
  const [busy, setBusy] = useState(false)
  const [error, fail] = useState('')
  const [copied, setCopied] = useState(false)
  const validation = useMemo(() => {
    try {
      const source = parse(text)
      const preview = composeStudio([source], schema)
      return { source, preview }
    } catch (err) { return { error: String(err) } }
  }, [text, schema])
  const stale = base.config_revision !== settings.config_revision || lock !== base.lock_id
  const lines = useMemo(() => text.split('\n').length, [text])
  function cancel() {
    if (!busy && (text === original || confirm('放弃未保存的工作台配置？'))) close()
  }
  async function save(next: StudioConfig | null) {
    if (busy || stale || !confirm(next ? '将此布局应用到工作区的所有分支？' : '移除工作区自定义布局，恢复各分支的包配置？')) return
    setBusy(true); fail('')
    try {
      await client.saveSettings({ branch, expected_lock_id: base.lock_id, expected_config_revision: base.config_revision, config: next })
      saved(); close()
    } catch (err) { fail(String(err)); setBusy(false) }
  }
  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key !== 'Tab') return
    e.preventDefault()
    const el = e.currentTarget
    const start = el.selectionStart
    const end = el.selectionEnd
    if (e.shiftKey) {
      const lineStart = text.lastIndexOf('\n', start - 1) + 1
      const segment = text.slice(lineStart, end)
      const replaced = segment.replace(/^  /gm, '')
      const diff = segment.length - replaced.length
      if (!diff) return
      edit(text.slice(0, lineStart) + replaced + text.slice(end))
      requestAnimationFrame(() => el.setSelectionRange(Math.max(lineStart, start - Math.min(2, start - lineStart)), end - diff))
      return
    }
    const next = text.slice(0, start) + '  ' + text.slice(end)
    edit(next)
    requestAnimationFrame(() => el.setSelectionRange(start + 2, start + 2))
  }
  const { preview, source } = validation
  return <Dialog title="自定义工作台布局" close={cancel} wide>
    <p className="muted">编辑工作区共享配置 · 影响所有分支，不会提交世界动作。当前按 {branch} 的蓝图校验。</p>
    <div className="sc-config">
      <div className="sc-config-editor">
        <div className="sc-config-toolbar">
          <small className="muted">{lines} 行 · Tab 缩进 2 空格</small>
          <div className="row">
            <button type="button" disabled={!source} title="格式化 YAML" onClick={() => {
              if (source) { edit(stringify(source, { aliasDuplicateObjects: false })); fail('') }
            }}><Wand2 size={12}/>格式化</button>
            <button type="button" title="复制配置" onClick={() => {
              navigator.clipboard?.writeText(text)
              setCopied(true); setTimeout(() => setCopied(false), 1500)
            }}>{copied ? <Check size={12}/> : <Copy size={12}/>}{copied ? '已复制' : '复制'}</button>
            <button type="button" disabled={text === original} title="还原初始内容" onClick={() => { edit(original); fail('') }}>
              <RotateCcw size={12}/>重置</button>
          </div>
        </div>
        <label>配置 YAML / JSON<textarea spellCheck={false} value={text} onKeyDown={onKeyDown}
          onChange={e => { edit(e.target.value); fail('') }}/></label>
      </div>
      <aside>
        <div className="between">
          <h3>结构预览</h3>
          {preview && !preview.warnings.length && <span role="status" className="sc-status-ok"><CheckCircle2 size={13}/>配置校验通过</span>}
        </div>
        {preview && <>
          <div className="sc-config-stats">
            <span>{Object.keys(preview.config.workspace.pages).length} 页面</span>
            <span>{Object.keys(source.modules ?? {}).length} 模块</span>
            <span>{Object.keys(source.actions ?? {}).length} 动作</span>
            <span>{Object.keys(source.variables ?? {}).length} 变量</span>
          </div>
          {Object.entries(preview.config.workspace.pages).map(([key, page]) => <div key={key} className="sc-preview">
            <strong>{page.title}</strong><small>{page.builtin ?? page.layout.type}</small>
          </div>)}
          {preview.warnings.map((message, i) => <p key={i} className="error">{message}</p>)}
        </>}
        {validation.error && <p role="alert" className="error">{validation.error}</p>}
      </aside>
    </div>
    {stale && <p role="alert" className="error">工作台配置已变更，请复制需要保留的内容并重新打开编辑器。</p>}
    {error && <p role="alert" className="error">{error}</p>}
    <div className="sc-actions">
      <button type="button" onClick={() => save(null)} disabled={busy || stale || base.source !== 'custom'}>恢复默认配置</button>
      <button type="button" onClick={cancel} disabled={busy}>取消</button>
      <button type="button" className="primary" disabled={busy || stale || !source || !!preview?.warnings.length}
        onClick={() => source && save(source)}>保存布局</button>
    </div>
  </Dialog>
}
