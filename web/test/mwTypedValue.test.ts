import assert from 'node:assert/strict'
import test from 'node:test'
import {
  decodeValueForInput,
  displayRawValue,
  encodeValueFromInput,
  inferValueKind,
  typeLabel,
} from '../src/library/mwTypedValue.ts'

test('decodes and encodes strongly-typed values without requiring manual quotes for strings', () => {
  assert.equal(decodeValueForInput('"青云宗"', 'str'), '青云宗')
  assert.equal(decodeValueForInput('""', 'str'), '')
  assert.equal(encodeValueFromInput('青云宗', 'str'), '"青云宗"')
  assert.equal(encodeValueFromInput('', 'str'), '""')
  assert.equal(encodeValueFromInput('42', 'int'), '42')
  assert.equal(encodeValueFromInput('3', 'float'), '3.0')
  assert.equal(encodeValueFromInput('true', 'bool'), 'true')
  assert.equal(displayRawValue('"你好"'), '你好')
  assert.equal(displayRawValue('""'), '（空）')
  assert.equal(displayRawValue('true'), '是')
  assert.equal(typeLabel('node'), '对象')
  assert.equal(typeLabel('str'), '文字')
})

test('infers variable references vs literal types accurately', () => {
  const vars = [{ name: 'place_id', type: 'str' }, { name: 'actor', type: 'node' }]
  assert.equal(inferValueKind('place_id', 'str', vars), 'expr')
  assert.equal(inferValueKind('"scene_1"', 'str', vars), 'str')
  assert.equal(inferValueKind('10', undefined, vars), 'int')
  assert.equal(inferValueKind('1.5', undefined, vars), 'float')
  assert.equal(inferValueKind('false', undefined, vars), 'bool')
})
