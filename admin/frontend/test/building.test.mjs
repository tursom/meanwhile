import assert from 'node:assert/strict';
import test from 'node:test';
import { reviewTurn, verificationDraft } from '../src/studio/building.ts';

const protocol = 'building/1';
const draft = { input: '取杯子', narration: '拿起杯子。', minutes: 1 };
const tasks = ['cup', 'plate'].map((item) => ({
  task_id: `task_${item}`,
  question: '来源是否相符？',
  projection: { action_id: item, actor: 'a', scene: 'room', key: 'table', text: '桌上的餐具', item },
  reply: { action_id: item, source_matches: true },
}));
const report = { protocol, path: 'review', requests: tasks };

test('legacy and direct turns stay plain; a ticket wraps the original turn with empty replies', () => {
  assert.equal(reviewTurn(draft).turn, draft);
  assert.equal(reviewTurn(draft, { protocol, path: 'direct', requests: [] }).turn, draft);
  const preview = { protocol, path: 'preview', requests: [], ticket: 'abc' };
  assert.deepEqual(reviewTurn(draft, preview).turn, { protocol, draft, ticket: 'abc', replies: {} });
});

test('tasks block submission even with a ticket and verification requires every explicit reply', () => {
  const { pending, turn } = reviewTurn(draft, { ...report, ticket: 'old' });
  assert.equal(turn, undefined);
  assert.deepEqual(pending.replies, {});
  pending.replies.task_cup = tasks[0].reply;
  assert.equal(verificationDraft(draft, pending), undefined);
  pending.replies.task_plate = tasks[1].reply;
  const replies = { task_cup: tasks[0].reply, task_plate: tasks[1].reply };
  assert.deepEqual(verificationDraft(draft, pending), { protocol, draft, replies });
  assert.throws(() => reviewTurn(draft, undefined, pending));
  const verified = { ...report, requests: [], ticket: 'new' };
  assert.deepEqual(reviewTurn(draft, verified, pending).turn, { protocol, draft, ticket: 'new', replies });
});

test('repeated tasks require fresh confirmation; a new preview starts with no replies', () => {
  const { pending } = reviewTurn(draft, report);
  pending.replies = { task_cup: tasks[0].reply, task_plate: tasks[1].reply };
  const next = reviewTurn(draft, { ...report, requests: [tasks[1]] }, pending);
  assert.equal(next.turn, undefined);
  assert.deepEqual(next.pending.replies, { task_cup: tasks[0].reply });
  assert.equal(verificationDraft(draft, next.pending), undefined);
  assert.deepEqual(reviewTurn({ ...draft, narration: '修改' }, report).pending.replies, {});
});
