import { useState } from 'react';
import {
  ArrowRight, Box, ChevronLeft, ChevronRight, Eye, GitFork, Link2, ListTree, Search, Zap,
} from 'lucide-react';
import { categories, type AtlasModel, type Definition, type Kind } from './atlasModel';
import './atlasGraph.css';

const icons = { component: Box, relation: Link2, action: Zap, query: Search, view: Eye };

export function KindIcon({ kind }: { kind: Kind }) {
  const Icon = icons[kind];
  return <Icon className={`atlas-${kind}`} size={15} aria-label={categories[kind]} />;
}

type Choose = (item: Definition) => void;

function NodeLabel({ item }: { item: Definition }) {
  return <>
    <small>{item.namespace}</small>
    <strong>{item.label}</strong>
  </>;
}

function Connectors({ count, incoming }: { count: number; incoming: boolean }) {
  return <svg className="atlas-lines" viewBox="0 0 300 40" preserveAspectRatio="none" aria-hidden>
    {Array.from({ length: count }, (_, index) => {
      const position = 300 * (index + 0.5) / count;
      const start = incoming ? position : 150;
      const end = incoming ? 150 : position;
      return <path key={index} vectorEffect="non-scaling-stroke"
        d={`M${start} 0 C${start} 24 ${end} 12 ${end} 37 m-3 -5 l3 5 3 -5`} />;
    })}
  </svg>;
}

function Neighbors({ nodes, incoming = false, choose }: { nodes: Definition[]; incoming?: boolean; choose: Choose }) {
  const [page, setPage] = useState(0);
  const pages = Math.ceil(nodes.length / 3);
  const shown = nodes.slice(page * 3, page * 3 + 3);
  const title = incoming ? '依赖此项' : '此项依赖';
  if (!nodes.length) return null;
  return <div className="atlas-neighbors">
    <div className="atlas-direction">
      <span>{title} · {nodes.length}</span>
      {pages > 1 && <>
        <button type="button" aria-label={`${title}上一页`} disabled={!page} onClick={() => setPage(page - 1)}>
          <ChevronLeft size={15} />
        </button>
        {page + 1} / {pages}
        <button type="button" aria-label={`${title}下一页`} disabled={page + 1 === pages} onClick={() => setPage(page + 1)}>
          <ChevronRight size={15} />
        </button>
      </>}
    </div>
    {!incoming && <Connectors count={shown.length} incoming={false} />}
    <div className="atlas-nodes">
      {shown.map(node => <div key={node.key}>
        <button type="button" onClick={() => choose(node)} title={node.name}><NodeLabel item={node} /></button>
      </div>)}
    </div>
    {incoming && <Connectors count={shown.length} incoming />}
  </div>;
}

function Types({ item, search }: { item: Definition; search: (type: string) => void }) {
  const groups = new Map<string, string[]>();
  for (const field of item.fields) {
    const names = groups.get(field.type) ?? [];
    names.push(field.name);
    groups.set(field.type, names);
  }
  if (!groups.size) return null;
  return <div className="atlas-types">
    <span>{item.component ? '字段' : '参数'}类型 · 点击搜索相关定义</span>
    {[...groups].map(([type, names]) => <button type="button" key={type} onClick={() => search(type)}>
      <code>{type}</code><span>{names.join('、')}</span><Search size={13} />
    </button>)}
  </div>;
}

interface GraphProps {
  model: AtlasModel;
  item: Definition;
  choose: Choose;
  searchType: (type: string) => void;
}

export function AtlasGraph({ model, item, choose, searchType }: GraphProps) {
  const [overview, setOverview] = useState(false);
  const { dependencies, dependents, missing } = model.adjacent.get(item.key)!;
  const connected = !!(dependencies.length || dependents.length);

  function inspect(node: Definition) {
    setOverview(false);
    choose(node);
  }

  return <>
    <div className="atlas-modes" role="group" aria-label="图谱视图">
      <button type="button" aria-pressed={!overview} onClick={() => setOverview(false)}><GitFork size={14} />当前定义</button>
      <button type="button" aria-pressed={overview} disabled={!model.links.length} onClick={() => setOverview(true)}>
        <ListTree size={15} />依赖总览
      </button>
    </div>
    {overview ? <div className="atlas-links">
      <div><span>依赖方</span><span>所需组件</span></div>
      {model.links.map(({ source, target }) => <div key={`${source.key}/${target.key}`}>
        <button type="button" onClick={() => inspect(source)} aria-pressed={item === source}><NodeLabel item={source} /></button>
        <ArrowRight size={18} />
        <button type="button" onClick={() => inspect(target)} aria-pressed={item === target}><NodeLabel item={target} /></button>
      </div>)}
    </div> : <div className="atlas-canvas">
      <Neighbors nodes={dependents} incoming choose={inspect} />
      <div className="atlas-focus" aria-live="polite">
        <span><KindIcon kind={item.kind} />{categories[item.kind]}{item.component && ` #${item.component.id}`}</span>
        <NodeLabel item={item} />
      </div>
      <Neighbors nodes={dependencies} choose={inspect} />
      {!!missing.length && <span className="error">未找到依赖组件 {missing.map(id => `#${id}`).join('、')}</span>}
      {!connected && <>
        <span>{item.component ? '未发现直接依赖或被依赖项' : '编译摘要未提供组件依赖信息'}</span>
        <Types item={item} search={searchType} />
      </>}
    </div>}
    {(overview || connected) && <div className="atlas-legend">
      <ArrowRight size={16} />箭头指向所需组件，点击定义查看详情
    </div>}
  </>;
}
