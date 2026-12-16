import { useEffect, useState, type ReactNode } from 'react';
import { api, ApiError } from '../api';
import type { SaveTimelinePage } from '../types';

interface Browse {
  save?: string;
  initial?: SaveTimelinePage;
  ancestor?: number;
  search: string;
  // 仅保留回退所需的游标。详情自带的首页升序，后续页保持接口返回的倒序。
  cursors: string[];
}

export function useTimeline({ save, initial, startAncestor, limit }: {
  save?: string; initial?: SaveTimelinePage; startAncestor?: number; limit?: number;
}) {
  const first: Browse = { save, initial, ancestor: startAncestor, search: '', cursors: [] };
  const [browse, setBrowse] = useState(first);
  const [result, setResult] = useState<{ browse: Browse; page?: SaveTimelinePage; error?: Error }>();
  // 详情刷新时，旧游标即使档名相同也不能复用。
  if (browse.save !== save || browse.initial !== initial) {
    setBrowse(browse.save === save ? { ...browse, initial, cursors: [] } : first);
    setResult(undefined);
  }
  const { search, ancestor, cursors } = browse;
  const cursor = cursors.at(-1);
  const q = search.trim().replace(/^#(?=\d+$)/, '');
  const cached = !cursor && !q && ancestor === undefined ? initial : undefined;
  const reply = result?.browse === browse ? result : undefined;
  const page = cached ?? reply?.page;
  const error = reply?.error;

  useEffect(() => {
    if (!save || cached) return;
    const controller = new AbortController();
    const { signal } = controller;
    const load = () => api.getSaveTimeline(save, { cursor, ancestor, q, limit }, signal)
      .then(page => { if (!signal.aborted) setResult({ browse, page }); })
      .catch(error => { if (!signal.aborted) setResult({ browse, error }); });
    const timer = window.setTimeout(load, q && !cursor ? 250 : 0);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [save, cached, browse, cursor, ancestor, q, limit]);

  return {
    page, error, search, ancestor, index: cursors.length,
    rejected: !!cursor && error instanceof ApiError && [400, 409, 410, 422].includes(error.status),
    setSearch: (search: string) => setBrowse({ ...browse, search, cursors: [] }),
    setAncestor: (ancestor?: number, search = browse.search) => setBrowse({ ...browse, ancestor, search, cursors: [] }),
    retry: () => setBrowse({ ...browse }),
    reset: () => setBrowse({ ...browse, cursors: [] }),
    previous: () => setBrowse({ ...browse, cursors: cursors.slice(0, -1) }),
    next: () => {
      if (page?.next_cursor) setBrowse({ ...browse, cursors: [...cursors, page.next_cursor] });
    },
  };
}

export function TimelinePager({ timeline, refresh, children }: {
  timeline: ReturnType<typeof useTimeline>;
  refresh?: () => void;
  children: ReactNode;
}) {
  const { page, error, index, rejected } = timeline;
  return <>
    <div className="toolbar-left at-row at-controls">
      {children}
      <input className="input" type="search" aria-label="搜索时间线" placeholder="搜索输入、摘要、地点或标签"
        style={{ flex: '1 1 180px', minWidth: 0 }} value={timeline.search} onChange={e => timeline.setSearch(e.target.value)} />
    </div>
    {error ? <div role="alert" className="alert alert-error toolbar-left">
      读取时间线失败：{error.message}
      {rejected ? <span>游标可能已过期，请重新加载首页。</span>
        : <button className="btn btn-sm" onClick={timeline.retry}>重试</button>}
      {index > 0 && <button className="btn btn-sm" onClick={refresh ?? timeline.reset}>重新加载首页</button>}
    </div> : !page ? <div role="status" className="muted">读取时间线…</div> : <>
      <div className="toolbar-left at-row">
        <span className="muted">本页 {page.nodes.length} 个节点</span>
        {(index > 0 || page.next_cursor) && <>
          {index > 1 && <button className="btn btn-sm" onClick={timeline.reset}>首页</button>}
          <button className="btn btn-sm" disabled={!index} onClick={timeline.previous}>上一页</button>
          <span>第 {index + 1} 页</span>
          <button className="btn btn-sm" disabled={!page.next_cursor} onClick={timeline.next}>下一页</button>
        </>}
      </div>
      {!page.nodes.length && <div className="muted">{page.next_cursor ? '本页无匹配，可继续下一页' : '本页没有匹配的历史节点'}</div>}
    </>}
  </>;
}
