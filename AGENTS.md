# Meanwhile · 仓库开发约束

- 代码和文档示例统一用有意义的英文 ASCII 标识符，尤其是 MW 的组件、枚举、动作、事件、视图、函数、字段、参数、实体和局部变量。中文用于讲解、剧情和显示文案（如 `guide.label`），不要把中文显示名当作代码名。仅专门验证 Unicode 兼容性的测试可例外。
- Rust 工作区为 `native/v2`。遵守 `docs/v2/v2_frozen_contracts.md` 的依赖白名单、ABI、分层与 HTTP 信封。Python 通过 `meanwhile` 与六入口 `meanwhile_v2` 扩展协作。不要给内核加入领域专用回调。
- HTTP、共享协议与蓝图的生成入口是 `python3 tools/codegen.py --write`。在已安装扩展的 Python 环境中运行，先执行 `npm --prefix web ci`。不要手改生成物。提交前运行 `python3 tools/codegen.py --check`，按 `README.md` 验证相关测试。Web 端到端测试使用 `npm --prefix web run e2e` 的真实临时服务。
- 测试只用临时工作区与合成数据。不要改动 `saves/`、`player_content/`、已有部署数据或个人凭据。`docs/history/` 是历史参考资料，不提供当前执行入口。
