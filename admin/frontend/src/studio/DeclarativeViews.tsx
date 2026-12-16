import { useMemo, useState } from 'react';
import { ArrowRight, BookOpen, CheckCircle2, FileText, Grid, Network, Search, Table } from 'lucide-react';
import { Atlas } from './Atlas';
import type { IndexedObject, ObjectIndex } from './objectIndex';
import { own, type Data, type Selection } from './inspectorModel';
import { collectionEntries, matchInspectors, valueAtPath } from './studioViews';

type PanelProps = {
  panel: Data;
  index: ObjectIndex;
  snapshot: Data;
  draft: Data;
  selection: Selection;
  onSelect: (s: Selection) => void;
  base: string;
  save: string;
  branch: string;
  node: number;
  version: string;
  regenerate: boolean;
  perceptions: Data;
  catalog?: Data;
};

function Prose({ text }: { text: string }) {
  return (
    <div className="dv-prose">
      {text.split('\n').map((line, i) => {
        if (line === '---') return <hr key={i} />;
        if (!line.trim()) return <div key={i} className="dv-gap" />;
        const heading = /^(#{1,3})\s+(.*)$/.exec(line);
        if (heading) {
          const Tag = heading[1].length === 1 ? 'h3' : heading[1].length === 2 ? 'h4' : 'h5';
          return <Tag key={i}>{heading[2]}</Tag>;
        }
        const quote = line.startsWith('> ');
        const body = quote ? line.slice(2) : line;
        return (
          <div key={i} className={quote ? 'st-quote' : ''}>
            {body
              .split('**')
              .map((part, j, all) =>
                j % 2 === 1 && j < all.length - 1 ? <strong key={j}>{part}</strong> : j % 2 === 1 ? '**' + part : part,
              )}
          </div>
        );
      })}
    </div>
  );
}

function formatCell(value: any, format = 'text', index?: ObjectIndex) {
  if (value === undefined || value === null || value === '') return <span className="dv-muted">—</span>;
  if (format === 'boolean') return <span className={`badge ${value ? 'badge-accent' : ''}`}>{value ? '是' : '否'}</span>;
  if (format === 'badge') return <span className="badge">{String(value)}</span>;
  if (format === 'ref' && index) {
    const target = index.references.get(String(value)) || index.references.get(`character:${value}`) || index.get(['characters', String(value)]);
    if (target) {
      const entry = 'selection' in target ? target : index.get(target);
      return <span>{entry?.label || String(value)}</span>;
    }
  }
  return <span>{String(value)}</span>;
}

function refOf(entry: { ref?: string; path: string[] }) {
  if (entry.ref) return entry.ref;
  const [group, id] = entry.path;
  if (group === 'characters') return `character:${id}`;
  if (group === 'scenes') return `scene:${id}`;
  if (group === 'items') return `item:${id}`;
  if (group === 'graph' && entry.path.length === 3) {
    const sub = entry.path[1];
    return `${sub.endsWith('s') ? sub.slice(0, -1) : sub}:${entry.path[2]}`;
  }
  return entry.path.join(':');
}

function CollectionTable({ panel, index, selection, onSelect }: Pick<PanelProps, 'panel' | 'index' | 'selection' | 'onSelect'>) {
  const [query, setQuery] = useState('');
  const rows = useMemo(() => collectionEntries(index, panel.collection, panel.types), [index, panel.collection, panel.types]);
  const filter = query.trim().toLowerCase();
  const visible = filter
    ? rows.filter(
        (row) =>
          row.label.toLowerCase().includes(filter) ||
          row.path.join('.').toLowerCase().includes(filter) ||
          JSON.stringify(row.value).toLowerCase().includes(filter),
      )
    : rows;
  const columns: Data[] = panel.columns ?? [];
  return (
    <div className="st-stack">
      <div className="st-inline">
        <Table size={16} />
        <strong>{panel.label}</strong>
        <small>{visible.length} / {rows.length}</small>
        <label className="st-inline dv-search">
          <Search size={14} />
          <input className="input" placeholder="筛选条目" value={query} onChange={(e) => setQuery(e.target.value)} />
        </label>
      </div>
      {!visible.length ? (
        <p className="dv-muted">没有匹配的条目</p>
      ) : (
        <div className="dv-table-wrap">
          <table className="dv-table">
            <thead>
              <tr>
                <th>ID</th>
                {columns.map((col) => (
                  <th key={col.field}>{col.label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {visible.map((entry) => {
                const active = selection[0] === entry.selection[0] && selection[1] === entry.selection[1];
                return (
                  <tr
                    key={JSON.stringify(entry.selection)}
                    className={active ? 'active' : ''}
                    onClick={() => onSelect(entry.selection)}
                  >
                    <td>
                      <code>{entry.path.at(-1)}</code>
                    </td>
                    {columns.map((col) => {
                      const val = col.field === 'id' ? entry.path.at(-1) : valueAtPath(entry.value, col.field);
                      return <td key={col.field}>{formatCell(val, col.format, index)}</td>;
                    })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function MarkdownViewer({ panel, index, selection, onSelect }: Pick<PanelProps, 'panel' | 'index' | 'selection' | 'onSelect'>) {
  const [query, setQuery] = useState('');
  const [activeKey, setActiveKey] = useState<string>('');
  const rows = useMemo(() => collectionEntries(index, panel.collection, panel.types), [index, panel.collection, panel.types]);
  const filter = query.trim().toLowerCase();
  const visible = filter
    ? rows.filter(
        (row) =>
          row.label.toLowerCase().includes(filter) ||
          String(valueAtPath(row.value, panel.title_field) ?? '').toLowerCase().includes(filter) ||
          String(valueAtPath(row.value, panel.body_field) ?? '').toLowerCase().includes(filter),
      )
    : rows;
  const current =
    visible.find((r) => JSON.stringify(r.selection) === activeKey) ||
    visible.find((r) => r.selection[0] === selection[0] && r.selection[1] === selection[1]) ||
    visible[0];
  return (
    <div className="dv-docs">
      <div className="dv-doc-list st-stack">
        <div className="st-inline">
          <BookOpen size={15} />
          <strong>{panel.label}</strong>
          <small>{visible.length}</small>
        </div>
        <input
          className="input"
          aria-label={`搜索${panel.label}`}
          placeholder="搜索标题或正文"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <div className="dv-doc-items">
          {visible.map((entry) => {
            const k = JSON.stringify(entry.selection);
            const title = valueAtPath(entry.value, panel.title_field) ?? entry.label;
            const status = panel.status_field ? valueAtPath(entry.value, panel.status_field) : undefined;
            const isSelected = current && JSON.stringify(current.selection) === k;
            return (
              <button
                type="button"
                key={k}
                className={`dv-doc-item ${isSelected ? 'active' : ''}`}
                onClick={() => {
                  setActiveKey(k);
                  onSelect(entry.selection);
                }}
              >
                <div className="dv-doc-title">{String(title)}</div>
                <div className="st-inline">
                  <small>{entry.path.at(-1)}</small>
                  {status !== undefined && <span className="badge">{String(status)}</span>}
                </div>
              </button>
            );
          })}
          {!visible.length && <p className="dv-muted">没有匹配的文档</p>}
        </div>
      </div>
      <div className="dv-doc-body st-stack">
        {current ? (
          <>
            <div className="st-inline">
              <FileText size={18} />
              <strong className="dv-grow">{String(valueAtPath(current.value, panel.title_field) ?? current.label)}</strong>
              {panel.status_field && valueAtPath(current.value, panel.status_field) !== undefined && (
                <span className="badge badge-accent">{String(valueAtPath(current.value, panel.status_field))}</span>
              )}
              <button type="button" className="btn btn-sm" onClick={() => onSelect(current.selection)}>
                在检查器编辑
              </button>
            </div>
            {panel.summary_field && valueAtPath(current.value, panel.summary_field) && (
              <div className="dv-summary">{String(valueAtPath(current.value, panel.summary_field))}</div>
            )}
            {!!panel.meta_fields?.length && (
              <div className="dv-meta">
                {panel.meta_fields.map((meta: Data) => (
                  <div key={meta.field} className="st-inline">
                    <small>{meta.label}</small>
                    {formatCell(valueAtPath(current.value, meta.field), meta.format, index)}
                  </div>
                ))}
              </div>
            )}
            <Prose text={String(valueAtPath(current.value, panel.body_field) ?? '（暂无正文）')} />
          </>
        ) : (
          <p className="dv-muted">选择左侧条目查看正文内容</p>
        )}
      </div>
    </div>
  );
}

function MatrixPanel({ panel, index, snapshot, draft, onSelect }: Pick<PanelProps, 'panel' | 'index' | 'snapshot' | 'draft' | 'onSelect'>) {
  const rows = useMemo(() => collectionEntries(index, panel.row_collection, panel.row_types), [index, panel.row_collection, panel.row_types]);
  const cols = useMemo(() => collectionEntries(index, panel.column_collection, panel.column_types), [index, panel.column_collection, panel.column_types]);
  const edges = useMemo(() => {
    const merged: Record<string, Data> = { ...(snapshot.graph?.edges ?? {}) };
    for (const [k, v] of Object.entries<Data>(draft.graph?.edges ?? {})) {
      if (v === null) delete merged[k];
      else if (v && typeof v === 'object') merged[k] = v;
    }
    return Object.entries(merged).filter(([, edge]) => edge?.type === panel.edge_type);
  }, [snapshot.graph?.edges, draft.graph?.edges, panel.edge_type]);

  function findEdge(rowRef: string, colRef: string) {
    const [src, dst] = panel.direction === 'column_to_row' ? [colRef, rowRef] : [rowRef, colRef];
    return edges.find(([, edge]) => edge.source === src && edge.target === dst);
  }

  return (
    <div className="st-stack">
      <div className="st-inline">
        <Grid size={16} />
        <strong>{panel.label}</strong>
        <small>
          {rows.length} 项 × {cols.length} 栏 · {panel.edge_type}
        </small>
      </div>
      {!rows.length || !cols.length ? (
        <p className="dv-muted">暂无矩阵数据</p>
      ) : (
        <div className="dv-table-wrap">
          <table className="dv-table dv-matrix">
            <thead>
              <tr>
                <th>条目</th>
                {cols.map((col) => {
                  const title = (panel.column_label_field && valueAtPath(col.value, panel.column_label_field)) || col.label;
                  return (
                    <th key={JSON.stringify(col.selection)}>
                      <button type="button" className="dv-link" onClick={() => onSelect(col.selection)}>
                        {String(title)}
                      </button>
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const rowRef = refOf(row);
                const rowTitle = valueAtPath(row.value, panel.row_label_field) ?? row.label;
                return (
                  <tr key={JSON.stringify(row.selection)}>
                    <td>
                      <button type="button" className="dv-link" onClick={() => onSelect(row.selection)}>
                        {String(rowTitle)}
                      </button>
                    </td>
                    {cols.map((col) => {
                      const colRef = refOf(col);
                      const hit = findEdge(rowRef, colRef);
                      if (!hit) return <td key={JSON.stringify(col.selection)} className="dv-muted">—</td>;
                      const [edgeId, edge] = hit;
                      const status = panel.status_field ? valueAtPath(edge, panel.status_field) : true;
                      const pendingEdit = own(draft.graph?.property_edits ?? {}, `edge:${edgeId}`);
                      return (
                        <td key={JSON.stringify(col.selection)}>
                          <button
                            type="button"
                            className={`badge ${status ? 'badge-accent' : ''}`}
                            onClick={() => onSelect(['graph.edges', edgeId])}
                          >
                            {typeof status === 'boolean' ? (status ? '已确认' : '未确认') : String(status)}
                            {pendingEdit ? ' *' : ''}
                          </button>
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function DeclarativePanel(props: PanelProps) {
  const { panel } = props;
  if (panel.kind === 'collection_table') return <CollectionTable {...props} />;
  if (panel.kind === 'markdown_viewer') return <MarkdownViewer {...props} />;
  if (panel.kind === 'matrix') return <MatrixPanel {...props} />;
  if (panel.kind === 'graph_preset') {
    return (
      <Atlas
        view="世界图"
        base={props.base}
        snapshot={props.snapshot}
        perceptions={props.perceptions}
        selection={props.selection}
        onSelect={props.onSelect}
        save={props.save}
        branch={props.branch}
        node={props.node}
        version={props.version}
        regenerate={props.regenerate}
        catalog={props.catalog}
        preset={{ nodeTypes: panel.node_types, edgeTypes: panel.edge_types }}
      />
    );
  }
  return <p className="dv-muted">不支持的视图类型：{String(panel.kind)}</p>;
}

export function DeclarativeInspector({
  views,
  selection,
  entry,
  base,
  snapshot,
  draft,
  index,
  onSelect,
}: {
  views?: Data;
  selection: Selection;
  entry?: IndexedObject;
  base?: Data;
  snapshot: Data;
  draft: Data;
  index: ObjectIndex;
  onSelect: (s: Selection) => void;
}) {
  const [group] = selection;
  const current = base ?? entry?.value;
  const matched = matchInspectors(views, {
    group,
    type: entry?.type || current?.type,
    capabilities: Array.isArray(current?.capabilities) ? current.capabilities : undefined,
  });
  if (!matched.length || !current) return null;

  const selfRef = entry ? refOf(entry) : undefined;
  const edges = Object.entries<Data>(snapshot.graph?.edges ?? {});

  return (
    <>
      {matched.map((item) => (
        <section key={item.id} className="mi-section dv-inspector-card">
          <div className="mi-stack">
            <strong>{item.title}</strong>
            {(item.widgets ?? []).map((widget: Data, idx: number) => {
              if (widget.kind === 'markdown_preview') {
                const text = valueAtPath(current, widget.field);
                return (
                  <div key={idx} className="mi-stack">
                    {widget.label && <small>{widget.label}</small>}
                    {typeof text === 'string' && text ? (
                      <div className="mi-record">
                        <Prose text={text} />
                      </div>
                    ) : (
                      <span className="mi-note">暂无内容</span>
                    )}
                  </div>
                );
              }
              if (widget.kind === 'field_group') {
                const props = current.properties ?? current;
                return (
                  <div key={idx} className="mi-stack">
                    {widget.fields.map((field: string) => (
                      <div key={field} className="mi-row">
                        <small className="mi-grow">{field}</small>
                        {formatCell(props?.[field], typeof props?.[field] === 'boolean' ? 'boolean' : 'text', index)}
                      </div>
                    ))}
                  </div>
                );
              }
              if (widget.kind === 'linked_edges' && selfRef) {
                const related = edges.filter(([, edge]) => {
                  if (edge?.type !== widget.edge_type) return false;
                  if (widget.direction === 'outgoing') return edge.source === selfRef;
                  if (widget.direction === 'incoming') return edge.target === selfRef;
                  return edge.source === selfRef || edge.target === selfRef;
                });
                return (
                  <div key={idx} className="mi-stack">
                    <small>{widget.label || widget.edge_type} · {related.length}</small>
                    {!related.length && <span className="mi-note">暂无关联</span>}
                    {related.map(([edgeId, edge]) => {
                      const peerRef = edge.source === selfRef ? edge.target : edge.source;
                      const peerSel = index.references.get(peerRef);
                      const peerEntry = peerSel ? index.get(peerSel) : undefined;
                      const arrow = edge.source === selfRef ? '→' : '←';
                      const edited = own(draft.graph?.property_edits ?? {}, `edge:${edgeId}`);
                      return (
                        <div key={edgeId} className="mi-row mi-record">
                          <Network size={13} />
                          <span className="mi-grow">
                            {arrow}{' '}
                            {peerSel ? (
                              <button type="button" className="dv-link" onClick={() => onSelect(peerSel)}>
                                {peerEntry?.label || peerRef}
                              </button>
                            ) : (
                              peerRef
                            )}
                          </span>
                          <button type="button" className="mi-link" onClick={() => onSelect(['graph.edges', edgeId])}>
                            <CheckCircle2 size={12} />
                            {edited ? '已改' : '详情'}
                            <ArrowRight size={11} />
                          </button>
                        </div>
                      );
                    })}
                  </div>
                );
              }
              return null;
            })}
          </div>
        </section>
      ))}
    </>
  );
}
