# 资源发布和本地工坊

- [工作区资源库](README.md) 托管个人蓝图。Studio 通过 v2 服务安装完整 `meanwhile.blueprint/2` 文档，现有工作区保留锁定版本。
- [本地工坊](workshop/README.md) 使用独立组合锁、原文缓存和信任配置。发布前核对包 ID、版本、依赖及发行摘要，签名和撤销见[密钥说明](workshop/KEYS.md)。
- [Registry](registry/README.md) 提供发行物审核和分发。服务端和工坊共享 [packaging.py](meanwhile/contracts/packaging.py) 的协议定义，蓝图使用 `meanwhile_v2` 编译验包。

安装 Registry 测试依赖及项目宿主后，在仓库根运行 `python -m tools.workshop_smoke`。该命令使用临时目录、隔离的本机服务和一次性签名密钥，验证发布、锁定、再导入、整合包和已安装蓝图查询。它不会连接个人配置的资源站。

旧版架构与术语保存在[历史设计资料](docs/history/WORKSHOP.md)。
