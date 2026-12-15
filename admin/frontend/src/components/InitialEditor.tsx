import { useMemo, useState } from 'react';
import { Check, CircleHelp, Eraser, EyeOff, FileLock2, RefreshCw, Undo2 } from 'lucide-react';
import { editInitial, isObject, type Inspection } from '../initial';

const sections: Record<string, string> = {
  characters: '人物', items: '物品', scenes: '场景', passages: '通道', relationships: '关系',
  components: '组件', graph: '图谱', world: '世界', memory: '记忆',
};

type Props = {
  text: string;
  active: boolean;
  error: string;
  view?: Inspection;
  pending?: string;
  onEdit: (text?: string) => void;
  onChange: (text: string, view?: Inspection) => void;
  onLoad: () => void;
  onHide: () => void;
  loading: boolean;
  ready: boolean;
};

function EntityEditor({ view, text, pending, onEdit, onChange }: Pick<Props, 'text' | 'pending' | 'onEdit' | 'onChange'> & { view: Inspection }) {
  const names = Object.keys(view.data);
  const [section, setSection] = useState(names.includes('characters') ? 'characters' : names[0]);
  const [key, setKey] = useState<string>();
  const [error, setError] = useState('');
  const data = view.data[section];
  const keys = isObject(data) ? Object.keys(data) : [];
  const original = useMemo(() => JSON.stringify(key !== undefined && isObject(data) ? data[key] : data, null, 2), [data, key]);
  const editing = pending !== undefined;

  function apply() {
    if (pending === undefined) return;
    try {
      const next = editInitial(view, text, section, key, pending);
      onChange(next.text, next.view);
    } catch (ex) {
      setError((ex as Error).message);
    }
  }

  if (!names.length) return <small className="muted">暂无可编辑的数据段</small>;
  return <>
    <div className="toolbar-left">
      <select className="select" aria-label="开局数据段" value={section} disabled={editing}
        onChange={(e) => { setSection(e.target.value); setKey(undefined); }}>
        {names.map((name) => <option key={name} value={name}>
          {Object.hasOwn(sections, name) ? `${sections[name]} · ${name}` : name}
        </option>)}
      </select>
      {keys.length > 0 && <select className="select" aria-label="开局实体或字段" disabled={editing}
        value={key ?? ''} onChange={(e) => setKey(keys[e.target.selectedIndex - 1])}>
        <option value="">整段 · {keys.length} 项</option>
        {keys.map((id) => {
          const item = isObject(data) && data[id];
          return <option key={id} value={id}>{isObject(item) && typeof item.name === 'string' && `${item.name} · `}{id}</option>;
        })}
      </select>}
    </div>
    <textarea className="textarea mono" aria-label="开局数据 JSON" rows={12} spellCheck={false} autoComplete="off"
      value={pending ?? original} onChange={({ target }) => {
        setError('');
        onEdit(target.value === original ? undefined : target.value);
      }} />
    {error && <small role="alert" className="casting-warning">{error}</small>}
    <div className="toolbar-right">
      <button type="button" className="btn btn-sm" disabled={!editing} onClick={() => { onEdit(); setError(''); }}>
        <Undo2 size={14} /> 放弃编辑
      </button>
      <button type="button" className="btn btn-sm btn-primary" disabled={!editing} onClick={apply}>
        <Check size={14} /> 写入补丁
      </button>
    </div>
  </>;
}

export function InitialEditor(props: Props) {
  const { text, error, view, pending, onChange, onLoad, onHide, loading, ready } = props;
  const editing = pending !== undefined;
  return <details className="initial-editor">
    <summary>开局数据 · 高级
      {(editing || props.active) && <span className={`badge ${error ? 'badge-danger' : 'badge-accent'}`}>
        {editing ? '编辑中' : error ? '补丁有误' : '有补丁'}
      </span>}
    </summary>
    <div className="casting-body">
      <div className="toolbar-left">
        <button type="button" className="btn btn-sm" disabled={!ready || editing || !!error} onClick={onLoad}>
          {view ? <RefreshCw size={14} /> : <FileLock2 size={14} />}
          {loading ? '正在加载…' : view ? '重新加载' : '加载开局数据'}
        </button>
        {view && <button type="button" className="btn btn-sm" disabled={editing} onClick={onHide}>
          <EyeOff size={14} /> 关闭数据
        </button>}
        <small className="casting-warning">含档案私密数据</small>
        {view && <small className="muted">种子 {view.seed}</small>}
      </div>
      {view && <EntityEditor {...props} view={view} />}
      <div className="toolbar-left">
        <label htmlFor="initial-patch">全部补丁 JSON</label>
        <CircleHelp size={14} className="muted" aria-label="补丁规则">
          <title>对象深合并，数组替换，null 赋空，{'{"$delete":true}'} 删除键</title>
        </CircleHelp>
        <button type="button" className="btn btn-sm" disabled={editing || !text} onClick={() => onChange('')}>
          <Eraser size={14} /> 清空补丁
        </button>
      </div>
      <textarea className="textarea mono" id="initial-patch" rows={text ? 7 : 3} spellCheck={false} autoComplete="off"
        placeholder="{}" disabled={editing} aria-invalid={!!error} value={text} onChange={(e) => onChange(e.target.value)} />
      {error && <small className="casting-warning" role="alert">{error}</small>}
    </div>
  </details>;
}
