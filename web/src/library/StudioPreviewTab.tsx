import { useMemo, useState } from 'react'
import { AlertTriangle, CheckCircle2, LayoutDashboard, Plus, Sparkles } from 'lucide-react'
import type { MwDraft } from './mwModel'
import { createStarterStudioYaml, parseStudioPreview } from './mwStudio'

export function StudioPreviewTab({
  draft,
  studioYaml,
  onChangeYaml,
}: {
  draft: MwDraft
  studioYaml: string | null
  onChangeYaml: (next: string) => void
}) {
  const [showRaw, setShowRaw] = useState(false)
  const preview = useMemo(() => parseStudioPreview(studioYaml, draft), [studioYaml, draft])

  if (!preview) {
    return <div className="stack">
      <div>
        <h2>看板预览</h2>
        <p className="muted">这个资源包还没有工作台看板配置（<code>studio.yaml</code>）。</p>
      </div>
      <div className="lib-field-card" style={{ alignItems: 'start' }}>
        <p className="muted">点击下方按钮可根据当前操作与视图自动生成一版初始看板。</p>
        <button className="primary" onClick={() => onChangeYaml(createStarterStudioYaml(draft))}>
          <Plus size={15}/>生成默认看板配置
        </button>
      </div>
    </div>
  }

  return <div className="stack">
    <div className="between">
      <div>
        <h2>看板预览</h2>
        <p className="muted">
          预览进入「世界工作台」后看到的页面、工具栏按钮与数据模块，并自动校验操作引用是否存在。
        </p>
      </div>
      <button aria-pressed={showRaw} onClick={() => setShowRaw(v => !v)}>
        <LayoutDashboard size={14}/>{showRaw ? '收起配置文本' : '编辑看板配置 (YAML)'}
      </button>
    </div>

    {preview.parseError && <p className="error" role="alert">看板配置语法有误：{preview.parseError}</p>}

    {preview.warnings.length > 0 ? (
      <div className="lib-banner" role="note">
        <div className="stack" style={{ gap: 4 }}>
          <strong className="row"><AlertTriangle size={15}/>发现 {preview.warnings.length} 处引用提醒</strong>
          {preview.warnings.map((w, i) => <small key={i}>{w}</small>)}
        </div>
      </div>
    ) : !preview.parseError && (
      <div className="lib-banner ok">
        <span className="row"><CheckCircle2 size={15}/>看板引用校验通过（匹配包：{preview.matchPacks.join('、') || draft.packId}）</span>
      </div>
    )}

    <div className="lib-studio-pages">
      {preview.pages.map(page => <div className="lib-studio-page" key={page.key}>
        <div className="between">
          <strong><Sparkles size={13} style={{ marginRight: 6 }}/>{page.title}</strong>
          <small className="muted">{page.layoutType === 'grid' ? '网格布局' : '堆叠布局'}</small>
        </div>
        {page.toolbar.length > 0 && <div className="lib-studio-toolbar">
          {page.toolbar.map(btn => (
            <span key={btn.key} className={`lib-studio-btn ${btn.missing ? 'missing' : ''}`} title={btn.op}>
              {btn.label}
            </span>
          ))}
        </div>}
        <div className={`lib-studio-modules ${page.layoutType === 'grid' ? 'grid' : ''}`}>
          {page.modules.length === 0 ? <small className="muted">该页面暂无数据模块。</small> : (
            page.modules.map(mod => (
              <div key={mod.key} className={`lib-studio-mod ${mod.missing ? 'missing' : ''}`}>
                <div className="between">
                  <strong>{mod.title}</strong>
                  <span className="lib-badge">{mod.vizType || mod.kind}</span>
                </div>
                {mod.fields.length > 0 && <small className="muted">{mod.fields.join(' · ')}</small>}
                {mod.missing && <small className="error">未找到视图 {mod.op}</small>}
              </div>
            ))
          )}
        </div>
      </div>)}
    </div>

    {showRaw && <label>看板配置文本（studio.yaml）
      <textarea rows={14} spellCheck={false} value={studioYaml ?? ''}
        onChange={e => onChangeYaml(e.target.value)}/>
    </label>}
  </div>
}
