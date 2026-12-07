# 租赁房源行为特征操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `publish-schema` | version, status |
| 2 | `publish-schema` | version, status |
| 3 | `publish-consumer` | revision, allowed_versions |
| 4 | `online-vector` | schema_version, behavior_status, vector |
| 5 | `record-behavior` | recorded |
| 6 | `record-behavior` | recorded |
| 7 | `online-vector` | schema_version, behavior_status, vector |
| 8 | `online-vector` | behavior_status, diagnostics |
| 9 | `retract-behavior` | retracted, changed |
| 10 | `compare-vectors` | previous_behavior, next_behavior |
| 11 | `retire-schema` | status |
| 12 | `online-vector` | schema_version, schema_selection, vector |
| 13 | `erase-session` | discarded |
| 14 | `online-vector` | behavior_status, vector |

## 同名片区消歧

运行 `python3 -m service --db state/demo.sqlite3 demo --scenario fixtures/districts.json`
可回放同名片区消歧。发布 `yuan` 组后，第一问排除 north-gate 不在地标附近的片区，
第二问确认 river 在附近，余下 yuan-south 直接给出排序片区和同区互动占比；旧答案重试只返回
`already-answered`，回读仍显示同一结论。
