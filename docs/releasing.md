# 发布 Meanwhile Server

发行源是 `tursom/meanwhile` 的版本标签，对应 [.github/workflows/publish.yml](../.github/workflows/publish.yml)。**手动 Run workflow 只构建、测试和保存产物，不上传、不创建 Release**。首发前建议先在默认分支手动跑一次。

## 一次性配置

在 [PyPI Publishing](https://pypi.org/manage/account/publishing/) 分别登记 GitHub Pending Publisher。三个项目的 Owner 均为 `tursom`，Repository 为 `meanwhile`，Workflow **只填 `publish.yml`**。不要填写目录或仓库 URL。PyPI 不允许不同的待创建项目共用相同的发布者配置，务必按项目填写不同的 Environment：

| PyPI Project Name | Environment name | 可选 TestPyPI Environment |
| --- | --- | --- |
| `meanwhile-server` | `pypi` | `testpypi-server` |
| `meanwhile-v2` | `pypi-v2` | `testpypi-v2` |
| `meanwhile-mwc` | `pypi-mwc` | `testpypi-mwc` |

Pending Publisher 不保留名称，提交后检查列表。已存在且归自己所有的项目需从各自 Publishing 页面配置。无需 GitHub Secret 或 PyPI API token。

在 GitHub Environments 将三个正式环境分别限制为标签 `v*.*.*`，开启必需审核人。可选 TestPyPI：先在 [TestPyPI](https://test.pypi.org/manage/account/publishing/) 按表格最后一列独立配置 Publisher，并配置对应的 GitHub Environment，再将仓库 Actions 变量 `PUBLISH_TESTPYPI` 设为 `true`。启用后标签发布会先上传同一批文件到 TestPyPI，失败将阻断正式发布。不启用时直接进入正式审批。

## 发版清单

1. 在根 `pyproject.toml` 同步修改 `version` 和两个 `==` 原生依赖；在 `native/v2/Cargo.toml` 更新 `workspace.package.version`，原生 wheel 版本继承自这里。同步更新 Rust 工作区及依赖它的 Cargo.lock，保留 `--locked` 校验。更新 `README.md`、`docs/pypi.md` 和用作 GitHub Release 正文的 `docs/release-notes.md`。完成测试并提交全部配套代码、资源与锁文件。
2. 从干净检出检查 `python tools/check_release.py --tag v0.2.0`（换成目标版本），在 Actions 手动运行 **Build and publish Meanwhile**，核对七个 wheel 及三个 `story` 客户端。支持标准 CPython 3.13、3.14，Linux x86_64（manylinux_2_28）、Windows x64、macOS arm64。暂不发布 sdist 或自由线程版扩展。
3. 确认目标提交已在默认分支后，显式执行 `git tag -a v0.2.0 -m 'Meanwhile 0.2.0' <已验证的提交>`，再执行 `git push origin refs/tags/v0.2.0`。此步骤会触发发布流程，请勿推送无关标签。
4. 标签流程重新构建，运行 `platforms.yml`、`twine check --strict`、文件清单校验及 3 平台 × 2 Python 版本的全新环境测试。检查本次任务摘要中的 SHA256、制品及标签指向，再在 Actions 审批 `pypi-v2` 和 `pypi-mwc`。两个依赖包均发布成功后再审批主包 `pypi`。各 job 只下载本项目已核验的制品，用 OIDC 上传，不检出或运行仓库代码；随后创建 GitHub Release，附 wheel、Go 客户端和 `SHA256SUMS`。
5. 从独立环境验证 `python -m pip install --only-binary=:all: meanwhile-server==0.2.0`、`meanwhile --version`、`meanwhile serve`。已有工作区升级前应停服备份。下载单独的 `story` 后在 Unix 上执行 `chmod +x`。

三个 PyPI 项目之间没有原子事务。上传中断时先对照 PyPI 文件列表和本次 SHA256，不要移动标签、覆盖同名文件或盲目重跑；PyPI 不允许复用已上传文件名。需要修复内容时发布新版本。若只缺 GitHub Release，使用同一次 run 的已核验制品补建，不要重发 PyPI。

## 本地验证

使用干净检出和全新虚拟环境，在仓库根目录运行（以下为 POSIX shell）。本机编译需要 Rust、C++、libclang、Python 3.13/3.14、Node.js 24 和 npm。运行时不依赖系统 `zstd`。不要上传本地构建的 Linux wheel，CI 使用 manylinux 容器保证基线。

```sh
python -m pip install build twine 'maturin>=1.9,<2'
python tools/check_release.py
npm --prefix web ci
npm --prefix web run build
out=$(mktemp -d)
python -m build --wheel --outdir "$out"
maturin build --locked --release -m native/v2/crates/compiler/Cargo.toml --out "$out"
maturin build --locked --release -m native/v2/crates/py/Cargo.toml --out "$out"
python -m twine check --strict "$out"/*.whl
python -m venv "$out/venv"
"$out/venv/bin/python" -m pip install --only-binary=:all: "$out"/*.whl
"$out/venv/bin/python" -m pip check
"$out/venv/bin/python" -I tools/wheel_smoke.py
```

`setup.py` 只复制 `packs/*/*/{blueprint.mw,blueprint.yaml,studio.yaml}`、`packs/*/*/views/*/{manifest.json,index.html}`、`web/dist/index.html` 和打包的 JS/CSS。源码的 editable 安装直接使用仓库中的资源。没有前端构建产物时仍可安装 API 开发环境，但 Studio 启动及发行测试会报错。测试在空目录、临时数据和受限 PATH 下运行，覆盖登录、静态资源、创建工作区、`km.api` 自定义视图发现与内容校验、离线 CLI、两种存储后端的归档、恢复和复制。
