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
  SaveTimelinePage,
  StoryItem,
  ValidationStatus,
  WorkshopPlan,
  WorkshopProfiles,
  WorkshopSearch,
  WorkshopSecurity,
  WorkshopSite,
  WorkshopUpdates,
} from './types';

type Presets = { presets: Record<string, Casting> };
export type AuthConfig = { mode: 'single' | 'multi'; local: boolean; registration: boolean; features: string[] };
export type Me = {
  deployment_id: string; user_id: string; login: string; display_name: string; role: 'user' | 'admin';
  credential_kind: 'session'; credential_id: string; login_method: 'local' | 'password'; expires_at: number;
};
type Session = { token: string; controller: AbortController; expires: number; close: (message: string) => void };
let session: Session | undefined;

export class ApiError extends Error {
  readonly status: number;
  constructor(message: string, status: number) { super(message); this.status = status; }
}

function send(path: string, options: RequestInit, token?: string) {
  const headers = new Headers(options.headers);
  if (options.body) headers.set('Content-Type', 'application/json');
  if (token) headers.set('Authorization', `Bearer ${token}`);
  return fetch(`/api/v1${path}`, { ...options, headers, cache: 'no-store', redirect: 'error' });
}

async function decode<T>(res: Response): Promise<T> {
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
      : typeof detail === 'string' ? detail : detail?.message || detail?.code || body?.message || body?.code;
    throw new ApiError(message || `HTTP ${res.status}`, res.status);
  }
  return body as T;
}

export async function authConfig(signal: AbortSignal) {
  return decode<AuthConfig>(await send('/auth/config', { signal }));
}

const sessionKey = 'meanwhile.admin.session';

function saveSessionToken(token?: string) {
  try {
    if (token) sessionStorage.setItem(sessionKey, token);
    else sessionStorage.removeItem(sessionKey);
  } catch {
    // 禁用浏览器存储时，当前页面仍可使用内存中的会话。
  }
}

export async function restoreSession(signal: AbortSignal, onClose: Session['close']) {
  let token: string | null;
  try { token = sessionStorage.getItem(sessionKey); } catch { return; }
  if (!token) return;
  if (!/^[A-Za-z0-9_-]+$/.test(token)) {
    saveSessionToken();
    return;
  }
  try {
    return await openSession(token, 'password', signal, onClose);
  } catch (ex) {
    signal.throwIfAborted();
    if (!(ex instanceof ApiError && [401, 403].includes(ex.status))) throw ex;
    saveSessionToken();
    onClose('会话已失效，请重新登录。');
  }
}

export async function signIn(method: 'login' | 'register' | 'activate' | 'local', body: object,
  signal: AbortSignal, onClose: Session['close']) {
  const { token, expires_at } = await decode<{ token: string; expires_at: number }>(
    await send(`/auth/${method}`, { method: 'POST', body: JSON.stringify(body), signal }));
  signal.throwIfAborted();
  if (!token || !(expires_at * 1000 > Date.now())) throw Error('登录会话无效');
  return openSession(token, method === 'local' ? 'local' : 'password', signal, onClose, expires_at);
}

async function openSession(token: string, method: Me['login_method'], signal: AbortSignal,
  onClose: Session['close'], expiresAt = Infinity) {
  const me = await decode<Me>(await send('/me', { signal }, token));
  signal.throwIfAborted();
  const expires = Math.min(expiresAt, me.expires_at) * 1000;
  if (me.credential_kind !== 'session' || me.login_method !== method || !(expires > Date.now()))
    throw new ApiError('登录会话无效', 401);
  const controller = new AbortController();
  const timer = setTimeout(() => close('会话已到期，请重新登录。'), expires - Date.now());
  function close(message: string) {
    if (session?.controller !== controller) return;
    session = undefined;
    saveSessionToken();
    clearTimeout(timer);
    controller.abort();
    onClose(message);
  }
  session = { token, controller, expires, close };
  saveSessionToken(method === 'password' ? token : undefined);
  return me;
}

export function signOut(passwordChanged = false) {
  if (!session) return;
  const { token, close } = session;
  close(passwordChanged ? '密码已修改，请重新登录。' : '已退出登录');
  // Logout is the only request that must outlive the local session.
  if (!passwordChanged) return send('/auth/logout', { method: 'POST', body: '{}', keepalive: true }, token)
    .then(res => { if (!res.ok && res.status !== 401) throw Error('退出未获服务端确认'); });
}

function checkSession() {
  if (session && Date.now() >= session.expires) session.close('会话已到期，请重新登录。');
  if (!session) throw new ApiError('请重新登录', 401);
  return session;
}

async function fetchApi(path: string, options: RequestInit) {
  const sent = checkSession();
  const lifetime = sent.controller.signal;
  const signal = options.signal ? AbortSignal.any([options.signal, lifetime]) : lifetime;
  const res = await send(path, { ...options, signal }, sent.token);
  signal.throwIfAborted();
  if (res.status === 401) sent.close('会话已失效，请重新登录。');
  signal.throwIfAborted();
  return { res, signal };
}

export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const { res, signal } = await fetchApi(path, options);
  const data = await decode<T>(res);
  signal.throwIfAborted();
  checkSession();
  return data;
}

// EventSource 不能附带 Authorization，使用同一请求入口读取 SSE。
async function readEvents(signal: AbortSignal, onSync: () => void) {
  const { res } = await fetchApi('/events', { signal, headers: { Accept: 'text/event-stream' } });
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
      const name = /^event:\s*(\S+)/m.exec(frame)?.[1];
      try {
        const type = name && name !== 'message' ? name : JSON.parse(data)?.type;
        if (['changed', 'ready', 'public_resources_changed'].includes(type)) onSync();
      } catch {
        // 忽略单条无法解析的消息。
      }
    }
  }
}

export function subscribeEvents(onSync: () => void) {
  const controller = new AbortController();
  const signal = AbortSignal.any([controller.signal, checkSession().controller.signal]);
  let retry: number | undefined;
  let refresh: number | undefined;
  let delay = 1000;

  const scheduleSync = () => {
    if (signal.aborted || refresh !== undefined) return;
    refresh = setTimeout(() => {
      refresh = undefined;
      if (!signal.aborted) onSync();
    }, 400);
  };

  const connect = async () => {
    const start = Date.now();
    try {
      await readEvents(signal, scheduleSync);
    } catch {
      // 断网和正常 EOF 都需要重连，短连接即使收到 ready 也要退避。
    }
    if (signal.aborted) return;
    if (Date.now() - start > 30000) delay = 1000;
    retry = setTimeout(connect, delay);
    delay = Math.min(delay * 2, 30000);
  };
  signal.addEventListener('abort', () => {
    clearTimeout(retry);
    clearTimeout(refresh);
  }, { once: true });
  connect();
  return () => controller.abort();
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

export function submissionPayload(version: string, submission: object) {
  const request_id = crypto.getRandomValues(new Uint32Array(4)).join('-');
  return JSON.stringify({ ...submission, version, request_id });
}

// Keep verification material out of drafts, receipts and replay payloads.
export async function confirmSubmission(path: string, payload: string, password?: string) {
  const original = JSON.parse(payload);
  const { confirmation } = await request<{ confirmation: string }>(path, {
    method: 'POST', body: JSON.stringify({ ...original, confirm: true, password }),
  });
  if (!confirmation) throw Error('服务未返回确认凭据，请重新预演。');
  return JSON.stringify({ ...original, confirmation });
}

export const api = {
  listResources: (signal?: AbortSignal) => request<ResourceLibrary>('/resources', { signal }),
  deletePackage: (id: string, revision: string) => request<void>(`/resources/${encodeURIComponent(id)}`, {
    method: 'DELETE', headers: { 'If-Match': `"${revision}"` },
  }),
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
    request<{ items: StoryItem[]; revision?: string }>(`/stories${storyQuery(lock)}`, { signal }),
  storyForm: (id: string, start?: string, player?: string, signal?: AbortSignal, lock?: ProfileLock) =>
    request<CreationForm>(`/stories/${encodeURIComponent(id)}/form${storyQuery(lock, start, player)}`, { signal }),
  castingCatalog: (id: string, start: string, signal?: AbortSignal, lock?: ProfileLock) =>
    request<CastingCatalog>(`/stories/${encodeURIComponent(id)}/casting${storyQuery(lock, start)}`, { signal }),
  previewCasting: (id: string, payload: Partial<ProfileLock> & {
    start?: string; player?: string; answers?: Record<string, unknown>; seed?: number; casting?: Casting; preset?: string;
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
  getSaveTimeline: (name: string, options: { limit?: number; cursor?: string; ancestor?: number; q?: string }, signal?: AbortSignal) => {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(options)) {
      if (value !== undefined && value !== '') query.set(key, String(value));
    }
    return request<SaveTimelinePage>(`/saves/${encodeURIComponent(name)}/timeline${query.size ? `?${query}` : ''}`, { signal });
  },
  getSaveNode: (name: string, nodeId: number, signal?: AbortSignal) =>
    request<SaveNodeDetail>(`/saves/${encodeURIComponent(name)}/nodes/${nodeId}`, { signal }),
  diffSaveNodes: (name: string, left: number, right: number, signal?: AbortSignal) =>
    request<{ left: number; right: number; diffs: string[] }>(
      `/saves/${encodeURIComponent(name)}/diff?left=${left}&right=${right}`, { signal },
    ),
  createSave: (payload: Partial<ProfileLock> & {
    name: string;
    story_id: string;
    revision?: string;
    preset?: string;
    preset_digest?: string;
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
