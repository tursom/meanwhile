import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  Check,
  Copy,
  GitBranch,
  GitCompare,
  Plus,
  RefreshCw,
  Tag,
  Trash2,
  Undo2,
} from 'lucide-react';
import { api } from '../api';
import type { SaveDetail, SaveNodeDetail, SaveNodeSummary, SaveSummary } from '../types';
import { Modal } from './FormPrimitives';
import { NewSaveDialog } from './NewSaveDialog';
import { useSession } from './Session';
import { TypeBrowser } from './TypeBrowser';
import { TimelinePager, useTimeline } from './TimelinePager';
import { InstallTypes } from './InstallTypes';
import { CharacterExport, OpeningLauncher } from './CharacterExport';

type InspectTab = 'summary' | 'outcomes' | 'characters' | 'relations' | 'perceptions' | 'types' | 'diff' | 'raw';

function GenerationBadge({ generation }: { generation?: number }) {
  return typeof generation === 'number' ? <span className="badge badge-muted">第 {generation} 代</span> : null;
}

interface LayoutNode {
  node: SaveNodeSummary;
  col: number;
  row: number;
}

function layoutDag(nodes: SaveNodeSummary[]): { items: LayoutNode[]; width: number; height: number } {
  if (!nodes.length) return { items: [], width: 400, height: 180 };
  const children: Record<number, number[]> = {};
  const roots: number[] = [];
  const byId = new Map(nodes.map(n => [n.id, n]));
  for (const n of nodes) {
    // 分页和搜索都可能截断父链。页外父节点的子树也要独立排版。
    if (n.parent_id === null || !byId.has(n.parent_id)) roots.push(n.id);
    else (children[n.parent_id] ||= []).push(n.id);
  }

  const placed: LayoutNode[] = [];
  let nextRow = 0;

  const visit = (id: number, col: number): number => {
    const kids = children[id] || [];
    let myRow: number;
    if (kids.length === 0) {
      myRow = nextRow++;
    } else {
      const firstRow = visit(kids[0], col + 1);
      for (let i = 1; i < kids.length; i++) {
        visit(kids[i], col + 1);
      }
      myRow = firstRow;
    }
    const node = byId.get(id)!;
    placed.push({ node, col, row: myRow });
    return myRow;
  };

  for (const r of roots) visit(r, 0);

  const maxCol = Math.max(...placed.map((p) => p.col), 0);
  const maxRow = Math.max(...placed.map((p) => p.row), 0);
  return {
    items: placed,
    width: Math.max(540, (maxCol + 1) * 190 + 60),
    height: Math.max(160, (maxRow + 1) * 84 + 40),
  };
}

function validNodeId(value = '') {
  return /^\d+$/.test(value) && Number.isSafeInteger(Number(value));
}

function DiffEndpoint({ label, value, onChange, detail, selected }: {
  label: string; value: string; onChange: (value: string) => void; detail: SaveDetail; selected?: number;
}) {
  return <div className="toolbar-left">
    <span>{label}</span>
    {detail.next_cursor ? <>
      <input className="input" aria-label={label} style={{ width: 140 }} list="diff-nodes" inputMode="numeric"
        value={value} placeholder="任意节点 ID" onChange={e => onChange(e.target.value)} />
      {selected !== undefined && <button className="btn btn-sm" onClick={() => onChange(String(selected))}>使用 #{selected}</button>}
    </> : <select className="select" aria-label={label} style={{ width: 160 }} value={value} onChange={e => onChange(e.target.value)}>
      {detail.nodes.map(n => <option key={n.id} value={n.id}>#{n.id} (步 {n.step})</option>)}
    </select>}
  </div>;
}

export function SavesPage({
  onNotify,
  onActiveSlot,
  revision,
}: {
  onNotify: (msg: string, type?: 'ok' | 'error') => void;
  onActiveSlot: (name: string | null) => void;
  revision: number;
}) {
  const [saves, setSaves] = useState<SaveSummary[]>([]);
  const [loadError, setLoadError] = useState('');
  const [selectedName, setSelectedName] = useState<string | null>(null);
  const [detail, setDetail] = useState<SaveDetail | null>(null);
  // 未手选节点时跟随分支头；手选后即使原先选的是头节点也保持不变。
  const [pinned, setPinned] = useState<{ id: number; data?: SaveNodeDetail } | null>(null);
  const selectedNodeId = pinned?.id ?? detail?.head_node;
  const nodeDetail = pinned ? pinned.data : detail?.head_detail;
  const [inspectTab, setInspectTab] = useState<InspectTab>('summary');
  const [lookup, setLookup] = useState('');
  const nodeRequest = useRef<AbortController>();

  const [diffLeft, setDiffLeft] = useState<string>();
  const [diffRight, setDiffRight] = useState('');
  const [diffLines, setDiffLines] = useState<string[] | null>(null);
  const [comparing, setComparing] = useState(false);
  const diffRequest = useRef<AbortController>();

  const [forkOpen, setForkOpen] = useState(false);
  const [forkName, setForkName] = useState('');
  const [tagOpen, setTagOpen] = useState(false);
  const [tagName, setTagName] = useState('');
  const [copyOpen, setCopyOpen] = useState(false);
  const [copyName, setCopyName] = useState('');

  const [newOpen, setNewOpen] = useState(false);
  const canExport = useSession().config.features.includes('export');

  const [selection, setSelection] = useState<{ name?: string; list: boolean }>({ list: true });
  const loaded = useRef<{ selection: typeof selection; revision: number }>();
  const editing = newOpen || forkOpen || tagOpen || copyOpen;
  const switching = loaded.current?.selection !== selection;
  const source = switching || loadError ? undefined : detail ?? undefined;
  const timeline = useTimeline({ save: source?.name, initial: source });
  const nodes = timeline.page?.nodes;

  useEffect(() => () => {
    nodeRequest.current?.abort();
    diffRequest.current?.abort();
  }, [selection, selectedName]);

  useEffect(() => {
    const manual = loaded.current?.selection !== selection;
    const changed = loaded.current?.revision !== revision;
    if (editing || (!manual && !changed)) return;
    const controller = new AbortController();
    const { signal } = controller;
    setLoadError('');
    const load = async () => {
      const list = changed || selection.list ? await api.listSaves(signal) : null;
      if (signal.aborted) return;
      if (list) onActiveSlot(list.active_slot);
      const items = list?.saves ?? saves;
      const name = manual ? selection.name : selectedName;
      const target = items.find((s) => s.name === name) || items.find((s) => s.active) || items[0];
      let d: SaveDetail | null = null;
      let error = target?.error || '';
      if (target && !error) {
        try {
          d = await api.getSave(target.name, signal);
        } catch (ex) {
          error = (ex as Error).message;
        }
      }
      if (signal.aborted) return;
      loaded.current = { selection, revision };
      if (list) setSaves(list.saves);
      setLoadError(error);
      setSelectedName(target?.name ?? null);
      setDetail(d);
      if (manual || target?.name !== selectedName) {
        setLookup('');
        setPinned(null);
        const head = d?.nodes.find(n => n.id === d.head_node);
        setDiffRight(String(d?.head_node ?? ''));
        setDiffLeft(head ? String(head.parent_id ?? head.id) : undefined);
        setComparing(false);
        setDiffLines(null);
      }
    };
    load().catch((ex) => {
      if (!signal.aborted) setLoadError(ex.message);
    });
    return () => controller.abort();
  }, [selection, revision, editing, selectedName, saves, onActiveSlot]);

  // 分支头可能在首页之外。仅打开对比时补取父 ID，手动编辑（包括清空）后不再覆盖。
  useEffect(() => {
    if (!source || inspectTab !== 'diff' || diffLeft !== undefined) return;
    const controller = new AbortController();
    const { signal } = controller;
    api.getSaveTimeline(source.name, { ancestor: source.head_node, limit: 1 }, signal).then(({ nodes }) => {
      const head = nodes[0];
      if (!signal.aborted) setDiffLeft(current => current ?? (head ? String(head.parent_id ?? head.id) : ''));
    }).catch(error => {
      if (!signal.aborted) onNotify(`读取默认对比节点失败，可手动输入 ID。${error.message}`, 'error');
    });
    return () => controller.abort();
  }, [source, inspectTab, diffLeft, onNotify]);

  const selectNode = async (nodeId?: number) => {
    nodeRequest.current?.abort();
    if (nodeId === undefined) return setPinned(null);
    if (!selectedName) return;
    const controller = new AbortController();
    nodeRequest.current = controller;
    const pin = { id: nodeId };
    setPinned(pin);
    try {
      const nd = await api.getSaveNode(selectedName, nodeId, controller.signal);
      setPinned((current) => current === pin ? { ...pin, data: nd } : current);
    } catch (ex: any) {
      if (controller.signal.aborted) return;
      setPinned((current) => current === pin ? null : current);
      onNotify(ex.message, 'error');
    }
  };

  const dag = useMemo(() => layoutDag(nodes ?? []), [nodes]);
  const posMap = useMemo(() => new Map(dag.items.map(item => [item.node.id, item])), [dag]);
  const dagWrap = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const wrap = dagWrap.current;
    if (!wrap) return;
    const target = selectedNodeId === undefined ? undefined : posMap.get(selectedNodeId);
    wrap.scrollLeft = target ? target.col * 190 + 104 - wrap.clientWidth / 2 : 0;
    wrap.scrollTop = target ? target.row * 84 + 50 - wrap.clientHeight / 2 : 0;
  }, [posMap, selectedNodeId]);

  const handleAction = async (fn: () => Promise<any>, okMsg: string) => {
    try {
      await fn();
      onNotify(okMsg, 'ok');
      setSelection(current => current === selection ? { name: selectedName ?? undefined, list: true } : current);
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const changeDiff = (set: (value: string) => void, value: string) => {
    diffRequest.current?.abort();
    setComparing(false);
    setDiffLines(null);
    set(value);
  };

  const handleDiff = async () => {
    if (!selectedName || !validNodeId(diffLeft) || !validNodeId(diffRight)) return;
    const controller = new AbortController();
    diffRequest.current = controller;
    setComparing(true);
    setDiffLines(null);
    try {
      const res = await api.diffSaveNodes(selectedName, Number(diffLeft), Number(diffRight), controller.signal);
      setDiffLines(res.diffs);
    } catch (ex: any) {
      if (!controller.signal.aborted) onNotify(ex.message, 'error');
    } finally {
      if (!controller.signal.aborted) setComparing(false);
    }
  };

  const snap = nodeDetail?.snapshot;

  return (
    <div className="workspace saves-workspace">
      <aside className="sidebar">
        <div className="sidebar-header">
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, justifyContent: 'space-between', alignItems: 'center' }}>
            <strong>存档与故事线</strong>
            {canExport && <OpeningLauncher onCreated={name => {
              onNotify(`已新建并切换到存档 ${name}`);
              setSelection({ name, list: true });
            }} />}
            <button type="button" className="btn btn-sm btn-primary" onClick={() => setNewOpen(true)}>
              <Plus size={13} /> 开新档
            </button>
          </div>
        </div>
        <div className="sidebar-list">
          {saves.map((s) => (
            <button
              key={s.name}
              type="button"
              className={`list-item ${s.name === selectedName ? 'active' : ''}`}
              onClick={() => setSelection({ name: s.name, list: false })}
            >
              <div className="list-item-row">
                <span className="list-item-title">
                  {s.active && '★ '}
                  {s.name}
                </span>
                {s.error ? (
                  <span className="badge badge-danger">异常</span>
                ) : (
                  <span className="badge badge-muted">步 {s.step}</span>
                )}
              </div>
              <div className="list-item-sub">
                {s.story_id && <span>{s.story_id}</span>}
                {s.active_branch && <span className="mono">{s.active_branch}</span>}
                {s.node_count !== undefined && <span>{s.node_count} 节点</span>}
              </div>
            </button>
          ))}
        </div>
      </aside>

      <main className="main-pane">
        {loadError ? (
          <div className="page-container">
            <div role="alert" className="alert alert-error">读取存档失败：{loadError}</div>
            <div><button className="btn" onClick={() => setSelection({ name: selectedName ?? undefined, list: true })}>
              <RefreshCw size={14} /> 重试
            </button></div>
          </div>
        ) : switching || !selectedName ? (
          <div className="empty-state">{switching ? '正在加载存档…' : '暂无存档'}</div>
        ) : detail ? (
          <div className="page-container">
            <div className="toolbar">
              <div className="toolbar-left">
                <h2 style={{ margin: 0, fontSize: 18 }}>{detail.name}</h2>
                {detail.active ? (
                  <span className="badge badge-ok">当前使用中</span>
                ) : (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => handleAction(() => api.switchSave(detail.name), `已切换当前档为 ${detail.name}`)}
                  >
                    <Check size={13} /> 设为当前档
                  </button>
                )}
                <span className="badge badge-accent">
                  <GitBranch size={12} /> {detail.active_branch} (#{detail.head_node})
                </span>
              </div>
              <div className="toolbar-right">
                <button type="button" className="btn btn-sm" onClick={() => setSelection({ name: detail.name, list: true })}>
                  <RefreshCw size={13} /> 刷新
                </button>
                <button type="button" className="btn btn-sm" disabled={!nodeDetail} onClick={() => setForkOpen(true)}>
                  <GitBranch size={13} /> 从 #{selectedNodeId} 开分支
                </button>
                <button type="button" className="btn btn-sm" disabled={!nodeDetail} onClick={() => setTagOpen(true)}>
                  <Tag size={13} /> 给 #{selectedNodeId} 打标签
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => handleAction(() => api.undoSave(detail.name), '已撤销当前分支最后一步')}
                >
                  <Undo2 size={13} /> 撤销上一步
                </button>
                <button type="button" className="btn btn-sm" disabled={!nodeDetail} onClick={() => setCopyOpen(true)}>
                  <Copy size={13} /> 另存为
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-danger"
                  onClick={() => {
                    if (window.confirm(`确定删除存档 ${detail.name}.sqlite 吗？`)) {
                      handleAction(() => api.deleteSave(detail.name), `已删除存档 ${detail.name}`);
                    }
                  }}
                >
                  <Trash2 size={13} /> 删除
                </button>
              </div>
            </div>

            <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <div className="card-title">
                <span>分支与标签</span>
              </div>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {detail.branches.map((b) => (
                  <button
                    key={b.name}
                    type="button"
                    className={`btn btn-sm ${b.active ? 'btn-primary' : ''}`}
                    onClick={() =>
                      !b.active &&
                      handleAction(() => api.checkoutBranch(detail.name, b.name), `已切换到分支 ${b.name}`)
                    }
                  >
                    <GitBranch size={12} /> {b.active ? `*${b.name}` : b.name} (#{b.head} 步{b.step})
                  </button>
                ))}
                {detail.tags.map((t) => (
                  <button
                    key={t.name}
                    type="button"
                    className="btn btn-sm"
                    onClick={() => selectNode(t.node)}
                  >
                    <Tag size={12} /> @{t.name} → #{t.node}
                  </button>
                ))}
              </div>
            </div>

            <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <div className="toolbar-left">
                <strong>故事线分支树 ({detail.node_count} 节点)</strong>
                <form className="toolbar-left" onSubmit={e => {
                  e.preventDefault();
                  if (validNodeId(lookup)) selectNode(Number(lookup));
                }}>
                  <input className="input" style={{ width: 115 }} aria-label="节点 ID" inputMode="numeric"
                    placeholder="节点 ID" value={lookup} onChange={e => setLookup(e.target.value)} />
                  <button className="btn btn-sm" disabled={!validNodeId(lookup)}>查看节点</button>
                </form>
                {pinned && <button className="btn btn-sm" onClick={() => selectNode()}>跟随分支头 #{detail.head_node}</button>}
                {!nodeDetail ? <span role="status">读取节点 #{selectedNodeId}…</span>
                  : nodes && !nodes.some(n => n.id === selectedNodeId) && <span className="muted">已选 #{selectedNodeId} 不在本页</span>}
              </div>
              <TimelinePager timeline={timeline} refresh={() => setSelection({ name: detail.name, list: true })}>
                <button className={`btn btn-sm ${timeline.ancestor === undefined ? 'btn-primary' : ''}`}
                  onClick={() => timeline.setAncestor()}>全部分支</button>
                {timeline.ancestor !== undefined && <span className="badge badge-accent">#{timeline.ancestor} 及祖先</span>}
                <button className="btn btn-sm" disabled={!nodeDetail} onClick={() => timeline.setAncestor(selectedNodeId, '')}>
                  展开 #{selectedNodeId} 的祖先
                </button>
              </TimelinePager>
              {!!nodes?.length && <div className="dag-wrap" ref={dagWrap}>
                <svg width={dag.width} height={dag.height}>
                  {dag.items.map(({ node, col, row }) => {
                    if (node.parent_id === null) return null;
                    const parent = posMap.get(node.parent_id);
                    if (!parent) return null;
                    const x1 = parent.col * 190 + 160;
                    const y1 = parent.row * 84 + 38;
                    const x2 = col * 190 + 24;
                    const y2 = row * 84 + 38;
                    const mx = (x1 + x2) / 2;
                    return (
                      <path
                        key={`edge-${node.id}`}
                        d={`M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`}
                        fill="none"
                        stroke="#3e475c"
                        strokeWidth={2}
                      />
                    );
                  })}
                  {dag.items.map(({ node, col, row }) => {
                    const x = col * 190 + 24;
                    const y = row * 84 + 14;
                    const isSel = node.id === selectedNodeId;
                    const stroke = isSel ? '#d4a36a' : node.is_head ? '#52c48c' : '#2b313f';
                    return (
                      <g
                        key={node.id}
                        role="button" tabIndex={0} aria-label={`节点 #${node.id}`} aria-pressed={isSel}
                        transform={`translate(${x}, ${y})`}
                        style={{ cursor: 'pointer' }}
                        onClick={() => selectNode(node.id)}
                        onKeyDown={e => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            selectNode(node.id);
                          }
                        }}
                      >
                        <title>{[node.input, node.narration_preview, node.location, node.time_label].filter(Boolean).join('\n')}</title>
                        <rect
                          width={136}
                          height={48}
                          rx={8}
                          fill={isSel ? '#242938' : '#161920'}
                          stroke={stroke}
                          strokeWidth={isSel ? 2 : 1.5}
                        />
                        <text x={10} y={19} fill="#e7eaf0" fontSize={12} fontWeight={600}>
                          #{node.id} · 步 {node.step}
                        </text>
                        <text x={10} y={36} fill="#9aa3b2" fontSize={10}>
                          {(node.branches.length ? node.branches.join(',') : node.tags.map((t) => `@${t}`).join(',')) ||
                            node.time_label.slice(0, 16)}
                        </text>
                        {node.parent_id !== null && !posMap.has(node.parent_id) &&
                          <text x={0} y={64} fill="#9aa3b2" fontSize={11}>← 父节点 #{node.parent_id} 在页外</text>}
                      </g>
                    );
                  })}
                </svg>
              </div>}
            </div>

            {(nodeDetail || inspectTab === 'types' || inspectTab === 'diff') && (
              <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
                  <div>
                    <strong>节点 #{selectedNodeId}</strong>{' '}
                    {snap && <span className="badge badge-info">步 {snap.step}</span>}{' '}
                    {nodeDetail && <span className="badge badge-muted">{nodeDetail.time_label}</span>}{' '}
                    {nodeDetail?.version && <span className="badge badge-muted mono">ver: {nodeDetail.version}</span>}
                  </div>
                  <div className="sub-tabs" style={{ borderBottom: 'none', paddingBottom: 0 }}>
                    {[
                      ['summary', '剧情与数值面板'],
                      ['outcomes', '变换结果'],
                      ['characters', '实体状态'],
                      ['relations', '关系与物品'],
                      ['perceptions', '各自感知'],
                      ['types', '类型浏览'],
                      ['diff', '节点对比'],
                      ['raw', '快照 JSON'],
                    ].map(([k, lbl]) => (
                      <button
                        key={k}
                        type="button"
                        className={`sub-tab ${inspectTab === k ? 'active' : ''}`}
                        onClick={() => setInspectTab(k as InspectTab)}
                      >
                        {lbl}
                      </button>
                    ))}
                  </div>
                </div>

                {inspectTab === 'types' && !pinned && (
                  <InstallTypes key={`${detail.name}:${detail.active_branch}:${detail.head_detail.version}`}
                    detail={detail} onInstalled={() => {
                      onNotify('类型包已安装');
                      setSelection({ name: detail.name, list: true });
                    }} />
                )}
                {inspectTab === 'types' && (
                  <TypeBrowser
                    key={detail.name}
                    reflection={nodeDetail?.types}
                    nodes={nodes ?? []}
                    head={detail.head_node}
                    pinned={pinned?.id}
                    onSelectNode={selectNode}
                  />
                )}

                {inspectTab === 'summary' && nodeDetail && snap && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                    <div className="grid-2">
                      <div className="card" style={{ background: 'var(--bg-elev)' }}>
                        <div className="card-title">数值面板 (panel)</div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                          {nodeDetail.panel.map((p) => (
                            <div key={`${p.owner}/${p.key}`} style={{ display: 'flex', justifyContent: 'space-between', gap: 8, overflowWrap: 'anywhere' }}>
                              <span className="muted">{p.group}·{p.label}</span>
                              <strong>{p.value}</strong>
                            </div>
                          ))}
                        </div>
                      </div>
                      <div className="card" style={{ background: 'var(--bg-elev)' }}>
                        <div className="card-title">记忆摘要 (memory)</div>
                        <div style={{ fontSize: 13, display: 'flex', flexDirection: 'column', gap: 6 }}>
                          <div><span className="muted">长期：</span>{snap.memory?.long_term || '（空）'}</div>
                          <div><span className="muted">近期：</span>{snap.memory?.recent || '（空）'}</div>
                          <div><span className="muted">挂钩：</span>{snap.memory?.next || '（空）'}</div>
                          <div><span className="muted">账目：</span>{snap.memory?.accounts || '（空）'}</div>
                        </div>
                      </div>
                    </div>
                    <div className="card" style={{ background: 'var(--bg-elev)' }}>
                      <div className="card-title">本轮记录 (turn)</div>
                      <div style={{ marginBottom: 8 }}>
                        <span className="muted">玩家输入：</span>
                        <span>{snap.turn?.input || '（开局节点）'}</span>
                      </div>
                      <div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.65 }}>
                        {nodeDetail.narration_plain || '（暂无正文）'}
                      </div>
                    </div>
                  </div>
                )}

                {inspectTab === 'outcomes' && nodeDetail && snap && (
                  <div style={{ display: 'grid', gap: 10, overflowWrap: 'anywhere' }}>
                    <div className="muted">叙述者记录 · 本节点 {snap.turn.outcomes.length} 条变换结果</div>
                    {snap.turn.outcomes.map(({ id, type, at, roles, generations, params, effects, captured }) => (
                      <details key={`${nodeDetail.slot}/${nodeDetail.node}/${id}`}>
                        <summary style={{ cursor: 'pointer' }}>
                          <strong className="mono">{type}</strong> · <span className="mono">{id}</span>
                          <span className="muted"> · 第 {at} 分钟 · {effects.length} 项效果</span>
                        </summary>
                        {Object.entries(roles).map(([role, ref]) => (
                          <div key={role}>
                            <span className="muted">{role}：</span><span className="mono">{ref}</span>{' '}
                            <GenerationBadge generation={generations[role]} />
                          </div>
                        ))}
                        <pre className="json-pre">{JSON.stringify({ params, effects, captured }, null, 2)}</pre>
                      </details>
                    ))}
                    <details>
                      <summary style={{ cursor: 'pointer' }}>本节点实例代次（含已删除实例的最后代次）</summary>
                      <pre className="json-pre">{JSON.stringify(snap.generations, null, 2)}</pre>
                    </details>
                  </div>
                )}

                {inspectTab === 'characters' && nodeDetail && snap && (
                  <div className="grid-2">
                    {Object.entries(snap.characters || {}).map(([cid, ch]: [string, any]) => (
                      <div key={cid} className="card" style={{ background: 'var(--bg-elev)', display: 'flex', flexDirection: 'column', gap: 6 }}>
                        <div className="card-title">
                          <span className="mono">
                            {ch.profile.identity.name} ({cid}){' '}
                            <GenerationBadge generation={snap.generations[`character:${cid}`]} />
                            {snap.controlled_id === cid && (
                              <span className="badge badge-info" style={{ marginLeft: 8 }}>当前控制</span>
                            )}
                          </span>
                          <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                            {canExport && <CharacterExport key={`${detail.name}:${nodeDetail.node}:${cid}`} save={detail.name}
                              node={nodeDetail.node} who={cid} />}
                            {snap.controlled_id !== cid && nodeDetail.node === detail.head_node && (
                              <button
                                type="button"
                                className="btn btn-sm"
                                onClick={() =>
                                  handleAction(() => api.controlSave(detail.name, cid), `已切换控制对象为 ${cid}`)
                                }
                              >
                                切换控制
                              </button>
                            )}
                          </div>
                        </div>
                        <div><span className="muted">原型：</span>{ch.archetype}</div>
                        <div><span className="muted">原生能力：</span>{ch.capabilities.join('、') || '无'}</div>
                        {'spatial' in ch && <div><span className="muted">所在场景：</span>{ch.spatial.scene}</div>}
                        {'observation_sources' in ch && <div><span className="muted">观察来源：</span>{ch.observation_sources.join(', ') || '无'}</div>}
                        {nodeDetail.panel.filter((p) => p.owner === `character:${cid}`).map((p) => (
                          <div key={p.key} title={p.key} style={{ overflowWrap: 'anywhere' }}>
                            <span className="muted">{p.label}：</span>{p.value}
                          </div>
                        ))}
                        {'inventory' in ch && <div><span className="muted">随身物品：</span>{ch.inventory.join(', ') || '无'}</div>}
                      </div>
                    ))}
                  </div>
                )}

                {inspectTab === 'relations' && snap && (
                  <div className="grid-2">
                    <div className="card" style={{ background: 'var(--bg-elev)' }}>
                      <div className="card-title">实体关系 (relationships)</div>
                      <pre className="json-pre">{JSON.stringify(snap.relationships || {}, null, 2)}</pre>
                    </div>
                    <div className="card" style={{ background: 'var(--bg-elev)' }}>
                      <div className="card-title">物品与访客 (items / visitors)</div>
                      <pre className="json-pre">{JSON.stringify({ items: snap.items, visitors: snap.visitors }, null, 2)}</pre>
                    </div>
                  </div>
                )}

                {inspectTab === 'perceptions' && nodeDetail && (
                  <div className="grid-2">
                    {Object.entries(nodeDetail.perceptions || {}).map(([who, view]) => (
                      <div key={who} className="card" style={{ background: 'var(--bg-elev)' }}>
                        <div className="card-title">视角：<span className="mono">{who}</span></div>
                        <pre className="json-pre">{JSON.stringify(view, null, 2)}</pre>
                      </div>
                    ))}
                  </div>
                )}

                {inspectTab === 'diff' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                    <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                      {detail.next_cursor && <datalist id="diff-nodes">
                        {nodes?.map(n => <option key={n.id} value={n.id}>步 {n.step}</option>)}
                      </datalist>}
                      <DiffEndpoint label="左节点" detail={detail} selected={nodeDetail?.node}
                        value={diffLeft ?? ''} onChange={value => changeDiff(setDiffLeft, value)} />
                      <DiffEndpoint label="右节点" detail={detail} selected={nodeDetail?.node}
                        value={diffRight} onChange={value => changeDiff(setDiffRight, value)} />
                      <button type="button" className="btn btn-primary" onClick={handleDiff}
                        disabled={comparing || !validNodeId(diffLeft) || !validNodeId(diffRight)}>
                        <GitCompare size={14} /> {comparing ? '对比中…' : '对比状态差异'}
                      </button>
                    </div>
                    {diffLines && (
                      <pre className="json-pre">
                        {diffLines.length ? diffLines.join('\n') : '两个节点的动态状态完全相同'}
                      </pre>
                    )}
                  </div>
                )}

                {inspectTab === 'raw' && (
                  <pre className="json-pre" style={{ maxHeight: 500 }}>
                    {JSON.stringify(snap, null, 2)}
                  </pre>
                )}
              </div>
            )}
          </div>
        ) : null}
      </main>

      {forkOpen && (
        <Modal title={`从节点 #${selectedNodeId} 创建新分支`} onClose={() => setForkOpen(false)}>
          <div className="field">
            <label>分支名称</label>
            <input className="input" placeholder="如 留在家" value={forkName} onChange={(e) => setForkName(e.target.value)} />
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button type="button" className="btn" onClick={() => setForkOpen(false)}>取消</button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => {
                setForkOpen(false);
                handleAction(
                  () => api.forkBranch(detail!.name, forkName.trim(), selectedNodeId ?? undefined),
                  `已创建并切换到分支 ${forkName.trim()}`,
                );
                setForkName('');
              }}
            >
              创建分支
            </button>
          </div>
        </Modal>
      )}

      {tagOpen && (
        <Modal title={`为节点 #${selectedNodeId} 添加标签`} onClose={() => setTagOpen(false)}>
          <div className="field">
            <label>标签名</label>
            <input className="input" placeholder="如 第一次约会" value={tagName} onChange={(e) => setTagName(e.target.value)} />
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button type="button" className="btn" onClick={() => setTagOpen(false)}>取消</button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => {
                setTagOpen(false);
                handleAction(
                  () => api.tagNode(detail!.name, tagName.trim(), selectedNodeId ?? undefined),
                  `已打标 @${tagName.trim()}`,
                );
                setTagName('');
              }}
            >
              确认打标
            </button>
          </div>
        </Modal>
      )}

      {copyOpen && (
        <Modal title={`另存为独立存档（基于当前分支当前节点）`} onClose={() => setCopyOpen(false)}>
          <div className="field">
            <label>新存档名称</label>
            <input className="input" placeholder="如 出门前" value={copyName} onChange={(e) => setCopyName(e.target.value)} />
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button type="button" className="btn" onClick={() => setCopyOpen(false)}>取消</button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => {
                setCopyOpen(false);
                handleAction(
                  () => api.copySave(detail!.name, copyName.trim(), selectedNodeId ?? undefined),
                  `已另存为 ${copyName.trim()}`,
                );
                setCopyName('');
              }}
            >
              导出新存档
            </button>
          </div>
        </Modal>
      )}

      {newOpen && (
        <NewSaveDialog onClose={() => setNewOpen(false)} onCreated={(name) => {
          setNewOpen(false);
          onNotify(`已新建并切换到存档 ${name}`);
          setSelection({ name, list: true });
        }} />
      )}
    </div>
  );
}
