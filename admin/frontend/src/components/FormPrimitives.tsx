import React, { useEffect, useState } from 'react';
import { AlertCircle, CheckCircle2, Plus, Trash2, X } from 'lucide-react';
import type { ValidationStatus } from '../types';

export function ValidationBanner({
  status,
  okText = '校验通过（符合引擎 Pydantic 契约）',
}: {
  status: ValidationStatus | null;
  okText?: string;
}) {
  if (!status) return null;
  if (status.valid) {
    return (
      <div className="alert alert-ok">
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <CheckCircle2 size={15} />
          <span>{okText}</span>
        </div>
      </div>
    );
  }
  return (
    <div className="alert alert-error">
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontWeight: 600 }}>
        <AlertCircle size={15} />
        <span>校验未通过（{status.errors.length} 项）</span>
      </div>
      <ul style={{ margin: '4px 0 0 18px', padding: 0 }}>
        {status.errors.map((err, i) => (
          <li key={i} className="mono" style={{ fontSize: 12 }}>
            {err}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function StringListEditor({
  label,
  values,
  onChange,
  placeholder = '输入条目…',
  multiline = false,
}: {
  label: string;
  values: string[];
  onChange: (next: string[]) => void;
  placeholder?: string;
  multiline?: boolean;
}) {
  const [draft, setDraft] = useState('');

  const add = () => {
    const trimmed = draft.trim();
    if (!trimmed) return;
    onChange([...values, trimmed]);
    setDraft('');
  };

  return (
    <div className="field">
      <label>
        <span>{label}</span>
        <span className="muted">{values.length} 项</span>
      </label>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        {values.map((item, idx) => (
          <div key={idx} style={{ display: 'flex', gap: 6, alignItems: 'flex-start' }}>
            {multiline ? (
              <textarea
                className="textarea"
                style={{ minHeight: 54 }}
                value={item}
                onChange={(e) => {
                  const next = [...values];
                  next[idx] = e.target.value;
                  onChange(next);
                }}
              />
            ) : (
              <input
                className="input"
                value={item}
                onChange={(e) => {
                  const next = [...values];
                  next[idx] = e.target.value;
                  onChange(next);
                }}
              />
            )}
            <button
              type="button"
              className="btn btn-sm btn-danger"
              title="删除"
              onClick={() => onChange(values.filter((_, i) => i !== idx))}
            >
              <Trash2 size={13} />
            </button>
          </div>
        ))}
        <div style={{ display: 'flex', gap: 6 }}>
          <input
            className="input"
            value={draft}
            placeholder={placeholder}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                add();
              }
            }}
          />
          <button type="button" className="btn btn-sm" onClick={add}>
            <Plus size={13} /> 添加
          </button>
        </div>
      </div>
    </div>
  );
}

export function TagChipInput({
  label,
  values,
  onChange,
  placeholder = '输入标签后按回车…',
}: {
  label: string;
  values: string[];
  onChange: (next: string[]) => void;
  placeholder?: string;
}) {
  const [draft, setDraft] = useState('');

  const add = () => {
    const t = draft.trim();
    if (!t) return;
    if (!values.includes(t)) onChange([...values, t]);
    setDraft('');
  };

  return (
    <div className="field">
      <label>{label}</label>
      <div className="chip-list" style={{ marginBottom: values.length ? 4 : 0 }}>
        {values.map((v, idx) => (
          <span key={idx} className="chip">
            {v}
            <button type="button" onClick={() => onChange(values.filter((_, i) => i !== idx))} title="移除">
              <X size={12} />
            </button>
          </span>
        ))}
      </div>
      <div style={{ display: 'flex', gap: 6 }}>
        <input
          className="input"
          value={draft}
          placeholder={placeholder}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              add();
            }
          }}
        />
        <button type="button" className="btn btn-sm" onClick={add}>
          <Plus size={13} /> 添加
        </button>
      </div>
    </div>
  );
}

export function KeyValueEditor({
  label,
  value,
  onChange,
  keyPlaceholder = '键 (如 key)',
  valPlaceholder = '值',
  numeric = false,
}: {
  label: string;
  value: Record<string, any>;
  onChange: (next: Record<string, any>) => void;
  keyPlaceholder?: string;
  valPlaceholder?: string;
  numeric?: boolean;
}) {
  const [newKey, setNewKey] = useState('');
  const [newVal, setNewVal] = useState('');
  const entries = Object.entries(value || {});

  const add = () => {
    const k = newKey.trim();
    if (!k) return;
    onChange({
      ...value,
      [k]: numeric ? Number(newVal || 0) : newVal,
    });
    setNewKey('');
    setNewVal('');
  };

  return (
    <div className="field">
      <label>
        <span>{label}</span>
        <span className="muted">{entries.length} 项</span>
      </label>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        {entries.map(([k, v]) => (
          <div key={k} style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            <input className="input mono" style={{ maxWidth: 180 }} value={k} disabled />
            <input
              className="input"
              type={numeric ? 'number' : 'text'}
              value={v ?? ''}
              onChange={(e) =>
                onChange({
                  ...value,
                  [k]: numeric ? Number(e.target.value) : e.target.value,
                })
              }
            />
            <button
              type="button"
              className="btn btn-sm btn-danger"
              onClick={() => {
                const next = { ...value };
                delete next[k];
                onChange(next);
              }}
            >
              <Trash2 size={13} />
            </button>
          </div>
        ))}
        <div style={{ display: 'flex', gap: 6 }}>
          <input
            className="input mono"
            style={{ maxWidth: 180 }}
            value={newKey}
            placeholder={keyPlaceholder}
            onChange={(e) => setNewKey(e.target.value)}
          />
          <input
            className="input"
            type={numeric ? 'number' : 'text'}
            value={newVal}
            placeholder={valPlaceholder}
            onChange={(e) => setNewVal(e.target.value)}
          />
          <button type="button" className="btn btn-sm" onClick={add}>
            <Plus size={13} /> 添加
          </button>
        </div>
      </div>
    </div>
  );
}

export function JsonObjectEditor({
  label,
  value,
  onChange,
  minHeight = 140,
}: {
  label: string;
  value: unknown;
  onChange: (next: any) => void;
  minHeight?: number;
}) {
  const serialized = JSON.stringify(value ?? {}, null, 2);
  const [text, setText] = useState(serialized);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    setText(JSON.stringify(value ?? {}, null, 2));
    setErr(null);
  }, [serialized]);

  return (
    <div className="field">
      <label>
        <span>{label}</span>
        {err ? <span style={{ color: 'var(--danger)' }}>{err}</span> : <span className="muted">JSON</span>}
      </label>
      <textarea
        className="textarea mono"
        aria-invalid={!!err}
        style={{ minHeight, fontSize: 12 }}
        value={text}
        onChange={(e) => {
          const next = e.target.value;
          setText(next);
          try {
            const parsed = JSON.parse(next);
            setErr(null);
            onChange(parsed);
          } catch (ex: any) {
            setErr(ex?.message || 'JSON 格式错误');
          }
        }}
      />
    </div>
  );
}

export function Modal({
  title,
  onClose,
  children,
  large = false,
}: {
  title: string;
  onClose: () => void;
  children: React.ReactNode;
  large?: boolean;
}) {
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className={`modal ${large ? 'modal-lg' : ''}`} onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <h3 style={{ margin: 0, fontSize: 16 }}>{title}</h3>
          <button type="button" className="btn btn-sm" onClick={onClose}>
            <X size={14} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}
