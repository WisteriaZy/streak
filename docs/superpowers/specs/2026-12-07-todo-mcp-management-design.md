# Streak Todo MCP 管理能力扩展设计

## 意图

扩展 Streak 现有 MCP Todo 工具，使 AI 客户端能查询、创建、编辑、管理子步骤、完成、删除及恢复待办；写操作继续使用现有 SQLite 存储、revision、备份及 SSE 通知，随后由 Streak 客户端同步。

## 目标与非目标

**目标**
- 让 MCP schema 覆盖 Streak 中适合远程管理的 Todo 字段，并明确必填、类型、默认、单位和清空语义。
- 支持单项查询、搜索/分页和子步骤原子编辑。
- 用 120 天墓碑删除/恢复，避免物理删除导致设备间复活。
- 用可选幂等键避免超时重试造成重复创建或重复完成。
- 保持已有 MCP 客户端兼容，尤其不改变现有 `list_todos` 的结果形态。

**非目标**
- 不做图片/封面上传、对象存储、客户端下载或跨设备图片同步。
- 不做批量删除、条件删除、多用户权限角色、Web UI 或 App 内 AI 聊天。
- 不把 `minutes`（计划时刻）误当作 `estimate`（预计耗时）。

## 现状与约束

- MCP 定义在 `server/app/mcp_server.py`；SQLite 合并、快照及 CRUD 在 `server/app/merge.py`。
- `entities(kind,id,payload_json,updated_at,deleted_at)` 已承载 Todo；快照会输出活动实体、`changes` 和 120 天内的 `deleted` 墓碑。
- MCP 每次实际写入需在 SQLite 事务内更新记录、`updated_at` 并递增 revision；提交后发布一条 SSE 事件。无变化和幂等重放不产生 revision/事件。
- Flutter Todo 字段包括 `text`, `done`, `date`, `minutes`, `estimate`, `priority`, `photos`, `tags`, `project`, `steps`, `paper`, `cover`, `pinned`, `repeat`, `createdAt`, `doneAt`, `focusOnly`, `remindBefore`。
- `minutes` 是一天中的计划时刻（0–1439 分钟）；MCP 使用 `time: HH:MM`。`estimate` 是预计耗时（分钟）。`remindBefore` 是提前提醒分钟数。
- Flutter 的 `photos` 与 `cover` 是设备本机路径。MCP 响应不得回传这些路径，仅可给出 `has_photos`/`has_cover` 布尔值；写操作不接受这两个字段。
- Streak 重复 Todo 完成时会推进原 Todo 到下一期并另建完成历史记录。若直接按同一 Todo ID 重试，会误完成下一期，因此重复完成必须按“发生日 + 幂等键”识别具体实例。

## 方案对比与选择

1. **仅补 create/update 字段**：改动较小，但不解决查询、步骤、删除/恢复和重复操作问题。
2. **完整 Todo 管理（本设计选定）**：增加单项读取、兼容的搜索/分页、完整安全字段写入、原子步骤工具、幂等创建、墓碑删除/恢复与重复实例幂等完成；不做图片同步。覆盖附件指出的主要缺口，且无需 Flutter 客户端改动。
3. **完整管理并同步图片**：再增加 blob 上传、哈希、存储、客户端下载和迁移；需要单独设计文件权限及生命周期，不属于当前 schema 扩展范围。

## MCP 工具设计

### 查询

#### `get_todo(todo_id)`
- `todo_id` 必填。
- 活动 Todo 返回规范化后的服务端 Todo JSON 和 `has_photos`/`has_cover`；不返回设备路径。
- 删除墓碑在保留期内返回 `{id, deleted: true, deleted_at}`，不返回原 Todo 正文；不存在或墓碑已过期返回明确 not-found。

#### `list_todos(...)`
- 保留当前返回 Todo 数组的结构及默认 `status="open"`，不改为 envelope。
- 现有过滤 `status=open|done|all`、`project`、单数 `tag`、`date` 全部保持兼容。
- 新增可选 `query`（正文不区分大小写子串）、`pinned`、`limit`（默认 100，范围 1..100）、`offset`（默认 0，非负）。过滤后按 `(createdAt,id)` 稳定排序，再分页。旧调用仍返回数组。
- 如需精确总数和 `hasMore`，新增 `search_todos_page`，返回 `{items,total,limit,offset,hasMore}`；不得悄悄改变旧工具的响应。
- `date` 接受 `YYYY-MM-DD` 或 Streak `DD-MM-YYYY`。

### 创建与编辑

#### `create_todo(...)`
- 必填 `text: string`，trim 后不得为空。
- 可选：`date: string?`、`time: string?`（`HH:MM`）、`estimate_minutes: int?`（1..1440）、`priority: int=0`（0..3）、`project: string=""`、`tags: list[string]=[]`、`pinned: bool=false`、`steps: list[{text: string}]`、`paper: int=-1`、`repeat: object?`、`focus_only: bool=false`、`remind_before_minutes: int?`、`idempotency_key: string?`。
- 服务端生成 UUID、`createdAt`，初始 `done=false`；不接受客户端指定同步戳或 `doneAt`。
- `date` 统一存为 `DD-MM-YYYY`，无日期存空字符串；`time` 映射到原生 `minutes`（0..1439）。无 date 时禁止 time、reminder 和 repeat。
- `paper` 接受 `-1`（默认）或 `0..8`（Streak 九种纸张）。`photos`/`cover` 不接受写入。
- priority 越界、负提醒分钟、非法步骤或 repeat 均返回参数错误，不静默截断。
- repeat 对象映射原生字段：`unit=days|weeks|months|years`、正整数 `every`、`weekdays`（1..7）、`by_weekday`、`day`、`from_done`、`last_day`、`spaced`。仅有 date 时才允许 repeat；`stage` 由服务端管理，创建为 0，不接受客户端写入。

#### 幂等创建
- 可选 `idempotency_key` 由调用端在同一逻辑动作的重试中复用。
- 新增一张 schema 迁移管理的幂等表：`scope,key,request_hash,response_json,created_at`，唯一键 `(scope,key)`；当前服务是单用户，scope 使用固定服务端作用域，绝不保存 Token 明文。若以后支持多用户，再扩展用户作用域。
- 相同 key 和相同规范化请求返回原 Todo/revision，不重复创建、备份或广播；相同 key 不同请求返回冲突。
- 不提供 key 时保留当前非幂等语义。幂等记录至少保留 30 天，并由 prune 清理。

#### `update_todo(...)`
- 必填 `todo_id`；只允许更新 `text,date,time,estimate_minutes,priority,project,tags,pinned,steps,paper,repeat,focus_only,remind_before_minutes`。
- 不允许修改 `id,createdAt,done,doneAt,photos,cover`；完成状态用完成工具。
- 可空字段提供清空标记 `clear_date,clear_time,clear_estimate,clear_repeat,clear_reminder`，默认 false。清空标志与同字段新值同时出现时拒绝。
- `clear_date=true` 遵循 Streak 现有编辑行为，同时清除时间、提前提醒和重复规则。若只需移除时间但保留日期，使用 `clear_time=true`。
- 至少须提供一个更新字段或清空标记；空更新拒绝。显式空 `text` 报错，不当作省略。
- 可选 `expected_updated_at` 作乐观锁；时间戳不匹配返回 conflict 和当前安全版 Todo。省略时在服务端写事务中更新。
### 子步骤

以下操作按 Todo ID 和 step ID 定位，在单个事务中读-改-写步骤数组，避免整数组覆盖造成并发丢更：
- `add_todo_step(todo_id,text)`：服务端生成 step UUID。
- `update_todo_step(todo_id,step_id,text)`。
- `complete_todo_step(todo_id,step_id,done=true)`。
- `remove_todo_step(todo_id,step_id)`。
- 空文本、未找到 Todo/步骤均返回明确错误；成功才更新戳、revision、备份和 SSE。

### 完成、删除、恢复

- `complete_todo(todo_id,done=true)` 只处理非重复 Todo；目标状态已满足时返回 unchanged，不增 revision。
- 对有 repeat 的 Todo，`complete_todo` 拒绝并提示使用重复发生工具，防止工具重试推进多期。
- 新增 `complete_todo_occurrence(todo_id,occurrence_date,idempotency_key,today_date?)`：`todo_id`、`occurrence_date`、`idempotency_key` 必填；`occurrence_date` 必须等于当前 Todo 的 due date。可选 `today_date` 是用户当前 Streak 逻辑日（`YYYY-MM-DD` 或 `DD-MM-YYYY`），用于推进下一期；省略时由服务端使用当前日期。服务端在一个事务中核对日期/未完成状态，按 `Todo.nextTime(today)` 规则推进原 Todo、重置下一期步骤，并创建独立完成历史 Todo（新 UUID、`done=true`、`doneAt` 为当前服务端时间）。相同 key 重放不再次推进；旧 occurrence 或不同 key 的重复请求返回 conflict。一次操作产生一个 revision、一个备份及一条 SSE 事件。
- `delete_todo(todo_id,confirm=false)` 默认仅预览并返回 `{requires_confirmation:true,todo_summary}`；只有 `confirm=true` 才写墓碑、清空 `updated_at`、增加 revision/备份并广播。仅支持单条删除，不支持过滤条件批量删除。
- 删除保留原 payload 供 120 天内恢复，但普通查询/快照只显示墓碑戳，不公开删除内容。
- `restore_todo(todo_id,confirm=false)` 默认预览；确认后仅能恢复保留期内且 payload 尚在的墓碑。清除 `deleted_at` 并以当前时间写 `updated_at`，增加 revision/备份并广播；同一 Todo ID 复用，较新戳使客户端穿过旧墓碑。过期或 payload 已清理时返回不可恢复错误。

## revision、备份与事件

- 实体/墓碑更新和 revision 在同一 SQLite 写事务内提交；仅提交成功后发布 SSE。
- 所有实际创建、编辑、步骤、完成、删除、恢复写操作写入兼容 Streak 的 JSON 备份；无变化与幂等重放不增加 revision、备份或 SSE。
- SSE 仅包含 revision/source/time，不包含 Todo 正文、图片路径或 Token。

## 验收

1. `tools/list` 的 schema 对必填、nullable、默认、枚举、单位与确认参数表达准确。
2. Todo 可写字段 round-trip；图片字段只输出布尔状态，不泄露本机路径。
3. `update_todo` 的省略/设置/清空区分正确；清空日期同时清除 time/reminder/repeat；无效请求事务回滚。
4. 幂等 create 同 key 重试只创建一次、只发一次 revision/SSE；同 key 不同请求冲突。
5. 子步骤操作只改变目标步骤，不覆盖其它步骤。
6. 普通 Todo 完成/重开幂等；重复发生完成重试不再次推进；旧 occurrence 或缺失 key 被拒绝。
7. 删除预览无写入；确认后产生 tombstone，快照不含活动 Todo，旧戳同步不能复活。
8. 保留期内恢复复用原 ID 且客户端可通过同步恢复；过期/无 payload 不可恢复。
9. MCP 与 Sync Token 鉴权隔离不变；现有服务端测试通过，新增测试覆盖以上所有边界。

## 实现者可决定

- `list_todos` 追加可选分页参数并保持数组响应；若需要精确总数/hasMore，可加 `search_todos_page`。
- 内部 DTO/辅助方法、错误文本、JSON key 命名、SQLite migration 使用 `PRAGMA user_version` 或版本表；需兼容已有数据库并可重复启动。
- Repeat 输入字段的 snake_case 到 Streak camelCase 映射与规则验证实现细节。

## 本期不做

- 图片/封面路径写入、回传、上传或下载。
- 批量删除、按筛选结果删除、清空 Todo。
- 对 AI 模型进行推理；本服务只提供 MCP 工具。
