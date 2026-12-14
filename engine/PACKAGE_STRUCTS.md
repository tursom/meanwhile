# 类型包结构体

`story.types/1` 的结构体是一组可复用的属性绑定。官方包、第三方包都用 `definitions.structs` 声明。结构体本身没有实例，不是属性值类型，也不授予原生能力。安装时把嵌套引用展开，实例依然只存组件或图字段的值。

## 声明与复用

```python
from type_system.sdk import Module

m = Module('route', '1.0.0')
axis = m.property('axis', 'core.Integer', '坐标', audience='observable')
point = m.struct('Point', x=axis, y=axis)
stop = m.struct('Stop', at=point, name=m.property('title', 'core.Text', '站名'))
m.component('Plan', start=stop, end=stop)
site = m.node('Site', stop=stop)
m.edge('Link', site, site, properties={'via': point})
ir = m.compile()
```

`Module.struct()` 返回限定名。和组件一样，别名右侧写属性 ID 或结构体 ID。以下是上例的 `definitions.structs`，不需要 SDK 也能直接编写相同 IR：

```json
{
  "route.Point": {"properties": {"x": "route.axis", "y": "route.axis"}},
  "route.Stop": {"properties": {"at": "route.Point", "name": "route.title"}}
}
```

每层别名用 `_` 连接。`route.Site` 的图属性为 `stop_at_x`、`stop_at_y`、`stop_name`；`route.Link` 的为 `via_x`、`via_y`。组件初次挂载和原型初值要提供完整的扁平字段，例如：

```yaml
components:
  world:
    route.Plan:
      start_at_x: 1
      start_at_y: 2
      start_name: 北站
      end_at_x: 3
      end_at_y: 4
      end_name: 南站
```

后续可单独更新 `start_at_x`。不写 `start: {at: {x: 1}}`。属性的类型、可见性、标签、操作权限及生命周期仍取自原属性定义。

## 安装边界

- 每包最多 64 个结构体。结构体与组件各有 1–32 个字段，节点与边各有 0–24 个字段。展开前后都检查数量和别名格式 `^[a-z][a-z0-9_]{0,47}$`。`at='route.Point'` 与 `at_x='route.axis'` 会重名，即使指向同一属性也拒绝。
- 包内允许前向引用。循环、未知属性、跨组重名（包括原型）、错误命名空间都会使整批安装失败。结构体字段必填，属性期限只能使用合法 `reset`。图字段还要满足标量和可见性限制，资源用组件。
- `core`、`std` 可直接引用。其他包的结构体和展开后引用的外部属性都要在 `requires` 直接声明所在包及精确版本。例如 `Module('tour', '1.0.0', requires={'route': '1.0.0'})` 可用 `m.component('Ticket', dest='route.Stop')`（此处 `m` 为 `tour` 包）。普通依赖随同一批安装；已启用的标准库依赖按 `data['stdlib']` 的版本匹配，不必再次安装。原型引用外部组件同样检查依赖。
- `core`、`std`、`local`、`graph`、`world`、`story` 不可作为包 ID。标准库模块名即使未启用也保留。只有可信装载端调用 `install(packages, official=True)` 才能使用标准库命名空间；IR 不能指定安装权限。
- 输入结构体只接受 `properties`。不接受 `fields`、`joins`、`readonly`、脚本、快照路径或内联存储契约。不能将结构体用作 `property` 的类型或 `define` 的基类。组件字段即便与原生字段同名也只存在组件内。

## 注册表与复核

`registry.data['structs']['route.Stop']` 固定为以下格式。嵌套关系只保留在作者 IR，注册表的反射依赖指向最终值类型和属性。

```json
{
  "type": "Struct",
  "fields": {"at_x": "core.Integer", "at_y": "core.Integer", "name": "core.Text"},
  "properties": {"at_x": "route.axis", "at_y": "route.axis", "name": "route.title"}
}
```

对非原生结构体用 `Struct.model_validate(raw).validate_properties(data)` 复核。两张表键集相同，每个 `fields[k]` 必须等于 `data['properties'][properties[k]]['type']`。引擎原生快照契约由内置定义单独核对。`GROUPS` 不变，`structs` 与 `archetypes` 一样独立存放。

定向测试：`PYTHONPATH=engine engine/.venv/bin/python -m unittest test_package_structs`。
