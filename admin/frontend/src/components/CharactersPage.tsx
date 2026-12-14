import { useEffect, useMemo, useState } from 'react';
import yaml from 'js-yaml';
import { CheckCircle2, Copy, Download, FileCode2, Plus, Save, ShieldCheck, Trash2, AlertCircle } from 'lucide-react';
import { api } from '../api';
import type { CardItem, CardKind, ValidationStatus } from '../types';
import { Modal, StringListEditor, TagChipInput, ValidationBanner } from './FormPrimitives';

function blankCard(id: string): Record<string, any> {
  return {
    schema_version: 1,
    id,
    supplement: null,
    tags: [],
    identity: {
      name: id,
      full_name: null,
      aliases: [],
      pronoun: '她',
      age_years: null,
      age_approximate: false,
      sex: null,
      presentation: null,
      origin: null,
      occupation: null,
      major: null,
    },
    appearance: {
      height_cm: null,
      weight_kg: null,
      measurements: null,
      build: null,
      face: null,
      skin: null,
      hair: null,
      eyes: null,
      marks: [],
    },
    background: {
      family: [],
      education: null,
      livelihood: null,
      history: [],
    },
    personality: {
      traits: [],
      behaviors: [],
      signature_items: [],
    },
    languages: { zh: 'native' },
    speech: [],
    intimacy: {
      touch_sensitivity: null,
      sensitive_areas: null,
      anatomy: null,
      organs: null,
      physiology: null,
      preferences: { closeness: null, initiative: null, communication: null },
      personal_limits: null,
      boundaries: [],
    },
    by_origin: {},
    portrayal: {
      scenario: null,
      rules: [],
      first_message: null,
      examples: [],
      notes: null,
    },
  };
}

type SectionTab = 'identity' | 'appearance' | 'personality' | 'language' | 'intimacy' | 'memories' | 'portrayal';

const LANG_LEVELS = ['none', 'basic', 'intermediate', 'fluent', 'native'] as const;

export function CharactersPage({
  kind,
  onNotify,
  onChanged,
}: {
  kind: CardKind;
  onNotify: (msg: string, type?: 'ok' | 'error') => void;
  onChanged: () => void;
}) {
  const [items, setItems] = useState<CardItem[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [search, setSearch] = useState('');
  const [mode, setMode] = useState<'form' | 'raw'>('form');
  const [section, setSection] = useState<SectionTab>('identity');

  const [formData, setFormData] = useState<Record<string, any> | null>(null);
  const [rawText, setRawText] = useState('');
  const [validation, setValidation] = useState<ValidationStatus | null>(null);
  const [saving, setSaving] = useState(false);

  const [createOpen, setCreateOpen] = useState(false);
  const [newId, setNewId] = useState('');
  const [tavernJson, setTavernJson] = useState<string | null>(null);

  const [newOriginKey, setNewOriginKey] = useState('');
  const [newOrganKey, setNewOrganKey] = useState('');
  const [newLangKey, setNewLangKey] = useState('');

  const load = async (preferId?: string) => {
    try {
      const res = await api.listCards(kind);
      setItems(res.items);
      const targetId = preferId || selectedId;
      const found = res.items.find((x) => x.id === targetId) || res.items[0] || null;
      if (found) {
        selectItem(found);
      } else {
        setSelectedId(null);
        setFormData(null);
        setRawText('');
        setValidation(null);
      }
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const selectItem = (item: CardItem) => {
    setSelectedId(item.id);
    setFormData(item.data ? structuredClone(item.data) : null);
    setRawText(item.raw);
    setValidation(item.validation);
    if (!item.data) setMode('raw');
  };

  useEffect(() => {
    setSelectedId(null);
    load();
  }, [kind]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      (i) =>
        i.id.toLowerCase().includes(q) ||
        i.name.toLowerCase().includes(q) ||
        i.tags.some((t) => t.toLowerCase().includes(q)),
    );
  }, [items, search]);

  const switchMode = (nextMode: 'form' | 'raw') => {
    if (nextMode === mode) return;
    if (nextMode === 'raw') {
      if (formData) {
        setRawText(yaml.dump(formData, { lineWidth: 120, noRefs: true }));
      }
      setMode('raw');
    } else {
      try {
        const parsed = yaml.load(rawText);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          throw new Error('YAML 根节点必须是对象');
        }
        setFormData(parsed as Record<string, any>);
        setMode('form');
      } catch (ex: any) {
        onNotify(`无法切换到可视化表单：${ex.message}`, 'error');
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
    if (!selectedId) return;
    try {
      const payload = mode === 'raw' ? { raw: rawText } : { data: formData || {} };
      const res = await api.validateCard(kind, selectedId, payload);
      setValidation({ valid: res.valid, errors: res.errors });
      if (res.valid) onNotify('校验通过', 'ok');
      else onNotify(`发现 ${res.errors.length} 项校验问题`, 'error');
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const handleSave = async () => {
    if (!selectedId) return;
    setSaving(true);
    try {
      const payload = mode === 'raw' ? { raw: rawText } : { data: formData || {} };
      const saved = await api.saveCard(kind, selectedId, payload);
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
      const card = blankCard(id);
      await api.createCard(kind, id, { data: card });
      setCreateOpen(false);
      setNewId('');
      onNotify(`已创建 ${id}.yaml`, 'ok');
      await load(id);
      onChanged();
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const handleDelete = async () => {
    if (!selectedId) return;
    if (!window.confirm(`确定删除 ${selectedId}.yaml 吗？此操作不可撤销。`)) return;
    try {
      await api.deleteCard(kind, selectedId);
      onNotify(`已删除 ${selectedId}.yaml`, 'ok');
      setSelectedId(null);
      await load();
      onChanged();
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const handleExportTavern = async () => {
    if (!selectedId) return;
    try {
      const data = await api.exportTavern(kind, selectedId);
      setTavernJson(JSON.stringify(data, null, 2));
    } catch (ex: any) {
      onNotify(ex.message, 'error');
    }
  };

  const emptyText = (val: string) => (val === '' ? null : val);
  const numOrNull = (val: string) => (val === '' ? null : Number(val));

  const titleLabel = kind === 'preset' ? '创角预设' : '共享人物卡';

  return (
    <div className="workspace">
      <aside className="sidebar">
        <div className="sidebar-header">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <strong>{titleLabel}</strong>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => setCreateOpen(true)}>
              <Plus size={13} /> 新建
            </button>
          </div>
          <input
            className="input"
            placeholder="搜索 ID / 姓名 / 标签…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <div className="sidebar-list">
          {filtered.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`list-item ${item.id === selectedId ? 'active' : ''}`}
              onClick={() => selectItem(item)}
            >
              <div className="list-item-row">
                <span className="list-item-title">{item.name}</span>
                {item.validation.valid ? (
                  <CheckCircle2 size={14} color="var(--ok)" />
                ) : (
                  <AlertCircle size={14} color="var(--danger)" />
                )}
              </div>
              <div className="list-item-sub">
                <span className="mono">{item.id}.yaml</span>
                {item.tags.slice(0, 2).map((t) => (
                  <span key={t} className="badge badge-muted">{t}</span>
                ))}
              </div>
            </button>
          ))}
          {filtered.length === 0 && <div className="muted" style={{ padding: 12 }}>无匹配条目</div>}
        </div>
      </aside>

      <main className="main-pane">
        {!selectedId ? (
          <div className="empty-state">请从左侧选择或新建一张{titleLabel}</div>
        ) : (
          <div className="page-container">
            <div className="toolbar">
              <div className="toolbar-left">
                <h2 style={{ margin: 0, fontSize: 18 }}>
                  {formData?.identity?.name || selectedId}
                </h2>
                <span className="badge badge-muted mono">{selectedId}.yaml</span>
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
                <button type="button" className="btn" onClick={handleExportTavern}>
                  <Download size={14} /> 导出酒馆卡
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
                <label>
                  <span>原始 YAML（保存时通过 CardLoader 检查重复键并执行 Pydantic 严格校验）</span>
                  <span className="muted">id 必须保持为 {selectedId}</span>
                </label>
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
                  {[
                    ['identity', '基础身份'],
                    ['appearance', '体貌特征'],
                    ['personality', '背景与性格'],
                    ['language', '语言与说话方式'],
                    ['intimacy', '私密与边界'],
                    ['memories', '起点记忆 (by_origin)'],
                    ['portrayal', '扮演规则与样例'],
                  ].map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      className={`sub-tab ${section === key ? 'active' : ''}`}
                      onClick={() => setSection(key as SectionTab)}
                    >
                      {label}
                    </button>
                  ))}
                </div>

                {section === 'identity' && (
                  <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                    <div className="grid-3">
                      <div className="field">
                        <label>人物 ID（只读）</label>
                        <input className="input mono" value={formData.id || ''} disabled />
                      </div>
                      <div className="field">
                        <label>姓名 (name)</label>
                        <input
                          className="input"
                          value={formData.identity?.name || ''}
                          onChange={(e) => patch((d) => { d.identity.name = e.target.value; })}
                        />
                      </div>
                      <div className="field">
                        <label>全名 (full_name)</label>
                        <input
                          className="input"
                          value={formData.identity?.full_name ?? ''}
                          onChange={(e) => patch((d) => { d.identity.full_name = emptyText(e.target.value); })}
                        />
                      </div>
                      <div className="field">
                        <label>代词 (pronoun)</label>
                        <input
                          className="input"
                          value={formData.identity?.pronoun || ''}
                          onChange={(e) => patch((d) => { d.identity.pronoun = e.target.value; })}
                        />
                      </div>
                      <div className="field">
                        <label>年龄 (age_years)</label>
                        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                          <input
                            className="input"
                            type="number"
                            min={1}
                            value={formData.identity?.age_years ?? ''}
                            onChange={(e) => patch((d) => { d.identity.age_years = numOrNull(e.target.value); })}
                          />
                          <label style={{ display: 'flex', gap: 4, alignItems: 'center', whiteSpace: 'nowrap' }}>
                            <input
                              type="checkbox"
                              checked={Boolean(formData.identity?.age_approximate)}
                              onChange={(e) => patch((d) => { d.identity.age_approximate = e.target.checked; })}
                            />
                            约龄
                          </label>
                        </div>
                      </div>
                      <div className="field">
                        <label>生理性别 (sex)</label>
                        <input
                          className="input"
                          value={formData.identity?.sex ?? ''}
                          onChange={(e) => patch((d) => { d.identity.sex = emptyText(e.target.value); })}
                        />
                      </div>
                      <div className="field">
                        <label>外在形象/气质 (presentation)</label>
                        <input
                          className="input"
                          value={formData.identity?.presentation ?? ''}
                          onChange={(e) => patch((d) => { d.identity.presentation = emptyText(e.target.value); })}
                        />
                      </div>
                      <div className="field">
                        <label>出身/族裔 (origin)</label>
                        <input
                          className="input"
                          value={formData.identity?.origin ?? ''}
                          onChange={(e) => patch((d) => { d.identity.origin = emptyText(e.target.value); })}
                        />
                      </div>
                      <div className="field">
                        <label>职业 (occupation)</label>
                        <input
                          className="input"
                          value={formData.identity?.occupation ?? ''}
                          onChange={(e) => patch((d) => { d.identity.occupation = emptyText(e.target.value); })}
                        />
                      </div>
                      <div className="field">
                        <label>专业 (major)</label>
                        <input
                          className="input"
                          value={formData.identity?.major ?? ''}
                          onChange={(e) => patch((d) => { d.identity.major = emptyText(e.target.value); })}
                        />
                      </div>
                    </div>

                    <div className="grid-2">
                      <TagChipInput
                        label="别名 (aliases)"
                        values={formData.identity?.aliases || []}
                        onChange={(next) => patch((d) => { d.identity.aliases = next; })}
                      />
                      <TagChipInput
                        label="卡片标签 (tags)"
                        values={formData.tags || []}
                        onChange={(next) => patch((d) => { d.tags = next; })}
                      />
                    </div>

                    <div className="field">
                      <label>补充设定 (supplement)</label>
                      <textarea
                        className="textarea"
                        value={formData.supplement ?? ''}
                        onChange={(e) => patch((d) => { d.supplement = emptyText(e.target.value); })}
                      />
                    </div>
                  </div>
                )}

                {section === 'appearance' && (
                  <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                    <div className="grid-3">
                      <div className="field">
                        <label>身高 cm（十进制字符串，如 148）</label>
                        <input
                          className="input mono"
                          value={formData.appearance?.height_cm ?? ''}
                          onChange={(e) => patch((d) => { d.appearance.height_cm = emptyText(e.target.value); })}
                        />
                      </div>
                      <div className="field">
                        <label>体重 kg（十进制字符串，如 38）</label>
                        <input
                          className="input mono"
                          value={formData.appearance?.weight_kg ?? ''}
                          onChange={(e) => patch((d) => { d.appearance.weight_kg = emptyText(e.target.value); })}
                        />
                      </div>
                      <div className="field">
                        <label>体型 (build)</label>
                        <input
                          className="input"
                          value={formData.appearance?.build ?? ''}
                          onChange={(e) => patch((d) => { d.appearance.build = emptyText(e.target.value); })}
                        />
                      </div>
                      <div className="field">
                        <label>面容 (face)</label>
                        <input
                          className="input"
                          value={formData.appearance?.face ?? ''}
                          onChange={(e) => patch((d) => { d.appearance.face = emptyText(e.target.value); })}
                        />
                      </div>
                      <div className="field">
                        <label>肤色 (skin)</label>
                        <input
                          className="input"
                          value={formData.appearance?.skin ?? ''}
                          onChange={(e) => patch((d) => { d.appearance.skin = emptyText(e.target.value); })}
                        />
                      </div>
                      <div className="field">
                        <label>发色/发型 (hair)</label>
                        <input
                          className="input"
                          value={formData.appearance?.hair ?? ''}
                          onChange={(e) => patch((d) => { d.appearance.hair = emptyText(e.target.value); })}
                        />
                      </div>
                      <div className="field">
                        <label>眼眸 (eyes)</label>
                        <input
                          className="input"
                          value={formData.appearance?.eyes ?? ''}
                          onChange={(e) => patch((d) => { d.appearance.eyes = emptyText(e.target.value); })}
                        />
                      </div>
                    </div>

                    <div className="card" style={{ background: 'var(--bg-elev)' }}>
                      <div className="card-title">
                        <span>三围 (measurements)</span>
                        {formData.appearance?.measurements ? (
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            onClick={() => patch((d) => { d.appearance.measurements = null; })}
                          >
                            清除三围
                          </button>
                        ) : (
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() =>
                              patch((d) => {
                                d.appearance.measurements = { bust_cm: 80, cup: null, waist_cm: 60, hips_cm: 84 };
                              })
                            }
                          >
                            <Plus size={12} /> 启用三围
                          </button>
                        )}
                      </div>
                      {formData.appearance?.measurements && (
                        <div className="grid-4">
                          <div className="field">
                            <label>胸围 cm</label>
                            <input
                              className="input"
                              type="number"
                              min={1}
                              value={formData.appearance.measurements.bust_cm}
                              onChange={(e) => patch((d) => { d.appearance.measurements.bust_cm = Number(e.target.value || 1); })}
                            />
                          </div>
                          <div className="field">
                            <label>罩杯 (cup)</label>
                            <input
                              className="input"
                              value={formData.appearance.measurements.cup ?? ''}
                              onChange={(e) => patch((d) => { d.appearance.measurements.cup = emptyText(e.target.value); })}
                            />
                          </div>
                          <div className="field">
                            <label>腰围 cm</label>
                            <input
                              className="input"
                              type="number"
                              min={1}
                              value={formData.appearance.measurements.waist_cm}
                              onChange={(e) => patch((d) => { d.appearance.measurements.waist_cm = Number(e.target.value || 1); })}
                            />
                          </div>
                          <div className="field">
                            <label>臀围 cm</label>
                            <input
                              className="input"
                              type="number"
                              min={1}
                              value={formData.appearance.measurements.hips_cm}
                              onChange={(e) => patch((d) => { d.appearance.measurements.hips_cm = Number(e.target.value || 1); })}
                            />
                          </div>
                        </div>
                      )}
                    </div>

                    <StringListEditor
                      label="身体特征/印记 (marks)"
                      values={formData.appearance?.marks || []}
                      onChange={(next) => patch((d) => { d.appearance.marks = next; })}
                    />
                  </div>
                )}

                {section === 'personality' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                    <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                      <div className="card-title">背景 (background)</div>
                      <div className="grid-2">
                        <div className="field">
                          <label>学历/学业 (education)</label>
                          <input
                            className="input"
                            value={formData.background?.education ?? ''}
                            onChange={(e) => patch((d) => { d.background.education = emptyText(e.target.value); })}
                          />
                        </div>
                        <div className="field">
                          <label>生计来源 (livelihood)</label>
                          <input
                            className="input"
                            value={formData.background?.livelihood ?? ''}
                            onChange={(e) => patch((d) => { d.background.livelihood = emptyText(e.target.value); })}
                          />
                        </div>
                      </div>
                      <div className="grid-2">
                        <StringListEditor
                          label="家庭成员与关系 (family)"
                          values={formData.background?.family || []}
                          onChange={(next) => patch((d) => { d.background.family = next; })}
                        />
                        <StringListEditor
                          label="过往经历 (history)"
                          values={formData.background?.history || []}
                          onChange={(next) => patch((d) => { d.background.history = next; })}
                          multiline
                        />
                      </div>
                    </div>

                    <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                      <div className="card-title">性格与行为 (personality)</div>
                      <div className="grid-2">
                        <TagChipInput
                          label="性格特质 (traits)"
                          values={formData.personality?.traits || []}
                          onChange={(next) => patch((d) => { d.personality.traits = next; })}
                        />
                        <TagChipInput
                          label="标志性物品 (signature_items)"
                          values={formData.personality?.signature_items || []}
                          onChange={(next) => patch((d) => { d.personality.signature_items = next; })}
                        />
                      </div>
                      <div className="field">
                        <label>
                          <span>情境反应 (behaviors)</span>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() =>
                              patch((d) => {
                                d.personality.behaviors = [...(d.personality.behaviors || []), { when: '情境', response: '反应' }];
                              })
                            }
                          >
                            <Plus size={12} /> 添加反应
                          </button>
                        </label>
                        {(formData.personality?.behaviors || []).map((b: any, idx: number) => (
                          <div key={idx} className="card" style={{ background: 'var(--bg-elev)', display: 'flex', gap: 8 }}>
                            <div className="grid-2" style={{ flex: 1 }}>
                              <input
                                className="input"
                                placeholder="情境 (when)"
                                value={b.when}
                                onChange={(e) => patch((d) => { d.personality.behaviors[idx].when = e.target.value; })}
                              />
                              <input
                                className="input"
                                placeholder="反应 (response)"
                                value={b.response}
                                onChange={(e) => patch((d) => { d.personality.behaviors[idx].response = e.target.value; })}
                              />
                            </div>
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              onClick={() =>
                                patch((d) => {
                                  d.personality.behaviors = d.personality.behaviors.filter((_: any, i: number) => i !== idx);
                                })
                              }
                            >
                              <Trash2 size={13} />
                            </button>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                )}

                {section === 'language' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                    <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                      <div className="card-title">语言能力 (languages)</div>
                      {Object.entries(formData.languages || {}).map(([lang, level]) => (
                        <div key={lang} style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                          <input className="input mono" style={{ maxWidth: 120 }} value={lang} disabled />
                          <select
                            className="select"
                            style={{ maxWidth: 200 }}
                            value={String(level)}
                            onChange={(e) => patch((d) => { d.languages[lang] = e.target.value; })}
                          >
                            {LANG_LEVELS.map((lv) => (
                              <option key={lv} value={lv}>
                                {lv}
                              </option>
                            ))}
                          </select>
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            onClick={() => patch((d) => { delete d.languages[lang]; })}
                          >
                            <Trash2 size={13} />
                          </button>
                        </div>
                      ))}
                      <div style={{ display: 'flex', gap: 8 }}>
                        <input
                          className="input mono"
                          style={{ maxWidth: 160 }}
                          placeholder="语言代码 (如 zh, en, ru)"
                          value={newLangKey}
                          onChange={(e) => setNewLangKey(e.target.value)}
                        />
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => {
                            const k = newLangKey.trim().toLowerCase();
                            if (!k) return;
                            patch((d) => {
                              d.languages = { ...(d.languages || {}), [k]: 'basic' };
                            });
                            setNewLangKey('');
                          }}
                        >
                          <Plus size={13} /> 添加语言
                        </button>
                      </div>
                    </div>

                    <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                      <div className="card-title">
                        <span>说话方式 (speech)</span>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() =>
                            patch((d) => {
                              const firstLang = Object.keys(d.languages || {})[0] || 'zh';
                              d.speech = [...(d.speech || []), { language: firstLang, when: '日常交流', style: '自然口语' }];
                            })
                          }
                        >
                          <Plus size={12} /> 添加规则
                        </button>
                      </div>
                      {(formData.speech || []).map((s: any, idx: number) => (
                        <div key={idx} style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                          <input
                            className="input mono"
                            style={{ maxWidth: 90 }}
                            value={s.language}
                            onChange={(e) => patch((d) => { d.speech[idx].language = e.target.value; })}
                          />
                          <input
                            className="input"
                            placeholder="使用场景 (when)"
                            value={s.when}
                            onChange={(e) => patch((d) => { d.speech[idx].when = e.target.value; })}
                          />
                          <input
                            className="input"
                            placeholder="风格 (style)"
                            value={s.style}
                            onChange={(e) => patch((d) => { d.speech[idx].style = e.target.value; })}
                          />
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            onClick={() =>
                              patch((d) => {
                                d.speech = d.speech.filter((_: any, i: number) => i !== idx);
                              })
                            }
                          >
                            <Trash2 size={13} />
                          </button>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {section === 'intimacy' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                    <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                      <div className="card-title">敏感度与生理基线 (intimacy)</div>
                      <div className="grid-2">
                        <div className="field">
                          <label>触碰敏感度 (touch_sensitivity)</label>
                          <input
                            className="input"
                            value={formData.intimacy?.touch_sensitivity ?? ''}
                            onChange={(e) => patch((d) => { d.intimacy.touch_sensitivity = emptyText(e.target.value); })}
                          />
                        </div>
                        <TagChipInput
                          label="敏感部位列表 (sensitive_areas)"
                          values={formData.intimacy?.sensitive_areas || []}
                          onChange={(next) => patch((d) => { d.intimacy.sensitive_areas = next.length ? next : null; })}
                        />
                      </div>
                      <div className="field">
                        <label>整体生理基线 (anatomy)</label>
                        <textarea
                          className="textarea"
                          value={formData.intimacy?.anatomy ?? ''}
                          onChange={(e) => patch((d) => { d.intimacy.anatomy = emptyText(e.target.value); })}
                        />
                      </div>
                      <StringListEditor
                        label="整体生理反应倾向 (physiology)"
                        values={formData.intimacy?.physiology || []}
                        onChange={(next) => patch((d) => { d.intimacy.physiology = next.length ? next : null; })}
                        multiline
                      />
                    </div>

                    <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                      <div className="card-title">
                        <span>分部位记录 (organs)</span>
                        <div style={{ display: 'flex', gap: 6 }}>
                          <input
                            className="input mono"
                            style={{ width: 140 }}
                            placeholder="部位键 (如 neck)"
                            value={newOrganKey}
                            onChange={(e) => setNewOrganKey(e.target.value)}
                          />
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => {
                              const k = newOrganKey.trim();
                              if (!k) return;
                              patch((d) => {
                                d.intimacy.organs = {
                                  ...(d.intimacy.organs || {}),
                                  [k]: { label: k, appearance: '待补充', sensitivity: null, response: null, note: null },
                                };
                              });
                              setNewOrganKey('');
                            }}
                          >
                            <Plus size={12} /> 添加部位
                          </button>
                        </div>
                      </div>
                      {Object.entries(formData.intimacy?.organs || {}).map(([key, organ]: [string, any]) => (
                        <div key={key} className="card" style={{ background: 'var(--bg-elev)', display: 'flex', flexDirection: 'column', gap: 8 }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                            <strong className="mono">{key}</strong>
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              onClick={() =>
                                patch((d) => {
                                  const next = { ...(d.intimacy.organs || {}) };
                                  delete next[key];
                                  d.intimacy.organs = Object.keys(next).length ? next : null;
                                })
                              }
                            >
                              <Trash2 size={12} /> 删除部位
                            </button>
                          </div>
                          <div className="grid-2">
                            <div className="field">
                              <label>中文名称 (label)</label>
                              <input
                                className="input"
                                value={organ.label || ''}
                                onChange={(e) => patch((d) => { d.intimacy.organs[key].label = e.target.value; })}
                              />
                            </div>
                            <div className="field">
                              <label>外观 (appearance)</label>
                              <input
                                className="input"
                                value={organ.appearance || ''}
                                onChange={(e) => patch((d) => { d.intimacy.organs[key].appearance = e.target.value; })}
                              />
                            </div>
                            <div className="field">
                              <label>敏感度 (sensitivity)</label>
                              <input
                                className="input"
                                value={organ.sensitivity ?? ''}
                                onChange={(e) => patch((d) => { d.intimacy.organs[key].sensitivity = emptyText(e.target.value); })}
                              />
                            </div>
                            <div className="field">
                              <label>反应 (response)</label>
                              <input
                                className="input"
                                value={organ.response ?? ''}
                                onChange={(e) => patch((d) => { d.intimacy.organs[key].response = emptyText(e.target.value); })}
                              />
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>

                    <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                      <div className="card-title">偏好与沟通边界 (preferences / limits / boundaries)</div>
                      <div className="grid-3">
                        <div className="field">
                          <label>亲近方式 (closeness)</label>
                          <textarea
                            className="textarea"
                            value={formData.intimacy?.preferences?.closeness ?? ''}
                            onChange={(e) => patch((d) => { d.intimacy.preferences.closeness = emptyText(e.target.value); })}
                          />
                        </div>
                        <div className="field">
                          <label>主动性 (initiative)</label>
                          <textarea
                            className="textarea"
                            value={formData.intimacy?.preferences?.initiative ?? ''}
                            onChange={(e) => patch((d) => { d.intimacy.preferences.initiative = emptyText(e.target.value); })}
                          />
                        </div>
                        <div className="field">
                          <label>沟通方式 (communication)</label>
                          <textarea
                            className="textarea"
                            value={formData.intimacy?.preferences?.communication ?? ''}
                            onChange={(e) => patch((d) => { d.intimacy.preferences.communication = emptyText(e.target.value); })}
                          />
                        </div>
                      </div>
                      <div className="grid-2">
                        <StringListEditor
                          label="个人雷区/禁忌 (personal_limits)"
                          values={formData.intimacy?.personal_limits || []}
                          onChange={(next) => patch((d) => { d.intimacy.personal_limits = next.length ? next : null; })}
                          multiline
                        />
                        <StringListEditor
                          label="互动边界规则 (boundaries)"
                          values={formData.intimacy?.boundaries || []}
                          onChange={(next) => patch((d) => { d.intimacy.boundaries = next; })}
                          multiline
                        />
                      </div>
                    </div>
                  </div>
                )}

                {section === 'memories' && (
                  <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                    <div className="card-title">
                      <span>按起点的专属记忆 (by_origin)</span>
                      <div style={{ display: 'flex', gap: 6 }}>
                        <input
                          className="input"
                          style={{ width: 200 }}
                          placeholder="故事ID:起点"
                          value={newOriginKey}
                          onChange={(e) => setNewOriginKey(e.target.value)}
                        />
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => {
                            const k = newOriginKey.trim();
                            if (!/^[a-z][a-z0-9_-]{0,47}:\S/.test(k)) {
                              onNotify('起点键格式应为 故事ID:起点', 'error');
                              return;
                            }
                            if (Object.hasOwn(formData.by_origin || {}, k)) {
                              onNotify('该起点已有记忆', 'error');
                              return;
                            }
                            patch((d) => {
                              d.by_origin = { ...(d.by_origin || {}), [k]: [] };
                            });
                            setNewOriginKey('');
                          }}
                        >
                          <Plus size={12} /> 添加起点
                        </button>
                      </div>
                    </div>
                    {Object.entries(formData.by_origin || {}).map(([origin, list]: [string, any]) => (
                      <div key={origin} className="card" style={{ background: 'var(--bg-elev)' }}>
                        <div className="card-title">
                          <span className="mono">{origin}</span>
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            onClick={() => patch((d) => { delete d.by_origin[origin]; })}
                          >
                            <Trash2 size={12} /> 删除起点
                          </button>
                        </div>
                        <StringListEditor
                          label="回忆条目"
                          values={Array.isArray(list) ? list : []}
                          onChange={(next) => patch((d) => { d.by_origin[origin] = next; })}
                          multiline
                        />
                      </div>
                    ))}
                  </div>
                )}

                {section === 'portrayal' && (
                  <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                    <div className="field">
                      <label>场景设定 (scenario，支持 {'{{char}}'} 与 {'{{user}}'})</label>
                      <textarea
                        className="textarea"
                        value={formData.portrayal?.scenario ?? ''}
                        onChange={(e) => patch((d) => { d.portrayal.scenario = emptyText(e.target.value); })}
                      />
                    </div>
                    <StringListEditor
                      label="扮演规则 (rules)"
                      values={formData.portrayal?.rules || []}
                      onChange={(next) => patch((d) => { d.portrayal.rules = next; })}
                      multiline
                    />
                    <div className="grid-2">
                      <div className="field">
                        <label>酒馆开场白 (first_message)</label>
                        <textarea
                          className="textarea"
                          value={formData.portrayal?.first_message ?? ''}
                          onChange={(e) => patch((d) => { d.portrayal.first_message = emptyText(e.target.value); })}
                        />
                      </div>
                      <div className="field">
                        <label>作者备注 (notes)</label>
                        <textarea
                          className="textarea"
                          value={formData.portrayal?.notes ?? ''}
                          onChange={(e) => patch((d) => { d.portrayal.notes = emptyText(e.target.value); })}
                        />
                      </div>
                    </div>

                    <div className="field">
                      <label>
                        <span>对话样例 (examples)</span>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() =>
                            patch((d) => {
                              d.portrayal.examples = [
                                ...(d.portrayal.examples || []),
                                { user: '玩家示例台词', character: '角色示例回应' },
                              ];
                            })
                          }
                        >
                          <Plus size={12} /> 添加样例
                        </button>
                      </label>
                      {(formData.portrayal?.examples || []).map((ex: any, idx: number) => (
                        <div key={idx} className="card" style={{ background: 'var(--bg-elev)', display: 'flex', flexDirection: 'column', gap: 8 }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                            <span className="muted">样例 #{idx + 1}</span>
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              onClick={() =>
                                patch((d) => {
                                  d.portrayal.examples = d.portrayal.examples.filter((_: any, i: number) => i !== idx);
                                })
                              }
                            >
                              <Trash2 size={12} />
                            </button>
                          </div>
                          <div className="grid-2">
                            <div className="field">
                              <label>user</label>
                              <textarea
                                className="textarea"
                                value={ex.user}
                                onChange={(e) => patch((d) => { d.portrayal.examples[idx].user = e.target.value; })}
                              />
                            </div>
                            <div className="field">
                              <label>character</label>
                              <textarea
                                className="textarea"
                                value={ex.character}
                                onChange={(e) => patch((d) => { d.portrayal.examples[idx].character = e.target.value; })}
                              />
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </>
            ) : (
              <div className="alert alert-warn">当前文件无法解析为结构化对象，请先在「原始 YAML」模式修复语法。</div>
            )}
          </div>
        )}
      </main>

      {createOpen && (
        <Modal title={`新建${titleLabel}`} onClose={() => setCreateOpen(false)}>
          <div className="field">
            <label>文件 ID（小写字母开头，仅含小写字母/数字/下划线/连字符）</label>
            <input
              className="input mono"
              placeholder="例如 alice 或 traveler_02"
              value={newId}
              onChange={(e) => setNewId(e.target.value)}
            />
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button type="button" className="btn" onClick={() => setCreateOpen(false)}>
              取消
            </button>
            <button type="button" className="btn btn-primary" onClick={handleCreate}>
              创建
            </button>
          </div>
        </Modal>
      )}

      {tavernJson && (
        <Modal title={`Character Card V2 导出 (${selectedId})`} onClose={() => setTavernJson(null)} large>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                navigator.clipboard.writeText(tavernJson);
                onNotify('已复制 JSON 到剪贴板', 'ok');
              }}
            >
              <Copy size={13} /> 复制 JSON
            </button>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() => {
                const blob = new Blob([tavernJson], { type: 'application/json' });
                const a = document.createElement('a');
                a.href = URL.createObjectURL(blob);
                a.download = `${selectedId}_tavern_v2.json`;
                a.click();
              }}
            >
              <Download size={13} /> 下载 JSON
            </button>
          </div>
          <pre className="json-pre" style={{ maxHeight: 460 }}>
            {tavernJson}
          </pre>
        </Modal>
      )}
    </div>
  );
}
