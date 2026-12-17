import { Braces, ChevronRight, SlidersHorizontal } from 'lucide-react';
import { categories, permissions, type Definition, type Field } from './atlasModel';

function FieldRow({ field }: { field: Field }) {
  const { min, max, defaultValue } = field;
  return <li>
    <div><strong>{field.name}</strong><code>{field.type}</code></div>
    {defaultValue !== undefined && <span>默认值 <code>{defaultValue}</code></span>}
    {min !== undefined && <span>最小值 {min}</span>}
    {max !== undefined && <span>最大值 {max}</span>}
  </li>;
}

export function Inspector({ item }: { item: Definition }) {
  const { component, permission, fields, kind } = item;
  const heading = component ? '组件字段' : `${categories[kind]}参数`;
  return <aside className="panel atlas-inspector" aria-label="定义检查器">
    <h3><SlidersHorizontal size={16} />定义检查器</h3>
    <strong className="atlas-name">{item.name}</strong>
    <dl>
      {component ? <>
        <dt>组件编号</dt><dd>#{component.id}</dd>
        <dt>适用对象</dt><dd>{component.target}</dd>
        <dt>角色</dt><dd>{component.role}</dd>
        {component.ephemeral !== undefined && <>
          <dt>生命周期</dt><dd>{component.ephemeral ? '临时' : '持久'}</dd>
        </>}
        {component.edgeIndex !== undefined && (kind === 'relation' || component.edgeIndex) && <>
          <dt>关系索引</dt><dd>{component.edgeIndex ? '已启用' : '未启用'}</dd>
        </>}
      </> : <><dt>类别</dt><dd>{categories[kind]}</dd></>}
      {permission && <><dt>所需权限</dt><dd>{permissions[permission]} · <code>{permission}</code></dd></>}
    </dl>
    <h4>{heading} <span>{fields.length}</span></h4>
    {fields.length ? <ul>{fields.map(field => <FieldRow field={field} key={field.name} />)}</ul> :
      <span className="muted">{component ? '此组件没有字段' : '无需参数'}</span>}
    <details>
      <summary><ChevronRight size={15} /><Braces size={15} />编译定义</summary>
      <pre>{JSON.stringify(item.raw, null, 2)}</pre>
    </details>
  </aside>;
}
