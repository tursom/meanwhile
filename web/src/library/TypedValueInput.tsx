import { useMemo } from 'react'
import {
  decodeValueForInput, encodeValueFromInput, inferValueKind, isVarReference,
  normalizeKind, typeLabel, type TypedVar, type ValueKind,
} from './mwTypedValue'

export function TypeBadge({ type }: { type?: string }) {
  const kind = normalizeKind(type) ?? (type === 'expr' ? 'expr' : 'other')
  return <span className={`lib-type-pill type-${kind}`}>{typeLabel(type)}</span>
}

export function TypedValueInput({
  value,
  expectedType,
  vars = [],
  placeholder,
  ariaLabel,
  allowVarToggle = true,
  minWidth = 110,
  onChange,
}: {
  value: string
  expectedType?: string
  vars?: TypedVar[]
  placeholder?: string
  ariaLabel?: string
  allowVarToggle?: boolean
  minWidth?: number
  onChange: (nextRaw: string) => void
}) {
  const varNames = useMemo(() => new Set(vars.map(v => v.name)), [vars])
  const isRef = isVarReference(value, varNames)
  const effectiveKind: ValueKind = useMemo(
    () => (isRef ? 'expr' : inferValueKind(value, expectedType, vars)),
    [isRef, value, expectedType, vars],
  )
  const displayType = expectedType || (isRef ? 'expr' : effectiveKind)
  const listId = useMemo(() => `typed-vars-${Math.random().toString(36).slice(2, 9)}`, [])

  const compatibleVars = useMemo(() => {
    const wanted = normalizeKind(expectedType)
    if (!wanted) return vars
    return vars.filter(v => {
      const vk = normalizeKind(v.type)
      return !vk || vk === wanted
    })
  }, [vars, expectedType])

  const varOptions = compatibleVars.length > 0 ? compatibleVars : vars
  const mustPickVar = effectiveKind === 'node' || effectiveKind === 'edge'

  function switchMode(toRef: boolean) {
    if (toRef) {
      onChange(varOptions[0]?.name ?? '')
    } else {
      const base = normalizeKind(expectedType) ?? 'str'
      if (base === 'bool') onChange('false')
      else if (base === 'int') onChange('0')
      else if (base === 'float') onChange('0.0')
      else onChange('""')
    }
  }

  return <span className="lib-typed-input" style={{ minWidth }}>
    <TypeBadge type={displayType}/>
    {isRef || mustPickVar ? (
      <>
        <input
          list={listId}
          value={value}
          aria-label={ariaLabel}
          placeholder={placeholder ?? '选择变量或输入表达式'}
          onChange={e => onChange(e.target.value)}
        />
        <datalist id={listId}>
          {varOptions.map(v => <option key={v.name} value={v.name}>{typeLabel(v.type)}</option>)}
        </datalist>
      </>
    ) : effectiveKind === 'bool' ? (
      <select
        aria-label={ariaLabel}
        value={value === 'true' ? 'true' : 'false'}
        onChange={e => onChange(encodeValueFromInput(e.target.value, 'bool'))}
      >
        <option value="true">是</option>
        <option value="false">否</option>
      </select>
    ) : effectiveKind === 'int' || effectiveKind === 'float' ? (
      <input
        type="number"
        step={effectiveKind === 'int' ? 1 : 'any'}
        aria-label={ariaLabel}
        value={decodeValueForInput(value, effectiveKind)}
        placeholder={placeholder ?? '0'}
        onChange={e => onChange(encodeValueFromInput(e.target.value, effectiveKind))}
      />
    ) : (
      <input
        type="text"
        aria-label={ariaLabel}
        value={decodeValueForInput(value, 'str')}
        placeholder={placeholder ?? '直接输入文字'}
        onChange={e => onChange(encodeValueFromInput(e.target.value, 'str'))}
      />
    )}
    {allowVarToggle && !mustPickVar && varOptions.length > 0 && (
      <button
        type="button"
        className="lib-mode-chip"
        title={isRef ? '切换为直接输入值' : '切换为引用变量'}
        onClick={() => switchMode(!isRef)}
      >
        {isRef ? '改填值' : '引用'}
      </button>
    )}
  </span>
}
