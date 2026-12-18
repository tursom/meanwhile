# `meanwhile_v2` 的 Python 接口

在仓库根目录、已激活的 Python 虚拟环境中执行以下命令。工作区 Python 包要求 Python 3.13 及以上。RocksDB 的构建需要 C++ 工具链和 libclang。只有归档与恢复需要 PATH 上的 `zstd` 命令。

```sh
python -m pip install -e '.[test]' 'maturin>=1.9,<2'
(cd native/v2/crates/py && maturin develop --locked)
python -m pytest -q native/v2/crates/py/tests
```

`meanwhile.sdk` 只生成 AST 和调用编译器。`meanwhile.contracts.protocol` 定义请求和响应。以下示例构造一个只读视图，完整的步进时钟、屏障续算和查询降级示例见 `tests/test_binding.py`。

```python
import meanwhile_v2
import msgpack
from pydantic import TypeAdapter
from meanwhile.contracts import AuthorityToken, QueryOutcome, QueryRequest, ScopeGrant, StoreOptions
from meanwhile.sdk import Blueprint, statement


def wire(model):
    return msgpack.packb(model.model_dump(by_alias=True), use_bin_type=True)


pack = Blueprint('example').view('Read', params={'n': 'int'}, body=[
    statement('project', fields={'answer': 'n + 1'}),
])
summary = pack.compile()
options = StoreOptions(docs=[pack.document()])
store = meanwhile_v2.open_store('memory:', wire(options))
request = QueryRequest(
    query='example.Read', params={'n': {'t': 'int', 'v': 41}},
    token=AuthorityToken(principal='reader', purpose='user_query', auth_epoch=1,
                         scope_grants={'example': ScopeGrant(perms=['read'])}),
)
raw = meanwhile_v2.query(store, wire(request))
result = TypeAdapter(QueryOutcome).validate_python(msgpack.unpackb(raw, strict_map_key=False))
assert result.data.v[0].v['answer'].v == 42
```

## 调用约定

- `compile_blueprint` 接受完整蓝图列表，返回 `CompiledSummary`。`pack_digest` 是 32 字节的整数数组。`schemas` 按组件全名索引，`ops` 包含 `actions` 和 `queries`。`views` 按视图全名列出参数类型。
- 用 `Blueprint('tasks').enum('Status', ['pending', 'done'], open=True)` 声明具名枚举。默认不允许扩展；开放后，依赖包可用 `.require('tasks').extend_enum('tasks.Status', ['more'])` 添加成员。`summary.enums['tasks.Status'].values` 列出本次编译的全部合法值。参数类型使用全名（如 `list(optional(tasks.Status))`），单个成员仍传 `{'t': 'str', 'v': 'done'}`。
- `open_store` 支持 `memory:`、`sqlite:/文件路径` 和 `blobdb:/目录路径`。每次打开传 `docs` 和 `bridges`，默认均为空列表。磁盘库复验蓝图与桥接配置。路径与管理命令应由可信宿主提供。
- 新库位于 `main` 修订 0。仅在首次初始化时提供 `initial_nodes`，按 Scope 映射到节点 ID 列表。受信导入还可提供 `initial_components[scope][node]` 和 `initial_edges[scope][edge]`。每条边指定同作用域的 `src`、`dst` 和非空 `components`。组件按全限定名映射到字段名和带类型的 `Value`。初始化会检查默认值、类型、上下界、引用、目标和组件依赖，并在一次提交中产生修订 1。需要有序或全文索引的组件必须通过动作写入。邻接索引随边建立。
- `initial_bindings` 按行键指定特权槽 `facet`、作用域 `scope`、所有者 `owner` 和 `nodes`。`nodes` 将字段名映射到该作用域的节点 ID，宿主为每个字段补齐同名加 `_generation` 的代次。声明必须是蓝图中的特权槽。只有审计区保存这组引用。`binding_keys` 列出全部行键，重新打开时保留行键、蓝图和桥，省略所有 `initial_*`。打开时在 `main` 检查绑定行及各端代次，缺失或失效会拒绝打开。带绑定的初始化修订是撤销下限，后续动作仍可正常撤销。
- `apply`、`query`、`resume` 分别接收 `ApplyRequest`、`QueryRequest`、`ResumeRequest`。每个句柄持有独立的续算表。挂起后应保留原句柄，重新核验授权，再提交屏障答复、覆盖层或搜索结果。`manage` 接收 `ManageCommand`，返回带类型标签的 `Value`。
- 宿主的 SQLite 适配器可在 `apply`、`resume` 和库内管理写入时用 MsgPack fixarray `[limit, request]` 包装原请求。`limit` 为本次调用分配给数据库、WAL 和共享内存文件的总字节上限，由宿主在账号写锁内计算。该值不进入运行时请求摘要或续算状态，HTTP 客户端不能指定。
- `MeanwhileNativeError` 携带 `code`、`detail`、`span`、`written`。写入结果不明时 `written` 为 `None`，应先核对当前状态。重放已提交的动作需保留原请求 ID 和内容。

## 在动作中创建和删除实体

蓝图可在 `body` 内用 `create_node`、`create_edge`、`delete_edge` 和 `delete_node` 修改当前作用域。Python SDK 的 `statement` 接受同名操作。下面的蓝图片段在同一次提交中加入一个子节点和一条关系，删除时先断开关系。生产蓝图还应通过守卫核对目标身份和业务条件。

```yaml
components:
  Note: { target: node, fields: { title: { type: str } } }
  Links: { target: edge, edge_index: true }
actions:
  Attach:
    required_perm: write
    params: { parent: 'ref(node)', noteId: str, linkId: str, title: str }
    body:
      - { op: create_node, id: noteId, bind: child, components: { Note: { title: title } } }
      - { op: create_edge, id: linkId, from: parent, to: child, components: { Links: {} } }
  Remove:
    required_perm: write
    params: { child: 'ref(node)', link: 'ref(edge)' }
    body:
      - { op: delete_edge, target: link }
      - { op: delete_node, target: child }
```

- `id` 是求值为非空字符串的表达式。常量须带表达式引号，例如 `id: '"note-42"'`。节点可省略 `components`，边至少带一个组件，两个端点必须是同作用域的持久节点。初始字段沿用类型、默认值、范围和依赖校验。
- 可选的 `bind` 把新实体引用绑定到当前语句块的局部名称，后续语句和内层循环可读取。后续命令也可按 ID 传入正常的 `ref(node)` 或 `ref(edge)`。同批可以遍历新边、修改新组件，挂起期间外部读者仍看提交前的图。
- 结构编辑要求动作授权和当前作用域的完整读写视野。带标签限制、隐藏组件或字段裁剪的授权不能修改结构，以免探测隐藏 ID 或删除不可见数据。临时图只读。每次增删实体计入 `max_nodes` 和 `max_bytes`，删除节点核对入边与出边时也消耗扫描预算。
- 节点仍有关联边或受宿主特权绑定保护时拒绝删除。删除不级联清理其他组件中的引用，读取时按不可见引用处理。ID 按作用域和实体种类区分，删除后在沿用该删除记录的分支历史中保留，不能复用。同批创建又删除也会保留 ID。全批失败或预演不会占用 ID。
- 重试保留原请求 ID 和原稿。已有工作区继续使用锁定的蓝图，新动作只对声明它们的蓝图生效。示例测试见 [SDK 挂起与重开](tests/test_binding.py)和[事务与索引](../runtime/tests/graph_mutations.rs)。
- 归档保存数据库的一致快照，保留热库。复制与恢复要求目标路径不存在。归档可以在两种磁盘后端之间恢复，蓝图与桥接配置必须匹配。
