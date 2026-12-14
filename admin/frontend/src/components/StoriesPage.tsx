import { useEffect, useRef, useState } from 'react';
import yaml from 'js-yaml';
import { AlertCircle, CheckCircle2, Eye, FileCode2, Plus, Save, ShieldCheck, Trash2 } from 'lucide-react';
import { api } from '../api';
import type { AuthoringForms, StoryData, StoryItem, ValidationStatus, WorldItem } from '../types';
import { CreationInput } from './CreationInput';
import { JsonObjectEditor, KeyValueEditor, Modal, TagChipInput, ValidationBanner } from './FormPrimitives';

function blankStart(cast: Record<string, string>) {
  return {
    scene: null,
    day: 1,
    weekday: null,
    occasion: null,
    weather: null,
    clock: '09:00',
    items: {},
    characters: Object.fromEntries(Object.keys(cast).map((id) => [id, {}])),
    relationships: {},
    components: {},
    accounts: '',
    long_term: '',
    recent: '',
    next: '',
  };
}

function blankStory(worldId: string, solo: boolean): StoryData {
  const cast: Record<string, string> = { traveler: 'tursom' };
  if (!solo) cast.keeper = 'anna';
  return {
    name: '新故事',
    world: worldId || 'fantasy',
    initial_control: 'traveler',
    cast,
    type_packages: [],
    default_start: '开篇',
    creation: {},
    starts: {
      开篇: {
        ...blankStart(cast),
        scene: !worldId || worldId === 'fantasy' ? 'porch' : null,
        weather: '晴',
        recent: '故事刚刚开始。',
        next: '等待玩家行动。',
      },
    },
  };
}

export function StoriesPage({
  forms,
  onNotify,
  onChanged,
}: {
  forms: AuthoringForms;
  onNotify: (msg: string, type?: 'ok' | 'error') => void;
  onChanged: () => void;
}) {
  const [stories, setStories] = useState<StoryItem[]>([]);
  const [worlds, setWorlds] = useState<WorldItem[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [mode, setMode] = useState<'form' | 'raw'>('form');
  const [tab, setTab] = useState<'basic' | 'creation' | 'starts'>('basic');
  const startsEditor = useRef<HTMLDivElement>(null);

  const [formData, setFormData] = useState<StoryData | null>(null);
  const [rawText, setRawText] = useState('');
  const [validation, setValidation] = useState<ValidationStatus | null>(null);
  const [saving, setSaving] = useState(false);

  const [createOpen, setCreateOpen] = useState(false);
  const [newId, setNewId] = useState('');
  const [solo, setSolo] = useState(false);
  const [newStartName, setNewStartName] = useState('');
  const [newFieldKey, setNewFieldKey] = useState('');
  const [targets, setTargets] = useState<StoryItem['component_fields']>({});
  const [formPreview, setFormPreview] = useState<Record<string, any> | null>(null);

  const load = async (preferId?: string) => {
    try {
      const [sRes, wRes] = await Promise.all([api.listStories(), api.listWorlds()]);
      setStories(sRes.items);
      setWorlds(wRes.items);
      const found = sRes.items.find((x) => x.id === (preferId || selectedId)) || sRes.items[0] || null;
      if (found) selectStory(found);
      else setSelectedId(null);
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const selectStory = (item: StoryItem) => {
    setSelectedId(item.id);
    setTargets(item.component_fields);
    setFormData(item.data ? structuredClone(item.data) : null);
    setRawText(item.raw);
    setValidation(item.validation);
    if (!item.data) setMode('raw');
  };

  useEffect(() => {
    load();
  }, []);

  const validDraft = () => {
    const invalid = startsEditor.current?.querySelector<HTMLTextAreaElement>('textarea[aria-invalid="true"]');
    if (!invalid) return true;
    invalid.focus();
    onNotify('请先修正起点中的 JSON 格式错误', 'error');
    return false;
  };

  const switchMode = (nextMode: 'form' | 'raw') => {
    if (nextMode === mode || !validDraft()) return;
    if (nextMode === 'raw') {
      if (formData) setRawText(yaml.dump(formData, { lineWidth: 120, noRefs: true }));
      setMode('raw');
    } else {
      try {
        const parsed = yaml.load(rawText);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('故事 YAML 根节点必须是对象');
        setFormData(parsed as StoryData);
        setMode('form');
      } catch (ex: any) {
        onNotify(`无法切换至可视化表单：${ex.message}`, 'error');
      }
    }
  };

  const patch = (updater: (draft: Record<string, any>) => void) => {
    if (!formData) return;
    const copy = structuredClone(formData);
    updater(copy);
    setFormData(copy);
  };

  const handleValidate = async () => {
    if (!selectedId || !validDraft()) return;
    try {
      const payload = mode === 'raw' ? { raw: rawText } : { data: formData || {} };
      const res = await api.validateStory(selectedId, payload);
      setTargets(res.component_fields);
      setValidation({ valid: res.valid, errors: res.errors });
      onNotify(res.valid ? '故事配置校验通过' : `发现 ${res.errors.length} 项错误`, res.valid ? 'ok' : 'error');
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const handleSave = async () => {
    if (!selectedId || !validDraft()) return;
    setSaving(true);
    try {
      const payload = mode === 'raw' ? { raw: rawText } : { data: formData || {} };
      const saved = await api.saveStory(selectedId, payload);
      setValidation(saved.validation);
      onNotify(`已保存 ${selectedId}.yaml`, 'ok');
      await load(selectedId);
      onChanged();
    } catch (ex: any) {
      setValidation({ valid: false, errors: [ex.message] });
      onNotify(ex.message, 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleCreate = async () => {
    const id = newId.trim();
    if (!id) return;
    try {
      const data = blankStory(worlds[0]?.id || 'fantasy', solo);
      await api.createStory(id, { data });
      setCreateOpen(false);
      setNewId('');
      setSolo(false);
      onNotify(`已创建故事 ${id}.yaml`, 'ok');
      await load(id);
      onChanged();
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const handleDelete = async () => {
    if (!selectedId) return;
    if (!window.confirm(`确定删除故事 ${selectedId}.yaml 吗？`)) return;
    try {
      await api.deleteStory(selectedId);
      onNotify(`已删除故事 ${selectedId}`, 'ok');
      setSelectedId(null);
      await load();
      onChanged();
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const handlePreviewForm = async () => {
    if (!selectedId) return;
    try {
      const res = await api.storyForm(selectedId);
      setFormPreview(res);
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  return (
    <div className="workspace stories-workspace">
      <aside className="sidebar">
        <div className="sidebar-header">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <strong>故事线配置</strong>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => setCreateOpen(true)}>
              <Plus size={13} /> 新建
            </button>
          </div>
        </div>
        <div className="sidebar-list">
          {stories.map((s) => (
            <button
              key={s.id}
              type="button"
              className={`list-item ${s.id === selectedId ? 'active' : ''}`}
              onClick={() => selectStory(s)}
            >
              <div className="list-item-row">
                <span className="list-item-title">{s.name}</span>
                {s.validation.valid ? (
                  <CheckCircle2 size={14} color="var(--ok)" />
                ) : (
                  <AlertCircle size={14} color="var(--danger)" />
                )}
              </div>
              <div className="list-item-sub">
                <span className="mono">{s.id}.yaml</span>
                {s.world && <span className="badge badge-muted">{s.world}</span>}
              </div>
            </button>
          ))}
        </div>
      </aside>

      <main className="main-pane">
        {!selectedId ? (
          <div className="empty-state">请从左侧选择或新建一个故事配置</div>
        ) : (
          <div className="page-container">
            <div className="toolbar">
              <div className="toolbar-left">
                <h2 style={{ margin: 0, fontSize: 18 }}>{formData?.name || selectedId}</h2>
                <span className="badge badge-muted mono">stories/{selectedId}.yaml</span>
                <div className="mode-switch">
                  <button type="button" className={mode === 'form' ? 'active' : ''} onClick={() => switchMode('form')}>
                    可视化表单
                  </button>
                  <button type="button" className={mode === 'raw' ? 'active' : ''} onClick={() => switchMode('raw')}>
                    <FileCode2 size={12} style={{ verticalAlign: '-1px', marginRight: 4 }} />
                    原始 YAML
                  </button>
                </div>
              </div>
              <div className="toolbar-right">
                <button type="button" className="btn" onClick={handlePreviewForm}>
                  <Eye size={14} /> 预览创角问卷
                </button>
                <button type="button" className="btn" onClick={handleValidate}>
                  <ShieldCheck size={14} /> 校验
                </button>
                <button type="button" className="btn btn-primary" disabled={saving} onClick={handleSave}>
                  <Save size={14} /> {saving ? '保存中…' : '保存'}
                </button>
                <button type="button" className="btn btn-danger" onClick={handleDelete}>
                  <Trash2 size={14} /> 删除
                </button>
              </div>
            </div>

            <ValidationBanner status={validation} />

            {mode === 'raw' ? (
              <div className="field">
                <label>原始 YAML</label>
                <textarea
                  className="code-editor"
                  value={rawText}
                  onChange={(e) => setRawText(e.target.value)}
                  spellCheck={false}
                />
              </div>
            ) : formData ? (
              <>
                <div className="sub-tabs">
                  <button type="button" className={`sub-tab ${tab === 'basic' ? 'active' : ''}`} onClick={() => validDraft() && setTab('basic')}>
                    基础与出场表 (cast)
                  </button>
                  <button type="button" className={`sub-tab ${tab === 'creation' ? 'active' : ''}`} onClick={() => validDraft() && setTab('creation')}>
                    创角字段 ({Object.keys(formData.creation || {}).length})
                  </button>
                  <button type="button" className={`sub-tab ${tab === 'starts' ? 'active' : ''}`} onClick={() => setTab('starts')}>
                    故事起点 ({Object.keys(formData.starts || {}).length})
                  </button>
                </div>

                {tab === 'basic' && (
                  <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                    <div className="grid-3">
                      <div className="field">
                        <label>故事名称 (name)</label>
                        <input
                          className="input"
                          value={formData.name || ''}
                          onChange={(e) => patch((d) => { d.name = e.target.value; })}
                        />
                      </div>
                      <div className="field">
                        <label>所属世界 (world)</label>
                        <select
                          className="select"
                          value={formData.world || ''}
                          onChange={(e) => patch((d) => { d.world = e.target.value; })}
                        >
                          {worlds.map((w) => (
                            <option key={w.id} value={w.id}>
                              {w.id} ({w.name})
                            </option>
                          ))}
                          {!worlds.some((w) => w.id === formData.world) && formData.world && (
                            <option value={formData.world}>{formData.world}</option>
                          )}
                        </select>
                      </div>
                      <div className="field">
                        <label>默认起点 (default_start)</label>
                        <select
                          className="select"
                          value={formData.default_start || ''}
                          onChange={(e) => patch((d) => { d.default_start = e.target.value; })}
                        >
                          {Object.keys(formData.starts || {}).map((st) => (
                            <option key={st} value={st}>{st}</option>
                          ))}
                        </select>
                      </div>
                      <div className="field">
                        <label>初始控制实例 ID (initial_control)</label>
                        <input
                          className="input mono"
                          value={formData.initial_control || ''}
                          onChange={(e) => patch((d) => { d.initial_control = e.target.value; })}
                        />
                      </div>
                      <div className="field">
                        <label>默认原型 (default_archetype)</label>
                        <input className="input mono" value={formData.default_archetype ?? ''}
                          onChange={(e) => patch((d) => { d.default_archetype = e.target.value || null; })} />
                      </div>
                    </div>
                    <TagChipInput
                      key={selectedId}
                      label="类型包 (type_packages，可选)"
                      placeholder="类型包 ID"
                      values={Array.isArray(formData.type_packages) ? formData.type_packages.filter((v) => typeof v === 'string') : []}
                      onChange={(next) => patch((d) => { d.type_packages = next; })}
                    />
                    <TagChipInput
                      key={`views-${selectedId}`}
                      label="视图包 (view_packages，可选)"
                      placeholder="视图包 ID"
                      values={Array.isArray(formData.view_packages) ? formData.view_packages.filter((v) => typeof v === 'string') : []}
                      onChange={(next) => patch((d) => { d.view_packages = next; })}
                    />
                    <JsonObjectEditor
                      label="回合视图 (views)"
                      value={formData.views ?? {}}
                      minHeight={240}
                      onChange={(next) => patch((d) => { d.views = next; })}
                    />
                    <KeyValueEditor
                      label="出场实体映射 (cast: 实例ID → 卡ID)"
                      value={formData.cast || {}}
                      keyPlaceholder="实例 ID (如 keeper)"
                      valPlaceholder="人物卡/预设 ID (如 anna)"
                      onChange={(next) => patch((d) => { d.cast = next; })}
                    />
                    <JsonObjectEditor label="故事原型 (archetypes)" value={formData.archetypes ?? {}}
                      onChange={(next) => patch((d) => { d.archetypes = next; })} />
                    <KeyValueEditor label="实例原型 (cast_archetypes)" value={formData.cast_archetypes ?? {}}
                      keyPlaceholder="实例 ID" valPlaceholder="原型 ID"
                      onChange={(next) => patch((d) => { d.cast_archetypes = next; })} />
                  </div>
                )}

                {tab === 'creation' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                    <div className="card" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <span>故事级创角字段 (creation)</span>
                      <div style={{ display: 'flex', gap: 6 }}>
                        <input
                          className="input mono"
                          style={{ width: 160 }}
                          placeholder="字段键 (如 nickname)"
                          value={newFieldKey}
                          onChange={(e) => setNewFieldKey(e.target.value)}
                        />
                        <button
                          type="button"
                          className="btn btn-sm btn-primary"
                          onClick={() => {
                            const k = newFieldKey.trim();
                            if (!k) return;
                            patch((d) => {
                              d.creation = {
                                ...(d.creation || {}),
                                [k]: { field: `state.extensions.${k}`, label: k, type: forms.default_type, mode: forms.default_mode },
                              };
                            });
                            setNewFieldKey('');
                          }}
                        >
                          <Plus size={12} /> 添加字段
                        </button>
                      </div>
                    </div>
                    <datalist id="creation-targets">
                      {Object.entries(targets).map(([path, target]) => (
                        <option key={path} value={path}>{target.label} ({target.value_type})</option>
                      ))}
                    </datalist>
                    {Object.entries(formData.creation || {}).map(([fkey, fdef]: [string, any]) => {
                      const target = targets[fdef.field];
                      const control = forms.controls[fdef.type ?? target?.type ?? forms.default_type];
                      const choices: string[] = fdef.options?.length ? fdef.options : target?.options ?? [];
                      return (
                      <div key={fkey} className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <strong className="mono">{fkey}</strong>
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            onClick={() => patch((d) => { delete d.creation[fkey]; })}
                          >
                            <Trash2 size={12} /> 删除
                          </button>
                        </div>
                        <div className="grid-4">
                          <div className="field">
                            <label>写入路径 (field)</label>
                            <input
                              className="input mono"
                              value={fdef.field || ''}
                              list="creation-targets"
                              onChange={(e) => patch((d) => {
                                const field = d.creation[fkey];
                                field.field = e.target.value;
                                if (Object.hasOwn(targets, field.field)) field.type = null;
                              })}
                            />
                          </div>
                          <div className="field">
                            <label>问题标题 (label)</label>
                            <input
                              className="input"
                              value={fdef.label || ''}
                              onChange={(e) => patch((d) => { d.creation[fkey].label = e.target.value; })}
                            />
                          </div>
                          <div className="field">
                            <label>类型 (type)</label>
                            <select
                              className="select"
                              value={fdef.type ?? ''}
                              onChange={(e) => patch((d) => { d.creation[fkey].type = e.target.value || null; })}
                            >
                              {(target || !fdef.type) && <option value="">{target?.value_type ?? '自动'}</option>}
                              {Object.keys(forms.controls).map((t) => (
                                <option key={t} value={t}>{t}</option>
                              ))}
                            </select>
                          </div>
                          <div className="field">
                            <label>模式 (mode)</label>
                            <select
                              className="select"
                              value={fdef.mode || forms.default_mode}
                              onChange={(e) => patch((d) => { d.creation[fkey].mode = e.target.value; })}
                            >
                              {forms.modes.map((m) => (
                                <option key={m} value={m}>{m}</option>
                              ))}
                            </select>
                          </div>
                        </div>
                        <div className="grid-3">
                          <div className="field">
                            <label>说明 (detail)</label>
                            <input
                              className="input"
                              value={fdef.detail || ''}
                              onChange={(e) => patch((d) => { d.creation[fkey].detail = e.target.value; })}
                            />
                          </div>
                          <div className="field">
                            <label>默认值 (default)</label>
                            {control && <CreationInput control={control} value={fdef.default}
                              choices={choices.map((value) => ({ value, label: value }))}
                              onChange={(value) => patch((d) => { d.creation[fkey].default = value; })} />}
                          </div>
                          <div className="field">
                            <label>数值范围 (min / max)</label>
                            <div style={{ display: 'flex', gap: 6 }}>
                              <input
                                className="input"
                                type="number"
                                placeholder={String(target?.min ?? 'min')}
                                value={fdef.min ?? ''}
                                onChange={(e) => patch((d) => { d.creation[fkey].min = e.target.value === '' ? null : Number(e.target.value); })}
                              />
                              <input
                                className="input"
                                type="number"
                                placeholder={String(target?.max ?? 'max')}
                                value={fdef.max ?? ''}
                                onChange={(e) => patch((d) => { d.creation[fkey].max = e.target.value === '' ? null : Number(e.target.value); })}
                              />
                            </div>
                          </div>
                        </div>
                        {control?.options && (
                          <TagChipInput
                            label="选项列表 (options)"
                            values={fdef.options || []}
                            onChange={(next) => patch((d) => { d.creation[fkey].options = next; })}
                          />
                        )}
                      </div>
                      );
                    })}
                  </div>
                )}

                {tab === 'starts' && (
                  <div ref={startsEditor} key={selectedId} style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                    <div className="card" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <span>故事起点 (starts)</span>
                      <div style={{ display: 'flex', gap: 6 }}>
                        <input
                          className="input"
                          style={{ width: 160 }}
                          placeholder="起点名称 (如 初遇)"
                          value={newStartName}
                          onChange={(e) => setNewStartName(e.target.value)}
                        />
                        <button
                          type="button"
                          className="btn btn-sm btn-primary"
                          onClick={() => {
                            const k = newStartName.trim();
                            if (!k) return;
                            patch((d) => {
                              d.starts = {
                                ...(d.starts || {}),
                                [k]: blankStart(d.cast || {}),
                              };
                            });
                            setNewStartName('');
                          }}
                        >
                          <Plus size={12} /> 添加起点
                        </button>
                      </div>
                    </div>

                    {Object.entries(formData.starts || {}).map(([sname, sdef]: [string, any]) => (
                      <div key={sname} className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                            <strong>{sname}</strong>
                            {formData.default_start === sname && <span className="badge badge-accent">默认起点</span>}
                          </div>
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            onClick={() => patch((d) => { delete d.starts[sname]; })}
                          >
                            <Trash2 size={12} /> 删除
                          </button>
                        </div>
                        <div className="grid-4">
                          <div className="field">
                            <label>初始场景 ID (scene，可选)</label>
                            <input
                              className="input mono"
                              value={sdef.scene || ''}
                              onChange={(e) => patch((d) => { d.starts[sname].scene = e.target.value || null; })}
                            />
                          </div>
                          <div className="field">
                            <label>初始天数 (day)</label>
                            <input
                              className="input"
                              type="number"
                              min={1}
                              value={sdef.day ?? 1}
                              onChange={(e) => patch((d) => { d.starts[sname].day = Number(e.target.value || 1); })}
                            />
                          </div>
                          <div className="field">
                            <label>天气 (weather)</label>
                            <input
                              className="input"
                              value={sdef.weather ?? ''}
                              onChange={(e) => patch((d) => { d.starts[sname].weather = e.target.value || null; })}
                            />
                          </div>
                          <div className="field">
                            <label>初始时刻 (clock)</label>
                            <input
                              className="input mono"
                              value={sdef.clock ?? ''}
                              onChange={(e) => patch((d) => { d.starts[sname].clock = e.target.value || null; })}
                            />
                          </div>
                        </div>
                        <div className="grid-2">
                          <div className="field">
                            <label>开局近期摘要 (recent)</label>
                            <textarea
                              className="textarea"
                              value={sdef.recent || ''}
                              onChange={(e) => patch((d) => { d.starts[sname].recent = e.target.value; })}
                            />
                          </div>
                          <div className="field">
                            <label>开局下一步挂钩 (next)</label>
                            <textarea
                              className="textarea"
                              value={sdef.next || ''}
                              onChange={(e) => patch((d) => { d.starts[sname].next = e.target.value; })}
                            />
                          </div>
                        </div>
                        <div className="grid-2">
                          <JsonObjectEditor
                            label="各实例初始状态 (characters)"
                            value={sdef.characters || {}}
                            onChange={(next) => patch((d) => { d.starts[sname].characters = next; })}
                          />
                          <JsonObjectEditor
                            label="初始关系 (relationships: 来源ID -> 目标ID)"
                            value={sdef.relationships || {}}
                            onChange={(next) => patch((d) => { d.starts[sname].relationships = next; })}
                          />
                        </div>
                        <JsonObjectEditor
                          label="初始组件 (components)"
                          value={sdef.components ?? {}}
                          onChange={(next) => patch((d) => { d.starts[sname].components = next; })}
                        />
                      </div>
                    ))}
                  </div>
                )}
              </>
            ) : (
              <div className="alert alert-warn">请先在「原始 YAML」模式修复语法。</div>
            )}
          </div>
        )}
      </main>

      {createOpen && (
        <Modal title="新建故事线配置" onClose={() => setCreateOpen(false)}>
          <div className="field">
            <label>故事 ID（文件名，小写字母开头）</label>
            <input className="input mono" value={newId} onChange={(e) => setNewId(e.target.value)} />
            <label>
              <input type="checkbox" checked={solo} onChange={(e) => setSolo(e.target.checked)} />
              单人开局
            </label>
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button type="button" className="btn" onClick={() => setCreateOpen(false)}>取消</button>
            <button type="button" className="btn btn-primary" onClick={handleCreate}>创建</button>
          </div>
        </Modal>
      )}

      {formPreview && (
        <Modal title={`开局创角问卷预览 (${selectedId})`} onClose={() => setFormPreview(null)} large>
          <pre className="json-pre" style={{ maxHeight: 480 }}>
            {JSON.stringify(formPreview, null, 2)}
          </pre>
        </Modal>
      )}
    </div>
  );
}
