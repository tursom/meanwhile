import { useState } from 'react';
import { BookOpenCheck, Download, Play } from 'lucide-react';
import { request } from '../api';
import type { ResourceLibrary } from '../types';
import { Modal } from './FormPrimitives';

export function CatalogTools({ library }: { library: ResourceLibrary }) {
  const [open, setOpen] = useState(false);
  const [command, setCommand] = useState('schema');
  const [result, setResult] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const resources = Object.values(library.resources);
  const [target, setTarget] = useState('turn');
  function clear() {
    setResult('');
    setError('');
  }
  return (
    <>
      <button className="btn" onClick={() => setOpen(true)}>
        <BookOpenCheck size={14} /> 校验与导出
      </button>
      {open && (
        <Modal
          title="资源库 · 校验与导出"
          large
          onClose={() => {
            if (!busy) {
              clear();
              setOpen(false);
            }
          }}
        >
          <form
            className="new-save"
            onChange={clear}
            onSubmit={async (e) => {
              e.preventDefault();
              const query = new URLSearchParams();
              new FormData(e.currentTarget).forEach((value, key) => {
                if (value) query.append(key, String(value));
              });
              setBusy(true);
              clear();
              try {
                const { data } = await request<{ data: unknown }>(`/catalog/inspect?${query}`);
                setResult(JSON.stringify(data, null, 2));
              } catch (e: any) {
                setError(e.message);
              } finally {
                setBusy(false);
              }
            }}
          >
            <fieldset className="new-save" disabled={busy}>
              <select
                className="select"
                aria-label="资源工具"
                name="command"
                value={command}
                onChange={(e) => setCommand(e.target.value)}
              >
                <option value="schema">数据契约</option>
                <option value="card">人物卡</option>
                <option value="rulesets">校验规则包</option>
              </select>
              {command === 'schema' ? (
                <>
                  <select
                    className="select"
                    aria-label="契约"
                    name="target"
                    value={target}
                    onChange={(e) => setTarget(e.target.value)}
                  >
                    {[
                      'turn',
                      'snapshot',
                      'card',
                      'ruleset',
                      'definitions',
                      'type-package',
                      'views',
                      'view-package',
                    ].map((s) => (
                      <option key={s}>{s}</option>
                    ))}
                  </select>
                  {['turn', 'snapshot'].includes(target) && (
                    <select className="select" aria-label="故事" name="story">
                      <option value="">默认标准库</option>
                      {resources
                        .filter((r) => r.type === 'narrative.Story')
                        .map((r) => (
                          <option value={String(r.data.slug)} key={r.id}>
                            {r.id}
                          </option>
                        ))}
                    </select>
                  )}
                </>
              ) : command === 'card' ? (
                <>
                  <select className="select" name="who" aria-label="人物卡">
                    <option value="">校验全部人物卡</option>
                    {resources
                      .filter((r) => r.type === 'narrative.Character')
                      .map((r) => (
                        <option key={r.id}>{r.id}</option>
                      ))}
                  </select>
                  <label>
                    <input type="checkbox" name="tavern" value="true" /> 酒馆卡 V2（单张，含私密档案）
                  </label>
                </>
              ) : (
                <select className="select" multiple required name="ids" aria-label="规则包">
                  {resources
                    .filter((r) => r.type === 'core.RuleSet')
                    .map((r) => (
                      <option key={r.id}>{r.id}</option>
                    ))}
                </select>
              )}
              <div className="toolbar-left">
                <button className="btn" type="submit">
                  <Play size={14} />
                  读取并校验
                </button>
                {result && (
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      const a = document.createElement('a');
                      a.href = URL.createObjectURL(new Blob([result], { type: 'application/json' }));
                      a.download = command + '.json';
                      a.click();
                      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
                    }}
                  >
                    <Download size={14} />
                    下载 JSON
                  </button>
                )}
              </div>
            </fieldset>
            {error && <div className="alert alert-error">{error}</div>}
            {result && <pre className="json-pre">{result}</pre>}
          </form>
        </Modal>
      )}
    </>
  );
}
