# DECISIONS · PRD 未覆盖的小决策

仅记录不改变产品范围、且为实现闭环必须具体化的决策。若与 PRD 冲突，以 PRD 为准。

| ID | 日期 | 决策 | 原因 |
|---|---|---|---|
| DEC-001 | 2026-07-23 | 仓内 V2.23 PDF 原件作为 EMS 协议事实源，产品行为与容错仍以 PRD 为准 | 消除外部协议资料缺口并保留可审计原件 |
| DEC-002 | 2026-07-23 | EMS 推送成功响应统一使用 V2.23 envelope，而非扁平 `{status:true}` | 与协议样例一致，避免 Mock 与 collector 互相验证错误实现 |
| DEC-003 | 2026-07-23 | 告警恢复 / 受理 / 确认先到时写 `occurred=false` 骨架行；各生命周期字段只按自身时间前进 | 保证 guid 幂等且不丢乱序消息，同时避免骨架触发通知 |
| DEC-004 | 2026-07-23 | A13 拆为同规模短时 smoke 和 24 小时 soak；前者是开发门禁，后者是发布门禁 | 24 小时等待不适合作为无人值守开发终点，但不能降低正式验收标准 |
| DEC-005 | 2026-07-23 | dev 宿主端口使用可覆盖的高位默认值，容器间端口保持固定 | 避免与本机既有项目冲突，不侵入其他运行环境 |
| DEC-006 | 2026-07-23 | Webhook 每次投递重新解析全部 A/AAAA、逐一校验 CIDR且禁止重定向 | 闭合 DNS 重绑定与 3xx 跳转造成的 SSRF 边界 |
| DEC-007 | 2026-07-23 | `docs/design_handoff_dcim_monitoring/` 作为 UI 唯一事实源并锁定原件 hash；PRD 范围内保真，原型 EMS 写能力只保留设计参考 | 接受已打磨原型，同时遵守 PRD D5 / D14 与一期只读铁律 |
| DEC-008 | 2026-07-23 | 按用户确认把 mobile 与 bigscreen 纳入一期；EMS 规则写入与控制量写入继续排除 | 扩展展示终端但不改变“一期绝不写 EMS”的安全边界 |
| DEC-009 | 2026-07-24 | T0-04 保持 DEV-SPEC 锁定的 Vite 5 / ECharts 5，不执行跨主版本 `npm audit fix --force`；Vite 仅用于 dev，prod 不包含；前端实现禁止把不可信内容交给 HTML formatter | 当前精确 lock 的 audit 修复要求 Vite 5→8、ECharts 5→6，擅自升级会违反锁定技术栈；风险必须显式保留并在技术栈解锁后复核 |
| DEC-010 | 2026-07-24 | Mock 非默认设备规模按 128 台基准权重做平滑轮询；生成 profile 由固定 seed + resource_id 决定，filter 必须覆盖该模板的正常波形 | 保持任意规模分布稳定、测试可重复，并防止自生成正常值被后续采集过滤器误丢弃 |
| DEC-011 | 2026-07-24 | Mock 会话超时使用单调时钟，遥测时间使用 Unix 墙上时钟；只有校验成功的心跳续期，后台每秒清理过期会话 | 防止 NTP 校时延长或提前终止会话，并满足无后续请求时也能在 30s 后主动失效 |
| DEC-012 | 2026-07-24 | Mock dev 默认账号为 `admin / mockpass`，允许通过专用环境变量覆盖；V2.23 错误消息逐字采用仓内 PDF 常量表，并发补数拒绝统一返回标准 code 4 | 提供开箱即用且仅限离线开发的凭据，同时避免 Mock 自造协议文案导致 collector 被错误验证 |
| DEC-013 | 2026-07-24 | Mock 实时推送的 `page_size` / 后续变体 `page_num` 统一表示总页数；每页设备数由 `devices` 数组长度得出 | 仓内 V2.23 PDF 表格写“当前页设备数量”，但示例使用另一键名；锁定契约 `openapi.yaml` 明确定义为总页数，按契约执行并保留 M0 差异回填入口 |
| DEC-014 | 2026-07-24 | Mock 默认不为 EMS→平台推送添加 token header；接收目标仅允许 `MOCK_PUSH_ALLOWED_HOSTS` 显式主机，失败数据页保留原 period / page_no，未 ACK 告警内存上限默认 10000 条 | PDF 未定义推送 token，PRD 要求接收端兼容缺失并以 M0 实测决定；同时闭合 dev SSRF、重试一致性与持续故障下的内存边界 |
| DEC-015 | 2026-07-24 | Mock 故障时长使用单调时钟；disconnect 仅拒绝 `/north/*` 并保留 control / health；reset 清空故障与推送状态但保留有效会话；告警注入队列复用推送上限并分批推进 | 让自动化能在故障期间观察和恢复 Mock、跨场景复用登录，同时避免时钟校准和风暴积压造成非确定行为或无界内存 |
| DEC-016 | 2026-07-24 | collector 以 Redis 中最后一次成功会话 checkpoint 作为补数窗口起点；重订阅后把 backfill 与 config_compare 依次写入同一 Stream，后续消费者按 Stream ID 串行处理 | 覆盖心跳检测延迟与计划停机缺口，并把 PRD 的恢复触发顺序具体化为可持久、可审计且不会被并行消费者打乱的命令序列 |
| DEC-017 | 2026-07-24 | T2-02 先注册手动配置同步 API 并默认拒绝未认证请求；T3-01 接入真实管理员身份后才开放，届时补齐用户名与客户端 IP 审计 | 避免为了提前满足手动入口而暴露无鉴权管理 API，同时保留 API→Redis Stream→collector 的完整可测链路 |
| DEC-018 | 2026-07-24 | 设备连续三轮缺席的“数据过期”状态存入 Redis Set `dcm:devices:data-stale`，不改写 EMS 真实 `comm_status`；设备重新出现即移除 | schema 没有独立 stale 列，复用 `comm_status=0` 会混淆 EMS 通信中断与平台推送缺席；Redis 标记可由后续资产 API 合并展示 |
| DEC-019 | 2026-07-24 | EMS 实时数据与告警分别进入 `dcm:ingress:data` / `dcm:ingress:alarm` Stream；Lua 先按 EXISTS 筛出新增候选，再用 `XLEN + 新增数` 检查 32 / 1024 项硬高水位，未饱和时按 `XADD → SET EX` 完成入队与幂等标记；饱和时新增项不 ACK、不写幂等键，已有重复项仍 ACK；数据 `(period,page_no)` 标记保留 2 天、告警 `(guid,msg_type,生命周期时间)` 标记保留 90 天 | 便于 T2-04 / T2-05 独立消费并保证 ACK 预算；硬上限避免 worker 故障时大报文无界占用 Redis且不令已接收页无限重试；XADD 在幂等标记前可避免运行时错误留下无 TTL 标记而永久丢消息；有限期标记避免 Redis 键无界增长，过期后的最终幂等仍由时序唯一键与 alarms.guid 数据库约束兜底 |
| DEC-020 | 2026-07-24 | 配置同步消费者只对尚未实现的 backfill 保持顺序阻塞；遇到独立的 `self_monitor` 命令只推进自己的 cursor，不删除 Stream 项，也不阻塞后续 config_compare | 自监控由后续独立消费者持有自己的 cursor 处理，不属于补数→比对顺序链；把两者都视为未知命令会让空白名单等自监控事件永久卡住配置同步 |
| DEC-021 | 2026-07-24 | 实时数据 worker 固定单副本、XREAD COUNT 1，以 30s TTL / 10s 续租的 Redis 租约和 `dcm:worker:data-cursor` 从起点顺序追赶；第二副本 fail-fast，失租令进程退出，提交 Lua 再校验租约；DB 事务同时提交业务写与按 Stream ID 保存的精确 outbox 结果，随后 Lua 更新 active-point 缓存、过滤混合页中的旧 WS 点、写状态事件、推进游标并 XDEL；成功后按数值游标清 outbox；每 5min HSCAN/HDEL 软删除缓存；未来偏差限 300s；坏项进入有界 dead-letter | 运行时租约防止误 scale 造成重复发布与游标回退；outbox 闭合 DB 已提交但 Redis 未提交时的状态事件丢失窗口，持久游标闭合 Redis 响应丢失与 outbox ACK 失败；单条读取限制 4 MiB 页的进程驻留，active / parent 校验与时间边界防止 phantom field 和未来值毒化，周期对账避免配置 churn 令 Hash 单调增长 |
| DEC-022 | 2026-07-24 | 告警 worker 为 data / alarm 两条独立单实例 consumer 组成的同进程组；告警使用独立租约、游标及事务 outbox，collector / worker 共用同一 payload parser 并在 ACK 前完成业务字段校验；原始单条 EMS 报文先入流水，各生命周期严格按自己的时间前进；未知受理 / 确认时间只接受首次写入，骨架不发布任何实时事件，发生补齐后才按 WS 契约发布 | 隔离两类 Stream 的积压和恢复游标，同时令任一 consumer 失租都使进程 fail-fast；统一解析边界避免成功 ACK 后才发现 worker 不可处理；精确 outbox 与原文流水分别保证 Redis 响应丢失时不漏事件、不重复业务写，以及所有乱序 / 旧报文可排障 |
| DEC-023 | 2026-07-24 | backfill 与 config_compare 继续共用 `dcm:collector:jobs` 和同一持久游标；跨日窗口先生成全部告警日片再生成数据日片，reconnect 以原 Stream ID 作为 request_key 幂等复用计划；数据批直接事务写 `point_values`，告警逐条进入既有 alarm Stream 并等待 worker 游标确认 | 保证告警优先与全局串行，闭合 collector 在建计划后、推进命令游标前崩溃造成重复计划的窗口，同时复用告警状态机与原文/outbox 可靠性 |
| DEC-024 | 2026-07-24 | `init_alarm` 与实时/断线告警共用解析和落库路径，但携带不进入原始报文的内部 source 标记并抑制 WS / 内部生命周期事件；Mock EMS 以未 ACK 告警上限作为历史记录上限，reset 同时清空历史 | 首次上线 30 天回灌不能形成实时告警洪泛；内部标记不得污染 EMS 原文审计，Mock 历史必须有界且场景间可重置 |
| DEC-025 | 2026-07-24 | 对账每次从当前全部活动告警的最早 event_time 起按日重查，并以 guid + resource_id 双键接纳恢复；对账与补数共用历史调用锁。有效数据页刷新 `dcm:collector:data-push`，60s 边界产生 / 恢复平台 data_stall；会话断线、配置同步等自监控也复用既有 alarm Stream，恢复来源为 platform | 全局 last_at 会漏掉迟到导入的旧活动告警，单 guid 校验无法抵御 EMS 错配资源；串行保护共济历史接口，统一告警状态机则让平台故障具有相同的持久化、通知和恢复语义。60s 边界同时满足 PRD 的“>60s”意图与 A5 的“≤60s 产生自告警”验收上限 |
| DEC-026 | 2026-07-24 | 登录失败锁使用 Redis failures + 30s pending reservation 两键 Lua，在凭据验证前原子限制 failures + pending ≤5；失败转计数、成功清失败、依赖故障只释放占位。锁定、错误凭据与无 AD 组统一 401，LDAP 用户 bind 仅 result=49 视为错误凭据，其余依赖故障 503。JWT 固定 HS256 + issuer / audience / 8h，codec 拒绝短密钥，prod 强制关闭 Mock、拒绝弱/开发密钥；所有 422 去除 input / ctx。LDAPS 先服务账号查唯一用户 / 直接组，再以用户 DN bind；成功登录刷新 users 并在同一事务写 client_ip 审计 | 原子占位防止慢 LDAP 下并发绕过第 5 次锁定，同时用独立 reservation 保留并发完成顺序；依赖抖动不应错误锁定账号。生产不得因漏改环境变量暴露 dev 管理员或弱 JWT；校验错误不得回显密码。统一响应避免账号枚举，角色每次登录刷新且密码永不落库 |
| DEC-027 | 2026-07-24 | 资产 API 的空间 device_count 采用子树总数；Redis data-stale 仅在响应中派生 `comm_status=0,data_stale=true`，不改数据库 EMS 状态。时序查询限制 raw≤24h、5m≤90d，start 与跨度均不超过 365 天；auto 的短窗口若早于 raw 90 天保留边界则提升到 5m，显式 raw 拒绝旧 start。聚合只取完整闭合桶，非对齐边桶与当前 1h 从 raw 动态聚合；raw 已淘汰的非对齐 5m / 1h 边界返回 422。data / init_data 补数落库后、任务成功前以 AUTOCOMMIT 连接同步刷新 `cagg_5m` / `cagg_1h` | 子树总数与原型空间导航的逐级态势一致，显式 stale 字段避免把平台缺页永久冒充 EMS 通信状态；绝对年龄与跨度双上限和 90 / 365 天保留策略一致，精确 `[start,end)` 不静默返回空、漏边或扩大区间；Timescale 刷新过程禁止事务块，专用连接既满足运行时限制又闭合迟到补数落在自动刷新窗口外的可见性缺口 |
