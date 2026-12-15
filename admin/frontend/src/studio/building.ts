type Reply = { action_id: string; source_matches: true };
type SourceRequest = {
  task_id: string;
  question: string;
  projection: { action_id: string; actor: string; scene: string; key: string; text: string; item: string };
  reply: Reply;
};
type Building = {
  protocol: 'building/1';
  path: 'direct' | 'review' | 'preview';
  requests: SourceRequest[];
  ticket?: string;
};
export type PendingSources = { requests: SourceRequest[]; replies: Record<string, Reply> };

export function reviewTurn(draft: object, building?: Building, previous?: PendingSources) {
  if (!building && !previous) return { turn: draft };
  if (building?.protocol !== 'building/1' || !Array.isArray(building.requests))
    throw Error('未收到有效的来源核对结果，请重新预演');
  const { protocol, requests, ticket } = building;
  const replies = { ...previous?.replies };
  if (requests.length) {
    // A returned task needs a fresh confirmation, even if its ID was seen before.
    for (const { task_id } of requests) delete replies[task_id];
    return { pending: { requests, replies } };
  }
  return { turn: ticket ? { protocol, draft, ticket, replies } : draft };
}

export function verificationDraft(draft: object, { requests, replies }: PendingSources) {
  if (!requests.every(({ task_id }) => Object.hasOwn(replies, task_id))) return;
  return { protocol: 'building/1', draft, replies };
}
