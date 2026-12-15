# 工坊社区

从「社区」查找作者、查看推荐和榜单；在版本详情下收藏、订阅、评分和讨论。点击 `@命名空间` 进入作者主页。整合包与普通包使用相同的接口、统计和权限。所有数据限本站，不读玩家存档，不向第三方发送事件。

## 账号与可见性

- 公开站可匿名阅读。`REGISTRY_PRIVATE=1` 时所有社区读取均要求有效的站点令牌。显式携带的无效、过期或撤销令牌返回 401。
- 只有 `owner` 和 `admin` 可以互动、编辑本人资料和读取自己的收藏、订阅、关注、动态、待审内容。`read` 和 `publish` 虽然与所有者共用用户 ID，但只看到公开社区内容。仅 `admin` 能审核。
- 显示名称和简介公开，身份以 `@命名空间` 为准。资料按用户保存，站点管理员持有的多个命名空间共享管理员资料；关注按具体命名空间区分。个人列表不公开，收藏数和关注人数公开。
- 社区只展示 `published` 版本。未发布的版本返回 404，下架或因依赖被阻止的版本返回 410，相关评论、评价、下载量和动态不再参与展示或汇总。收藏和订阅保留在包上；没有可用版本时包暂不展示。

## 数据口径

**包与版本**：收藏、订阅、评分以 `(namespace, id)` 为单位。每人每包一条 1 至 5 分的评价，允许只打分；改评替换原记录并关联到当前版本。列表每包返回最近一次发布且仍可用的版本，不按版本号大小选取。评论只属于当前版本，可以回复同一版本的可见主评论，不支持嵌套回复。

**审核**：`REGISTRY_REQUIRE_REVIEW=1` 时新评论、回复、新增或修改的评价均进入待审，包括管理员提交的内容。待审时仅本人和管理员可见，未通过的评分不参与统计。关闭该选项后新内容直接公开，已有待审内容仍需处理。管理员可在「社区审核」通过、隐藏或恢复，操作写入站点审计。隐藏主评论会一并遮住引用和回复，恢复后回复仍遵守自身状态。隐藏的评价不能通过改评重新发布。个人资料不进入审核队列。

**更新提醒**：订阅记录该包的新发布，关注记录作者名下所有新发布。按订阅或关注生效时的发布 ID 起算，重复启用不重置起点。同一发布只显示一次。取消关系后不再显示仅由该关系命中的动态。未读数在进入社区时读取；可在「动态」刷新或将当前最新发布及以前全部标为已读。已读位置只前进，不会把读取列表之后的发布误标为已读。仅站内提醒，无后台推送、邮件或定时任务。

**下载与推荐**：一次成功校验并返回原文的清单请求计一次，含查看原文、预览比较、客户端安装及重复下载；不是独立用户数，也不保证客户端接收完成。不记录访客标识，不追溯启用前的请求。下载榜按各可用版本下载总和、收藏数、最近发布时间排序。评分榜只列有评分的包，按均分、评价数、最近发布时间排序。推荐优先展示关注作者的新发现，其次为已收藏或订阅过的作者、其他作者，已收藏或订阅的包排在最后；匿名没有个人偏好分组。组内按 `(评分之和 + 9) / (评分人数 + 3)` 排序，减少单次评分的影响，同分沿用下载榜顺序。

## HTTP 接口

前缀 `/v1/community`，沿用站点的 Bearer 身份和 JSON 请求。下表的 `R` 表示 `/releases/{namespace}/{id}/{version}`，例如 `/releases/alice/demo/1.0.0`。涉及版本跳转的列表元素包含完整的 `release`，不改变原发布协议。

| 方法与相对路径 | 请求与结果 |
| --- | --- |
| `GET /packages` | `view=recommended`（默认）、`popular`、`top`、`latest`、`favorites`、`subscriptions`；可附 `namespace`。每项有 `release, downloads, favorites, reviews, score`，未评分为 `null`。 |
| `GET R` | 包汇总、`version_downloads`、本人 `favorite, subscribed, review` 和 `require_review`。 |
| `POST R/mark` | `{"kind":"favorite","enabled":true}`，或 `kind=subscription`；`false` 取消。 |
| `GET R/posts` | `kind=comments`（默认）或 `reviews`。回复项的 `parent` 包含主评论信息。 |
| `POST R/posts` | 评价 `{"stars":5,"text":"可选"}`；评论 `{"text":"正文"}`；回复额外传 `parent` 主评论 ID。正文最多 2000 字。返回 `id,status`。 |
| `GET /me`、`POST /me` | 读取个人资料及 `unread`；写入 `{"display_name":"名称","bio":"简介"}`，分别最多 40、600 字，空串清除。 |
| `GET /authors/{namespace}` | 公开资料、`followers, following, mine`。作品列表用 `/packages?view=latest&namespace=…`。 |
| `POST /authors/{namespace}/follow`、`GET /following` | `{"enabled":true}` 关注，`false` 取消；读取已关注作者。不能关注自己。 |
| `GET /feed`、`POST /feed/seen` | 返回 `id, release, unread`；将第一页最新一项的 `id` 作为 `{"through":123}` 提交。 |
| `GET /moderation` | `status=pending`（默认）、`visible`、`hidden`，返回待处理内容及版本。 |
| `POST /moderation/{post_id}` | 传 `status`（`visible` 通过或恢复、`hidden` 隐藏）、刚读取的 `updated`、隐藏时必填 `reason`。内容发生变化返回 409，重新读取再审核。 |

列表统一返回 `items`，`limit` 默认 20，范围 1 至 50。包和关注列表将 `next_offset` 传给下一页 `offset`，其余列表将 `next_before` 传给 `before`；值为 `null` 即结束。排名和可见性实时计算，翻页时数据可能变化。

## 接入与验证

在数据库初始化前导入 `backend.community`，使用 `app.include_router(community.router)`，无需额外前缀。沿用 `Base.metadata.create_all` 和站点写事务；附加表为 `community_profiles`、`community_marks`、`community_follows`、`community_posts`、`community_downloads`。清单端点在 `db.session(write=True)` 中完成权限、状态及原文摘要检查后，调用一次 `community.record_download(s, row)`。函数不自行提交，失败时与调用方一起回滚。

前端在基础样式后加载 `community.css`，原生模块 `community(ui)` 返回 `{home, detail, author}`。`home()` 用于社区导航，`detail(d)` 同步返回节点并异步填充，`author(namespace)` 通过 `navigate('community')` 打开作者页。图标与站点同用 lucide-static 1.91.0，见 [许可](frontend/icons/LICENSE)。

```bash
registry/.venv/bin/python -B -m pytest -q registry/tests/test_community.py
node --check registry/frontend/community.js
```

默认使用临时 SQLite；设置 `REGISTRY_TEST_POSTGRES_URL` 可在专用 PostgreSQL 测试库的随机 schema 中执行相同测试。站点启动及浏览器验证见 [README](README.md)。
