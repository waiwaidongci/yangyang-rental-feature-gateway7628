# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。

同名片区消歧使用四个动作：`publish-district-group` 登记搜索次数与地标，`start-disambiguation`
开启会话并返回第一问，`answer-disambiguation` 提交一个地标答案并回读余下片区，
`read-disambiguation` 只看当前状态。答案按会话与搜索名保存，重试相同旧答案返回
`replayed`，不同答案返回 `first-answer-won`。
审计接口只返回动作、时间和输入摘要。
