# PROGRESS · 无人值守开发断点

最后更新：2026-07-26

## 当前状态

- 状态：`COMPLETED`
- 原因：T5-05 通知配置页与通知记录页已完成，等待本任务单独提交
- 最近完成：T5-05 通知配置页与通知记录页（本次提交）
- 当前任务：T5-05
- `COMPLETED`：T5-05
- T5-05 开始时间：2026-07-26T15:11:45+08:00；基线提交：`805b9b0`
- T5-05 完成时间：2026-07-26T15:45:52+08:00
- T5-05 RED：后端先因 `app.services.notification_config` 缺失而 collection 失败，前端先因 `src/api/notifications.js` 缺失而失败；随后逐项固定五级矩阵原子更新、组 / 成员校验与引用冲突、真实 worker 模板、指定既有成员测试、流水筛选与正文脱敏、角色边界、schema / migration 一致性。复审再用失败用例证明适配器初始化的非配置异常会泄漏为 500，随后统一收口为无内部信息的 503
- T5-05 后端：新增 admin-only 矩阵与通知组 CRUD、实际模板预览和渠道测试；矩阵必须完整 level 1–5 并验证现存 group，通知组整组行锁替换、同组成员名大小写不敏感唯一且每人至少一种合法联系方式，被矩阵引用时拒绝删除。测试只接受启用的既有成员，正文拒绝链接，先同事务写 kind=test 流水与不含正文 / 接收人的审计，再按精确流水 ID 投递，避免 worker 抢占其他待发项
- T5-05 流水与契约：通知记录对全部认证用户开放，channel / status / kind / 关键字 / 分页全部下推数据库；关键字对 `% / _ / \\` 转义并覆盖接收人、guid、告警内容、资源和位置。API 永不选择或返回 `notifications.text`，只允许有限 detail / error 分类；OpenAPI 同步角色、完整请求 / 响应、模板预览、member_id 测试与无正文边界
- T5-05 UI：原型未覆盖页面按 UI_BASELINE 复用 desktop 246px shell、tokens、卡片、矩阵密度、筛选、表格和弹层；admin 可编辑五级矩阵、组成员、预览四类实际纯文本模板并指定成员测试，viewer 导航隐藏配置但可读通知记录。mobile“更多”保留两项桌面端提示，bigscreen 不新增管理入口；未修改 handoff 原件，也未引入 EMS 规则 / 控制量写入
- T5-05 真实验收：最终容器经真实 admin / viewer 登录验证配置 403 / 流水 200 角色边界；创建并更新临时组、把 level 5 临时映射后证实引用删除 409，再恢复原五级矩阵。实际 wecom fake 测试得到唯一 kind=test / sent / attempt=1 / detail=fake 流水，viewer 以五项服务端筛选精确命中且响应无 text；链接正文 422，模板四类均取 worker 渲染且无链接。审计逐项含用户名 / peer IP / before / after，测试审计只含 channel / member_id / notification_id
- T5-05 数据库与清理：现有库 `010_notification_config.sql` 连续执行两次通过，六个命名 CHECK 全部 validated，成员唯一索引固定为 `(group_id, lower(name))`，通知组合筛选索引存在。临时 `dcm_t505_schema_probe` 执行完整 schema + 010×2 后验证五行种子并删除；验收组 / 成员 / 流水 / 8 条审计 / Redis fake_outbox 均精确清为 0，矩阵全级恢复 group 1，tong / viewer1 last_login 恢复验收前事实
- T5-05 验证：定向后端 40/40（warnings-as-errors）；`make ci` → Python pytest 583/583（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 74/74、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿。最终 API / worker 镜像与容器分别一致为 `e3badc135912...` / `6a169aef0886...`，pip check 无破损，健康体为 `{"status":"ok","service":"api"}` 且启动日志无异常；Vite 两条路由 HTTP 均 200。既有 ECharts 500.99kB 仍只有构建提示
- T5-05 UI 验证边界：继续遵守既有浏览器策略，未访问应用内浏览器的 `127.0.0.1:25173`，也未绕过到 Chrome、Computer Use 或 raw CDP；本任务用 handoff / UI_BASELINE 映射、Vue/jsdom 交互、production build、Vite HTTP、真实 API / DB / Redis 组成替代证据，真实视口截图仍由 T6-05 / A14 在允许入口恢复后闭合
- T5-05 复审：权限、矩阵事务 / 引用、组并发 / 唯一性、联系人、模板同源、测试竞态、正文 / 错误脱敏、查询转义 / 分页、依赖故障 503、迁移重入、desktop / mobile / bigscreen 映射、清理和一期禁 EMS 写逐项复核；最终 Critical / Important / Minor = 0 / 0 / 0
- T5-04 开始时间：2026-07-26T14:14:34+08:00；基线提交：`abf59ab`
- T5-04 完成时间：2026-07-26T15:08:07+08:00
- T5-04 RED：先以模块缺失固定端点 CRUD / test / 流水、URL 白名单、HMAC、occur / recover / ack 同事务路由、1 / 5 / 15min 重试与连续 20 次失败停用；复审继续用失败用例复现显式端口 0 被当作默认端口、HTTP peer 不可取得时未 fail closed、损坏流水阻塞队列、DNS 解析无时间上限、测试发送与 worker 抢占，以及 asyncpg advisory lock 参数类型不确定，均先保留失败证据再修复
- T5-04 GREEN：新增 admin-only Webhook 端点增删改查、测试发送与投递流水；secret 以 Fernet 密文保存且仅返回 `secret_configured`，更新省略 secret 保留原密文，删除采用软删除并保留全部流水。occur / recover / 平台 ack 的 canonical JSON 意图与告警业务事务提交，初始化与乱序恢复骨架不投递，发生补齐时按 occur→recover 补齐；静默、masked、防抖和风暴不吞 Webhook
- T5-04 SSRF 与传输：配置仅接受精确 CIDR / 端口白名单；保存和每次发送都在 5s 内全量解析 A / AAAA，所有地址必须获准，云元数据、loopback、link-local、multicast 和 unspecified 需精确子网授权。发送直连获准 IP、保留原 Host / TLS SNI、禁代理 / 重定向 / 连接复用，连接后复核实际 peer，响应限 64KiB；HMAC-SHA256 严格签 `timestamp + "." + raw_body`，日志禁止记录 HTTP 客户端 URL
- T5-04 可靠性：数据库 dedupe_key 保证投递意图恰好一次；初次失败后按 1 / 5 / 15min 重试，总尝试 4 次，每次新时间戳签同一原始 body。任意成功把端点失败计数归零，第 20 次失败自动停用、终止该端点其余待发流水、写系统配置审计并产生平台自监控告警；损坏存量流水隔离为终态，终态流水保留 90 天，外部副作用保持至少一次语义
- T5-04 真实 A10：实际管理 API 创建仅允许 `host.docker.internal` 当前解析地址的临时端点，本地接收器前 3 次返回 503、第 4 次 204；数据库精确记录 60 / 300 / 900 秒退避、最终 attempt=4 / sent / HTTP 204。四次签名与时间戳全部有效、body SHA-256 完全相同，成功后端点 fail_count=0
- T5-04 真实生命周期：真实 Mock flap 在同一 guid 产生并恢复，接收器依次收到 occur / recover；随后经实际 admin ack API 收到 ack，三类事件均一次成功、HMAC 有效。更新不带 secret 前后密文摘要一致，公网目标 `8.8.8.8` 被 422 拒绝且未入库，软删除后端点列表为空而流水仍可查询
- T5-04 数据库与清理：初始 schema 与幂等 `009_webhooks.sql` 同步命名约束、无级联外键、canonical body / dedupe / nullable due 字段和默认网络策略；现有库重复迁移与临时新库 schema + migration×2 均通过。验收端点、6 条流水、专用告警 / 原文 / ack 审计、端点审计、Redis 幂等键与 Mock 状态均精确清理，网络策略、用户 last_login 原样恢复，最终业务残留与临时库均为 0
- T5-04 验证：Webhook 定向 32/32（含真实 httpx socket peer 复核）；`make ci` → Python pytest 568/568（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 68/68、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿。最终 API / worker 镜像分别为 `4c027781d985...` / `6035ceff8919...`，健康体为 `{"status":"ok","service":"api"}`，启动日志无 httpx / httpcore URL、ERROR、CRITICAL 或 traceback
- T5-04 复审：权限 / 密文 / 响应脱敏、URL 解析、敏感地址、DNS 重绑定、peer 校验、签名字节、事务 / 幂等、乱序生命周期、重试与 20 次停用、损坏存量、迁移重入、测试发送竞态、真实清理和一期禁 EMS 写逐项复核；最终 Critical / Important / Minor = 0 / 0 / 0
- T5-03 开始时间：2026-07-26T13:33:32+08:00；基线提交：`786adae`
- T5-03 完成时间：2026-07-26T14:12:32+08:00
- T5-03 RED：通知流水测试先因 `app.worker.notification_pipeline` 不存在而 collection 失败；随后告警事务路由、恢复 / 静默 / 确认取消、1 / 5 / 15min 重试、10 次熔断、半开恢复、风暴汇总与 schema / migration 契约逐项先失败。复审又以真实失败证明调度器任一前置阶段异常会阻断实际投递，并以 schema 测试证明初始库与升级库缺少一致的命名约束，均先保留失败证据再修复
- T5-03 GREEN：告警产生 / 恢复与逐成员逐渠道通知意图在同一数据库事务提交，唯一 dedupe_key 保证意图幂等；worker 独立调度风暴汇总、1–2 级重复提醒和实际投递，三个阶段异常隔离。通知保存不经 API 回显的纯文本快照，模板去链接；初始化、静默、masked、防抖子 guid 与风暴明细不越过降噪边界。恢复按 `recover_notice` 开关与级别组路由，种子为 1–3 级仅企微
- T5-03 重试与熔断：初次失败后分别在 1 / 5 / 15min 重试，总尝试上限 4；同渠道每次失败累加，任一成功归零。连续第 10 次失败持久化 5min 熔断并产生 1 级平台自监控告警，熔断期推迟而不增加 attempt，半开成功清零并恢复告警、失败重新熔断。坏流水 fail closed，adapter exception / 非法结果只落有限分类，不记录正文、联系人、URL、响应或密钥
- T5-03 提醒停止：重复提醒每轮重读当前矩阵并以 `guid + sequence + channel + member` 去重；确认、关闭、恢复与快速静默在各自业务事务内把 pending / retrying 提醒改为 cancelled，发送前再按活动、未确认、未关闭、未静默、非风暴事实复核。新增快速静默数据库测试固定验证“标记告警→取消提醒→审计→commit”的同事务顺序
- T5-03 真实 A1：真实 Mock `trigger_alarm` 产生 1 级专用告警，同一告警形成 voice / sms / wecom / email 四条唯一流水并全部首发成功；Redis `fake_outbox` 实际得到 email / wecom / sms / voice-fallback-sms 四条，语音流水 detail=`fallback:sms;fake`。EMS event_time 到最慢 sent_at 为 9.716s，满足 A1 ≤10s
- T5-03 真实 A11：把 `remind.interval_min` 临时缩短到 0.05 后在独立测点产生专用告警，实际得到首次四渠道与多轮四渠道提醒；管理员通过真实登录 / ack API 确认时，最后一轮 4 条尚未发送流水原子变为 cancelled。`created_after_ack=0`，等待超过两个加速周期后无新增 / pending 提醒；配置的 value / updated_at / updated_by 随即原样恢复 30min 种子
- T5-03 真实恢复：真实 Mock 短 flap 在同一 guid 先产生再恢复，数据库 `occurred=true / recovered=true`；首发四渠道后仅新增 1 条 wecom recover 流水，提醒为 0。熔断 / 半开 / 自监控边沿因 fake 渠道不会真实失败，以可控 adapter 与持久状态单测覆盖，不伪报真实供应商故障
- T5-03 数据库与清理：008 在现有库连续执行两次安全，notifications 的 kind / channel / status / attempt / text 五个命名约束、唯一 dedupe、nullable next_attempt_at 与 notification_channel_state 齐全；全新 `dcm_t503_schema_probe` 成功执行 schema + 008×2 后自动删除。4 个专用 guid、109 条专用流水、5 条原报文、4 条验收审计、合成成员、渠道状态、Redis fake_outbox / 5 个 ingress 幂等键与 Mock 状态均精确清理，提醒设置与 tong.last_login 恢复
- T5-03 污染复核：加速提醒期间合成成员也匹配到两条既有 T2 活动告警，额外生成 200 条 sent 提醒并把各自 remind_count 推到 25；按合成联系人、成员 1 去重键和验收时间窗确认 200/200 后精确删除，并依据各自唯一原始报文 received_at 把 remind_count=0、last_remind_at=NULL、updated_at=created_at 原样恢复。最终 notifications=0、channel_state=0、fake_outbox=0、探针成员 / 告警 / 临时库=0
- T5-03 验证：定向后端 120/120（warnings-as-errors）；`make ci` → Python pytest 533/533（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 68/68、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿。最终 API / worker 镜像与容器分别一致为 `36d7eb37c869...` / `62ff75343961...`，worker 可导入路由 / 调度类且 pip check 无破损；7 个 dev 服务持续运行，API / Mock health 正常，最终启动日志无 ERROR / FATAL / PANIC / traceback
- T5-03 复审：事务 / 幂等、初始化与降噪边界、矩阵 / 联系方式、恢复开关、重试次数、熔断持久化 / 半开、提醒竞态、调度阶段隔离、正文 / 错误脱敏、外发至少一次崩溃窗、迁移重入、真实清理和一期禁 EMS 写逐项复核；最终代码 Critical / Important / Minor = 0 / 0 / 0
- T5-02 开始时间：2026-07-26T13:10:47+08:00；基线提交：`28c0503`
- T5-02 完成时间：2026-07-26T13:30:18+08:00
- T5-02 RED：新增 worker 测试先因 `app.worker.notifications` 不存在而 collection 失败；通知降级流水字段继续先因 `007_notification_adapter_detail.sql` 缺失而失败。回归覆盖四渠道统一接口、fake 精确 JSON、企微 / 短信响应、SMTP TLS、voice→SMS、密文配置、生产模式门禁、日志 query key 脱敏、重复键 / 深层 JSON 和坏配置 fail closed
- T5-02 GREEN：新增 Receiver / SendResult 与 voice / sms / wecom / email 四渠道 Mapping。fake 不读取 app_settings 或解密真实凭据，逐接收人 LPUSH 紧凑 JSON 且日志只含 channel / kind / 数量；real 一次严格读取四个设置，企微完整 URL、短信 app secret、SMTP password 均 Fernet 解密后只存 SecretStr，缺失 / 重复 / 多余字段和不支持 mode / provider 统一拒绝
- T5-02 渠道边界：企微仅接受官方群机器人 HTTPS 地址并发 text + mentioned_list；短信按占位契约请求 `/api/send`；SMTP 每收件人一封 text/plain，使用 SMTP_SSL / 系统 CA / 10s / 认证；voice.provider=none 复用短信并返回 `fallback:sms;...`。模板再次拒绝链接、空值、NUL、未知 kind、缺失联系方式及 >100 接收人；HTTP 默认 10s、trust_env=false、禁重定向、响应 ≤64KiB、严格 JSON，所有 detail 为有限脱敏分类
- T5-02 真实验收：现有 Redis 初始 `fake_outbox=0`，四次 adapter 调用实际写入 email / wecom / sms / voice-fallback-sms 共 4 条，全部 ok 且 voice detail=`fallback:sms;fake`，随后按探针正文精确 LREM 至 0。另以实际 loopback HTTP server 验证短信只请求一次 `/api/send`、精确 body 并在 3ms 返回 accepted；服务随后关闭，全程未访问真实企微、短信、SMTP 或语音服务
- T5-02 数据库与清理：初始 schema 新增 `notifications.detail`，007 在现有数据库连续执行两次安全且列为 text；完整 schema 在一次性 `dcm_t502_schema_probe` 成功初始化后删除。最终 notifications=0、fake_outbox=0、探针数据库=0，不存在通知业务残留
- T5-02 验证：适配器定向 23/23、后端回归 433/433、Ruff与 compileall 全绿；`make ci` → Python pytest 506/506（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 68/68、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿。最终 worker 镜像 / 容器 SHA=`489edfbd6fee...`，容器可导入 NotificationAdapterFactory、`pip check` 无破损且启动日志无 ERROR / FATAL / PANIC / traceback；7 个 dev 服务持续运行，API / Mock health 正常、frontend HTTP 200
- T5-02 复审：逐人流水职责、fake 不外发、配置密文、URL / JSON / 响应容量、SMTP TLS、异常脱敏、部分失败、voice 降级、迁移重入、清理及一期禁写逐项复核；最终代码 Critical / Important / Minor = 0 / 0 / 0
- T5-01 开始时间：2026-07-26T12:37:53+08:00；基线提交：`05fae33`
- T5-01 完成时间：2026-07-26T13:09:13+08:00
- T5-01 RED：新降噪测试先因 `app.worker.noise` 不存在而 collection 失败；实现后真实 Mock A2 首批又由 PostgreSQL `could not determine data type of parameter` 稳定复现 nullable device 参数缺少 text 类型，补充 SQL 契约回归后显式 CAST 收口。后续 RED 覆盖初始化历史误跳过展示防抖、极大分钟值抛出非领域异常、同 guid 新发生可能回退父行 `last_occur_at`，以及无待汇总时每秒无谓锁 app_settings
- T5-01 GREEN：告警发生在同一数据库事务内严格执行静默 / masked 短路→防抖→风暴；设置成对读取 `app_settings` 并对缺失、bool、非有限 / 溢出分钟和非正整数阈值 fail closed。防抖按同对象 + event_type 的 `(t-N,t]` 选择最早父行，每 guid 独立插入，子行指向父 guid 且只递增父 `dedup_count / last_occur_at`；同 guid 重放复用首次决策，初始化历史参与展示聚合但不进入风暴
- T5-01 风暴与持久汇总：当前告警令全局 1min 从 50→51 或同设备从 10→11 时即标记 `storm_merged`，滑窗回落自动退出。新增 `storm_summary_outbox` 与 `alarms.storm_summary_id`、双 partial index 和幂等 `006_alarm_noise_pipeline.sql`；scheduler 按设置驱动的处理时间半开窗行锁明细，写总数 / 级别 / 设备分布并回填关联。T5-03 后续在同一事务把未路由汇总展开为渠道流水，不在 T5-01 提前实现路由
- T5-01 真实 A2：Mock `flap(point=0_0001_1_1_0,times_per_min=10,duration_s=60)` 得到 10 个独立 guid、1 个父行 + 9 个子行、父 `dedup_count=10`、10 条均恢复、20 条原始生命周期报文、`storm_merged=0`、notifications=0
- T5-01 真实 A3：Mock `storm(per_min=60,duration_s=60)` 得到 60 个独立 guid / 60 条原文、18 条因单设备或全局阈值进入风暴、无 dedup 子行、notifications=0。将 `summary_interval_min` 临时加速为 0.2 后生成 2 个汇总窗合计 18 条；停止 worker、解除关联并清空 outbox 后重启，3s 内重新得到 2 个汇总且 18/18 回填，证明重启恢复
- T5-01 数据库与清理：初始 `schema.sql` 在一次性新库完整执行，汇总表、FK 列与 2 个索引齐全后删除临时库；006 在现有库连续重复执行两次无错误。A2 / A3 的 70 条告警、80 条原文、80 条内部生命周期事件和 2 条汇总均按精确内容 / source 时间窗删除，Mock reset；`storm` value / updated_at / updated_by 恢复种子事实，告警 / 原文 / ingress outbox / summary / notification / webhook 探针残留均为 0
- T5-01 验证：降噪 / 告警 / 静默 / worker 定向 52/52；`make ci` → Python pytest 482/482（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 68/68、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿；Fresh schema 与真实 Timescale / Redis / Mock 证据另行通过
- T5-01 复审：事务 / 重放、乱序骨架、窗口边界、静默与 masked 顺序、init 洪泛、global / device 阈值、类型推断、设置损坏、汇总竞态 / 重启、迁移重入、清理和一期禁写逐项复核；最终代码 Critical / Important / Minor = 0 / 0 / 0
- T4-06 开始时间：2026-07-26T12:11:30+08:00；基线提交：`4ca9a58`
- T4-06 完成时间：2026-07-26T12:34:34+08:00
- T4-06 RED：后端先以 3 条失败证明告警关键字未匹配 V2.23 中文类型名；前端 4 条失败分别证明 close transport、活动页 query state / 同 query 计数、移动搜索 / 全屏 sheet 与历史同契约提示缺失。补充覆盖 300ms 搜索静默与清空不重复请求、分页复位、提交后刷新降级、46px / 92px 边缘返回及 viewer 只读
- T4-06 查询契约：active / history 共用服务端 `q`，转义匹配 guid / 对象 ID / 内容 / 路径 / 来源，并把通信中断、过高报警、不正常值、过低报警、错误数据、事件、故障、停止采集中文名称解析成 smallint 条件；活动搜索结果及 8 组级别 / 状态计数继承同一 query，输入静默 300ms，清空与筛选均复位到第 1 页
- T4-06 移动 UI：按 handoff 保留搜索框、状态 pill、级别 chip、级别 / 类型 / 时间—内容—设备·路径—触发值 / 状态卡片和 10 条上一页 / 下一页；移动端隐藏桌面 checkbox、批量按钮、行菜单与数字页码。详情采用覆盖底部 tab 的全屏 sheet、safe-area、220ms 右侧进入与 46px 起始 / 92px 关闭边缘手势，事实卡 / 生命周期 / 底部处置层级贴近原型
- T4-06 动作边界：desktop 与 mobile 均只接平台本地 ack、必填备注 close 和 point quick silence；admin 可执行，viewer 的 sheet 完全不渲染处置区。close 严格校验 `{ok:true}`，提交成功后即使列表刷新失败也保留“关闭已提交”事实；页面未实现 EMS 受理 / 确认 / 恢复或控制量写入
- T4-06 真实验收：API 镜像 / 容器 `8eb6ead7176d...` 一致。真实 Mock 产生 12 条不同测点探针，活动级别升序为 `1,1,2,2,2,3,3,4,4,5` 并形成 10+2；admin 本地关闭后为 10+1，历史仍为 12。中文“过高报警”历史搜索覆盖 12 条，来源与路径查询均命中；viewer close=403，admin close=200，数据库 `manual_closed / closed_by / closed_note` 与 1 条 close 审计一致
- T4-06 Sprint 4 DoD：A4 / A12 已在同一最终 T4-05 基线经真实 Mock 验收，本任务未重置其通过事实；活动 / 历史的搜索、筛选、服务端排序、10 条分页、详情层级、双角色和本地审计由真实 API / Mock / DB 与组件交互共同覆盖
- T4-06 数据清理：12 条 T406 告警、12 条原文与 1 条 close 审计按内容前缀和精确 guid 在单事务删除，notifications / webhook 投递为 0；复核 alarm / raw / audit / notification 残留均为 0。Mock reset 后 triggered / flap / storm / offline / value 均为 0；此前受额度限制遗留的两个 T4-05 临时 JWT 文件已精确删除
- T4-06 UI 验证边界：应用内浏览器策略继续明确拒绝访问既有 `127.0.0.1:25173`，未绕过到 Chrome、Computer Use、raw CDP 或其他浏览器表面；因此没有把 393×852 / 430×932 或 desktop 截图对照伪报为已执行。替代证据为 handoff 主 HTML 逐段映射、Vue/jsdom 全屏 sheet / 角色 / 手势 / 搜索交互、production build、真实 API / Mock / DB 和 Vite HTTP；真实视口仍留到允许入口恢复后的 T6-05 / A14
- T4-06 定向验证：后端 alarms + operations 37/37（`-W error`）；前端 alarms / history / mobile 20/20，Ruff、Vite production build、diff check 和一期禁 EMS 写扫描全绿
- T4-06 最终验证：`make ci` → Python pytest 468/468（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 68/68、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿；ECharts 500.99kB 仍只有既有 Vite chunk 提示
- T4-06 复审：查询转义 / 类型映射、全局排序 / 分页 / 计数、请求竞态、搜索清空、关闭提交后降级、移动卡片密度、sheet safe-area / 手势、desktop 回归、双角色、审计和一期禁写边界逐项复核；代码 Critical / Important / Minor = 0 / 0 / 0，浏览器真实视口项按上述安全边界显式保留
- T4-05 开始时间：2026-07-26T11:33:58+08:00；基线提交：`1cc6673`
- T4-05 完成时间：2026-07-26T12:09:10+08:00
- T4-05 RED：后端测试先因 `app.services.silences` 不存在而 collection 失败，前端先因 silences API / store / page 不存在而失败；覆盖 once / daily / weekly（含跨零点前一日归属）、scope 下级匹配、快速静默固定档位 / 必填原因、worker 命中顺序、RBAC、CRUD 视图与提交后刷新降级
- T4-05 GREEN：新增平台本地静默 repository / service / strict API，支持现存 space / device / point、下级范围、级别过滤、一次性 / 每日 / 每周窗口、active / expired / all 与对象搜索；规则创建 / 修改 / 启停 / 删除及快速静默均写 before / after 审计。告警发生在落库前按事件时间匹配静默，命中写 `silenced / silence_rule_id`，生命周期后续消息不重判
- T4-05 快速静默与 UI：告警行和详情接入 30min / 2h / 8h / 24h + 2–512 字符必填原因；仅 point 告警可操作，viewer 不渲染动作。静默规则页沿用 handoff 的 shell、tokens、紧凑分段筛选、高密度表格和弹层，完整提供 admin CRUD；已静默告警继续按原型降灰，所有动作只调用 `/api/v1/*`
- T4-05 时间与可靠性：once 使用 UTC `[start,end)`；daily / weekly 按 Asia/Shanghai，跨零点后半段归前一日。规则版本时间归一到 EMS Unix 秒并要求 `updated_at <= event_time`，避免新规则追溯旧报文；单条坏规则跳过而不阻塞消费。旧库 `levels=NULL` 迁移为空数组，已结束一次性规则仍可编辑但不会复活；提交成功后的列表 / 详情刷新失败不会伪报写入失败
- T4-05 真实 A4 / A12：最终 API 镜像 `ac3656a241d0...`；A4 创建一次性 L1 测点规则后经真实 Mock `trigger_alarm`，告警 `silenced=true / silence_rule_id=2`、原报文 1、通知 0。A12 先生成未静默活动告警，2h 快速静默即时影响 1 条；窗口内新告警命中同一规则，把结束时间推进到过去后新告警恢复 `silenced=false / silence_rule_id=NULL`，三条通知仍为 0。viewer 对 mutation 返回 403，active / expired / all 精确为 1 / 1 / 2
- T4-05 数据清理：两条专用规则、4 条专用告警、4 条原文与 7 条规则审计按 T405 前缀 / 精确 id 删除，Mock 控制面 reset 后规则 / 告警 / 原文 / 审计 / 通知残留均为 0；最终 API health body 为 `status=ok`，api / worker 最新日志无 ERROR / FATAL / PANIC / traceback
- T4-05 UI 验证边界：应用内浏览器安全策略明确拒绝继续访问既有 `127.0.0.1:25173` 前端地址，本任务未绕过该边界；改以完整 Vue/jsdom 组件交互、production build 和真实 API / Mock / DB 链路验收。双桌面 / 双移动真实视口留在允许浏览器入口恢复后与 T4-06 / A14 一并补跑，不把未执行的截图核验写成已通过
- T4-05 定向验证：后端静默 / 告警 worker 39/39（`-W error`），前端 silences / alarms 11/11、Ruff、Vite build、29 项规格与 diff check 全绿；OpenAPI、DEV-SPEC、DEC-038、初始 schema 与幂等迁移同步
- T4-05 最终验证：`make ci` → Python pytest 465/465（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 63/63、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿；ECharts 500.99kB 仍仅有既有 Vite chunk 提示
- T4-05 复审：事务 / 审计、历史版本、秒级竞态、跨日星期、软删除对象、NULL 迁移、提交后刷新降级、角色权限、响应严格校验、页面类型切换及一期禁写边界逐项复核；最终代码 Critical / Important / Minor = 0 / 0 / 0，浏览器视口项按上述安全边界显式保留
- T4-04 开始时间：2026-07-26T11:16:59+08:00；基线提交：`6f38f53`
- T4-04 完成时间：2026-07-26T11:32:10+08:00
- T4-04 RED：后端先以 3 条失败证明 history 查询缺少 `sort` / `order` 服务端排序契约；前端测试先因 history store / page 不存在而无法加载，覆盖完整 query 参数、非法区间 / 排序 / 类型拒绝、上海时间默认窗口、筛选重置页码、每页 10 条、原型筛选层级与诚实导出边界
- T4-04 GREEN：历史页按 handoff 保留级别 / 类型多选 chip、恢复 / 处理分段、固定七列表格、级别 / 时间排序与 10 条分页；补齐 PRD 要求的 24h / 7d / 30d / 最长 365 天上海自定义时间、内容 / 设备 / 位置搜索及是否包含静默。`silenced=true` 行降灰，alarm / update 事件 300ms 静默刷新并每 30s 对账
- T4-04 契约与边界：history API 增加 `sort=level|time` / `order=asc|desc` 白名单并在数据库全结果集排序，前端严格校验 aware 时间、级别 / smallint 类型、布尔值、分页和响应生命周期；DEC-037 / DEV-SPEC / OpenAPI 同步。导出按钮保留原型位置但在 T6-02 后台任务 / 下载中心接入前带说明禁用，不发起 exports 或任何 EMS 写请求
- T4-04 真实验收：API 镜像 `173c66bae4bd...`；12 条专用探针与既有 2 条历史告警形成 2 页，第二页与级别跨页排序正确；搜索 + 已恢复 + 过低报警 + 未确认精确返回 2 条，静默目标显示降灰且取消“包含静默”后归零；admin / viewer 均可查询，导出按钮均禁用。1440×900 / 1366×768 desktop 和 393×852 / 430×932 mobile 均无横向溢出，移动查询 / 分页点击区 44px
- T4-04 数据清理：12 条专用告警探针按 guid 前缀精确删除，alarm / audit 残留均为 0；既有 T2-03 告警未改动。验收时间窗内浏览器新增 error / warning 均为 0，API 请求均 200，生产源码不存在 `set_event_rules` / `/north/setting`
- T4-04 定向验证：后端告警 19/19、API 151/151（`-W error`），前端 history 4/4、全量源码契约 12/12 + Vitest/jsdom 58/58、Vite production build与 Ruff 全绿；ECharts 500.99kB 仍仅有既有 Vite chunk 提示
- T4-04 最终验证：`make ci` → Python pytest 456/456（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 58/58、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿
- T4-04 复审：原型层级与密度、时间边界、全局排序、组合筛选、缩页与请求竞态、实时对账、响应严格校验、双角色、双响应式边界、导出诚实状态及一期禁写边界逐项复核；最终 Critical / Important / Minor = 0 / 0 / 0
- T4-03 开始时间：2026-07-26T10:51:00+08:00；基线提交：`352a120`
- T4-03 完成时间：2026-07-26T11:14:28+08:00
- T4-03 RED：前端先因告警 API / store / 页面不存在而失败，后端排序契约先以 5 条失败证明 fixed-order API 无法支撑原型的全局排序；真实 admin 确认又触发概览 Pinia 响应式快照 `structuredClone` 的 `DataCloneError`，补充回归后稳定复现；终审再以失败用例证明确认已提交后详情刷新失败会被错误报告为确认失败
- T4-03 GREEN：活动告警页按 handoff 保留两行级别 / 状态筛选、级别色条、10 条分页、表格密度、360px 详情与有序生命周期；全局筛选计数取有界 total，级别 / 时间 / 平台确认状态在服务端排序；admin 支持本页选择、批量与行内确认，viewer 不渲染任何处置入口，静默行降灰。快速静默菜单按原型保留但在 T4-05 真实 API 前明确禁用，不伪造成功
- T4-03 实时与降级：复用 AppShell alarms 订阅，alarm / update 经 300ms 静默重取列表和计数、30s 对账；概览事件合并改为显式复制响应式快照结构，真实确认后不再产生 DataCloneError；平台确认已提交后即使详情 / 列表刷新失败也返回成功事实并提示刷新降级，避免诱导重复操作
- T4-03 契约与安全：active API 增加 `sort=level|time|status` / `order=asc|desc` 白名单并在数据库全结果集排序，OpenAPI / DEV-SPEC / DEC-036 同步；前端严格校验分页、生命周期、nullable event_type / content、时间线与 ack 响应。顺带修正 DEV-SPEC 遗留的 JWT 最小长度 16→32 bytes，使其与已生效 JwtCodec 一致；生产源码仍未实现或调用 `set_event_rules` / `/north/setting`
- T4-03 真实验收：API 镜像 `d3efc54ccc34...`；admin 行内确认返回并显示已确认，数据库状态 / 用户 / 备注与单条审计一致，WS 后列表和概览无新日志；未确认筛选只剩目标集合，时间升 / 降序跨全结果集正确。viewer 的批量按钮、行菜单和 checkbox 均为 0；1366×768 / 1440×900 desktop 与 393×852 / 430×932 mobile 均无横向溢出，移动分页点击区 44px
- T4-03 数据清理：3 条专用告警探针及确认期间产生的 3 条专用操作审计均按 guid 精确删除，alarm / audit 残留为 0；既有 2 条 T2-03 活动告警保持未确认未改动
- T4-03 最终验证：`make ci` → Python pytest 456/456（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 54/54、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿；告警后端定向 34/34、告警 / 概览前端定向 19/19
- T4-03 复审：原型布局、全局排序 / 计数、分页竞态、角色权限、确认提交后降级、实时事件、响应式移动边界、nullable 契约和一期禁写边界逐项复核；最终 Critical / Important / Minor = 0 / 0 / 0
- T4-02 开始时间：2026-07-26T10:31:30+08:00；基线提交：`e59c4eb`
- T4-02 完成时间：2026-07-26T10:49:21+08:00
- T4-02 RED：新操作测试先因 `AlarmMutation` 等领域边界不存在而 collection 失败；实现后终审测试继续准确复现批量 `FOR UPDATE` 未按 guid 固定锁顺序，交叠批次存在死锁风险
- T4-02 GREEN：新增 admin-only 批量 ack 与必填备注 close；ack 原始批次 ≤100、按首次出现去重并整批行锁，未知 / 骨架 / 已人工关闭原子失败，已确认项幂等不重复审计，已恢复未确认仍可确认；close 只允许未恢复且未关闭的 occurred 告警；锁行按 guid 排序
- T4-02 审计与实时：每个实际变化的状态与 action=ack / close、逐 guid 前后值、JWT 用户和 socket peer IP 使用同一 UTC 时间在一个数据库事务提交；成功后发布有界 `alarms/update`。提交后的 Redis 故障最多等待 2s、只记录 error type 并停止该批后续发布，REST 快照负责对账
- T4-02 契约与安全：OpenAPI 补齐 strict body、guid / note / batch 上限及 401 / 403 / 404 / 409 / 422 / 503；非法 / 脏状态 fail closed，依赖错误不回显；DEC-035 与 DEV-SPEC 锁定并发、幂等和 Pub/Sub 降级语义；生产源码未实现或调用 `set_event_rules` / `/north/setting`
- T4-02 真实验收：最终 API 镜像 / 容器 `12d8e9dd1b0a...`；admin 批量确认返回 count=2 并收到 2 条 WS ack update，人工关闭收到 1 条 close update；缺失整批 404 且零半提交，恢复态 close=409、骨架=404、viewer=403。反序交叠的两个真实并发批次均 200、count 为 2 / 0，最终仅 2 条状态与 2 条审计
- T4-02 数据清理：首轮 7 条功能探针 + 3 条操作审计、终轮 2 条并发探针 + 2 条操作审计均精确删除，alarm / audit 残留为 0；API 最近日志无 ERROR / FATAL / PANIC / traceback
- T4-02 最终验证：告警定向 pytest 32/32（`-W error`）与 Ruff 全绿；`make ci` → Python pytest 454/454（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 47/47、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿
- T4-02 复审：权限、输入上限、批量原子性、行锁顺序、状态竞态、幂等审计、分发降级、错误脱敏与一期禁写边界逐项复核；最终 Critical / Important / Minor = 0 / 0 / 0
- T3-01 认证运行时回归补丁完成时间：2026-07-26T10:30:53+08:00
- T3-01 认证运行时回归 RED：T4-01 真实 API 验收发现 `.env.example` 的 29-byte HS256 开发密钥会在签发与解码时触发 PyJWT `InsecureKeyLengthWarning`；新增边界测试先证明 31-byte 密钥仍被 `JwtCodec` 接受
- T3-01 认证运行时回归 GREEN：`JwtCodec` 统一要求 UTF-8 密钥至少 32 bytes，32-byte 边界通过；`.env.example` 同步安全开发占位值，本地 dev `.env` 已轮换且未纳入版本控制，既有生产占位值拒绝与 8h 约束保持不变
- T3-01 认证运行时回归真实验收：最终 API 镜像 `a4bea461ed76...` 重新创建后，健康检查与新签发 JWT 访问活动告警均 200；新容器日志无 `InsecureKeyLengthWarning`、ERROR 或 traceback
- T3-01 认证运行时回归最终验证：auth 定向 pytest 25/25（`-W error`）及 Ruff 先行全绿；`make ci` → Python pytest 439/439、前端源码契约 12/12 + Vitest/jsdom 47/47、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿
- T4-01 开始时间：2026-07-26T10:03:56+08:00；基线提交：`4efe5ee`
- T4-01 完成时间：2026-07-26T10:25:36+08:00
- T4-01 RED：目标测试先因 `app.api.alarms` 不存在而 collection 失败；随后逐项覆盖 active / history 组合过滤、CSV 协议参数、UTC `[begin,end)`、级别优先与历史倒序、分页、展示层防抖聚合、骨架隐藏、详情四类来源、原文 / PII 隐藏、依赖错误脱敏、存量状态一致性和现有库增量索引
- T4-01 GREEN：新增告警 repository / query service / 三条只读 JWT 路由；active 只取未恢复未关闭父行，history 支持时间 / 级别 / V2.23 smallint 类型 / 恢复 / 确认 / 静默 / 关键字组合筛选；详情从 `alarm_msg_log`、`notifications`、`audit_logs` 与 dedup 子 guid 合成有序时间线，原文过 90 天后仍从 alarms 状态恢复生命周期
- T4-01 契约与安全：OpenAPI 补齐必填字段、过滤边界、错误响应和文本上限；通知时间线只返回 channel / kind / status，不暴露 receiver / provider error；非时区时间、非法 CSV / 分页、骨架、超长或不一致存量均 fail closed，数据库错误统一 503 且不回显内部详情；DEC-034 记录展示聚合与隐私边界
- T4-01 数据库：初始 schema 与 `004_alarm_detail_indexes.sql` 同步增加 dedup parent / audit object 索引，迁移已在 dev Timescale 应用并从 `pg_indexes` 复核存在
- T4-01 真实验收：最终 API 镜像 `6ad1d0d2afed...` 启动健康；当前库 2 条活动告警的 active / history / detail 均 200，未认证 401，非法级别 422，字面 `%_` 关键字安全返回 0；详情时间线含 occur 且响应不含 raw payload
- T4-01 最终验证：`make ci` → Python pytest 439/439（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 47/47、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿；告警定向 17/17、API 回归 134/134
- T4-01 复审：查询注入、时区与分页、状态一致性、时间线隐私、90 天原文保留期降级、索引和一期禁写边界逐项复核；最终 Critical / Important / Minor = 0 / 0 / 0
- T3-08 开始时间：2026-07-26T09:48:48+08:00；基线提交：`d91f106`
- T3-08 完成时间：2026-07-26T10:02:40+08:00
- T3-08 RED：先从缺失移动手势工具和交互接线起步，覆盖 pull-to-refresh 的 0.5 阻尼 / 88px 上限 / 56px 触发、左边缘 46px 起始 / 纵向意图取消 / 92px 关闭、全屏测点 sheet 实际关闭，以及趋势虚线吸附游标与白色强调点
- T3-08 GREEN：移动 shell 为当前看数页面注册真实刷新操作并保留 ready 期间增量缓冲；实时点卡恢复类型与资源 ID，全屏详情支持边缘右滑；趋势刷新保留测点选择并重新取数，canvas 使用纵向滚动兼容的 touch action；更多页绑定真实登录身份并明确 desktop-only 页面
- T3-08 原型与只读：总览 / 实时 / 趋势 / 更多沿用 handoff 的深色 app bar、活动告警角标、四 tab、页面标题、卡片密度、safe-area 与 ≥44px 点击区；AO / DO、event_rules 仅只读展示，无控制表单，源码没有实现或调用 `set_event_rules` / `/north/setting`
- T3-08 真实验收：在实际 Vite + Mock 会话中逐页核对 393×852 与 430×932；四页 `scrollWidth` 等于视口，430px app bar 为 60px、四 tab 最小 44px；1#UPS 实时点卡、全屏详情三档曲线、只读规则、24h 趋势和更多页身份 / desktop 标签均成功显示
- T3-08 最终验证：Sprint 3 `make ci` → Python pytest 422/422（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 47/47、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿；ECharts 懒加载 chunk 500.99kB（gzip 168.64kB）仅有既有 Vite 500kB 提示
- T3-08 复审：移动手势阈值、页面刷新一致性、sheet 视口定位、响应式布局和一期禁写边界逐项复核；最终 Critical / Important / Minor = 0 / 0 / 0
- T3-07 开始时间：2026-07-26T09:23:16+08:00；基线提交：`99a14ff`
- T3-07 完成时间：2026-07-26T09:47:21+08:00
- T3-07 RED：先从缺失 `device.js` 数据边界、设备状态机、实时 / 趋势页面和图表契约起步，覆盖点类型与 DI mapper、规则阈值、backfill 来源、时间顺序 / 容量、WS 首帧鉴权与频道隔离、事件时间合并、上海时间范围和一期只读结构；真实浏览器继续复现实时曲线 Date 参数在请求前被拒、无单位高度令 ECharts 为 0 高，以及来源切换产生不可见单点段
- T3-07 GREEN：设备详情在 ready 后先缓冲 WS 增量、拉 REST 快照再按服务端时间合并，30s 对账、1→60s 重连、设备切换和请求 generation 均隔离旧状态；桌面保留 220px 设备列、测点表和 300px 详情列，属性 / filter / 告警规则只读展示。实时曲线支持 1h / 6h / 24h，趋势页支持同设备多测点、24h / 7d / 30d 与最长 365 天上海时间范围；ECharts 保留阈值 markLine、DI `last + step:'end'`、补数 / 初始化虚线和来源切换连续线段
- T3-07 原型与只读：按 handoff 保留时间分段、测点 chip、逐点趋势卡、当前值、最高 / 最低 / 均值和桌面密度；AO / 可写点只展示 `access` 与“一期只读”，不渲染控制表单，不实现或调用 `set_event_rules` / `/north/setting`，浏览器仅访问 `/api/v1/*` 与首帧 JWT 的 `/api/v1/ws`
- T3-07 真实验收：dev Compose 7 服务持续运行；实际 Mock 登录后 1#UPS 24 点通过设备频道实时刷新，观察值 / 采集时间从 `68.7% / 09:43:50` 更新至 `68.2% / 09:44:10`；1h / 6h / 24h 实时曲线、24h / 7d / 30d 自动粒度趋势、输出负载率 + 旁路状态双卡、DI 阶梯与阈值线均成功出图且无页面告警
- T3-07 浏览器与复审：1440×900、1366×768 对照原型验证实时 / 趋势，设备列 220px、详情列 300px、图表 180 / 150px，页面 `scrollWidth` 等于视口；最终代码复核关闭设备切换继承旧 buffer、非法上海时间抛出、实时 Date 参数、0 高图表和混合来源断线问题，Critical / Important / Minor = 0 / 0 / 0
- T3-07 最终验证：`make ci` → Python pytest 422/422（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 42/42、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿；ECharts 懒加载 chunk 500.99kB（gzip 168.64kB）仅有既有 Vite 500kB 提示
- T3-06 开始时间：2026-07-24T11:19:43+08:00；基线提交：`f54bed5`
- T3-06 完成时间：2026-07-24T11:51:29+08:00
- T3-06 RED：先从缺失资产页与设备全集摘要入手，覆盖 V2.23 空间类型 1–7 / -1、树路径与分支范围、筛选分页、通信中断与 stale 状态、真实中断时长、实时刷新、缩页竞态、无坐标热力图空态及设备详情跳转；复审继续用失败用例复现告警 resource_id 跨类型碰撞、分页外脏 comm_status 被静默算作离线，以及总览 `comm_status=0` 深链未在首轮加载前生效
- T3-06 GREEN：`GET /devices` 返回筛选后、分页前全集 summary，设备 / 测点告警按 resource_kind 隔离，通信状态以 IntEnum 接受查询串 0 / 1，任何筛选范围内脏状态均 fail closed；前端空间树可选择分支并查询完整后代范围，设备卡展示类型、路径、状态、活动告警、测点数与真实中断时长，300ms WebSocket 静默刷新与 30s 轮询均受 generation / request-id 竞态保护，筛选缩页自动回到有效页
- T3-06 原型与只读：保留原型 296px 树、面包屑、标题、三摘要卡、设备卡和机房热力图布局；数据契约没有温度测点坐标时明确显示“暂无可定位的温度数据”，不伪造热力值。未实现或调用 `set_event_rules` / `/north/setting`，设备卡只导航至只读实时详情
- T3-06 真实验收：最新 API 镜像重建后，机房301 返回 117 台设备 / 600 测点 / 2 条活动告警、首屏 24 台；通信中断筛选返回 0 台且 summary 同步为 0，UPS 类型筛选返回 4 台 / 96 测点；7 个 dev 服务持续运行，api / collector / worker 最近日志无 ERROR / FATAL / PANIC
- T3-06 最终验证：`make ci` → Python pytest 422/422（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 32/32、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿；后端资产定向 33/33、前端资产定向 9/9
- T3-06 复审：后端与前端独立复审指出的聚合、脏数据及深链问题均先回归复现后关闭；最终 Critical / Important / Minor = 0 / 0 / 0
- T3-05 开始时间：2026-07-24T10:36:57+08:00；基线提交：`6df2e4c`
- T3-05 完成时间：2026-07-24T11:18:33+08:00
- T3-05 RED：从 overview API / 真实登录门禁 / 页面缺失开始覆盖固定五子系统、活动告警、设备通信状态、EMS 会话与队列、最新告警、24h 趋势、ready→缓冲→快照合并和 desktop / mobile 原型结构；复审继续用失败用例复现返回页面不重连、stale 无提示、401 / 4401 不退登、未订阅即在线、平台告警误归环境、初始空白、ECharts legend 缺失、无事实源指标、后台轮询假同步、关窗假在线、身份硬编码，以及普通路由切换假断流
- T3-05 GREEN：overview REST 契约严格返回 5 个子系统与 24 个小时桶；设备在线率、活动告警、最新告警、EMS 会话与两条 Stream 积压均来自 DB / Redis，未伪造 PUE、测点总数、通知或静默统计。前端 JWT 仅存 sessionStorage，REST Authorization、WS 首帧鉴权；AppShell 全局持有 overview / alarms 订阅，缓冲事件按业务时间合并，统计事件触发 300ms 静默对账，30s 后台快照不污染实时指示，关窗 generation 作废
- T3-05 原型与只读：desktop / mobile 保留原型 KPI、五子系统健康、告警分布、采集链路、最新告警和 24h 趋势结构；头像、姓名、账号、角色、退出和 header 连接状态绑定真实会话。未实现或调用 `set_event_rules` / `/north/setting`，平台无事实源字段不以演示数字填充
- T3-05 真实验收：最新 API / collector 镜像重建后，经实际 Vite 代理登录与概览 REST 返回 200、128 台设备、5 子系统、24 趋势桶、EMS link online；真实 WebSocket URL 无凭据，首帧 token、次帧 channels 后收到 ready（overview / alarms）
- T3-05 最终验证：`make ci` → Python pytest 421/421（backend + Mock）、前端源码契约 12/12 + Vitest/jsdom 23/23、Vite production build、Ruff、29 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿；ECharts 页面懒加载 chunk 502.54kB（gzip 169.12kB）仅有 Vite 500kB 提示，终审确认不构成本任务缺陷
- T3-05 复审：多轮独立审查发现的快照一致性、认证、会话在线判定、聚合归属、状态可见性、图表注册、路由与 socket 生命周期问题均先回归复现后关闭；最终 Critical / Important / Minor = 0 / 0 / 0
- T3-04 开始时间：2026-07-24T09:54:36+08:00；基线提交：`c233e22`
- T3-04 完成时间：2026-07-24T10:34:53+08:00
- T3-04 RED：从 Vue / Router / Pinia / shell / tokens / 基础组件缺失起步；复审继续用失败回归复现初始 mobile 判定晚一拍、初始 open modal 不聚焦、Tab trap 越界、表格伪交互、动态视口被 100vh 顶回、浏览器本地时区、大屏断流仍亮绿、mobile 可绕过桌面路由、Router START_LOCATION 竞态、断流+stale 降级，以及 tree ARIA 无方向键 / 父节点误选
- T3-04 GREEN：Vue 3 + Vite 5 + Pinia + Router + ECharts 按需引入；精确抽取色板、字体、圆角、阴影、246px / 60px 与 1920×1080 tokens；button / tag / dot / card / table / chip / modal / chart / tree 九类基础组件和 desktop / mobile / bigscreen 三类 shell 完成。源码契约 12/12 + Vitest/jsdom 运行时 10/10，覆盖 639/640、启动 URL、modal 焦点、表格条件交互、tree roving / 方向键、上海时区与大屏三态
- T3-04 原型与范围：四个原件 SHA-256 与 `UI_BASELINE` 完全一致且保持只读；production 源码全树未出现 EMS 写接口、`/north/setting` 或 `support.js`。mobile 只保留总览 / 告警 / 实时 / 更多 / 趋势 / 历史，桌面专属入口仅提示；bigscreen 始终固定画布等比缩放
- T3-04 浏览器验收：实际 Compose 前端 `:25173` 在 1440×900 验证 246px / 60px、393×852 验证四 tab / 更多 / modal、1920×1080 与 1280×720 验证固定画布 1 / 0.666667 缩放、639 / 640 shell 切换；均无横向溢出与控制台错误。浏览器验收发生在终审的非视觉 / 可访问性收口之前，后续修复由运行时测试与 build 覆盖
- T3-04 性能与供应链：路由懒加载把入口从 618.69kB 降至约 121.5kB，生产构建无 chunk warning；Vitest 升至 3.2.6 消除自身 critical 公告。锁定 ECharts 5 的 1 个 production 中危上游公告无同主版本修复，继续按 DEC-009 禁止不可信 HTML formatter；字体生产自托管、断网与 CSP 验收已登记 DEC-029 / T6-06
- T3-04 最终验证：`make ci` → Python pytest 417/417（backend + Mock）、前端源码契约 12/12 + 运行时 10/10、Vite production build、Ruff、28 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿；7 个 dev 服务持续运行，frontend HTTP 200
- T3-04 复审：多轮独立审查发现的生命周期、响应式、时区、状态、路由、可访问性与键盘语义问题均先回归复现后关闭；最终 Critical / Important / Minor = 0 / 0 / 0
- T3-03 开始时间：2026-07-24T08:41:25+08:00；基线提交：`0adfc33`
- T3-03 完成时间：2026-07-24T09:52:32+08:00
- T3-03 RED：从路由 / 网关缺失开始覆盖首帧 JWT、订阅、Redis 扇出、慢客户端、帧 / JSON / 连接上限与断流；独立复审继续确定性复现 handler 取消泄漏、subscribe / close 卡死、退避被新连接打断、listener 并发 / 停机复活、超深 / 超长 / 非有限 JSON、查询串日志泄露、accept 前与 closing 容量绕过、快照到订阅丢事件窗、redis-py subscribe 未等确认、旧频道事件越过新 ready，以及双段 Redis 超时预算错配
- T3-03 GREEN：最终 `make ci` 全绿：Python pytest 417/417（backend + Mock）、frontend production build、Ruff、28 项规格回归、OpenAPI 引用 / Compose config / diff check 全部通过；WebSocket 定向 47/47
- T3-03 协议与容量：首帧 token 和后续 sub 各限 5s，URL / Cookie / Authorization 凭据拒绝且 Uvicorn 整段 query 脱敏；合法频道仅 overview / alarms / system / device:id。全局 500 包含 pending / active / closing，超额在 accept 前拒绝；每客户端队列 32、发送 2s，帧 8KiB、事件 1MiB、JSON 64 层，异常输入不泄漏 payload
- T3-03 Redis 与一致性：单一惰性 `dcm:ws:events` 订阅在读取并校验真实 subscribe ACK 后才发送 ready；sub 替换、ready 入队与事件频道重验共锁，旧频道事件不能越过新 ready。断流全部关闭 1012，退避 1→60s 且新连接不打断；前端恢复契约固定 ready 后缓冲增量→REST 快照→按业务时间合并
- T3-03 真实验收：最新 API 镜像上 ready 后 system 增量准确到达；query token 关闭 4401 且日志仅 `[REDACTED_QUERY]`；精确杀掉 API Pub/Sub 后活动连接与退避期新连接均关闭 1012，约 1.2s 后重新读取 Redis ACK 并 ready。7 服务持续运行，API `pip check` 无破损
- T3-03 清理与复审：探针只使用本地签发 JWT 与瞬时 Pub/Sub 消息，无业务写入；users / audit_logs 均为 0、认证临时键为 0；一期禁 EMS 写扫描实现命中 0；独立终审 Critical / Important / Minor = 0 / 0 / 0
- T3-01 回归稳定性补丁：全量回归发现 JWT 测试改写 Base64URL 末字符可能保留相同签名字节，已改为确定修改签名首字节并以独立 commit `897a29d` 提交
- T3-02 开始时间：2026-07-24T08:07:29+08:00；基线提交：`d4af785`
- T3-02 完成时间：2026-07-24T08:36:15+08:00
- T3-02 RED：资产模块 / 路由缺失后先覆盖空间树、递归设备筛选 / 分页、设备详情与活动告警、测点 Redis 实时值、event_rules 只读解析、UTC `[start,end)` 与 raw / 5m / 1h 分层；复审继续实证非对齐聚合边桶越界、90 / 365 天绝对保留期静默空窗、迟到补数不进入 cagg、DB 脏 ID 误报 422、框架 422 契约漂移，以及 Timescale 刷新禁止事务块和 asyncpg 时间参数类型不确定
- T3-02 GREEN：最终 Python pytest 370/370（含 Mock）、Ruff、27 项规格回归、OpenAPI 引用 / Compose config / diff check 全绿；空间树容错孤儿 / 环，设备递归筛选转义 `%/_` 并合并 data-stale，详情 / 测点返回实时值和只读规则；查询按完整闭合桶读取 cagg，非对齐边桶与最近 1h 从 raw 动态聚合
- T3-02 保留期与补数：start 与跨度双重限制 365 天；旧短窗口 auto 从已淘汰 raw 提升至 5m，显式旧 raw 与无法由 raw 精确重建的旧 5m / 1h 非对齐边界返回 422。data / init_data 全批落库后以专用 AUTOCOMMIT 连接刷新 cagg_5m / cagg_1h，刷新失败不得标 success
- T3-02 真实验收：当前 API / collector 镜像重建后，空间树 1 根、设备总数 128、首设备 24 测点；近 1h auto=raw、200 天前 6h auto=5m 均 200，旧 explicit raw / 旧非对齐 / 366 天前查询均 422。SQLAlchemy 真实连接刷新两层 cagg 成功；collector 重启后的 reconnect alarm 44（1/1）与 data 45（9/9）均 success，日志无 ERROR / FATAL / PANIC
- T3-02 清理与复审：HTTP 探针产生的 audit 7/8 与 viewer1 测试用户已精确删除，认证临时键为 0；7 服务持续运行，API / collector `pip check` 无破损；独立终审 Critical / Important / Minor = 0 / 0 / 0，一期禁 EMS 写边界保持
- T3-01 开始时间：2026-07-24T07:32:03+08:00；基线提交：`736bb31`
- T3-01 完成时间：2026-07-24T08:05:33+08:00
- T3-01 RED：认证模块缺失后先覆盖 Mock 静态账号、LDAPS 服务查找 + 用户 bind、组映射、HS256 claims / 过期、Redis 5 次 / 15min、disabled 用户、登录 user + audit 原子事务、Bearer 401 / viewer 403 / admin 手动同步身份；安全审查继续复现 20 路慢验证全部越过门禁、prod 可启 Mock / 1 字符 JWT / 非 8h、422 回显完整密码、LDAP result=81 错算口令及明显 placeholder 密钥漏拒
- T3-01 GREEN：最终 Python pytest 336/336、Ruff 与 26 项规格回归全绿；Redis failures + pending reservation 两键 Lua 在验证前原子限制最多 5 路，失败 / 成功 / 依赖故障各自 finalize；JWT 固定 HS256 + issuer / audience / claims，prod 强制 Mock 关闭、8h 与强非占位密钥；422 只留 type / loc / msg；LDAP 仅 result=49 视为错误凭据
- T3-01 真实验收：只重建 API 后 7 服务持续运行；20 路并发错误登录全部 401、failure 精确为 5 / TTL 900 / pending 0；admin / viewer Mock 登录与 `/auth/me` 200、坏 token 401、viewer 手动同步 403、admin 200；users 角色 / last_login、两条 login 审计及一条 sync 审计均含 Docker socket peer IP，手动作业 25 完成 success 且配置差异 0，DB / API 日志未出现探针口令
- T3-01 清理与复审：探针 users / 3 条 audit / sync job 25 / 精确 job Stream ID / failure + pending keys / 临时响应文件均已删除，基线用户与审计仍为 0；独立终审 Critical / Important / Minor = 0 / 0 / 0，并以真实 Redis 7 复核 20 并发最多 5 reservation、成功仅清 failure 且保留其他 pending；一期禁 EMS 写边界保持
- T2-07 开始时间：2026-07-24T06:52:12+08:00；基线提交：`c93a660`
- T2-07 完成时间：2026-07-24T07:30:26+08:00
- T2-07 RED：先以失败回归覆盖恢复过滤 / 日切片 / 活动 guid、02:30 与补数后触发、history 全局串行锁、60s 新鲜度边沿与启动宽限、会话断线 / 恢复平台告警、Mock 吞在线恢复但保留历史、A5 加速组件编排；复审继续复现全局 last_at 漏扫迟到旧活动告警、legacy self_monitor 缺 event_time 卡共享 cursor、guid 命中但 resource_id 错配及 platform recover_source 契约漂移
- T2-07 GREEN：最终 Python pytest 311/311、frontend production build、Ruff 与 25 项规格回归全绿；对账始终从当前最早 active event_time 起按 ≤1 天切片，仅接纳 guid + resource_id 同时匹配的恢复，补数 / 初始化 / 对账共用单一历史调用锁；状态写 `dcm:collector:reconcile-status`
- T2-07 自监控：有效或幂等数据页刷新 `dcm:collector:data-push`，60s 边界产生 `platform:data_stall` 并在下一页恢复；两次心跳失败 / 普通会话断线产生 `platform:ems_session`，成功重登恢复；配置 / 凭据等既有 self_monitor 统一进入 alarm Stream，旧命令缺 event_time 时用 consumer UTC 兼容，平台恢复落 `recover_source=platform`
- T2-07 真实 A5：`disconnect(120)` 从 23:22:09Z 起；EMS session 在约 23s 落库、data stall 在最后有效页后 60s 落库，断线期唯一告警未提前出现；23:24:35Z 后台自动登录 + 双订阅，alarm 作业 40 先于 data 作业 41，分别 1/1 与 9/9 成功，告警原文仅 1 条，两类平台告警自动恢复；120s 短于 5min，窗口起点与最后 realtime 唯一键冲突故不伪造新行，T2-06 长窗口已实证 4340 条 five 粒度回补
- T2-07 真实对账：`drop_recovery=true` 下规则告警发生入库而恢复在线报文被吞，平台保持 active 且仅 1 条发生原文；下一次补数完成后 offline_alarm 返回历史恢复，同 guid 增加恰好 1 条恢复原文，`recover_source=reconcile`、reconcile `fixed=1`
- T2-07 清理与复审：4 个 probe 告警 / 7 条原文 / 4 个 backfill 作业 / 2 个 sync 作业 / 884 条 probe 测点值 / 7 条内部事件 / 13 条命令与唯一 dedup key 已精确删除，Mock reset、平台 active hash=0、实时值恢复自然波形、7 服务持续运行；独立终审 Critical / Important / Minor = 0 / 0 / 0，一期禁 EMS 写边界保持
- T2-06 开始时间：2026-07-24T06:02:52+08:00；基线提交：`997fbd8`
- T2-06 完成时间：2026-07-24T06:50:58+08:00
- T2-06 RED：先以失败回归覆盖计划切片 / 告警优先、持久队列与 request_key 幂等、全局串行、≤100 点 / ≤1 天 / ≥2s、断点续跑、API 权限与审计、初始化互斥和事件抑制；复审继续复现无会话 / disconnect 期间 Mock 不生成历史、微秒窗口拒绝 EMS 整秒、部分响应漏检、失败请求未节流、内部 source 可伪造与非法值未过滤
- T2-06 GREEN：最终 Python pytest 293/293、Ruff 与 24 项规格回归全绿；backfill / config_compare 共用单 cursor，跨日全部 alarm 后全部 data，批次数据与进度同事务，重启按 batches_done 续跑，reconnect 按原 Stream ID 唯一复用；初始化 API 默认 30 / 7 天且 queued / running 全局互斥
- T2-06 数据与告警：数据固定 five 粒度、请求尝试间隔 ≥2s，active point 与 filter / finite 校验后写 source=backfill / init，异常累计 invalid_backfill_values；告警查询 active space / device / point，逐条复用既有 alarm Stream / worker 并等待持久游标，init 原文照存但不发布 WS / 内部生命周期事件
- T2-06 真实恢复：持久 Stream 重放得到 7 组 alarm→data 共 14 个成功作业，数据 7×9 批、请求间隔约 2.02s、868 点写入 4340 条 source=backfill；45s disconnect 中探针未在线入库，Mock 在断线期形成历史，恢复后 alarm 作业 1/1 先补齐且原始流水 1 条，data 作业 9/9 后 config cursor 追到尾端
- T2-06 初始化与安全：真实手动告警回灌以 guid 合并业务行并追加原文；真实 init_alarm 1/1 且活动初始化冲突返回 409；入口强制覆盖 EMS 伪造的 `_ingest_source`，错误与 API 响应统一脱敏，一期仍无 EMS 写接口
- T2-06 清理与复审：所有探针业务行 / 原文 / 审计 / 作业 / Stream 命令 / 幂等标记已精确删除，Mock reset 后失败及运行中 backfill 均为 0、7 服务持续运行；独立终审 Critical / Important / Minor = 0 / 0 / 0
- T2-05 开始时间：2026-07-24T05:34:04+08:00；基线提交：`4cfac39`
- T2-05 完成时间：2026-07-24T06:01:35+08:00
- T2-05 RED：先以失败回归覆盖四类报文解析、严格生命周期时钟、乱序骨架、原文流水、事务 outbox、Redis 原子提交、持久游标、坏项隔离、租约与双 consumer 失败传播；独立审查继续复现 ACK 前后校验分裂造成缺 level 报文“成功 ACK 后丢原文”，以及 `masked=[]` 触发 TypeError 后无限重试卡住告警 Stream
- T2-05 GREEN：collector / worker 共用同一 payload parser，入口在 ACK 前完整校验且 worker 防御复核；定向 worker + ingress pytest 108/108；最终 `make ci` → Python 250/250（backend + mock-ems）+ frontend production build + ruff + 24 项规格回归、Compose config 与 diff check 全绿
- T2-05 状态机：guid 单行 upsert，产生 / 恢复 / EMS 受理 / EMS 确认按 event / recover / accept / confirm 各自严格时间前进；恢复先到写 `occurred=false` 且 `recover_source=ems`，unknown accept / confirm 仅首写，产生补齐不回退已到生命周期；旧报文保留原文但不发事件
- T2-05 恢复与事件：业务写、`alarm_msg_log` 原文及按 Stream ID 的精确 `alarm_ingest_outbox` 同事务；Redis Lua 在独立租约内发布 alarm / update、写轻量内部事件、推进游标并 XDEL，响应丢失后按持久游标清 outbox；骨架完全不发布 WS / 内部事件
- T2-05 真实验收：恢复→unknown 受理/确认→产生→旧恢复→新受理/确认乱序序列得到 1 条 alarm + 2 条 update，旧恢复零事件；原始 `resource_ids` 别名逐字留存，重复产生仅 1 条流水；outbox 同 ID 精确重放且 ACK 后归零；无效 level / `masked=[]` 均返回 code 1 且 Stream / 流水不增长
- T2-05 容器：迁移 `002_alarm_ingest_outbox.sql` 重复应用安全；最终 worker / collector 镜像与容器 SHA 分别 `41069295fcb2...` / `6013afa7c4cc...`，两镜像 `pip check` 无破损；alarm Stream / outbox / 测试 guid 残留均为 0，7 服务持续运行
- T2-05 复审：独立终审 Critical / Important / Minor = 0 / 0 / 0；真实 TimescaleDB 回滚事务再次验证乱序、unknown 首写、发生补齐和旧发生拒绝，回滚后残留 0；一期源码仍未实现或调用 EMS 写接口
- T2-04 开始时间：2026-07-24T04:43:47+08:00；基线提交：`f0b4827`
- T2-04 完成时间：2026-07-24T05:32:05+08:00
- T2-04 RED：先以失败回归覆盖报文解析、批量落库、有限值 / filter、状态乱序、Redis 原子提交、WS 契约、持久游标、坏项隔离与依赖退避；终审继续复现 DB→Redis 状态事件丢失窗、phantom point、4 MiB 批量驻留、入口积压、混合新旧点泄漏、缓存软删除增长、未来时间毒化、双 worker、同批重复与 Redis cjson 空数组破约
- T2-04 GREEN：worker + ingress 定向 pytest 76/76；最终 `make ci` → Python 218/218（backend + mock-ems）+ frontend production build + ruff + 24 项规格回归、Compose config 与 diff check 全绿
- T2-04 落库与恢复：active 且 parent 命中的有限测点批量 `ON CONFLICT DO NOTHING`；设备状态只按未乱序 period 前进并留历史；业务写与精确 Redis 结果同事务进入 `realtime_ingest_outbox`，Redis 成功后按 Stream `ms/seq` 数值游标清理；真实 DB 验证 outbox 保留→同 ID 精确重放→ACK 后归零
- T2-04 Redis / WS：COUNT 1 顺序消费；Lua 在租约内原子刷新 cache、状态内部事件、metrics、cursor 与 XDEL；Redis 7 实测空点 / 全旧点均为 `points:[]`，同设备一旧一新只发布新点；internal / dead-letter 近似上限 10000 / 1000，未知、错绑、NaN / Inf / 空串 / 越界值不入 DB / cache
- T2-04 容量与防毒化：入口先做同批 + 持久 dedup，再按新增数检查 data 32 / alarm 1024 硬高水位；真实 Lua 验证满载重复 ACK、同批重复只入 1 条、满载新增不写 dedup；period / save_time 未来偏差限 300s；每 5min HSCAN 500 项 / 批清除软删除缓存 field
- T2-04 单实例：worker 使用 30s TTL / 10s 续租，提交 Lua 再验租约；第二真实容器在 1s 内 fail-fast 退出 1，主 worker 持续运行并续租；续租失败由 supervisor 传到进程退出，避免假活与重复发布
- T2-04 容器：迁移 `001_realtime_ingest_outbox.sql` 已应用；最终 worker / collector 镜像与容器 SHA 分别 `3c458668bd0c...` / `614137b1f302...`，`pip check` 无破损；Stream backlog / outbox 均为 0、实时 cache 868 点，7 服务持续运行
- T2-04 复审：独立终审 Critical / Important / Minor = 0 / 0 / 0；一期源码仍未实现或调用 EMS 写接口
- T2-03 开始时间：2026-07-24T03:56:21+08:00；基线提交：`b8dee1d`
- T2-03 完成时间：2026-07-24T04:42:01+08:00
- T2-03 RED：入口模块缺失、路由缺失、来源 / token / 代理链、字段别名、生命周期时间、Lua 丢消息顺序、非对象 JSON、Redis 故障、超时、漂移任务无界、请求体先解析与超大 chunk 均先以定向回归复现
- T2-03 GREEN：入口 pytest 45/45、collector pytest 107/107；最终 `make ci` → Python 187/187（backend + mock-ems）+ frontend production build + ruff + 24 项规格回归、Compose 与 diff check 全绿
- T2-03 安全与 ACK：socket peer / 可信代理链、IP/CIDR 与可选 token 在读取 body 前校验；4 MiB 流式硬上限；Redis / JSON / timeout 统一返回 V2.23 envelope；成功同步路径受 180ms timeout 约束且先入 Stream 后 ACK
- T2-03 规范化与幂等：兼容三组已知别名；数据按 `(period,page_no)` 保留 2 天，告警按 URL 编码 guid + msg_type + 规范化生命周期时间保留 90 天；Lua `EXISTS → XADD → SET EX`，XADD 故障不遗留幂等键
- T2-03 容量与漂移：单 worker + 32 条轻量观测队列，满载丢最旧保最新；最多跟踪 4 个未完成 period；未知资源、三周期设备缺席继续接入 T2-02 配置漂移机制，不在 ACK 路径等待 DB / drift Redis
- T2-03 容器：最终 collector 镜像 / 容器 SHA `bf0a6c170309...` 一致且 `pip check` 无破损；Mock 来源数据页精确 ACK、重复仅 1 条、错误 token code 2、宿主来源拒绝；真实告警进入 Stream，2 天 / 90 天 TTL 生效；WRONGTYPE 注入得到 `dedup_exists=0`；7 服务持续运行，测试注入已 reset
- T2-03 复审：独立终审 Critical / Important / Minor = 0 / 0 / 0；一期源码仍未实现或调用 EMS 写接口
- T2-02 开始时间：2026-07-24T03:12:01+08:00；基线提交：`21d4aba`
- T2-02 RED：目标 pytest collection 先因 `app.collector.config_sync` 不存在而失败；仓储、调度 / Stream、手动 API、双请求键、部分响应、任务取消、差异留痕、漂移状态 hydration 均先以定向回归复现
- T2-02 GREEN：定向终审 pytest 62/62；最终 `make ci` → Python 141/141（backend 72 + mock-ems 69）+ frontend build + ruff + 24 项规格回归全绿
- T2-02 同步：startup / Asia/Shanghai 每日 02:00 / 管理员手动 API 共用单实例锁；space→device→point 严格按 50 台分批，完整计数与 wrapper 校验后单事务 upsert / soft delete；`event_rules/filter/mapper` 含空串原样入库
- T2-02 任务与差异：`sync_jobs` 记录 running→success/failed、数量统计与逐资源字段前后值；创建 / 结束 / cursor / XADD / 取消故障统一脱敏并发 L1 自监控，失败 Stream ID 不前移，依赖异常按 1→60s 退避
- T2-02 顺序与容错：恢复 Stream 遇到尚未实现的 backfill 必须阻断后续 compare，T2-06 只能在同一全局串行消费者中接续；manual 在 collector 启动前以 tail+SETNX 建游标；get_spot_list 对 `resource_ids/resource_id` code 1 自动回退并缓存
- T2-02 漂移自愈：生产 collector 已实例化全局 10min 未知资源防抖和三周期设备缺席跟踪；compare 写同一 Stream，stale 写 Redis Set 且启动 hydration，设备恢复即清除，不伪造 EMS `comm_status`
- T2-02 安全：手动 API 在 T3-01 接入真实管理员身份与审计前默认 401 fail-closed；一期源码仍无 EMS 写接口；所有 EMS / DB / Redis 异常不含 token、口令或底层敏感详情
- T2-02 容器：最新 API / collector 镜像 `pip check` 无破损；Mock 严格 singular spot key 下观察首次回退 + 后续缓存；真实库保持 6 空间 / 128 设备 / 868 点，构造名称漂移后 startup job 精确记录 1 条 before/after 并自动恢复；两个 health 200、7 服务持续运行
- T2-02 复审：独立审查提出的 Stream 顺序、启动前 manual、双键、任务故障、差异留痕、生产漂移接线及 stale 重启恢复均先以回归复现后关闭；终审 Critical / Important / Minor = 0 / 0 / 0
- T2-01 开始时间：2026-07-24T02:42:15+08:00；基线提交：`3b66e81`
- T2-01 RED：目标 pytest collection 先因 collector application/client/session 不存在而失败；全量 CI 又暴露 backend 包路径缺失；独立审查回归继续复现依赖异常静默杀死任务、health 假绿、取消后漏 logout、订阅 2/106 错误退避、checkpoint 过早推进及重启补数窗口遗漏
- T2-01 GREEN：collector pytest 25/25、backend pytest 33/33；`make ci` → Python 102/102（backend 33 + mock-ems 69）+ frontend build + ruff + 24 项规格回归全绿
- T2-01 会话：V2.23 登录上报 collector:8800；active token 内存 + Redis 双存；15s 心跳、首失败锁定最后健康 checkpoint、连续 2 次断线；网络/依赖失败按 1→60s 退避，2/106 零等待重登，3/100 停止并入 1 级自监控命令
- T2-01 恢复：登录 / 持久 token 恢复均严格执行数据订阅→告警订阅→backfill→config_compare；同一 Redis Stream 按 ID 串行；只有整条恢复链成功才推进 UTC checkpoint，进程重启和检测延迟均不漏补数窗口
- T2-01 可靠性：DB / Redis / hook 短暂异常不会静默结束后台任务；任务退出或 fatal 时 health 503；取消订阅阶段仍用内存 token 优雅 logout；HTTP/Redis/DB 关闭分层执行；凭据以 Fernet 密文落库且异常/日志不含明文或 token
- T2-01 容器：最终 API / collector 镜像 `pip check` 无破损；真实 Mock 链路观察登录、双订阅、15s 心跳、token_expire 后立即重登、计划重启 logout、checkpoint 补数与配置比对顺序；两个 health 200，开发 Compose 7 服务持续运行
- T2-01 复审：独立审查提出的 1 Critical、6 Important、3 Minor 均先以回归复现后关闭；终审 Critical / Important / Minor = 0 / 0 / 0
- T1-05 开始时间：2026-07-24T02:30:11+08:00；基线提交：`3a58875`
- T1-05 RED：新增自测 pytest 先因 `mock_ems.selftest` 不存在而 collection 失败；Makefile 入口先红；独立审查回归继续证明直接调用 push_once 可绕过应用 lifespan，且 reset 语义缺少旧 token 与双请求键验证
- T1-05 GREEN：自测 pytest 5/5、Mock pytest 69/69；`make mock-selftest` 输出 `ok=true`，覆盖心跳 106→2、互踢、三类补数拒绝、schema 变体、3 台设备两页数据、直接告警与全部 11 控制
- T1-05 运行链路：自测通过 FastAPI lifespan 启动真实后台 `_push_loop`，注入可观测 ACK 接收端并等待数据与告警事件；不直接调用 push_once；reset 后验证旧 token code 2，resource_ids / resource_id 均恢复 code 0
- T1-05 容器：最终 `dcm-mock-ems` 镜像内自测 `ok=true`、`pip check` 无破损；重建 mock-ems 后宿主 `:29000/healthz` 返回 200，开发 Compose 7 服务持续运行
- T1-05 复审：独立审查提出的后台运行链路与 reset 语义假绿风险均先以测试复现后关闭；终审 Critical / Important / Minor = 0 / 0 / 0
- T1-04 开始时间：2026-07-24T01:56:56+08:00；基线提交：`c677c75`
- T1-04 RED：新增控制面 pytest 先因 `create_app(control_clock=...)` 不存在而 19 项失败；容量回归复现超过上限后零进展；复审并发回归继续复现 latency 窗口 token_expire / 同账号重登 / reset 仍发旧批次，以及 data+alarm 同订阅 reset 后 alarm pending KeyError
- T1-04 GREEN：控制面目标 pytest 35/35、Mock pytest 64/64；`make ci` → Python 71/71（backend 7 + mock-ems 64）+ frontend build + ruff + 24 项规格回归全绿
- T1-04 行为：11 条 `/mock/*` 命令和 `/mock/state` 全部实装；持续时间走单调时钟，set_value / device_offline / 规则与直接告警 / flap / storm / drop_recovery 均作用于真实推送；disconnect 停止北向与推送、token_expire 返回 code 2、latency 覆盖响应与每次推送、三类 schema key 可切换
- T1-04 容量与竞态：注入事件及活动计划受 `MOCK_PUSH_MAX_PENDING_ALARMS` 上限并分批前进；push generation 与 Session 对象身份在 await 后复核，token 复用 / reset 不会向旧回调发送页或告警，也不会误删新会话 pending；token 失效 / 重登期间未 ACK 告警进入独立有界队列，待新订阅重发
- T1-04 容器：最终镜像 `pip check` 无破损；真实 HTTP 验证 11 命令均 `{ok:true}`、token 失效 code 2、断线期 north HTTP 503、state 可观察且 reset 后逐字段恢复初始；开发 Compose 7 服务持续运行
- T1-04 复审：独立审查发现的计划无界与 latency/reset/session 竞态均先复现后关闭；终审 Critical / Important / Minor = 0 / 0 / 0
- T1-03 开始时间：2026-07-24T01:25:50+08:00；基线提交：`eba29ec`
- T1-03 RED：目标 pytest collection 因 `mock_ems.push` 不存在按预期失败；应用生命周期推送配置、HTTP 客户端依赖与 Compose 运行值契约分别先红；复审回归继续复现总页数、失败页重试、告警独立投递、会话淘汰、严格 ACK、token 重用、pending 容量与双 transition 零进展等缺口
- T1-03 GREEN：Push 目标 pytest 13/13、Mock pytest 29/29；`make ci` → Python 36/36（backend 7 + mock-ems 29）+ frontend build + ruff + 24 项规格回归全绿
- T1-03 协议：每轮同 period 全量分页，`page_size` 按 OpenAPI 表示总页数；失败页保持原 period / page_no，收到严格布尔 ACK 后才续页；数据通道失败不阻断 event_rules 的真实产生 / 恢复判定，同 guid msg_type 0/1 未 ACK 前保留
- T1-03 安全与容量：回调主机默认只允许 `collector`；每页 / 告警前复核 Session 对象身份，token 重用不继承旧 pending；未 ACK 告警默认上限 10000 且不小于启用规则数，溢出按尝试计数并保持规则状态事务性
- T1-03 容器：最终镜像 `pip check` 无破损；真实 Docker 网络 ACK 接收器观察到 128 台按 50 / 50 / 28 三页顺序推送，三页 `page_size=3`、period 一致；临时容器已清理，开发 Compose 7 服务持续运行
- T1-03 复审：多轮独立审查发现的问题均逐项复现并关闭；最终终审 Critical / Important / Minor = 0 / 0 / 0
- T1-02 开始时间：2026-07-24T01:10:00+08:00；基线提交：`3f7878e`
- T1-02 RED：目标 pytest collection 因 `mock_ems.application` 不存在按预期失败；Docker 契约因缺少 Mock 依赖锁与 `python -m mock_ems` 入口按预期失败；审查回归先复现错误心跳续期、墙上时钟驱动会话超时、非标准错误文案与仅 ASGI 测试等缺口
- T1-02 GREEN：Mock pytest 16/16（含真实 TCP/Uvicorn 入口、token header、30s 主动清理、错误心跳不续期、同账号互踢、单调会话时钟、真实并发补数、有界过期 token 墓碑与 V2.23 精确错误文案）；`make ci` → Python 23/23 + frontend build + ruff + 24 项规格回归全绿
- T1-02 容器：锁定镜像 `pip check` 无破损，FastAPI 0.139.2 / Uvicorn 0.51.0；开发 Compose 7 服务持续运行，真实 HTTP 链路登录→6 空间→128 设备→测点→实时值→3 个历史点通过
- T1-02 复审：两轮独立审查发现并关闭错误文案、错误心跳续期、墙上时钟会话超时、主动 reaper、真实 TCP / 并发覆盖及 reaper 抢先删除导致 106→2 的竞态；终审无 Critical / Important / Minor
- T1-01 开始时间：2026-07-24T00:38:00+08:00；基线提交：`7e292f2`
- T1-01 RED：`PYTHONPATH=mock-ems .venv/bin/python -m pytest mock-ems/tests/test_topology.py -q` → collection 因 `mock_ems` 包不存在按预期失败；CI 纳入 Mock 测试的规格项也先红
- T1-01 GREEN：目标 pytest 5/5（含默认 128 台 / 868 点、500 台 / 10000 点、500 点中间裁剪、完整 V2.23 高限 / 低限 / DI / 多规则原串、六类模板、AI 正弦+高斯噪声、DI 600–3600s）；`make ci` → Python 12/12 + frontend build + ruff + 24 项规格回归全绿
- T1-01 容器：`python:3.12-slim` 镜像以 `MOCK_DEVICES=500 MOCK_POINTS=10000` 实际生成 `{"devices":500,"points":10000,"spaces":6}`；独立复审最终无 Critical / Important，唯一剩余性能门禁建议不属于本任务阈值范围
- T0-04 开始时间：2026-07-24T00:19:36+08:00；基线提交：`d092e49`
- T0-04 RED：`python3.12 -m unittest tests.spec.test_t0_04_ci -v` → 2 项预期失败（前端 manifest / exact lock 缺失，Makefile 未覆盖后端 pytest 与前端 npm ci）
- T0-04 评审 RED：补充“每个 Sprint 的 CI 必须构建前端”契约后，目标测试因缺少 `build` script / `frontend-build` target 按预期失败
- T0-04 GREEN：`make ci` → backend pytest 7/7、前端 `npm ci` + Vite production build、ruff、24 项规格回归、OpenAPI / Compose / diff check 全绿；Node 20.20.2 / npm 10.8.2 容器内 production build 复核通过
- T0-04 Compose DoD：7 服务持续运行；API / collector `/healthz` 与前端均 200，Redis PONG；schema 为 20 张业务表、3 hypertable、2 continuous aggregate、8 个用户策略任务；正式运行阶段 Timescale 日志无 ERROR / FATAL / PANIC
- T0-03 开始时间：2026-07-23T23:58:53+08:00；基线提交：`af7cd75`
- T0-03 RED：锁定依赖镜像内运行 `pytest tests/test_app_skeleton.py -q` → 5 项预期失败（配置、应用工厂、数据库、日志、三入口模块均缺失），只读边界检查 1 项通过
- T0-03 GREEN：锁定依赖镜像内 `pytest -W error` → 7/7；`ruff check backend`、`verify_spec.py`、diff check 通过；当前源码 API / collector `/healthz` 均 200，async session 实连 20 表；结构化 JSON 日志保留真实调用位置；worker `docker stop -t 3` 后 exit=0、`worker stopped`
- T0-03 DB：schema 初始化得到 20 表、3 hypertable、2 continuous aggregate、8 个用户策略任务；正式启动后的 Timescale 日志无 ERROR / FATAL / PANIC
- Sprint 0 外部拉取：2026-07-24 网络恢复后按锁定标签拉取 `redis:7-alpine` 与 `node:20-alpine` 成功；未换标签，完整编排与运行时复核已通过
- T0-02 开始时间：2026-07-23T23:52:11+08:00；基线提交：`cd7db5d`
- T0-02 RED：`python3.12 -m unittest tests.spec.test_t0_02_compose -v` → 2 项预期失败（backend / mock-ems Dockerfile 缺失）；编排地址契约项已通过
- T0-02 GREEN：目标测试 3/3；backend / collector / worker / mock-ems 四镜像构建通过，Dockerfile `--check` 无告警；后端镜像 Python 3.12.13 可导入锁定依赖；`make test` 21/21、`make ci` PASS
- T0-01 开始时间：2026-07-23T23:43:35+08:00；基线提交：`a7d72eb`
- T0-01 RED：`python3 -m unittest tests.spec.test_t0_01_scaffold -v` → 3 项预期失败（目录、工具文件、依赖锁均缺失）
- T0-01 GREEN（Python 3.12.12）：`make test` → 18 项通过；`make ci` → ruff + 18 项规格回归 + OpenAPI / Compose / diff check 通过

## 规格收口

| 项目 | 状态 | 证据 |
|---|---|---|
| v1.5 事实源统一 | READY | `python3 scripts/verify_spec.py` |
| V2.23 ACK 与字段容错 | READY | `tests/spec/test_spec_closure.py` |
| 告警乱序可存储 | READY | `schema.sql` + 规格回归 |
| A13 开发 / 发布边界 | READY | PRD、DEV-SPEC、TASKS |
| 端口与规模可覆盖 | READY | Compose + `.env.example` |
| 无人值守控制面 | READY | AUTOPILOT、READINESS、preflight |
| UI 视觉事实源 | READY | `docs/design_handoff_dcim_monitoring/` + `docs/UI_BASELINE.md`，原件 hash 锁定 |

## 最近验证（2026-07-26）

- T4-01 回归 → Python pytest 439/439（backend + Mock）、告警定向 17/17、API 134/134、前端 12 项源码契约 + 47 项 Vitest/jsdom、Ruff、29 项规格 / UI 范围回归、OpenAPI 引用、Compose config、diff check 与 production build 全绿。
- 实际 API / Timescale → active / history / detail 读取当前 2 条活动告警均 200，非法过滤 422、未认证 401、原始报文 / 通知 PII 不出响应；`004_alarm_detail_indexes.sql` 的两个索引已应用。
- T3-08 / Sprint 3 回归 → Python pytest 422/422（backend + Mock）、前端 12 项源码契约 + 47 项 Vitest/jsdom 运行时回归、Ruff、29 项规格 / UI 范围回归、OpenAPI 引用、Compose config、diff check 与 production build 全绿。
- 实际 Vite / Mock 移动端 → 393×852 与 430×932 的总览、实时、趋势、更多逐页对照通过；全屏点位 sheet、三档曲线、只读规则、四 tab、safe-area 与最小点击区符合原型且无 EMS 写入口。
- T3-07 回归 → Python pytest 422/422（backend + Mock）、前端 12 项源码契约 + 42 项 Vitest/jsdom 运行时回归、Ruff、29 项规格 / UI 范围回归、OpenAPI 引用、Compose config、diff check 与 production build 全绿。
- 实际 Vite / Mock → 设备频道实时值更新，1h / 6h / 24h 与 24h / 7d / 30d 曲线成功；实时 / 趋势在 1440×900 和 1366×768 无横向溢出，AO / 规则只读且无 EMS 写入口。
- T3-06 回归 → Python pytest 422/422（backend + Mock）、前端 12 项源码契约 + 32 项 Vitest/jsdom 运行时回归、Ruff、29 项规格 / UI 范围回归、OpenAPI 引用、Compose config、diff check 与 production build 全绿。
- 实际只读资产 API → 机房301 为 117 台设备 / 600 测点 / 2 条活动告警，`comm_status=0` 与设备类型筛选的 total / summary 一致；最新 API 镜像运行且业务进程日志无错误。
- T3-05 回归 → Python pytest 421/421（backend + Mock）、前端 12 项源码契约 + 23 项 Vitest/jsdom 运行时回归、Ruff、29 项规格 / UI 范围回归、OpenAPI 引用、Compose config、diff check 与 production build 全绿。
- 实际 Vite 代理 → dev Mock 登录、`GET /api/v1/overview` 200（5 子系统 / 24 桶 / 128 设备 / link online）；WebSocket 无 URL 凭据并在 token / sub 两帧后 ready。
- T3-04 回归 → Python pytest 417/417（backend + Mock）、前端 12 项源码契约 + 10 项 Vitest/jsdom 运行时回归、Ruff、28 项规格 / UI 范围回归、OpenAPI 引用、Compose config、diff check 与 production build 全绿。
- `docker compose ... ps` → api / collector / worker / mock-ems / frontend / redis / timescaledb 共 7 服务运行；API、collector、frontend HTTP 200；Redis PONG。
- Mock EMS 真实容器 HTTP → 登录、空间 / 设备 / 测点配置、实时值与 5min 历史值链路通过；镜像 `pip check` 通过。
- `timescale/timescaledb:2.17.2-pg16` → 22 张业务表、3 hypertable、2 continuous aggregate、8 个用户策略任务；正式运行阶段日志无 ERROR / FATAL / PANIC。
- Node / npm 精确锁经 `npm ci` 后执行 Vite 5.4.21 production build → 入口 121.50kB / gzip 46.96kB，Foundation 懒加载 chunk 499.51kB，无 chunk warning。

## Sprint 断点

| Sprint | 状态 | 最后任务 | 验证 |
|---|---|---|---|
| Sprint 0 | DONE | T0-04 | `make ci` 全绿；7 服务编排、schema / policies、HTTP / Redis 与 Node 20 production build 验证通过 |
| Sprint 1 | DONE | T1-05 | `make mock-selftest` 全流程 `ok=true`；pytest 5/5；11 控制、真实后台推送、reset 语义与终审通过 |
| Sprint 2 | DONE | T2-07 | A5 断线恢复、补数 / 对账、自监控恢复、真实 Compose 与终审通过 |
| Sprint 3 | DONE | T3-08 | desktop / mobile 看数、Mock WebSocket、双桌面与双移动视口、完整手势和全量 CI 通过 |
| Sprint 4 | DONE | T4-06 | 活动 / 历史 desktop + mobile、A4 / A12、真实 Mock / API / DB 与全量 CI 通过；浏览器真实视口按入口安全策略留待 T6-05 / A14 |
| Sprint 5 | IN_PROGRESS | T5-04 | 端点 / 流水、SSRF 与 DNS 重绑定防护、HMAC、occur / recover / ack、A10 真实重试和全量 CI 通过 |
| Sprint 6 | NOT_STARTED | — | — |

执行时只允许出现一个 `IN_PROGRESS` 任务。每项提交后更新：任务号、commit、测试命令与结果；中断恢复必须以本文件、Git 和新鲜测试结果三者交叉确认。
