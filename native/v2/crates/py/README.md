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
- `open_store` 支持 `memory:`、`sqlite:/文件路径` 和 `blobdb:/目录路径`。每次打开传 `docs` 和 `bridges`，默认均为空列表。磁盘库复验蓝图与桥接配置。路径与管理命令应由可信宿主提供。
- 新库位于 `main` 修订 0。可选的 `initial_nodes` 按 Scope 映射到节点 ID 列表，仅在首次初始化时传入。它以单次提交创建空节点，修订变为 1。组件通过蓝图动作写入。再次打开时省略 `initial_nodes`。
- `apply`、`query`、`resume` 分别接收 `ApplyRequest`、`QueryRequest`、`ResumeRequest`。每个句柄持有独立的续算表。挂起后应保留原句柄，重新核验授权，再提交屏障答复、覆盖层或搜索结果。`manage` 接收 `ManageCommand`，返回带类型标签的 `Value`。
- `MeanwhileNativeError` 携带 `code`、`detail`、`span`、`written`。写入结果不明时 `written` 为 `None`，应先核对当前状态。重放已提交的动作需保留原请求 ID 和内容。
- 归档保存数据库的一致快照，保留热库。复制与恢复要求目标路径不存在。归档可以在两种磁盘后端之间恢复，蓝图与桥接配置必须匹配。
