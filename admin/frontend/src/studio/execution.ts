type Data = Record<string, any>;
export type TurnIntent = { input: string; minutes: number; actions?: Data[] };

export function requiresExecution(operations?: Data) {
  return operations?.assistant?.execution === true;
}

function empty(value: unknown) {
  if (value == null) return true;
  if (typeof value === 'string') return !value.trim();
  if (Array.isArray(value)) return !value.length;
  return typeof value === 'object' && !Object.keys(value).length;
}

function validPlan({ minutes, actions }: Data) {
  return Number.isSafeInteger(minutes) && minutes >= 0 && (actions === undefined ||
    (Array.isArray(actions) && actions.every(a => a && typeof a === 'object' && !Array.isArray(a))));
}

// Keep the editor's draft intact. Only empty display fields can be omitted without consent.
export function executionDraft(draft: Data): TurnIntent {
  const { input, minutes = 0, actions, ...other } = draft;
  const conflicts = Object.keys(other).filter(key => !empty(other[key]));
  if (conflicts.length) {
    throw Error(`正式执行只接受玩家输入、分钟和行动。请先移除以下编辑：${conflicts.join('、')}。草稿已保留。`);
  }
  if (typeof input !== 'string' || !input.trim() || !validPlan({ minutes, actions })) {
    throw Error('请检查玩家输入、目标分钟和行动列表。');
  }
  return actions === undefined ? { input, minutes } : { input, minutes, actions };
}

export function checkedIntent(answer: Data, version: string, input: string): TurnIntent | null {
  if (answer?.version !== version) throw Error('分支版本已变化，请重新读取工作台。');
  if (answer.status === 'blocked') return null;
  const intent = answer.intent;
  if (answer.status !== 'requires_execution' || !intent || intent.input !== input || !validPlan(intent) ||
      Object.keys(intent).some(key => !['input', 'minutes', 'actions'].includes(key))) {
    throw Error('没有收到有效的行动计划，请重新检查。');
  }
  return intent;
}
