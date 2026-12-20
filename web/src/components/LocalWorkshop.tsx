import { useMemo, useState } from 'react'
import { JSON_SCHEMA, load } from 'js-yaml'
import {
  BookOpen, CopyPlus, Eye, Lock, PackagePlus, Pencil, Plus, Trash2, Wand2,
} from 'lucide-react'
import { routes } from '../gen/client'
import { record, text, useLibrary } from '../resources'
import { unwrap, useSession } from '../session'
import { LibraryEditor, type EditorTarget } from '../library/LibraryEditor'
import { DocumentEditor, type DocEditorTarget } from '../library/DocumentEditor'
import { createBlankDraft, parseMwDraft, suggestForkId } from '../library/mwModel'
import type { BlueprintDoc } from '../library/docModel'
import '../library/library.css'

type WorkshopTab = 'catalog' | 'editor'
type ActiveTarget =
  | { kind: 'mw'; value: EditorTarget }
  | { kind: 'doc'; value: DocEditorTarget }

export function LocalWorkshop({ onOpenWorkspace }: { onOpenWorkspace?: (id: string) => void } = {}) {
  const { sdk, cache } = useSession()
  const { data, error, loading } = useLibrary()
  const [tab, setTab] = useState<WorkshopTab>('catalog')
  const [editorTarget, setEditorTarget] = useState<ActiveTarget | null>(null)
  const [loadingPack, setLoadingPack] = useState('')
  const [draft, setDraft] = useState('')
  const [base, setBase] = useState('')
  const [saving, setSaving] = useState(false)
  // A refresh keeps the previous catalog visible, but its revision is stale.
  const busy = saving || loading
  const [failure, setFailure] = useState('')
  const [success, setSuccess] = useState('')
  const [filter, setFilter] = useState('')

  const existingIds = useMemo(() => new Set((data?.packs ?? []).map(p => p.id)), [data?.packs])

  function edit(content: string) {
    if (!draft || !content) setBase(data?.revision ?? '')
    setDraft(content); setFailure(''); setSuccess('')
  }

  async function change(remove?: string) {
    if (!data || busy) return
    setSaving(true); setFailure(''); setSuccess('')
    try {
      const document = remove ? {} : record(load(draft, { schema: JSON_SCHEMA }))
      const pkg = remove ?? text(record(document.pack).id)
      if (!pkg || /[/\\]/.test(pkg) || ['.', '..'].includes(pkg)) throw new Error('无效的包名')
      const params = { path: { pkg } }
      if (remove) {
        if (!confirm(`确认从个人资源库删除 ${pkg}？`)) return
        await unwrap(sdk.DELETE(routes.LibraryPacksPkg, { params, body: { expected_revision: data.revision } }))
      } else {
        if (data.packs.some(p => p.id === pkg) && !confirm(`确认覆盖资源库中的 ${pkg}？`)) return
        await unwrap(sdk.PUT(routes.LibraryPacksPkg, { params, body: { expected_revision: base, document } }))
        edit('')
      }
      cache.invalidate({ topic: 'library.packs', workspace_id: '', branch: 'main' })
      setSuccess(`${pkg} 已${remove ? '删除' : '通过编译并保存'}`)
    } catch (e) { setFailure(String(e)) } finally { setSaving(false) }
  }

  async function openInEditor(pkg: string) {
    if (loadingPack) return
    setLoadingPack(pkg); setFailure(''); setSuccess('')
    try {
      const detail = await unwrap(sdk.GET(routes.LibraryPacksPkg, { params: { path: { pkg } } }))
      if (!detail) throw new Error(`未获取到 ${pkg} 的详情。`)
      if (!detail.mw_source) {
        setEditorTarget({
          kind: 'doc',
          value: {
            id: detail.id,
            origin: detail.origin,
            editable: detail.editable,
            initialDoc: detail.document as BlueprintDoc,
          },
        })
        setTab('editor')
        return
      }
      const parsed = parseMwDraft(detail.mw_source)
      if (!parsed.packId) parsed.packId = detail.id
      setEditorTarget({
        kind: 'mw',
        value: {
          id: detail.id,
          origin: detail.origin,
          editable: detail.editable,
          studioYaml: detail.studio_yaml ?? null,
          initialDraft: parsed,
        },
      })
      setTab('editor')
    } catch (e) {
      setFailure(String(e))
    } finally {
      setLoadingPack('')
    }
  }

  function startBlankStory() {
    const newId = suggestForkId('my.story', existingIds)
    setEditorTarget({
      kind: 'mw',
      value: {
        id: newId,
        origin: 'user',
        editable: true,
        isNew: true,
        studioYaml: null,
        initialDraft: createBlankDraft(newId, '我的新故事'),
      },
    })
    setFailure(''); setSuccess('')
    setTab('editor')
  }

  const query = filter.trim().toLowerCase()
  const filtered = useMemo(() => (data?.packs ?? []).filter(p => (
    !query || p.id.toLowerCase().includes(query) || (p.title ?? '').toLowerCase().includes(query)
  )), [data?.packs, query])

  const userPacks = filtered.filter(p => p.origin === 'user')
  const storyPacks = filtered.filter(p => p.origin === 'builtin' && p.id.startsWith('story.'))
  const rulePacks = filtered.filter(p => p.origin === 'builtin' && !p.id.startsWith('story.'))

  return <section className="stack">
    <div className="between">
      <div><span className="eyebrow">本地工坊</span><h1>蓝图资源库</h1></div>
      <div className="lib-tabs" role="tablist" aria-label="资源库视图">
        <button role="tab" aria-selected={tab === 'catalog'} onClick={() => setTab('catalog')}>
          <BookOpen size={15}/>资源包与导入
        </button>
        <button role="tab" aria-selected={tab === 'editor'} onClick={() => setTab('editor')}>
          <Wand2 size={15}/>可视化创作
        </button>
      </div>
    </div>

    {error && <p className="error" role="alert">{error}</p>}

    {tab === 'editor' ? (
      editorTarget && data ? (
        editorTarget.kind === 'mw' ? (
          <LibraryEditor
            key={`mw:${editorTarget.value.id}:${editorTarget.value.origin}:${editorTarget.value.isNew ? 'new' : 'open'}`}
            target={editorTarget.value}
            libraryRevision={data.revision}
            existingIds={existingIds}
            initialNotice={success}
            onBack={() => setTab('catalog')}
            onSaved={(next, msg) => {
              setSuccess(msg)
              setEditorTarget({ kind: 'mw', value: next })
            }}
            onOpenWorkspace={onOpenWorkspace}
          />
        ) : (
          <DocumentEditor
            key={`doc:${editorTarget.value.id}:${editorTarget.value.origin}`}
            target={editorTarget.value}
            libraryRevision={data.revision}
            existingIds={existingIds}
            initialNotice={success}
            onBack={() => setTab('catalog')}
            onSaved={(next, msg) => {
              setSuccess(msg)
              setEditorTarget({ kind: 'doc', value: next })
            }}
            onOpenWorkspace={onOpenWorkspace}
          />
        )
      ) : (
        <div className="panel stack empty">
          <h2>还没有打开资源包</h2>
          <p className="muted">可以从空白故事包开始创作，或在「资源包与导入」里选择任意标准包另存副本。</p>
          <div className="row" style={{ justifyContent: 'center' }}>
            <button className="primary" onClick={startBlankStory}><Plus size={15}/>新建空白故事包</button>
            <button onClick={() => setTab('catalog')}>浏览资源包</button>
          </div>
        </div>
      )
    ) : (
      <div className="columns">
        <div className="panel stack">
          <div className="between">
            <label style={{ flex: 1 }}>搜索已安装包
              <input type="search" value={filter} placeholder="搜索中文标题或包名…"
                onChange={e => setFilter(e.target.value)}/>
            </label>
            <button className="primary" style={{ alignSelf: 'end' }} disabled={!data} onClick={startBlankStory}>
              <Plus size={15}/>新建空白故事包
            </button>
          </div>

          <div className="lib-group">
            <div className="lib-group-title">我的资源包 · {userPacks.length}</div>
            {userPacks.length === 0 ? <p className="muted">还没有自定义资源包。可新建空白故事包，或基于内置剧本创作副本。</p> : (
              userPacks.map(p => <div className="lib-pack-card" key={p.id}>
                <div className="lib-pack-meta">
                  <div className="lib-pack-title">
                    <strong>{p.title || p.id}</strong>
                    <span className="chip">{p.title ? `${p.id} v${p.version}` : `v${p.version}`}</span>
                    <span className="lib-badge user">我的</span>
                  </div>
                  <small title={p.digest}>{p.digest.slice(0, 20)}…</small>
                  {p.requires.length > 0 && <small className="muted">依赖 {p.requires.map(r => r.id).join('、')}</small>}
                </div>
                <div className="row">
                  <button disabled={busy || loadingPack === p.id} onClick={() => openInEditor(p.id)}>
                    <Pencil size={14}/>编辑
                  </button>
                  <button aria-label={`删除 ${p.id}`} disabled={busy} onClick={() => change(p.id)}>
                    <Trash2 size={15}/>
                  </button>
                </div>
              </div>)
            )}
          </div>

          <div className="lib-group">
            <div className="lib-group-title"><Lock size={13}/>内置剧本模板（只读）· {storyPacks.length}</div>
            {storyPacks.map(p => <div className="lib-pack-card" key={p.id}>
              <div className="lib-pack-meta">
                <div className="lib-pack-title">
                  <strong>{p.title || p.id}</strong>
                  <span className="chip">{p.title ? `${p.id} v${p.version}` : `v${p.version}`}</span>
                  <span className="lib-badge readonly"><Lock size={10}/>只读</span>
                </div>
                {p.requires.length > 0 && <small className="muted">依赖 {p.requires.map(r => r.id).join('、')}</small>}
              </div>
              <button disabled={busy || loadingPack === p.id} onClick={() => openInEditor(p.id)}>
                <CopyPlus size={14}/>{loadingPack === p.id ? '载入中…' : '查看 / 基于此创作'}
              </button>
            </div>)}
          </div>

          <details className="lib-group" open>
            <summary className="lib-group-title" style={{ cursor: 'pointer' }}>
              <Lock size={13}/>标准规则库（只读）· {rulePacks.length}
            </summary>
            {rulePacks.map(p => <div className="lib-pack-card" key={p.id}>
              <div className="lib-pack-meta">
                <div className="lib-pack-title">
                  <strong>{p.title || p.id}</strong>
                  <span className="chip">{p.title ? `${p.id} v${p.version}` : `v${p.version}`}</span>
                  <span className="lib-badge readonly"><Lock size={10}/>只读</span>
                </div>
                {p.requires.length > 0 && <small className="muted">依赖 {p.requires.map(r => r.id).join('、')}</small>}
              </div>
              <button disabled={busy || loadingPack === p.id} onClick={() => openInEditor(p.id)}>
                <Eye size={14}/>{loadingPack === p.id ? '载入中…' : '查看 / 基于此创作'}
              </button>
            </div>)}
          </details>
        </div>

        <section className="panel stack"><h2>安装或更新</h2>
          <p className="muted">提交完整的 meanwhile.blueprint/2 文档。服务端会编译检查依赖，已有工作区继续使用锁定版本。</p>
          <label>加载文件<input disabled={busy || !data} type="file" accept=".yaml,.yml,.json" onChange={async e => {
            const file = e.target.files?.[0]
            if (file) try { edit(await file.text()) } catch { setFailure('无法读取文件') }
          }}/></label>
          <label>蓝图 YAML / JSON<textarea rows={12} spellCheck={false} disabled={saving || !data || (loading && !draft)}
            placeholder={'format: meanwhile.blueprint/2\npack: {id: demo.local, version: 1}'}
            value={draft} onChange={e => edit(e.target.value)}/></label>
          {draft && base !== data?.revision && <p className="error">资源库已变更。请核对新版，再重新载入文档。</p>}
          <button className="primary" disabled={busy || !draft || base !== data?.revision} onClick={() => change()}>
            <PackagePlus size={17}/>编译并保存</button>
          {failure && <p className="error" role="alert">{failure}</p>}
          {success && <p role="status">{success}</p>}
        </section>
      </div>
    )}
  </section>
}
