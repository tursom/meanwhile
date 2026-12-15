import { useState } from 'react';
import { Play, Search, X } from 'lucide-react';
import { request } from '../api';
import { SchemaForm, fieldLabel } from './SchemaForm';
import { requiresExecution } from './execution';

type Data = Record<string, any>;
export type Context = {
  save: string;
  branch: string;
  node: number;
  step: number;
  version: string;
  original_input?: string;
  rendered: string;
  snapshot: Data;
  turn_schema: Data;
  catalog?: Data;
  author_schema: Data;
  queries: string[];
  types: Data;
  perceptions: Data;
  panel: Data[];
};
type EditorProps = { ctx: Context; draft: Data; onDraft: (d: Data) => void; base: string; regenerate: boolean };

export function Json({ value }: { value: unknown }) {
  return <pre className="json-pre">{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</pre>;
}

export function Operations({ ctx, draft, onDraft }: EditorProps) {
  const [filter, setFilter] = useState('');
  const schema = ctx.turn_schema;
  return (
    <div className="st-stack">
      <label className="st-inline">
        <Search size={16} />
        <input
          className="input"
          placeholder="筛选回合操作"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
      </label>
      {Object.keys(schema.properties)
        .filter(k => !requiresExecution(ctx.catalog?.operations) || k === 'actions')
        .filter((k) => `${fieldLabel(k)} ${k}`.includes(filter.trim()) && !['input', 'minutes'].includes(k))
        .map((k) => {
          const active = Object.hasOwn(draft, k);
          return (
            <details className="st-detail" key={k}>
              <summary>
                {fieldLabel(k)} <small>{k}</small> {active && <span className="badge badge-accent">已加入</span>}
              </summary>
              <div className="st-stack">
                <SchemaForm
                  schema={schema}
                  snapshot={ctx.snapshot}
                  path={[k]}
                  value={draft[k]}
                  onChange={(v) => onDraft({ ...draft, [k]: v })}
                />
                {active && k !== 'narration' && (
                  <button
                    className="btn btn-sm"
                    onClick={() => {
                      const d = { ...draft };
                      delete d[k];
                      onDraft(d);
                    }}
                  >
                    <X size={14} />
                    移除{fieldLabel(k)}
                  </button>
                )}
              </div>
            </details>
          );
        })}
    </div>
  );
}

const examples: Record<string, string> = {
  graph: 'effects',
  views: 'list',
  types: 'list',
  diff: '1 2',
  panel: '--json',
  history: '--limit 10',
};
const graphQueries = [
  'effects',
  'memories',
  'simulation',
  'outcomes',
  'gc --dry-run',
  'properties world',
  'parts world',
  'neighbors world',
  'path',
  'preview --brief',
  'preview --director',
];

function parameters(spec?: Data): Data[] {
  return Array.isArray(spec?.parameters) ? spec.parameters.filter((p: Data) => typeof p?.name === 'string') : [];
}

export function queryOptions(ctx: Pick<Context, 'catalog' | 'queries'>) {
  const operations = ctx.catalog?.format === 'studio/1' ? ctx.catalog.operations : undefined;
  const legacy = operations === undefined;
  const specs = operations?.queries ?? {};
  const commands = ctx.queries.filter(name => legacy || (Object.hasOwn(specs, name) && Array.isArray(specs[name]?.parameters)));
  const graph = commands.includes('graph');
  const sub = graph ? specs.graph?.subcommands : undefined;
  const flags = (spec: Data) => parameters(spec).map(p => p.name);
  const shortcuts = (cmd: string): string[] => {
    if (legacy) return cmd === 'graph' ? graphQueries : [];
    return Object.entries<Data>(specs[cmd]?.subcommands ?? {}).flatMap(([name, spec]) => {
      if (!Array.isArray(spec?.parameters)) return [];
      const required = parameters(spec).filter(p => p.required).map(p => p.name === 'source' ? 'world' : p.name);
      const examples = [[name, ...required].join(' ')];
      if (cmd === 'graph' && name === 'preview') {
        for (const flag of ['--brief', '--director']) if (flags(spec).includes(flag)) examples.push(`${name} ${flag}`);
      }
      return examples;
    });
  };
  const filters = ['--target', '--subject', '--event'].filter(f => graph && (legacy ||
    (flags(specs.graph).includes('--node') && flags(sub?.simulation).includes(f))));
  return { commands, shortcuts, filters, specs, legacy, director: graph && (legacy || flags(sub?.preview).includes('--director')),
    regenerate: legacy || flags(sub?.preview).includes('--regenerate') };
}

export function Console({ base, ctx, draft, regenerate }: EditorProps) {
  const options = queryOptions(ctx);
  const [selected, setCmd] = useState('context');
  const cmd = options.commands.includes(selected) || selected === 'schema' ? selected : 'context';
  const shortcuts = options.shortcuts(cmd);
  const [args, setArgs] = useState('');
  const [result, setResult] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  async function run() {
    setBusy(true);
    try {
      if (cmd === 'context') {
        const res = await request<Data>(
          `${base}/context?${new URLSearchParams({ keywords: args, regenerate: String(regenerate) })}`,
        );
        setResult(res.text);
      } else if (cmd === 'schema') setResult(ctx.turn_schema);
      else {
        const parts: string[] = args.trim().startsWith('[')
          ? JSON.parse(args)
          : args.trim().split(/\s+/).filter(Boolean);
        if (!Array.isArray(parts) || parts.some(p => typeof p !== 'string')) throw Error('查询参数必须是字符串数组。');
        const subcommand = parts.find((p, i) => !p.startsWith('-') && !['--node', '--tag', '--step'].includes(parts[i - 1]));
        const preview = cmd === 'graph' && subcommand === 'preview';
        if (preview && !options.legacy && (!options.specs.graph?.subcommands?.preview ||
            (parts.includes('--director') && !options.director) || (regenerate && !options.regenerate))) {
          throw Error('当前服务不支持此预演。');
        }
        if (preview && regenerate && !parts.includes('--regenerate')) parts.push('--regenerate');
        const res = await request<Data>(`${base}/query`, {
          method: 'POST',
          body: JSON.stringify({
            command: cmd,
            args: parts,
            structured: true,
            draft: preview
              ? parts.includes('--director')
                ? { input: draft.input, minutes: draft.minutes }
                : draft
              : undefined,
          }),
        });
        setResult(res.data ?? res.text);
      }
    } catch (ex: any) {
      setResult(ex.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="st-stack">
      <div className="st-inline">
        <select
          className="select"
          aria-label="引擎查询"
          value={cmd}
          onChange={(e) => {
            setCmd(e.target.value);
            const name = e.target.value;
            const choices = options.shortcuts(name);
            const example = examples[name] ?? '';
            const supported = options.legacy || choices.includes(example) || (!choices.length &&
              (!example.startsWith('--') || parameters(options.specs[name]).some(p => p.name === example.split(' ')[0])));
            setArgs(supported ? example : choices[0] ?? '');
            setResult(undefined);
          }}
        >
          {['context', ...options.commands, 'schema'].map((q) => (
            <option key={q}>{q}</option>
          ))}
        </select>
        {cmd !== 'schema' && (
          <input
            className="input"
            aria-label="查询参数"
            placeholder={cmd === 'context' ? '关键词' : '参数或字符串数组'}
            value={args}
            onChange={(e) => setArgs(e.target.value)}
            onKeyDown={(e) => {
              if (!busy && e.key === 'Enter') void run();
            }}
          />
        )}
        <button className="btn" disabled={busy} onClick={run}>
          <Play size={14} />
          查询
        </button>
      </div>
      {shortcuts.length > 0 && (
        <div className="chip-list">
          {shortcuts.map((s) => (
            <button className="btn btn-sm" key={s} onClick={() => setArgs(s)}>
              {s}
            </button>
          ))}
        </div>
      )}
      {!options.legacy && options.commands.includes(cmd) && <small>
        {[...parameters(options.specs[cmd]), ...parameters(options.specs[cmd]?.subcommands?.[args.trim().split(/\s+/)[0]])]
          .map(p => `${p.name}${p.required ? ' *' : ''}${Array.isArray(p.choices) ? ` (${p.choices.join(' / ')})` : ''}`).join(' · ')}
      </small>}
      {regenerate && <small>普通查询基于分支头，context 与回合预演基于父节点。</small>}
      {result !== undefined && <Json value={result} />}
    </div>
  );
}

export function Simulation({ ctx, draft, onDraft, base, regenerate }: EditorProps) {
  const options = queryOptions(ctx);
  const execution = requiresExecution(ctx.catalog?.operations);
  const directorAvailable = !execution && options.director && (!regenerate || options.regenerate);
  const [selected, setFilter] = useState(options.filters[0]);
  const filter = options.filters.includes(selected) ? selected : options.filters[0];
  const [ref, setRef] = useState(filter === '--target' ? 'world' : '');
  const [result, setResult] = useState<any>();
  const [busy, setBusy] = useState(false);
  const binding = JSON.stringify([draft.input, draft.minutes]);
  async function query(director: boolean) {
    if (director ? !directorAvailable : !filter) return;
    setBusy(true);
    try {
      const response = await request<Data>(base + '/query', {
        method: 'POST',
        body: JSON.stringify({
          command: 'graph',
          structured: true,
          args: director
            ? ['preview', '--director', ...(regenerate ? ['--regenerate'] : [])]
            : ['--node', String(ctx.node), 'simulation', filter, ref],
          draft: director ? { input: draft.input, minutes: draft.minutes } : undefined,
        }),
      });
      const data = response.data ?? JSON.parse(response.text);
      if (director && data.version !== ctx.version) throw Error('版本已变化，请重新读取工作台。');
      setResult({ data, binding, director });
    } catch (ex: any) {
      setResult({ data: ex.message });
    } finally {
      setBusy(false);
    }
  }
  const replies = draft.simulation?.director_replies || {};
  const tasks: Data[] =
    result?.director && result.binding === binding ? result.data.simulation?.director?.requests || [] : [];
  return (
    <div className="st-stack">
      <div className="st-inline">
        <strong>世界分钟 {ctx.snapshot.world.elapsed_minutes}</strong>
        {directorAvailable && <button className="btn btn-sm" disabled={busy} onClick={() => query(true)}>
          查看导演任务
        </button>}
      </div>
      {filter && <div className="st-inline">
        <select
          aria-label="模拟查询"
          className="select"
          value={filter}
          onChange={(e) => {
            setFilter(e.target.value);
            setRef('');
          }}
        >
          {options.filters.map(key => <option value={key} key={key}>
            {key === '--target' ? '宏观场与约束' : key === '--subject' ? '人物信念' : '因果事件'}
          </option>)}
        </select>
        <input
          className="input"
          value={ref}
          placeholder={
            filter === '--subject' ? 'character:实例ID' : filter === '--event' ? '事件 ID' : 'scene:场景ID'
          }
          onChange={(e) => setRef(e.target.value)}
        />
        <button className="btn" disabled={busy || !ref} onClick={() => query(false)}>
          <Search size={14} />
          查询
        </button>
      </div>}
      {directorAvailable && tasks.map((task) => (
        <div className="st-inline" key={task.task_id}>
          <code>{task.task_id}</code>
          {['无事发生', '填写事件'].map((name, i) => (
            <button
              key={name}
              className="btn btn-sm"
              disabled={Object.hasOwn(replies, task.task_id)}
              onClick={() =>
                onDraft({
                  ...draft,
                  simulation: {
                    ...draft.simulation,
                    director_replies: {
                      ...replies,
                      [task.task_id]: i ? { events: [{ event_id: '', facts: { summary: '' } }] } : null,
                    },
                  },
                })
              }
            >
              {name}
            </button>
          ))}
        </div>
      ))}
      {result && (
        <Json
          value={result.director && result.binding !== binding ? '输入或时长已变化，请重新查询' : result.data}
        />
      )}
      {!execution && <>
        <strong>模拟变更</strong>
        <SchemaForm
          schema={ctx.turn_schema}
          path={['simulation']}
          snapshot={ctx.snapshot}
          value={draft.simulation}
          onChange={(simulation) => onDraft({ ...draft, simulation })}
        />
      </>}
    </div>
  );
}
