## Meanwhile 0.2.0 · 首个 PyPI 发行版

使用标准 CPython 3.13 或 3.14，在独立虚拟环境中运行：

```sh
python -m pip install meanwhile-server==0.2.0
meanwhile serve
```

按提示设置本次密码，用 `local` 登录 <http://127.0.0.1:8766>。也可直接运行 `uvx --from meanwhile-server==0.2.0 meanwhile serve`。不要与无关的 `meanwhile` 多线程库混装。

### 可以试试

- **Studio**：在「存档」创建含 `std.time_stepped` 的工作区，初始节点填 `clock,task`。进入「世界工作台」，初始化时钟、安排定时事项并推进时间。支持多标签布局、蓝图图谱、关系图、DAG 和按需启用的随包视图。
- **MW 0.2**：用 `.mw` 定义组件和动作，使用函数、`match` 和单跳关系遍历。`mwc check` 检查蓝图，`mwc inspect` 和 `mwc diagram` 分析枚举字段的状态变化。
- **本机与离线运行**：安装主包会一并安装同版本的 `meanwhile-v2` 和 `meanwhile-mwc`，无需自行编译 Rust 或前端。`meanwhile packs` 列出内置蓝图；独立 Go 客户端 `story` 见 Release 附件。

### 支持范围和数据兼容性

支持 Linux x86-64（glibc 2.28+）、Windows x64 和 macOS Apple Silicon，暂不提供源码发行包或自由线程版扩展。下载附件可用 `SHA256SUMS` 校验，Unix 下使用 `story` 前需添加执行权限。

这是早期开发版本，不保证跨版本存档与 API 兼容。请从新工作区开始，旧服务先停服备份并保留配套版本，不要直接打开旧索引或旧蓝图锁。本机工作台和离线 CLI 分别使用 `~/.meanwhile-studio/` 和 `~/.meanwhile/`。本机服务不要直接暴露到公网。

[第一次使用与升级说明](https://github.com/tursom/meanwhile/blob/v0.2.0/README.md) · [MW 语言参考](https://github.com/tursom/meanwhile/blob/v0.2.0/docs/v2/meanwhile_language.md)
