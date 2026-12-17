import assert from 'node:assert/strict'
import test from 'node:test'
import { readPreview } from '../src/studio/workbenchValues.ts'

test('创世确认不接受重放回执或携带句柄的提交回执', () => {
  const request = { expected_rev: 2 }
  const result = { status: 'committed', revision: 2, deliveries: [], view_data: { t: 'null' } }
  for (const extra of [{ replayed: true }, { continuation: 'private' }]) {
    assert.throws(() => readPreview(request, { preview: { ...result, ...extra }, approval: 'unexpected' }), /无法确认/)
  }
})
