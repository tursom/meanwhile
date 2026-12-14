import type { FormControl } from '../types';
import { TagChipInput } from './FormPrimitives';

export type Answer = string | number | boolean | string[] | null;

export function CreationInput({ id, control, value, choices = [], onChange }: {
  id: string;
  control: FormControl;
  value: Answer | undefined;
  choices?: { label: string; value: string }[];
  onChange: (value: Answer) => void;
}) {
  const { encoding, min, max, required } = control;
  const multiple = encoding === 'array';
  const items = Array.isArray(value) ? value : [];
  const options = choices.length ? choices : control.choices.map((value) => ({ label: value, value }));
  if (options.length) {
    return (
      <select id={id} className="select" multiple={multiple} required={required}
        value={multiple ? items : String(value ?? '')}
        onChange={({ target }) => {
          if (multiple) onChange(Array.from(target.selectedOptions, (opt) => opt.value));
          else if (!target.value) onChange(null);
          else onChange(encoding === 'boolean' ? target.value === 'true' : target.value);
        }}>
        {!multiple && <option value="">{required ? '请选择' : '（留空）'}</option>}
        {options.map((opt) => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
      </select>
    );
  }
  if (multiple) return <TagChipInput id={id} label="" values={items} onChange={onChange} />;
  const integer = encoding === 'integer';
  return (
    <input id={id} className="input" type={integer ? 'number' : 'text'} required={required}
      inputMode={encoding === 'decimal' ? 'decimal' : undefined}
      min={min ?? undefined} max={max ?? undefined} value={String(value ?? '')}
      onChange={({ target }) => {
        if (target.value === '') onChange(null);
        else if (integer && Number.isSafeInteger(target.valueAsNumber)) onChange(target.valueAsNumber);
        else onChange(target.value);
      }} />
  );
}
