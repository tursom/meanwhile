import type {
  BundleInput,
  Casting,
  CastingCatalog,
  CastingPreview,
  CreationForm,
  ImportInput,
  PackageEdit,
  PlanInput,
  ProfileLock,
  PublishInput,
  PublishPreview,
  ResourceLibrary,
  SaveDetail,
  SaveNodeDetail,
  SaveSummary,
  StoryItem,
  ValidationStatus,
  WorkshopPlan,
  WorkshopProfiles,
  WorkshopSearch,
  WorkshopSecurity,
  WorkshopSite,
  WorkshopUpdates,
} from './types';

type TokenPrompt = (invalid: boolean) => Promise<string | null>;
type Presets = { presets: Record<string, Casting> };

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

export class ApiError extends Error {
  readonly status: number;
  constructor(message: string, status: number) { super(message); this.status = status; }
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetchApi(path, { headers: { 'Content-Type': 'application/json' }, ...options });
  const text = await res.text();
  let body: any = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = { detail: text };
  }
  if (!res.ok) {
    const detail = body?.detail;
    const message = Array.isArray(detail)
      ? detail.map(e => `${e.loc?.join('.') || ''}: ${e.msg}`).join('\n')
      : detail;
    throw new ApiError(message || `HTTP ${res.status}`, res.status);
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

function storyQuery(lock?: ProfileLock, start?: string, player?: string) {
  const query = new URLSearchParams();
  if (start) query.set('start', start);
  if (player) query.set('player', player);
  if (lock) {
    query.set('profile_id', lock.profile_id);
    query.set('lock_id', lock.lock_id);
  }
  return query.size ? `?${query}` : '';
}

function workshopLockPath({ profile_id, lock_id }: ProfileLock, action: 'updates' | 'export' | 'repair' | 'transfer') {
  return `/workshop/profiles/${encodeURIComponent(profile_id)}/${action}?${new URLSearchParams({ lock_id })}`;
}

export const api = {
  typeInstall: (save: string, branch: string, packages: string[], confirmation?: {
    version: string; approval: string; request_id: string;
  }) => {
    const path = `/saves/${encodeURIComponent(save)}/branches/${encodeURIComponent(branch)}/author`;
    const draft = { intent: `安装类型包：${packages.join('、')}`, operations: [{ op: 'install_types', packages }] };
    return request<{
      save: string; branch: string; node: number; version: string; approval?: string;
      installed_types: Record<string, { version: string; declarations: string[] }>;
    }>(`${path}/${confirmation ? 'apply' : 'preview'}`, {
      method: 'POST', body: JSON.stringify({ draft, ...confirmation }),
    });
  },
  listResources: (signal?: AbortSignal) => request<ResourceLibrary>('/resources', { signal }),
  createPackage: ({ revision, name }: { revision: string; name: string }) =>
    request<ResourceLibrary & { created_package: string }>('/resources', {
      method: 'POST', body: JSON.stringify({ revision, name }),
    }),
  validatePackage: (id: string, payload: PackageEdit) =>
    request<ValidationStatus>(`/resources/${encodeURIComponent(id)}/validate`, {
      method: 'POST', body: JSON.stringify(payload),
    }),
  savePackage: (id: string, payload: PackageEdit) =>
    request<ResourceLibrary>(`/resources/${encodeURIComponent(id)}`, {
      method: 'PUT', body: JSON.stringify(payload),
    }),

  // Workshop
  workshopProfiles: (signal?: AbortSignal) => request<WorkshopProfiles>('/workshop/profiles', { signal }),
  checkSource: (name: string, signal: AbortSignal) => request<WorkshopSite>(`/workshop/sources/${encodeURIComponent(name)}/check`, { signal }),
  saveSource: (name: string, url: string, expected_url?: string) => request<WorkshopProfiles>(`/workshop/sources/${encodeURIComponent(name)}`, {
    method: 'PUT', body: JSON.stringify({ url, expected_url }),
  }),
  removeSource: (name: string, expected_url: string) => request<WorkshopProfiles>(`/workshop/sources/${encodeURIComponent(name)}`, {
    method: 'DELETE', body: JSON.stringify({ expected_url }),
  }),
  workshopExport: (lock: ProfileLock, signal?: AbortSignal, action: 'export' | 'transfer' = 'export') =>
    request<ImportInput['document']>(workshopLockPath(lock, action), { signal }),
  workshopUpdates: (lock: ProfileLock, signal?: AbortSignal) =>
    request<WorkshopUpdates>(workshopLockPath(lock, 'updates'), { signal }),
  repairWorkshop: (lock: ProfileLock) => request<{ restored?: number }>(workshopLockPath(lock, 'repair'), {
    method: 'POST', body: JSON.stringify({ confirm: true }),
  }),
  trustWorkshop: (package_id: string, issuer: string, basis: string) => request<unknown>('/workshop/trust', {
    method: 'POST', body: JSON.stringify({ package_id, issuer, confirm: true, basis }),
  }),
  previewImport: (input: ImportInput) => request<WorkshopPlan>(input.document.format === 'meanwhile.transfer/1'
    ? '/workshop/transfer/preview' : '/workshop/import/preview', {
    method: 'POST', body: JSON.stringify(input),
  }),
  workshopSearch: (source: string, q: string, cursor: string, signal?: AbortSignal) =>
    request<WorkshopSearch>(`/workshop/search?${new URLSearchParams({ source, q, cursor })}`, { signal }),
  workshopPlan: (input: PlanInput) => request<WorkshopPlan>('/workshop/plans', {
    method: 'POST', body: JSON.stringify(input),
  }),
  applyWorkshopPlan: (id: string) => request<unknown>(`/workshop/plans/${encodeURIComponent(id)}/apply`, {
    method: 'POST', body: '{}',
  }),
  previewPublish: (input: PublishInput) => request<PublishPreview>('/workshop/publish/preview', {
    method: 'POST', body: JSON.stringify(input),
  }),
  previewBundle: (input: BundleInput) => request<PublishPreview>('/workshop/bundles/preview', {
    method: 'POST', body: JSON.stringify(input),
  }),
  attestPublish: (id: string, attestations: Record<string, unknown>[]) =>
    request<{ plan_id: string; security: WorkshopSecurity }>(`/workshop/publish/${encodeURIComponent(id)}/attest`, {
      method: 'POST', body: JSON.stringify({ attestations }),
    }),
  confirmPublish: (id: string) => request<{ status: string }>(`/workshop/publish/${encodeURIComponent(id)}/confirm`, {
    method: 'POST', body: '{}',
  }),

  // Save creation
  listStories: (signal?: AbortSignal, lock?: ProfileLock) =>
    request<{ items: StoryItem[] }>(`/stories${storyQuery(lock)}`, { signal }),
  storyForm: (id: string, start?: string, player?: string, signal?: AbortSignal, lock?: ProfileLock) =>
    request<CreationForm>(`/stories/${encodeURIComponent(id)}/form${storyQuery(lock, start, player)}`, { signal }),
  castingCatalog: (id: string, start: string, signal?: AbortSignal, lock?: ProfileLock) =>
    request<CastingCatalog>(`/stories/${encodeURIComponent(id)}/casting${storyQuery(lock, start)}`, { signal }),
  previewCasting: (id: string, payload: Partial<ProfileLock> & {
    start?: string; player?: string; answers?: Record<string, unknown>; seed?: number; casting: Casting;
    inspect?: true;
  }, signal?: AbortSignal) => request<CastingPreview>(`/stories/${encodeURIComponent(id)}/casting/preview`, {
    method: 'POST', body: JSON.stringify(payload), signal,
  }),
  castingPresets: (signal?: AbortSignal) => request<Presets>('/casting-presets', { signal }),
  saveCastingPreset: (name: string, casting: Casting, overwrite?: boolean) => request<Presets>('/casting-presets', {
    method: 'POST', body: JSON.stringify({ name, casting, overwrite }),
  }),
  deleteCastingPreset: (name: string) => request<Presets>(`/casting-presets/${encodeURIComponent(name)}`, {
    method: 'DELETE',
  }),

  // Saves & Storylines
  listSaves: (signal?: AbortSignal) => request<{ active_slot: string | null; saves: SaveSummary[] }>('/saves', { signal }),
  getSave: (name: string, signal?: AbortSignal) => request<SaveDetail>(`/saves/${encodeURIComponent(name)}`, { signal }),
  getSaveNode: (name: string, nodeId: number) =>
    request<SaveNodeDetail>(`/saves/${encodeURIComponent(name)}/nodes/${nodeId}`),
  diffSaveNodes: (name: string, left: number, right: number) =>
    request<{ left: number; right: number; diffs: string[] }>(
      `/saves/${encodeURIComponent(name)}/diff?left=${left}&right=${right}`,
    ),
  createSave: (payload: Partial<ProfileLock> & {
    name: string;
    story_id: string;
    start?: string;
    player?: string;
    control?: string;
    answers?: Record<string, any>;
    seed?: number | null;
    casting?: Casting;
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
