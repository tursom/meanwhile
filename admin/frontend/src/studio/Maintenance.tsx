import { useEffect, useState } from 'react';
import { Archive, ArchiveRestore, LogOut, RefreshCw, Search, UserPlus } from 'lucide-react';
import { request } from '../api';
import './maintenance.css';

type Props = {
  save: string;
  branch: string;
  version: string;
  snapshot: Record<string, any>;
  onDone: () => void;
};
type Status = { archived: boolean; sources: string[] };
type Candidate = { id: string; name: string; items: { id: string; name: string }[] };
type Source = {
  source: string; source_branch: string; source_node: number; source_version: string;
  world: string; step: number; candidates: Candidate[];
};
type Action = 'archive' | 'restore' | 'visit' | 'depart';
type Run = (action: Action, message: string, data?: Record<string, unknown>) => void;

const path = (save: string) => `/saves/${encodeURIComponent(save)}`;

export function Maintenance(props: Props) {
  // A source selection and its travel options belong to exactly one target.
  return <Panel key={JSON.stringify([props.save, props.branch, props.version])} {...props} />;
}

function Panel({ save, branch, version, snapshot, onDone }: Props) {
  const [status, setStatus] = useState<Status>();
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const visitors = Object.keys(snapshot.visitors ?? {});

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setStatus(undefined);
    setError('');
    setNotice('');
    request<Status>(`${path(save)}/maintenance`, { signal }).then(result => {
      if (!signal.aborted) setStatus(result);
    }).catch(ex => { if (!signal.aborted) setError(ex.message); });
    return () => controller.abort();
  }, [save, refresh]);

  const run: Run = async (action, message, data) => {
    if (busy || !status || !version) return;
    const cast = action === 'visit' || action === 'depart';
    const effect = cast ? '本分支追加一步，时间不变。若已归档将自动解档。来源档不变。'
      : '作用于整档及全部分支。不会切档或推进剧情。';
    if (!window.confirm(`${message}\n目标：${save} / ${branch} · ${version}\n${effect}`)) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const result = await request<{ archived: boolean; node: number }>(
        `${path(save)}/branches/${encodeURIComponent(branch)}/maintenance/${action}`,
        { method: 'POST', body: JSON.stringify({ ...data, version, confirm: true }) },
      );
      setStatus({ ...status, archived: result.archived });
      setNotice(cast ? `已追加节点 #${result.node}` : result.archived ? '整档已归档' : '整档已解档');
    } catch (ex) {
      setError(`${(ex as Error).message}。如结果不明，请先重新读取存档核对。`);
      return;
    } finally {
      setBusy(false);
    }
    onDone();
  };

  return (
    <section className="maintenance" aria-label="存档维护" aria-busy={busy}>
      <div className="toolbar-left">
        <strong>存档维护</strong>
        <span className="muted">{save} / {branch}</span>
        {status && <span className="badge badge-info">{status.archived ? '冷档' : '热档'}</span>}
        <button type="button" className="btn btn-sm" title="刷新存储状态与来源列表" aria-label="刷新维护信息"
          disabled={busy} onClick={() => setRefresh(n => n + 1)}><RefreshCw size={13} /></button>
        {status && (status.archived ? (
          <button type="button" className="btn btn-sm" disabled={busy || !version}
            onClick={() => run('restore', `确定解档「${save}」？`)}><ArchiveRestore size={14} /> 解档</button>
        ) : (
          <button type="button" className="btn btn-sm" disabled={busy || !version}
            onClick={() => run('archive', `确定将「${save}」压缩为冷档？`)}><Archive size={14} /> 整档归档</button>
        ))}
      </div>
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      {notice && <div className="alert alert-ok" role="status">{notice}</div>}
      {(busy || (!status && !error)) && <span className="muted" role="status">{busy ? '正在维护…' : '读取中…'}</span>}
      {status && <fieldset disabled={busy || !version}>
        <strong>跨世界串门</strong>
        {status.sources.length ? <Invitation sources={status.sources} run={run} /> : <span className="muted">暂无其他来源档</span>}
        <strong>本线访客 · {visitors.length}</strong>
        {visitors.map(alias => {
          const guest = snapshot.visitors[alias];
          const name = snapshot.characters?.[alias]?.profile?.identity?.name ?? alias;
          const controlled = snapshot.controlled_id === alias;
          return <div className="toolbar-left" key={alias}>
            <span>{name}（{alias}）</span>
            <span className="muted">{guest.source_slot} #{guest.source_node} · {guest.source_instance}</span>
            {controlled ? <span className="badge badge-accent">受控中，需先切换控制</span> : (
              <button type="button" className="btn btn-danger btn-sm" onClick={() => run('depart',
                `确定让 ${name}（${alias}）离场？\n移除该访客、随身物品及其内容物和相关关系。已交给本地人的物品保留。`,
                { alias })}><LogOut size={13} /> 离场</button>
            )}
          </div>;
        })}
      </fieldset>}
    </section>
  );
}

function Invitation({ sources, run }: { sources: string[]; run: Run }) {
  const [save, setSave] = useState('');
  const [node, setNode] = useState('');
  const [source, setSource] = useState<Source>();
  const [who, setWho] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const candidate = source?.candidates.find(c => c.id === who);
  const invalid = node !== '' && (!/^\d+$/.test(node) || !Number.isSafeInteger(Number(node)));

  function clear() {
    setSource(undefined);
    setError('');
    setWho('');
  }

  async function inspect() {
    clear();
    setLoading(true);
    try {
      const query = node ? `?node=${Number(node)}` : '';
      const result = await request<Source>(`${path(save)}/maintenance/source${query}`);
      setSource(result);
      setWho(result.candidates[0]?.id ?? '');
    } catch (ex) {
      setError((ex as Error).message);
    } finally {
      setLoading(false);
    }
  }

  return <>
    <div className="maintenance-fields">
      <label>来源档<select className="select" value={save} disabled={loading}
        onChange={e => { clear(); setSave(e.target.value); setNode(''); }}>
        <option value="">选择存档</option>
        {sources.map(s => <option key={s} value={s}>{s}</option>)}
      </select></label>
      <label>来源节点 ID<input className="input" placeholder="默认活动分支头" inputMode="numeric" value={node}
        disabled={loading} aria-invalid={invalid} onChange={e => { clear(); setNode(e.target.value); }} /></label>
      <button type="button" className="btn" disabled={!save || loading || invalid} onClick={inspect}>
        <Search size={14} /> {loading ? '读取中…' : '读取来源'}
      </button>
    </div>
    {invalid && <span role="alert">节点 ID 需为非负整数</span>}
    {error && <span className="alert alert-error" role="alert">{error}</span>}
    {source && <>
      <span className="muted">{source.world} · #{source.source_node} · 第 {source.step} 步</span>
      {candidate ? <>
        <label className="field">来源人物<select className="select" value={who} onChange={e => setWho(e.target.value)}>
          {source.candidates.map(c => <option key={c.id} value={c.id}>{c.name}（{c.id}）</option>)}
        </select></label>
        <Options key={who} source={source} candidate={candidate} run={run} />
      </> : <span className="muted">此节点没有可邀请的原生人物</span>}
    </>}
  </>;
}

function Options({ source, candidate, run }: { source: Source; candidate: Candidate; run: Run }) {
  const [alias, setAlias] = useState(`guest_${candidate.id}`.slice(0, 48));
  const [travel, setTravel] = useState(false);
  const [memories, setMemories] = useState(false);
  const [relationship, setRelationship] = useState(false);
  const [items, setItems] = useState<string[]>([]);
  const invalid = alias === 'external' || !/^[a-z][a-z0-9_-]{0,47}$/.test(alias);

  function invite() {
    const { source: name, source_branch, source_node, source_version } = source;
    const transfer = travel ? ['身体、穿着和技能', memories && '个人知识与回忆', relationship && '对受控者的关系',
      ...items].filter(Boolean).join('、') : '仅人物档案';
    run('visit', `确定从「${name}」#${source_node} 邀请 ${candidate.name}（${candidate.id}）为 ${alias}？\n携带：${transfer}`, {
      source: name, source_branch, source_node, source_version, who: candidate.id, alias,
      mode: travel ? 'travel' : 'guest', ...(travel && { memories, relationship, items }),
    });
  }

  return <>
    <label className="field">访客实例 ID<input value={alias} className="input" maxLength={48} aria-invalid={invalid}
      onChange={e => setAlias(e.target.value)} /></label>
    {invalid && <span role="alert">以小写字母开头，仅限小写字母、数字、下划线和短横线，不可用 external。</span>}
    <div className="toolbar-left">
      <label><input type="radio" checked={!travel} onChange={() => {
        setTravel(false); setMemories(false); setRelationship(false); setItems([]);
      }} /> 来访 · 仅档案</label>
      <label><input type="radio" checked={travel} onChange={() => setTravel(true)} /> 旅行 · 身体、穿着和技能</label>
    </div>
    {travel && <>
      <div className="toolbar-left">
        <label><input type="checkbox" checked={memories} onChange={e => setMemories(e.target.checked)} /> 个人知识、起点回忆和最近 100 条主观记忆</label>
        <label><input type="checkbox" checked={relationship} onChange={e => setRelationship(e.target.checked)} /> 对受控者的单向关系</label>
      </div>
      {candidate.items.length > 0 && <div className="toolbar-left">
        <span className="muted">随身物品</span>
        {candidate.items.map(item => <label key={item.id}>
          <input type="checkbox" checked={items.includes(item.id)} onChange={e =>
            setItems(e.target.checked ? [...items, item.id] : items.filter(id => id !== item.id))} /> {item.name}（{item.id}）
        </label>)}
      </div>}
    </>}
    <div><button type="button" className="btn btn-primary" disabled={invalid} onClick={invite}>
      <UserPlus size={14} /> 邀请来访
    </button></div>
  </>;
}
