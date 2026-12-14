import type {
  CardItem,
  CardKind,
  CreationForm,
  OverviewData,
  SaveDetail,
  SaveNodeDetail,
  SaveSummary,
  StoryItem,
  WorldItem,
} from './types';

type TokenPrompt = (invalid: boolean) => Promise<string | null>;

let promptToken: TokenPrompt | undefined;
let token: string | null = '';
let pendingToken: Promise<void> | undefined;

export function onTokenRequired(prompt: TokenPrompt) {
  promptToken = prompt;
  return () => { promptToken = undefined; };
}

// 同一批 401 共用一次输入；迟到的响应不能使新令牌失效。
async function fetchApi(path: string, options: RequestInit): Promise<Response> {
  while (true) {
    options.signal?.throwIfAborted();
    const sent = token;
    const headers = new Headers(options.headers);
    if (sent) headers.set('Authorization', `Bearer ${sent}`);
    const res = await fetch(`/api/v1${path}`, { ...options, headers, cache: 'no-store' });
    if (res.status !== 401) return res;
    await res.body?.cancel();
    options.signal?.throwIfAborted();
    if (sent === token && promptToken) {
      pendingToken ??= promptToken(!!sent).then((value) => {
        token = value;
        pendingToken = undefined;
      });
      await pendingToken;
    }
    if (!token || !promptToken) throw new Error('需要访问令牌');
  }
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetchApi(path, { headers: { 'Content-Type': 'application/json' }, ...options });
  const text = await res.text();
  let body: any = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = { detail: text };
  }
  if (!res.ok) {
    throw new Error(body?.detail || `HTTP ${res.status}`);
  }
  return body as T;
}

// EventSource 不能附带 Authorization，使用同一请求入口读取 SSE。
async function readEvents(signal: AbortSignal, onSync: () => void) {
  const res = await fetchApi('/events', { signal, headers: { Accept: 'text/event-stream' } });
  if (!res.ok || !res.body || !res.headers.get('content-type')?.startsWith('text/event-stream')) {
    await res.body?.cancel();
    return;
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  while (!signal.aborted) {
    const { done, value } = await reader.read();
    if (done) return;
    const frames = (buffer + value).split(/\r?\n\r?\n/);
    buffer = frames.pop()!;
    for (const frame of frames) {
      const data = frame.split(/\r?\n/).filter((line) => line.startsWith('data:'))
        .map((line) => line.slice(5)).join('\n');
      if (!data) continue;
      try {
        const event = JSON.parse(data);
        if (event?.type === 'changed' || event?.type === 'ready') onSync();
      } catch {
        // 忽略单条无法解析的消息。
      }
    }
  }
}

export function subscribeEvents(onSync: () => void) {
  const controller = new AbortController();
  let retry: number | undefined;
  let refresh: number | undefined;
  let delay = 1000;

  const scheduleSync = () => {
    if (controller.signal.aborted || refresh !== undefined) return;
    refresh = window.setTimeout(() => {
      refresh = undefined;
      onSync();
    }, 400);
  };

  const connect = async () => {
    const start = Date.now();
    try {
      await readEvents(controller.signal, scheduleSync);
    } catch {
      // 断网和正常 EOF 都需要重连，短连接即使收到 ready 也要退避。
    }
    if (controller.signal.aborted) return;
    if (Date.now() - start > 30000) delay = 1000;
    retry = window.setTimeout(connect, delay);
    delay = Math.min(delay * 2, 30000);
  };
  connect();
  return () => {
    controller.abort();
    clearTimeout(retry);
    clearTimeout(refresh);
  };
}

export const api = {
  overview: () => request<OverviewData>('/overview'),

  // Cards & Presets
  listCards: (kind: CardKind) => request<{ items: CardItem[] }>(`/cards?kind=${kind}`),
  createCard: (kind: CardKind, id: string, payload: { raw?: string; data?: Record<string, any> }) =>
    request<CardItem>(`/cards?kind=${kind}`, { method: 'POST', body: JSON.stringify({ id, ...payload }) }),
  saveCard: (kind: CardKind, id: string, payload: { raw?: string; data?: Record<string, any> }) =>
    request<CardItem>(`/cards/${encodeURIComponent(id)}?kind=${kind}`, { method: 'PUT', body: JSON.stringify(payload) }),
  validateCard: (kind: CardKind, id: string, payload: { raw?: string; data?: Record<string, any> }) =>
    request<{ valid: boolean; errors: string[]; data: any; raw: string }>(
      `/cards/${encodeURIComponent(id)}/validate?kind=${kind}`,
      { method: 'POST', body: JSON.stringify(payload) },
    ),
  deleteCard: (kind: CardKind, id: string) =>
    request<{ ok: boolean }>(`/cards/${encodeURIComponent(id)}?kind=${kind}`, { method: 'DELETE' }),
  exportTavern: (kind: CardKind, id: string) =>
    request<Record<string, any>>(`/cards/${encodeURIComponent(id)}/tavern?kind=${kind}`),

  // Worlds
  listWorlds: () => request<{ items: WorldItem[] }>('/worlds'),
  createWorld: (id: string, name: string, currency: string | null) =>
    request<WorldItem>('/worlds', { method: 'POST', body: JSON.stringify({ id, name, currency }) }),
  saveWorldFile: (worldId: string, fileKind: 'world' | 'lorebook' | 'scenes', payload: { raw?: string; data?: Record<string, any> }) =>
    request(`/worlds/${encodeURIComponent(worldId)}/${fileKind}`, { method: 'PUT', body: JSON.stringify(payload) }),
  validateWorldFile: (worldId: string, fileKind: 'world' | 'lorebook' | 'scenes', payload: { raw?: string; data?: Record<string, any> }) =>
    request<{ valid: boolean; errors: string[]; data: any; raw: string }>(
      `/worlds/${encodeURIComponent(worldId)}/${fileKind}/validate`,
      { method: 'POST', body: JSON.stringify(payload) },
    ),
  simulateLorebook: (worldId: string, query: string) =>
    request<{ matches: any[] }>(`/worlds/${encodeURIComponent(worldId)}/lorebook/simulate`, {
      method: 'POST',
      body: JSON.stringify({ query }),
    }),
  deleteWorld: (worldId: string) =>
    request<{ ok: boolean }>(`/worlds/${encodeURIComponent(worldId)}`, { method: 'DELETE' }),

  // Stories
  listStories: () => request<{ items: StoryItem[] }>('/stories'),
  createStory: (id: string, payload: { raw?: string; data?: Record<string, any> }) =>
    request<StoryItem>('/stories', { method: 'POST', body: JSON.stringify({ id, ...payload }) }),
  saveStory: (id: string, payload: { raw?: string; data?: Record<string, any> }) =>
    request<StoryItem>(`/stories/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify(payload) }),
  validateStory: (id: string, payload: { raw?: string; data?: Record<string, any> }) =>
    request<{ valid: boolean; errors: string[]; data: any; raw: string; component_fields: StoryItem['component_fields'] }>(
      `/stories/${encodeURIComponent(id)}/validate`,
      { method: 'POST', body: JSON.stringify(payload) },
    ),
  deleteStory: (id: string) =>
    request<{ ok: boolean }>(`/stories/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  storyForm: (id: string, start?: string, player?: string) => {
    const qs = new URLSearchParams();
    if (start) qs.set('start', start);
    if (player) qs.set('player', player);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<CreationForm>(`/stories/${encodeURIComponent(id)}/form${suffix}`);
  },

  // Saves & Storylines
  listSaves: (signal?: AbortSignal) => request<{ active_slot: string | null; saves: SaveSummary[] }>('/saves', { signal }),
  getSave: (name: string, signal?: AbortSignal) => request<SaveDetail>(`/saves/${encodeURIComponent(name)}`, { signal }),
  getSaveNode: (name: string, nodeId: number) =>
    request<SaveNodeDetail>(`/saves/${encodeURIComponent(name)}/nodes/${nodeId}`),
  diffSaveNodes: (name: string, left: number, right: number) =>
    request<{ left: number; right: number; diffs: string[] }>(
      `/saves/${encodeURIComponent(name)}/diff?left=${left}&right=${right}`,
    ),
  createSave: (payload: {
    name: string;
    story_id: string;
    start?: string;
    player?: string;
    control?: string;
    answers?: Record<string, any>;
    seed?: number | null;
    switch_to?: boolean;
  }) => request<SaveDetail>('/saves/new', { method: 'POST', body: JSON.stringify(payload) }),
  switchSave: (name: string) =>
    request<{ active_slot: string }>(`/saves/${encodeURIComponent(name)}/switch`, { method: 'POST' }),
  checkoutBranch: (name: string, branch: string) =>
    request<SaveDetail>(`/saves/${encodeURIComponent(name)}/checkout`, {
      method: 'POST',
      body: JSON.stringify({ branch }),
    }),
  forkBranch: (name: string, branch: string, node_id?: number) =>
    request<SaveDetail>(`/saves/${encodeURIComponent(name)}/fork`, {
      method: 'POST',
      body: JSON.stringify({ branch, node_id }),
    }),
  tagNode: (name: string, tag: string, node_id?: number) =>
    request<SaveDetail>(`/saves/${encodeURIComponent(name)}/tag`, {
      method: 'POST',
      body: JSON.stringify({ tag, node_id }),
    }),
  undoSave: (name: string) =>
    request<SaveDetail>(`/saves/${encodeURIComponent(name)}/undo`, { method: 'POST' }),
  copySave: (name: string, target_name: string, node_id?: number) =>
    request<SaveDetail>(`/saves/${encodeURIComponent(name)}/copy`, {
      method: 'POST',
      body: JSON.stringify({ target_name, node_id }),
    }),
  controlSave: (name: string, who: string) =>
    request<SaveDetail>(`/saves/${encodeURIComponent(name)}/control`, {
      method: 'POST',
      body: JSON.stringify({ who }),
    }),
  deleteSave: (name: string) =>
    request<{ active_slot: string | null; saves: SaveSummary[] }>(`/saves/${encodeURIComponent(name)}`, {
      method: 'DELETE',
    }),
};
