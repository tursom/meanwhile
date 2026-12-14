import { useEffect, useMemo, useState } from 'react';
import yaml from 'js-yaml';
import { AlertCircle, CheckCircle2, FileCode2, Play, Plus, Save, ShieldCheck, Trash2 } from 'lucide-react';
import { api } from '../api';
import type { AuthoringForms, LoreEntry, PassageDef, SceneDef, ValidationStatus, WorldItem } from '../types';
import { JsonObjectEditor, KeyValueEditor, Modal, TagChipInput, ValidationBanner } from './FormPrimitives';

type WorldTab = 'world' | 'lorebook' | 'scenes';

export function WorldsPage({
  forms,
  onNotify,
  onChanged,
}: {
  forms: AuthoringForms;
  onNotify: (msg: string, type?: 'ok' | 'error') => void;
  onChanged: () => void;
}) {
  const [worlds, setWorlds] = useState<WorldItem[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [tab, setTab] = useState<WorldTab>('world');
  const [mode, setMode] = useState<'form' | 'raw'>('form');

  const [worldData, setWorldData] = useState<Record<string, any>>({ name: '', currency: null, overrides: {} });
  const [worldRaw, setWorldRaw] = useState('');
  const [worldVal, setWorldVal] = useState<ValidationStatus | null>(null);

  const [loreData, setLoreData] = useState<{ entries: Record<string, LoreEntry> }>({ entries: {} });
  const [loreRaw, setLoreRaw] = useState('');
  const [loreVal, setLoreVal] = useState<ValidationStatus | null>(null);

  const [scenesData, setScenesData] = useState<{
    scenes: Record<string, SceneDef>;
    passages: Record<string, PassageDef>;
  }>({ scenes: {}, passages: {} });
  const [scenesRaw, setScenesRaw] = useState('');
  const [scenesVal, setScenesVal] = useState<ValidationStatus | null>(null);

  const [saving, setSaving] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [newWorldId, setNewWorldId] = useState('');
  const [newWorldName, setNewWorldName] = useState('');
  const [newWorldCurrency, setNewWorldCurrency] = useState('金币');

  const [newOverrideCard, setNewOverrideCard] = useState('');
  const [simQuery, setSimQuery] = useState('');
  const [simMatches, setSimMatches] = useState<any[] | null>(null);

  const [newSceneId, setNewSceneId] = useState('');
  const [newPassageId, setNewPassageId] = useState('');

  const load = async (preferId?: string) => {
    try {
      const res = await api.listWorlds();
      setWorlds(res.items);
      const target = res.items.find((w) => w.id === (preferId || selectedId)) || res.items[0] || null;
      if (target) selectWorld(target);
      else setSelectedId(null);
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const selectWorld = (w: WorldItem) => {
    setSelectedId(w.id);
    setWorldData(w.world.data ? structuredClone(w.world.data) : { name: '', currency: null, overrides: {} });
    setWorldRaw(w.world.raw);
    setWorldVal(w.world.validation);

    setLoreData(w.lorebook.data ? structuredClone(w.lorebook.data) : { entries: {} });
    setLoreRaw(w.lorebook.raw);
    setLoreVal(w.lorebook.validation);

    const sd = structuredClone(w.scenes.data || {});
    setScenesData({
      ...sd,
      scenes: sd.scenes ?? {},
      passages: sd.passages ?? {},
    });
    setScenesRaw(w.scenes.raw);
    setScenesVal(w.scenes.validation);
    setSimMatches(null);
  };

  useEffect(() => {
    load();
  }, []);

  const currentVal = tab === 'world' ? worldVal : tab === 'lorebook' ? loreVal : scenesVal;
  const currentRaw = tab === 'world' ? worldRaw : tab === 'lorebook' ? loreRaw : scenesRaw;

  const setCurrentRaw = (txt: string) => {
    if (tab === 'world') setWorldRaw(txt);
    else if (tab === 'lorebook') setLoreRaw(txt);
    else setScenesRaw(txt);
  };

  const setCurrentVal = (v: ValidationStatus) => {
    if (tab === 'world') setWorldVal(v);
    else if (tab === 'lorebook') setLoreVal(v);
    else setScenesVal(v);
  };

  const switchMode = (nextMode: 'form' | 'raw') => {
    if (nextMode === mode) return;
    if (nextMode === 'raw') {
      if (tab === 'world') setWorldRaw(yaml.dump(worldData, { lineWidth: 120, noRefs: true }));
      else if (tab === 'lorebook') setLoreRaw(JSON.stringify(loreData, null, 2) + '\n');
      else setScenesRaw(yaml.dump(scenesData, { lineWidth: 120, noRefs: true }));
      setMode('raw');
    } else {
      try {
        if (tab === 'world') {
          const parsed = yaml.load(worldRaw);
          if (!parsed || typeof parsed !== 'object') throw new Error('world.yaml 必须是对象');
          setWorldData(parsed as Record<string, any>);
        } else if (tab === 'lorebook') {
          const parsed = JSON.parse(loreRaw);
          if (!parsed || typeof parsed !== 'object' || !parsed.entries) throw new Error('lorebook.json 必须包含 entries');
          setLoreData(parsed);
        } else {
          const parsed: any = yaml.load(scenesRaw) || {};
          setScenesData({ ...parsed, scenes: parsed.scenes ?? {}, passages: parsed.passages ?? {} });
        }
        setMode('form');
      } catch (ex: any) {
        onNotify(`无法切换至可视化表单：${ex.message}`, 'error');
      }
    }
  };

  const payloadForTab = () => {
    if (mode === 'raw') return { raw: currentRaw };
    if (tab === 'world') return { data: worldData };
    if (tab === 'lorebook') return { data: loreData };
    return { data: scenesData };
  };

  const handleValidate = async () => {
    if (!selectedId) return;
    try {
      const res = await api.validateWorldFile(selectedId, tab, payloadForTab());
      setCurrentVal({ valid: res.valid, errors: res.errors });
      onNotify(res.valid ? '校验通过' : `发现 ${res.errors.length} 项错误`, res.valid ? 'ok' : 'error');
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const handleSave = async () => {
    if (!selectedId) return;
    setSaving(true);
    try {
      await api.saveWorldFile(selectedId, tab, payloadForTab());
      setCurrentVal({ valid: true, errors: [] });
      onNotify(`已保存 ${selectedId} 的 ${tab}`, 'ok');
      await load(selectedId);
      onChanged();
    } catch (ex: any) {
      setCurrentVal({ valid: false, errors: [ex.message] });
      onNotify(ex.message, 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleCreateWorld = async () => {
    try {
      await api.createWorld(newWorldId.trim(), newWorldName.trim(), newWorldCurrency.trim() || null);
      setCreateOpen(false);
      const id = newWorldId.trim();
      setNewWorldId('');
      setNewWorldName('');
      onNotify(`已创建世界 ${id}`, 'ok');
      await load(id);
      onChanged();
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const handleDeleteWorld = async () => {
    if (!selectedId) return;
    if (!window.confirm(`确定删除世界 ${selectedId} 及其下全部配置吗？`)) return;
    try {
      await api.deleteWorld(selectedId);
      onNotify(`已删除世界 ${selectedId}`, 'ok');
      setSelectedId(null);
      await load();
      onChanged();
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const handleSimulateLore = async () => {
    if (!selectedId) return;
    try {
      const res = await api.simulateLorebook(selectedId, simQuery);
      setSimMatches(res.matches);
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const sortedLoreEntries = useMemo(() => {
    return Object.entries(loreData.entries || {}).sort((a, b) => (b[1]?.order || 0) - (a[1]?.order || 0));
  }, [loreData]);

  // Simple circular layout for SVG scene topology preview
  const sceneGraph = useMemo(() => {
    const keys = Object.keys(scenesData.scenes || {});
    const w = 720;
    const h = 280;
    const cx = w / 2;
    const cy = h / 2;
    const r = Math.min(w, h) * 0.34;
    const coords: Record<string, { x: number; y: number }> = {};
    keys.forEach((k, idx) => {
      const angle = (2 * Math.PI * idx) / Math.max(keys.length, 1) - Math.PI / 2;
      coords[k] = {
        x: keys.length === 1 ? cx : cx + r * Math.cos(angle),
        y: keys.length === 1 ? cy : cy + r * Math.sin(angle),
      };
    });
    return { keys, coords, w, h };
  }, [scenesData.scenes]);

  return (
    <div className="workspace">
      <aside className="sidebar">
        <div className="sidebar-header">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <strong>世界与世界书</strong>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => setCreateOpen(true)}>
              <Plus size={13} /> 新建
            </button>
          </div>
        </div>
        <div className="sidebar-list">
          {worlds.map((w) => {
            const ok = w.world.validation.valid && w.lorebook.validation.valid && w.scenes.validation.valid;
            return (
              <button
                key={w.id}
                type="button"
                className={`list-item ${w.id === selectedId ? 'active' : ''}`}
                onClick={() => selectWorld(w)}
              >
                <div className="list-item-row">
                  <span className="list-item-title">{w.name}</span>
                  {ok ? <CheckCircle2 size={14} color="var(--ok)" /> : <AlertCircle size={14} color="var(--danger)" />}
                </div>
                <div className="list-item-sub">
                  <span className="mono">{w.id}</span>
                  {w.currency && <span className="badge badge-muted">{w.currency}</span>}
                </div>
              </button>
            );
          })}
        </div>
      </aside>

      <main className="main-pane">
        {!selectedId ? (
          <div className="empty-state">请从左侧选择或新建一个世界</div>
        ) : (
          <div className="page-container">
            <div className="toolbar">
              <div className="toolbar-left">
                <h2 style={{ margin: 0, fontSize: 18 }}>{worldData.name || selectedId}</h2>
                <span className="badge badge-muted mono">worlds/{selectedId}/</span>
                <div className="mode-switch">
                  <button type="button" className={mode === 'form' ? 'active' : ''} onClick={() => switchMode('form')}>
                    可视化表单
                  </button>
                  <button type="button" className={mode === 'raw' ? 'active' : ''} onClick={() => switchMode('raw')}>
                    <FileCode2 size={12} style={{ verticalAlign: '-1px', marginRight: 4 }} />
                    原始文本
                  </button>
                </div>
              </div>
              <div className="toolbar-right">
                <button type="button" className="btn" onClick={handleValidate}>
                  <ShieldCheck size={14} /> 校验当前文件
                </button>
                <button type="button" className="btn btn-primary" disabled={saving} onClick={handleSave}>
                  <Save size={14} /> {saving ? '保存中…' : '保存当前文件'}
                </button>
                <button type="button" className="btn btn-danger" onClick={handleDeleteWorld}>
                  <Trash2 size={14} /> 删除世界
                </button>
              </div>
            </div>

            <div className="sub-tabs">
              <button
                type="button"
                className={`sub-tab ${tab === 'world' ? 'active' : ''}`}
                onClick={() => { setMode('form'); setTab('world'); }}
              >
                世界配置 (world.yaml) {!worldVal?.valid && '⚠️'}
              </button>
              <button
                type="button"
                className={`sub-tab ${tab === 'lorebook' ? 'active' : ''}`}
                onClick={() => { setMode('form'); setTab('lorebook'); }}
              >
                世界书 (lorebook.json · {Object.keys(loreData.entries || {}).length}) {!loreVal?.valid && '⚠️'}
              </button>
              <button
                type="button"
                className={`sub-tab ${tab === 'scenes' ? 'active' : ''}`}
                onClick={() => { setMode('form'); setTab('scenes'); }}
              >
                场景与通道 (scenes.yaml · {Object.keys(scenesData.scenes || {}).length}) {!scenesVal?.valid && '⚠️'}
              </button>
            </div>

            <ValidationBanner status={currentVal} />

            {mode === 'raw' ? (
              <div className="field">
                <label>
                  <span>{tab === 'lorebook' ? 'lorebook.json' : `${tab}.yaml`} 原始内容</span>
                </label>
                <textarea
                  className="code-editor"
                  value={currentRaw}
                  onChange={(e) => setCurrentRaw(e.target.value)}
                  spellCheck={false}
                />
              </div>
            ) : tab === 'world' ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div className="card grid-2">
                  <div className="field">
                    <label>世界名称 (name)</label>
                    <input
                      className="input"
                      value={worldData.name || ''}
                      onChange={(e) => setWorldData({ ...worldData, name: e.target.value })}
                    />
                  </div>
                  <div className="field">
                    <label>货币名称 (currency，可选)</label>
                    <input
                      className="input"
                      value={worldData.currency || ''}
                      onChange={(e) => setWorldData({ ...worldData, currency: e.target.value || null })}
                    />
                  </div>
                  <div className="field">
                    <label>默认原型 (default_archetype)</label>
                    <input className="input mono" value={worldData.default_archetype ?? ''}
                      onChange={(e) => setWorldData({ ...worldData, default_archetype: e.target.value || null })} />
                  </div>
                </div>
                <JsonObjectEditor label="世界原型 (archetypes)" value={worldData.archetypes ?? {}}
                  onChange={(archetypes) => setWorldData({ ...worldData, archetypes })} />

                <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                  <div className="card-title">
                    <span>人物覆盖设定 (overrides)</span>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <input
                        className="input mono"
                        style={{ width: 160 }}
                        placeholder="人物卡 ID (如 anna)"
                        value={newOverrideCard}
                        onChange={(e) => setNewOverrideCard(e.target.value)}
                      />
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => {
                          const cid = newOverrideCard.trim();
                          if (!cid) return;
                          setWorldData({
                            ...worldData,
                            overrides: { ...(worldData.overrides || {}), [cid]: {} },
                          });
                          setNewOverrideCard('');
                        }}
                      >
                        <Plus size={12} /> 添加覆盖
                      </button>
                    </div>
                  </div>
                  <p className="muted" style={{ margin: 0, fontSize: 12 }}>
                    对象逐层合并，列表和语言表整体替换；禁止覆盖 id、controller 和 schema_version。
                  </p>
                  {Object.entries(worldData.overrides || {}).map(([cid, ov]) => (
                    <div key={cid} className="card" style={{ background: 'var(--bg-elev)', display: 'flex', flexDirection: 'column', gap: 8 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <strong className="mono">{cid}</strong>
                        <button
                          type="button"
                          className="btn btn-sm btn-danger"
                          onClick={() => {
                            const next = { ...(worldData.overrides || {}) };
                            delete next[cid];
                            setWorldData({ ...worldData, overrides: next });
                          }}
                        >
                          <Trash2 size={12} /> 移除覆盖
                        </button>
                      </div>
                      <JsonObjectEditor
                        label={`overrides.${cid}`}
                        value={ov}
                        onChange={(nextVal) =>
                          setWorldData({
                            ...worldData,
                            overrides: { ...(worldData.overrides || {}), [cid]: nextVal },
                          })
                        }
                        minHeight={150}
                      />
                    </div>
                  ))}
                </div>
              </div>
            ) : tab === 'lorebook' ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                  <div className="card-title">
                    <span>关键词激活模拟器（对应 engine context 命中逻辑）</span>
                  </div>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <input
                      className="input"
                      placeholder="输入模拟场景与对话关键词，例如：林间药铺 买药 药方"
                      value={simQuery}
                      onChange={(e) => setSimQuery(e.target.value)}
                    />
                    <button type="button" className="btn btn-primary" onClick={handleSimulateLore}>
                      <Play size={13} /> 模拟触发
                    </button>
                  </div>
                  {simMatches && (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                      <div className="muted" style={{ fontSize: 12 }}>
                        命中 {simMatches.length} 条（基于已保存的 lorebook.json）：
                      </div>
                      {simMatches.map((m, i) => (
                        <div key={i} className="alert alert-ok">
                          <div>
                            <strong>【{m.comment}】</strong>{' '}
                            <span className="badge badge-info">order {m.order}</span>{' '}
                            <span className="badge badge-muted">
                              {m.reason === 'constant' ? '常驻' : `关键词：${m.matched_keys.join(', ')}`}
                            </span>
                          </div>
                          <div style={{ fontSize: 12 }}>{m.content}</div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <strong>条目列表（按 order 降序）</strong>
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    onClick={() => {
                      const existingNums = Object.keys(loreData.entries || {}).map((k) => Number(k)).filter((n) => !Number.isNaN(n));
                      const nextKey = String(existingNums.length ? Math.max(...existingNums) + 1 : 0);
                      setLoreData({
                        entries: {
                          ...(loreData.entries || {}),
                          [nextKey]: { order: 100, key: [], constant: false, disable: false, comment: '新条目', content: '' },
                        },
                      });
                    }}
                  >
                    <Plus size={13} /> 新增条目
                  </button>
                </div>

                {sortedLoreEntries.map(([eid, entry]) => (
                  <div key={eid} className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <span className="badge badge-muted mono">#{eid}</span>
                        <strong>{entry.comment || '未命名条目'}</strong>
                        {entry.constant && <span className="badge badge-accent">常驻</span>}
                        {entry.disable && <span className="badge badge-danger">已禁用</span>}
                      </div>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger"
                        onClick={() => {
                          const next = { ...(loreData.entries || {}) };
                          delete next[eid];
                          setLoreData({ entries: next });
                        }}
                      >
                        <Trash2 size={12} /> 删除
                      </button>
                    </div>
                    <div className="grid-3">
                      <div className="field">
                        <label>条目标题 (comment)</label>
                        <input
                          className="input"
                          value={entry.comment}
                          onChange={(e) =>
                            setLoreData({
                              entries: { ...loreData.entries, [eid]: { ...entry, comment: e.target.value } },
                            })
                          }
                        />
                      </div>
                      <div className="field">
                        <label>优先级权重 (order)</label>
                        <input
                          className="input"
                          type="number"
                          value={entry.order}
                          onChange={(e) =>
                            setLoreData({
                              entries: { ...loreData.entries, [eid]: { ...entry, order: Number(e.target.value || 0) } },
                            })
                          }
                        />
                      </div>
                      <div className="field">
                        <label>开关</label>
                        <div style={{ display: 'flex', gap: 16, paddingTop: 6 }}>
                          <label style={{ display: 'flex', gap: 6, alignItems: 'center', color: 'var(--text)' }}>
                            <input
                              type="checkbox"
                              checked={entry.constant}
                              onChange={(e) =>
                                setLoreData({
                                  entries: { ...loreData.entries, [eid]: { ...entry, constant: e.target.checked } },
                                })
                              }
                            />
                            常驻激活 (constant)
                          </label>
                          <label style={{ display: 'flex', gap: 6, alignItems: 'center', color: 'var(--text)' }}>
                            <input
                              type="checkbox"
                              checked={entry.disable}
                              onChange={(e) =>
                                setLoreData({
                                  entries: { ...loreData.entries, [eid]: { ...entry, disable: e.target.checked } },
                                })
                              }
                            />
                            禁用 (disable)
                          </label>
                        </div>
                      </div>
                    </div>
                    <TagChipInput
                      label="触发关键词 (key)"
                      values={entry.key || []}
                      onChange={(nextKeys) =>
                        setLoreData({
                          entries: { ...loreData.entries, [eid]: { ...entry, key: nextKeys } },
                        })
                      }
                    />
                    <div className="field">
                      <label>条目正文 (content)</label>
                      <textarea
                        className="textarea"
                        value={entry.content}
                        onChange={(e) =>
                          setLoreData({
                            entries: { ...loreData.entries, [eid]: { ...entry, content: e.target.value } },
                          })
                        }
                      />
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div className="card">
                  <div className="card-title">
                    <span>场景拓扑预览</span>
                    <span className="muted" style={{ fontSize: 12 }}>
                      绿=open / 黄=closed / 红=locked
                    </span>
                  </div>
                  {sceneGraph.keys.length === 0 ? (
                    <div className="muted">暂无场景节点</div>
                  ) : (
                    <div className="dag-wrap">
                      <svg width={sceneGraph.w} height={sceneGraph.h} style={{ display: 'block', margin: '0 auto' }}>
                        {Object.entries(scenesData.passages || {}).map(([pid, edge]) => {
                          const pa = sceneGraph.coords[edge.a];
                          const pb = sceneGraph.coords[edge.b];
                          if (!pa || !pb) return null;
                          const color =
                            edge.door === 'open' ? '#52c48c' : edge.door === 'closed' ? '#e5a94c' : '#e56b6f';
                          const mx = (pa.x + pb.x) / 2;
                          const my = (pa.y + pb.y) / 2;
                          return (
                            <g key={pid}>
                              <line
                                x1={pa.x}
                                y1={pa.y}
                                x2={pb.x}
                                y2={pb.y}
                                stroke={color}
                                strokeWidth={2}
                                strokeDasharray={edge.door === 'locked' ? '5 4' : undefined}
                              />
                              <text x={mx} y={my - 5} fill="#9aa3b2" fontSize={11} textAnchor="middle">
                                {pid} ({edge.door})
                              </text>
                            </g>
                          );
                        })}
                        {sceneGraph.keys.map((sid) => {
                          const pos = sceneGraph.coords[sid];
                          const room = scenesData.scenes[sid];
                          return (
                            <g key={sid} transform={`translate(${pos.x}, ${pos.y})`}>
                              <rect
                                x={-64}
                                y={-22}
                                width={128}
                                height={44}
                                rx={8}
                                fill="#1c2029"
                                stroke="#d4a36a"
                                strokeWidth={1.5}
                              />
                              <text x={0} y={-3} fill="#e7eaf0" fontSize={12} fontWeight={600} textAnchor="middle">
                                {room?.name || sid}
                              </text>
                              <text x={0} y={13} fill="#9aa3b2" fontSize={10} textAnchor="middle">
                                {sid}{room?.parent ? ` ⊂ ${room.parent}` : ''}
                              </text>
                            </g>
                          );
                        })}
                      </svg>
                    </div>
                  )}
                </div>

                <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                  <div className="card-title">
                    <span>场景房间 (scenes)</span>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <input
                        className="input mono"
                        style={{ width: 150 }}
                        placeholder="新场景 ID"
                        value={newSceneId}
                        onChange={(e) => setNewSceneId(e.target.value)}
                      />
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => {
                          const k = newSceneId.trim();
                          if (!k) return;
                          setScenesData({
                            ...scenesData,
                            scenes: { ...scenesData.scenes, [k]: { name: k } },
                          });
                          setNewSceneId('');
                        }}
                      >
                        <Plus size={12} /> 添加场景
                      </button>
                    </div>
                  </div>
                  {Object.entries(scenesData.scenes || {}).map(([sid, room]) => (
                    <div key={sid} className="card" style={{ background: 'var(--bg-elev)', display: 'flex', flexDirection: 'column', gap: 10 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <strong className="mono">{sid}</strong>
                        <button
                          type="button"
                          className="btn btn-sm btn-danger"
                          onClick={() => {
                            const next = { ...scenesData.scenes };
                            delete next[sid];
                            setScenesData({ ...scenesData, scenes: next });
                          }}
                        >
                          <Trash2 size={12} /> 删除
                        </button>
                      </div>
                      <div className="grid-3">
                        <div className="field">
                          <label>场景名称 (name)</label>
                          <input
                            className="input"
                            value={room.name || ''}
                            onChange={(e) =>
                              setScenesData({
                                ...scenesData,
                                scenes: { ...scenesData.scenes, [sid]: { ...room, name: e.target.value } },
                              })
                            }
                          />
                        </div>
                        <div className="field">
                          <label>父级场景 (parent)</label>
                          <select
                            className="select"
                            value={room.parent || ''}
                            onChange={(e) =>
                              setScenesData({
                                ...scenesData,
                                scenes: {
                                  ...scenesData.scenes,
                                  [sid]: { ...room, parent: e.target.value || null },
                                },
                              })
                            }
                          >
                            <option value="">（无父场景）</option>
                            {Object.keys(scenesData.scenes)
                              .filter((k) => k !== sid)
                              .map((k) => (
                                <option key={k} value={k}>
                                  {k} ({scenesData.scenes[k].name})
                                </option>
                              ))}
                          </select>
                        </div>
                        <div className="field">
                          <label>私密性 (environment.privacy)</label>
                          <select
                            className="select"
                            value={room.environment?.privacy || ''}
                            onChange={(e) =>
                              setScenesData({
                                ...scenesData,
                                scenes: {
                                  ...scenesData.scenes,
                                  [sid]: {
                                    ...room,
                                    environment: {
                                      ...(room.environment || {}),
                                      privacy: e.target.value || null,
                                    },
                                  },
                                },
                              })
                            }
                          >
                            <option value="">未指定</option>
                            {forms.privacy.map((v) => <option key={v} value={v}>{v}</option>)}
                          </select>
                        </div>
                      </div>
                      <div className="grid-2">
                        <KeyValueEditor
                          label="设施 (facilities)"
                          value={room.facilities || {}}
                          keyPlaceholder="设施 ID"
                          valPlaceholder="设施描述"
                          onChange={(next) =>
                            setScenesData({
                              ...scenesData,
                              scenes: {
                                ...scenesData.scenes,
                                [sid]: { ...room, facilities: Object.keys(next).length ? next : null },
                              },
                            })
                          }
                        />
                        <KeyValueEditor
                          label="菜单/商品价目 (menu)"
                          value={room.menu || {}}
                          keyPlaceholder="商品名"
                          valPlaceholder="价格"
                          numeric
                          onChange={(next) =>
                            setScenesData({
                              ...scenesData,
                              scenes: {
                                ...scenesData.scenes,
                                [sid]: { ...room, menu: Object.keys(next).length ? next : null },
                              },
                            })
                          }
                        />
                      </div>
                    </div>
                  ))}
                </div>

                <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                  <div className="card-title">
                    <span>连通通道 (passages)</span>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <input
                        className="input mono"
                        style={{ width: 150 }}
                        placeholder="新通道 ID"
                        value={newPassageId}
                        onChange={(e) => setNewPassageId(e.target.value)}
                      />
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => {
                          const k = newPassageId.trim();
                          const roomIds = Object.keys(scenesData.scenes);
                          if (!k || roomIds.length < 2) {
                            onNotify('请先填通道 ID 并确保至少存在 2 个场景', 'error');
                            return;
                          }
                          setScenesData({
                            ...scenesData,
                            passages: {
                              ...scenesData.passages,
                              [k]: { a: roomIds[0], b: roomIds[1], door: forms.doors[0] },
                            },
                          });
                          setNewPassageId('');
                        }}
                      >
                        <Plus size={12} /> 添加通道
                      </button>
                    </div>
                  </div>
                  {Object.entries(scenesData.passages || {}).map(([pid, edge]) => (
                    <div key={pid} style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                      <span className="badge badge-muted mono" style={{ minWidth: 110 }}>{pid}</span>
                      <select
                        className="select"
                        style={{ width: 170 }}
                        value={edge.a}
                        onChange={(e) =>
                          setScenesData({
                            ...scenesData,
                            passages: { ...scenesData.passages, [pid]: { ...edge, a: e.target.value } },
                          })
                        }
                      >
                        {Object.keys(scenesData.scenes).map((sid) => (
                          <option key={sid} value={sid}>{sid}</option>
                        ))}
                      </select>
                      <span className="muted">↔</span>
                      <select
                        className="select"
                        style={{ width: 170 }}
                        value={edge.b}
                        onChange={(e) =>
                          setScenesData({
                            ...scenesData,
                            passages: { ...scenesData.passages, [pid]: { ...edge, b: e.target.value } },
                          })
                        }
                      >
                        {Object.keys(scenesData.scenes).map((sid) => (
                          <option key={sid} value={sid}>{sid}</option>
                        ))}
                      </select>
                      <select
                        className="select"
                        style={{ width: 120 }}
                        value={edge.door}
                        onChange={(e) =>
                          setScenesData({
                            ...scenesData,
                            passages: { ...scenesData.passages, [pid]: { ...edge, door: e.target.value } },
                          })
                        }
                      >
                        {forms.doors.map((v) => <option key={v} value={v}>{v}</option>)}
                      </select>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger"
                        onClick={() => {
                          const next = { ...scenesData.passages };
                          delete next[pid];
                          setScenesData({ ...scenesData, passages: next });
                        }}
                      >
                        <Trash2 size={12} />
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </main>

      {createOpen && (
        <Modal title="新建世界" onClose={() => setCreateOpen(false)}>
          <div className="field">
            <label>世界 ID（目录名，如 starlight_port）</label>
            <input className="input mono" value={newWorldId} onChange={(e) => setNewWorldId(e.target.value)} />
          </div>
          <div className="field">
            <label>世界名称</label>
            <input className="input" value={newWorldName} onChange={(e) => setNewWorldName(e.target.value)} />
          </div>
          <div className="field">
            <label>货币单位（可选）</label>
            <input className="input" value={newWorldCurrency} onChange={(e) => setNewWorldCurrency(e.target.value)} />
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button type="button" className="btn" onClick={() => setCreateOpen(false)}>取消</button>
            <button type="button" className="btn btn-primary" onClick={handleCreateWorld}>创建</button>
          </div>
        </Modal>
      )}
    </div>
  );
}
