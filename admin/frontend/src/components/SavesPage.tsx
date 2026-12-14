import { useEffect, useMemo, useRef, useState } from 'react';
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
import type { CreationForm, SaveDetail, SaveNodeDetail, SaveNodeSummary, SaveSummary, StoryItem } from '../types';
import { CreationInput, type Answer } from './CreationInput';
import { Modal } from './FormPrimitives';
import { TypeBrowser } from './TypeBrowser';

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
  const byId = new Map<number, SaveNodeSummary>();
  for (const n of nodes) {
    byId.set(n.id, n);
    if (n.parent_id === null) roots.push(n.id);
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

export function SavesPage({
  onNotify,
  onChanged,
  revision,
}: {
  onNotify: (msg: string, type?: 'ok' | 'error') => void;
  onChanged: () => void;
  revision: number;
}) {
  const [saves, setSaves] = useState<SaveSummary[]>([]);
  const [activeSlot, setActiveSlot] = useState<string | null>(null);
  const [selectedName, setSelectedName] = useState<string | null>(null);
  const [detail, setDetail] = useState<SaveDetail | null>(null);
  // 未手选节点时跟随分支头；手选后即使原先选的是头节点也保持不变。
  const [pinned, setPinned] = useState<{ id: number; data?: SaveNodeDetail } | null>(null);
  const selectedNodeId = pinned?.id ?? detail?.head_node;
  const nodeDetail = pinned ? pinned.data : detail?.head_detail;
  const [inspectTab, setInspectTab] = useState<InspectTab>('summary');

  const [diffLeft, setDiffLeft] = useState<number>(0);
  const [diffRight, setDiffRight] = useState<number>(0);
  const [diffLines, setDiffLines] = useState<string[] | null>(null);

  const [forkOpen, setForkOpen] = useState(false);
  const [forkName, setForkName] = useState('');
  const [tagOpen, setTagOpen] = useState(false);
  const [tagName, setTagName] = useState('');
  const [copyOpen, setCopyOpen] = useState(false);
  const [copyName, setCopyName] = useState('');

  const [newOpen, setNewOpen] = useState(false);
  const [stories, setStories] = useState<StoryItem[]>([]);
  const [newSaveName, setNewSaveName] = useState('');
  const [newStoryId, setNewStoryId] = useState('');
  const [newStart, setNewStart] = useState('');
  const [newPlayer, setNewPlayer] = useState('');
  const [newControl, setNewControl] = useState('');
  const [formSpec, setFormSpec] = useState<CreationForm | null>(null);
  const [formError, setFormError] = useState('');
  const formRequest = useRef(0);
  const [answers, setAnswers] = useState<Record<string, Answer>>({});

  const [selection, setSelection] = useState<{ name?: string; list: boolean }>({ list: true });
  const loaded = useRef<{ selection: typeof selection; revision: number }>();
  const editing = newOpen || forkOpen || tagOpen || copyOpen;

  useEffect(() => {
    const manual = loaded.current?.selection !== selection;
    const changed = loaded.current?.revision !== revision;
    if (editing || (!manual && !changed)) return;
    const controller = new AbortController();
    const { signal } = controller;
    const load = async () => {
      const list = changed || selection.list ? await api.listSaves(signal) : null;
      const items = list?.saves ?? saves;
      const name = manual ? selection.name : selectedName;
      const target = items.find((s) => s.name === name) || items.find((s) => s.active) || items[0];
      const d = target && !target.error ? await api.getSave(target.name, signal) : null;
      if (signal.aborted) return;
      loaded.current = { selection, revision };
      if (list) {
        setSaves(list.saves);
        setActiveSlot(list.active_slot);
      }
      setSelectedName(target?.name ?? null);
      setDetail(d);
      if (manual || target?.name !== selectedName) {
        setPinned(null);
        setDiffRight(d?.head_node ?? 0);
        setDiffLeft(d?.nodes.find((n) => n.id === d.head_node)?.parent_id ?? d?.head_node ?? 0);
        setDiffLines(null);
      }
    };
    load().catch((ex) => {
      if (!signal.aborted) onNotify(ex.message, 'error');
    });
    return () => controller.abort();
  }, [selection, revision, editing, selectedName, saves, onNotify]);

  const selectNode = async (nodeId: number) => {
    if (!selectedName) return;
    const pin = { id: nodeId };
    setPinned(pin);
    try {
      const nd = await api.getSaveNode(selectedName, nodeId);
      setPinned((current) => current === pin ? { ...pin, data: nd } : current);
    } catch (ex: any) {
      setPinned((current) => current === pin ? null : current);
      onNotify(ex.message, 'error');
    }
  };

  const dag = useMemo(() => layoutDag(detail?.nodes || []), [detail?.nodes]);
  const posMap = useMemo(() => {
    const m = new Map<number, LayoutNode>();
    for (const item of dag.items) m.set(item.node.id, item);
    return m;
  }, [dag]);

  const openNewSaveModal = async () => {
    try {
      const res = await api.listStories();
      const validStories = res.items.filter((s) => s.validation.valid);
      setStories(res.items);
      const first = validStories[0] || res.items[0];
      if (!first) return onNotify('没有可用的故事', 'error');
      setNewPlayer('');
      setNewControl('');
      setNewStoryId(first.id);
      setNewStart(first.default_start || '');
      loadCreationForm(first.id, first.default_start);
      setNewOpen(true);
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const loadCreationForm = async (storyId: string, start?: string, player?: string) => {
    const request = ++formRequest.current;
    setFormSpec(null);
    setFormError('');
    setAnswers({});
    try {
      const spec = await api.storyForm(storyId, start || undefined, player || undefined);
      if (request === formRequest.current) setFormSpec(spec);
    } catch (ex: any) {
      if (request === formRequest.current) setFormError(ex.message);
    }
  };

  const handleCreateSave = async () => {
    if (!formSpec) return;
    try {
      const cleaned = Object.fromEntries(Object.entries(answers).filter(([, v]) =>
        v !== null && (!Array.isArray(v) || v.length > 0)));
      await api.createSave({
        name: newSaveName.trim(),
        story_id: newStoryId,
        start: newStart || undefined,
        player: newPlayer || undefined,
        control: newControl || undefined,
        answers: cleaned,
        switch_to: true,
      });
      setNewOpen(false);
      const createdName = newSaveName.trim();
      setNewSaveName('');
      onNotify(`已新建并切换到存档 ${createdName}`, 'ok');
      setSelection({ name: createdName, list: true });
      onChanged();
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const handleAction = async (fn: () => Promise<any>, okMsg: string) => {
    try {
      await fn();
      onNotify(okMsg, 'ok');
      setSelection({ name: selectedName ?? undefined, list: true });
      onChanged();
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const handleDiff = async () => {
    if (!selectedName) return;
    try {
      const res = await api.diffSaveNodes(selectedName, diffLeft, diffRight);
      setDiffLines(res.diffs);
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const currentSummary = saves.find((s) => s.name === selectedName);
  const snap = nodeDetail?.snapshot;

  return (
    <div className="workspace saves-workspace">
      <aside className="sidebar">
        <div className="sidebar-header">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <strong>存档与故事线</strong>
            <button type="button" className="btn btn-sm btn-primary" onClick={openNewSaveModal}>
              <Plus size={13} /> 开新档
            </button>
          </div>
          <div className="muted" style={{ fontSize: 12 }}>
            当前档：{activeSlot || '未设置'}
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
          {saves.length === 0 && <div className="muted" style={{ padding: 12 }}>暂无存档</div>}
        </div>
      </aside>

      <main className="main-pane">
        {!selectedName ? (
          <div className="empty-state">请从左侧选择一个存档或点击「开新档」</div>
        ) : currentSummary?.error ? (
          <div className="page-container">
            <div className="alert alert-error">读取存档失败：{currentSummary.error}</div>
          </div>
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
                <button type="button" className="btn btn-sm" onClick={() => setSelection({ name: detail.name, list: false })}>
                  <RefreshCw size={13} /> 刷新
                </button>
                <button type="button" className="btn btn-sm" onClick={() => setForkOpen(true)}>
                  <GitBranch size={13} /> 从 #{selectedNodeId} 开分支
                </button>
                <button type="button" className="btn btn-sm" onClick={() => setTagOpen(true)}>
                  <Tag size={13} /> 给 #{selectedNodeId} 打标签
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => handleAction(() => api.undoSave(detail.name), '已撤销当前分支最后一步')}
                >
                  <Undo2 size={13} /> 撤销上一步
                </button>
                <button type="button" className="btn btn-sm" onClick={() => setCopyOpen(true)}>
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
                <span className="muted" style={{ fontSize: 12 }}>点击分支名可直接 checkout 切换</span>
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
              <div className="card-title">
                <span>故事线分支树 ({detail.nodes.length} 节点)</span>
                <span className="muted" style={{ fontSize: 12 }}>点击节点查看该步完整快照</span>
              </div>
              <div className="dag-wrap">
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
                        transform={`translate(${x}, ${y})`}
                        style={{ cursor: 'pointer' }}
                        onClick={() => selectNode(node.id)}
                      >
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
                      </g>
                    );
                  })}
                </svg>
              </div>
            </div>

            {(nodeDetail || inspectTab === 'types') && (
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

                {inspectTab === 'types' && (
                  <TypeBrowser
                    key={detail.name}
                    reflection={nodeDetail?.types}
                    nodes={detail.nodes}
                    head={detail.head_node}
                    pinned={pinned?.id}
                    onSelectNode={(id) => id === undefined ? setPinned(null) : selectNode(id)}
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
                      <span>左节点：</span>
                      <select className="select" style={{ width: 160 }} value={diffLeft} onChange={(e) => setDiffLeft(Number(e.target.value))}>
                        {detail.nodes.map((n) => (
                          <option key={n.id} value={n.id}>#{n.id} (步 {n.step})</option>
                        ))}
                      </select>
                      <span>右节点：</span>
                      <select className="select" style={{ width: 160 }} value={diffRight} onChange={(e) => setDiffRight(Number(e.target.value))}>
                        {detail.nodes.map((n) => (
                          <option key={n.id} value={n.id}>#{n.id} (步 {n.step})</option>
                        ))}
                      </select>
                      <button type="button" className="btn btn-primary" onClick={handleDiff}>
                        <GitCompare size={14} /> 对比状态差异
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
        <Modal title="新建存档与创角" onClose={() => setNewOpen(false)} large>
          <div className="grid-2">
            <div className="field">
              <label>新存档名称</label>
              <input className="input" placeholder="如 雾松初夜" value={newSaveName} onChange={(e) => setNewSaveName(e.target.value)} />
            </div>
            <div className="field">
              <label>选择故事</label>
              <select
                className="select"
                value={newStoryId}
                onChange={(e) => {
                  const sid = e.target.value;
                  setNewStoryId(sid);
                  setNewPlayer('');
                  setNewControl('');
                  const st = stories.find((x) => x.id === sid);
                  const defStart = st?.default_start || '';
                  setNewStart(defStart);
                  loadCreationForm(sid, defStart);
                }}
              >
                {stories.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name} ({s.id}){s.validation.valid ? '' : ' [配置有误]'}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label>开局起点</label>
              <select
                className="select"
                value={newStart}
                onChange={(e) => {
                  setNewStart(e.target.value);
                  loadCreationForm(newStoryId, e.target.value, newPlayer);
                }}
              >
                {Object.keys(stories.find((x) => x.id === newStoryId)?.data?.starts || {}).map((st) => (
                  <option key={st} value={st}>{st}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label>创角预设</label>
              <select
                className="select"
                value={newPlayer}
                onChange={(e) => {
                  setNewPlayer(e.target.value);
                  loadCreationForm(newStoryId, newStart, e.target.value);
                }}
              >
                <option value="">（默认模板）</option>
                {(formSpec?.templates || []).map((tpl: string) => (
                  <option key={tpl} value={tpl}>{tpl}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label>初始控制对象</label>
              <select className="select" value={newControl} onChange={(e) => setNewControl(e.target.value)}>
                <option value="">（故事默认）</option>
                {Object.keys(stories.find((s) => s.id === newStoryId)?.data?.cast || {}).map((id) => (
                  <option key={id} value={id}>{id}</option>
                ))}
              </select>
            </div>
          </div>

          {formError ? (
            <div className="alert alert-error">无法加载创角问卷：{formError}</div>
          ) : !formSpec ? (
            <div className="muted">正在加载问卷…</div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <strong>创角问答（可选项留空即跳过）</strong>
              {formSpec.questions.map((q) => (
                <div key={q.id} className="field">
                  <label>
                    <span>{q.question}</span>
                    <span className="muted" style={{ fontSize: 11 }}>{q.detail}</span>
                  </label>
                  <CreationInput control={formSpec.controls[q.id]} choices={q.options} value={answers[q.id]}
                    onChange={(value) => setAnswers((prev) => ({ ...prev, [q.id]: value }))} />
                </div>
              ))}
            </div>
          )}

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button type="button" className="btn" onClick={() => setNewOpen(false)}>取消</button>
            <button type="button" className="btn btn-primary" disabled={!formSpec} onClick={handleCreateSave}>
              创建并切换存档
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}
