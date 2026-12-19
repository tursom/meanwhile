# Meanwhile · 与此同时

Meanwhile 是一个由蓝图定义规则的图运行时，包含本机 Web 工作台、HTTP 服务、离线 CLI 和 Python SDK。

**0.2.0 是早期开发版本**，暂不保证跨版本的存档和 API 兼容性。建议从新工作区开始，参阅[发行说明](https://github.com/tursom/meanwhile/blob/v0.2.0/docs/release-notes.md)。

使用标准 CPython 3.13 或 3.14，在独立环境中安装（不要与 PyPI 上无关的 `meanwhile` 多线程库混装）：

```sh
uv tool install meanwhile-server
meanwhile serve
```

也可在虚拟环境中执行 `python -m pip install meanwhile-server`。安装包包含配套的 `meanwhile-v2` 原生扩展、`meanwhile-mwc` 编译器、内置蓝图和已构建的前端。支持 Linux x86-64（glibc 2.28+）、Windows x64 和 macOS Apple Silicon。

启动时设置本次登录密码，在浏览器打开 <http://127.0.0.1:8766>，账号 `local`。本机工作台默认保存到 `~/.meanwhile-studio/`。只启动 API 可用 `meanwhile serve --api-only`。不要将本机服务直接暴露到公网，不要让多个进程共用数据目录。

```sh
meanwhile --version
meanwhile serve --help
meanwhile packs
```

离线命令使用独立的 `~/.meanwhile/` 目录。升级旧存档前请停服备份，并查看[兼容性与第一次使用](https://github.com/tursom/meanwhile#readme)和[服务端文档](https://github.com/tursom/meanwhile/blob/master/meanwhile/server/README.md)。
