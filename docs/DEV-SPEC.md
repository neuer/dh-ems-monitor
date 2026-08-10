# DEV-SPEC · 运行时具体化规格

本文件与 `CLAUDE.md`、`docs/PRD.md` 同级约束，消除自主开发中"代码之外的具体值"的自由裁量。冲突时优先级：PRD > 本文件 > 其余。

## 0. 自主运行边界（先读）

**无干预可达终点** = TASKS.md Sprint 0–6 全部开发 DoD：Mock 上验收 A1–A8 / A10–A12 自动化全绿 + desktop / mobile / bigscreen 的 A14 浏览器回归全绿 + `A13-smoke` 在 500 设备 / 1 万测点规模短时通过 + `docker-compose.prod.yml` 用测试证书完成静态配置与隔离验证。
**必须人工的部分** = `A13-soak` 连续 ≥24h、真实内网 CA 证书、真机阶段 R-01 / R-02（EMS 账号、防火墙、现场差异核实、灰度切换）——这是时间 / 外部系统边界，不是代码缺口。到达无干预终点后停下，输出交付说明，不得把人工门禁标为完成。

## 1. 服务拓扑与端口（唯一事实）

| 服务 | 容器名/hostname | 容器端口 | 宿主端口(dev) | 说明 |
|---|---|---|---|---|
| timescaledb | timescaledb | 5432 | `${DB_PORT:-25432}` | 挂载 schema.sql 至 initdb.d |
| redis | redis | 6379 | `${REDIS_PORT:-26379}` | `--appendonly yes` |
| mock-ems | mock-ems | 9000 | `${MOCK_EMS_PORT:-29000}` | 北向接口 + `/mock/*` 控制面同端口 |
| api | api | 8000 | `${API_PORT:-28000}` | FastAPI REST + WS |
| collector | collector | 8800 | `${COLLECTOR_RECV_PORT:-28800}` | EMS 会话 + 推送接收 HTTP 服务 |
| worker | worker | — | — | 队列消费 / 告警引擎 / 通知 / 导出 |
| frontend | frontend | 5173 | `${FRONTEND_PORT:-25173}` | vite dev，proxy `/api`→api:8000 |
| nginx（仅 prod） | nginx | 443 | `${HTTPS_PORT:-28443}` | 静态 + 反代 api/ws |

**端口原则**：容器端口与服务间地址固定，宿主端口全部可覆盖且默认使用高位避让值；只允许修改 `.env` 的宿主映射，不能把宿主端口写进容器间 URL。Compose 项目名默认 `${COMPOSE_PROJECT_NAME:-dcm}`，并行任务必须使用独立项目名与独立命名卷。

**三方约定值（dev）**：EMS base_url = `http://mock-ems:9000`；平台推送接收地址 = `recv_host=collector, recv_port=8800`。首启种子（见 §3）自动写入 app_settings，mock 从 login 报文取地址回推——三处由同一组值贯通。

## 2. 进程入口约定

backend 同一镜像三入口：`python -m app.entry.api` / `app.entry.collector` / `app.entry.worker`。三个模块必须存在且可独立启动；共享 `app/core`（配置、日志、DB、Redis、加密）。

## 3. .env 与首启种子

- `.env.example` 随包提供（复制为 `.env` 即可跑 dev，所有默认值可用）。
- 宿主端口与规模参数必须由 Compose 插值读取：`COMPOSE_PROJECT_NAME`、`DB_PORT`、`REDIS_PORT`、`MOCK_EMS_PORT`、`API_PORT`、`COLLECTOR_RECV_PORT`、`FRONTEND_PORT`、`MOCK_DEVICES`、`MOCK_POINTS`。预检发现端口占用时只改当前仓库 `.env`，不得停止或重配其他项目。
- Mock EMS dev 北向账号固定为 `admin / mockpass`，由 `MOCK_EMS_USERNAME` / `MOCK_EMS_PASSWORD` 可覆盖；默认版本 `20170714124155`、心跳超时 30s。实时数据默认每 10s 推送一轮、每页最多 50 台设备，由 `MOCK_PUSH_INTERVAL_S` / `MOCK_PUSH_PAGE_DEVICES` 可覆盖；每页收到精确 V2.23 成功 ACK 后才继续，失败页保留原 period / page_no 待下轮重试。登录注册的推送接收主机必须命中 `MOCK_PUSH_ALLOWED_HOSTS`（默认仅 `collector`），禁止把 dev Mock 当作任意 HTTP 转发器。未 ACK 告警按会话保存在内存，`MOCK_PUSH_MAX_PENDING_ALARMS` 默认限制 10000 条且启动时强制不小于当前拓扑启用规则总数；容量不足时停止提交新的规则状态并按尝试次数记录溢出，待旧消息 ACK 后重新判定，禁止无界增长或形成永不入队的超大单批。以上仅用于离线 Mock，不得复用于真实 EMS。
- **首启种子行为**：api 启动时若 `app_settings.ems.base_url` 为占位值（含 `EMS_IP`），且 `ENV=dev`，则覆写为 §1 的 dev 三方约定值。生产环境绝不自动覆写。
- **会话运行态**：collector 的 active token 写 Redis `dcm:ems:active_token` 并仅在内存保留同一份；每次成功建链 / 心跳把 UTC 时间写 `dcm:ems:last_healthy_at`。token 清除时保留该 checkpoint，使计划停机、进程重启或检测延迟后的补数窗口从最后一次确认健康时刻开始，不漏掉检测期。
- **恢复触发顺序**：重登 / 重启后先完成数据订阅与告警订阅，再把 backfill、config_compare 依次 XADD 到同一 `dcm:collector:jobs` Stream；后续任务消费者必须按 Stream ID 全局串行处理，禁止把两类恢复任务并行分发。fatal 或后台会话任务退出时 collector `/healthz` 返回 503；DB / Redis 短暂失败进入 1→60s 退避，不能静默结束任务。
- **实时数据 worker**：从 `dcm:ingress:data` 以持久游标 `dcm:worker:data-cursor` 顺序消费；该游标是单 consumer 契约，worker 全局只允许 1 个副本、禁止 scale，并以 `dcm:worker:data-lease`（TTL 30s、每 10s 续租）运行时强制互斥，第二副本启动立即失败，续租失败令 consumer 与进程退出以交给 Compose 重启。新部署从 `0-0` 追赶，单次 XREAD 固定 1 项、阻塞 1s（单页请求体上限 4 MiB），依赖失败按 1→60s 退避。每页在同一 DB 事务批量 `point_values ON CONFLICT DO NOTHING`、更新未乱序的设备状态、记录状态变化，并以 Redis Stream ID 为键把本次精确结果写 `realtime_ingest_outbox`；随后一个带租约校验的 Redis Lua 原子刷新缓存 / 发布增量 / 写内部事件 / 计数 / 推进游标 / XDEL 原 Stream 项，成功后按数值游标删除该项及更早 outbox。DB 已提交而 Redis 未提交时重放 outbox，不重复写状态历史；Redis 已提交但删除 outbox 失败时，下一次成功 ACK、异常恢复轮或启动按游标的 `ms/seq` 数值列清理，禁止按 ID 字符串比较。
- **实时数据 Redis 键**：`dcm:realtime:points` Hash 的 field 为 point_id、value 为 `{"value":"EMS原字符串","save_time":Unix秒,"source":"realtime"}`，仅允许同时间或更新时间覆盖；只接受 DB 中 active 且 parent_id 命中报文设备的测点，有限值且命中 filter min/max 才进入 DB / cache，未知、错绑、NaN / Inf / 空串 / 越界值丢弃并累计 `dcm:worker:metrics.invalid_realtime_values`。worker 启动后每 5min 以 HSCAN 500 项 / 批对 active point 集，HDEL 已软删除的历史 field；混合新旧页的 WS points 只包含本次实际刷新成功的点，状态变化仍可携带空 points。设备状态变化写 `dcm:internal:events`（近似上限 10000 项），WS 增量统一 PUBLISH 到 `dcm:ws:events` 且消息体严格使用 §9 的 `ch/type/data`；结构损坏的队列项只记录 error type 到 `dcm:worker:data-dead-letter`（近似上限 1000 项）后推进游标，绝不记录大 payload。period 及 save_time 允许的未来时钟偏差固定为 300s，且 save_time 不得超过 period + 300s，超限报文不得污染 last_seen / cache。
- **告警 worker**：从 `dcm:ingress:alarm` 以持久游标 `dcm:worker:alarm-cursor`、COUNT 1 / 阻塞 1s 顺序消费；使用独立的 `dcm:worker:alarm-lease`（TTL 30s、每 10s 续租）强制单实例，第二告警 consumer 启动即失败、失租令整个 worker 退出，依赖失败按 1→60s 退避。collector 与 worker 必须共用同一告警 payload parser；guid / resource / lifecycle 以及 level、masked、描述等业务字段必须在 ACK / 入队前完整通过该 parser，worker 仍做同一防御校验，禁止成功 ACK 后才因字段错误丢弃。每条消息在同一 DB 事务先把入口保留的原始单条 EMS 报文写 `alarm_msg_log`，再以 guid upsert `alarms`：产生 / 恢复 / EMS 受理 / EMS 确认只比较并推进各自的 event / recover / accept / confirm 时间，严格拒绝相同或更旧生命周期覆盖；受理 / 确认时间未知时仅允许首次写入，后续带有效时间仍可推进。恢复固定标 `recover_source='ems'`。发生消息必须包含 1–5 级别；任一生命周期时间超过当前 UTC 300s 不入队或入库。
- **告警乱序与事件**：恢复 / 受理 / 确认先到时创建 `occurred=false` 骨架；产生到达只补齐发生维度，不回退已到达的恢复 / 受理 / 确认维度。骨架不发布 WS / 内部生命周期事件，后续常规查询、统计、通知与重复提醒必须继续以 `occurred=true` 过滤。真实发生发布 `{"ch":"alarms","type":"alarm","data":<Alarm>}`，已发生告警的后续生命周期只发布 `type:"update"`；旧报文仍保留原文但不发布更新。业务写与精确事件结果同事务进入 `alarm_ingest_outbox`，随后带租约校验的 Lua 原子 PUBLISH、把仅含 action / guid 的事件写入近似上限 10000 的 `dcm:internal:events`、推进游标并 XDEL；Redis 成功后按 Stream `ms/seq` 数值游标清 outbox。坏项仅把 error type 写入近似上限 1000 的 `dcm:worker:alarm-dead-letter`，不得复制大 payload。
- **补数与初始化队列**：`backfill` 与 `config_compare` 由 `dcm:collector:jobs` 的同一 consumer / `dcm:collector:config-sync-cursor` 严格顺序消费；禁止增加第二个补数 cursor。手动 API 先在同一数据库事务创建 `backfill_jobs` 与审计，再把 job ID 列表入 Stream；reconnect 以原命令 Stream ID 组成 `request_key`，按 `request_key + kind + window` 唯一复用计划，重启不得重复建整套任务。窗口按连续 ≤24h 日片切分，计划顺序固定为全部 alarm / init_alarm 在前、全部 data / init_data 在后。数据只取 active points，每次 ≤100 点、`interval=five`、任意相邻数据请求间隔使用 `app_settings.backfill.batch_gap_s` 且不得小于 2s；空 point_ids 表示全部活动点，显式未知点令任务失败。每批数据与 `batches_done` 同事务写入，普通补数 source=`backfill`，初始化数据 source=`init`，`ON CONFLICT (point_id,time) DO NOTHING`；5min 数据不得伪装成断线期 10s 原始数据。数据任务全部批次落库后、标 success 前，按整小时向外对齐任务窗口并依次刷新 `cagg_5m` / `cagg_1h`；刷新失败令任务 failed，重试时依靠数据幂等写重新执行并刷新，避免 3h / 6h 自动刷新窗口之外的迟到补数在趋势图中静默缺失。补数值与实时值执行相同的 finite / filter min-max 校验，异常值丢弃并累计 `dcm:worker:metrics.invalid_backfill_values`。告警补数查询 active space / device / point，逐条写 `dcm:ingress:alarm` 并等待 `dcm:worker:alarm-cursor` 到达后才完成批次；普通 backfill 允许实时增量，`init_alarm` 仍保存原文和业务状态但抑制 WS / 内部生命周期事件。Mock 的规则状态与历史生成不依赖北向会话或订阅，disconnect 只阻止在线投递，断线期历史仍可由 `offline_alarm` 回灌。初始化默认 alarm 30 天、data 7 天，系统状态页使用 `app_settings.backfill` 的保存值提交初始化 API；API 允许分别在 1–30 / 0–7 天内调整，同一时刻只允许一个 queued / running 初始化计划。
- **告警对账**：每日按 `app_settings.reconcile.daily_at`（默认 Asia/Shanghai 02:30）及每次 reconnect backfill 全部完成后运行。先从数据库读取 `occurred=true AND recovered=false` 且有 event_time 的活动告警，从其中最早 event_time 到当前 UTC 按连续 ≤24h 窗口查询 `offline_alarm(is_recover=[1])`；每轮都从活动集合的最早时间重查，不以全局上次对账时间裁剪，避免迟到导入的旧活动告警永久漏扫。只接受请求资源集合内、时间窗内、且 guid 与该活动告警 resource_id 同时匹配的恢复；写入既有 `dcm:ingress:alarm` 并等待告警 worker 游标后计为纠正，落库 `recover_source='reconcile'`。对账与全部 backfill / initialize 历史调用共用单一进程锁，禁止并发请求 EMS；状态写 Redis Hash `dcm:collector:reconcile-status`，字段含 status / last_at / fixed / trigger，失败只记录 error_type。
- **采集自监控**：每个通过校验并已入队或命中幂等的有效数据推送页都刷新 Redis Hash `dcm:collector:data-push` 的 last_at / period / pages；collector 启动时给予 freshness 秒数的宽限，此后以 60s 边界检查，达到 60s 无有效数据即产生 `resource_kind=platform`、level=1 的 `platform:data_stall`，下一页有效推送后自动恢复。正常会话断线 / 连续两次心跳失败产生 `platform:ems_session`，成功重登并恢复订阅后恢复；配置同步 / 推送白名单等既有 `self_monitor` 命令同样进入平台告警。平台发生与恢复复用 `dcm:ingress:alarm` 和告警 worker，内部 source=`platform`，恢复标 `recover_source='platform'`；活动边沿保存在 Redis，重试用稳定 guid 保持幂等。旧版 Stream 中缺少 event_time 的 self-monitor 命令以 consumer 收到时的 UTC 作为兼容时间，不能阻塞共享 cursor。
- SECRET_KEY 的 dev 默认值是合法 Fernet key，仅限开发；`docs/OPS.md` 必须写明生产生成方式。

## 4. 依赖钉死（主版本，禁止替换）

**backend（requirements.txt）**：fastapi~=0.115 · uvicorn[standard] · sqlalchemy[asyncio]~=2.0 · asyncpg · redis~=5.0 · httpx · pydantic-settings~=2.0 · **ldap3**（纯 Python，禁用 python-ldap——需编译原生库）· cryptography（Fernet）· openpyxl · loguru · apscheduler~=3.10（AsyncIOScheduler；**不引入 Celery**）· websockets
**frontend（package.json）**：vue@3 · vite@5 · pinia · vue-router@4 · echarts@5 · axios；浏览器验收 devDependency 固定 `@playwright/test@1.62.0`
**镜像**：python:3.12-slim · node:20-alpine · timescale/timescaledb:2.17.2-pg16 · redis:7-alpine · nginx:1.30.4-alpine

主版本约束用于表达维护边界，实际构建必须同时提交精确解析结果：后端 `requirements.lock`、前端 `package-lock.json`。CI / Docker 构建只从锁文件安装（Python 使用锁定安装，Node 使用 `npm ci`）；任何依赖更新必须显式更新锁文件并单独审查。

## 5. MOCK_AD（开发登录）

`MOCK_AD=1` 时不连 LDAP，从环境变量取静态账号：
```
MOCK_AD_USERS=tong:admin:devpass,viewer1:viewer:devpass   # 格式 user:role:password，逗号分隔
```
账号名按 trim + Unicode casefold 归一；角色只接受 admin / viewer，重复账号、空口令或格式错误令 API fail-fast。比较口令使用常量时间比较，明文只存在于该环境变量和认证调用栈，绝不进入 users、audit_logs、日志、异常或响应。

登录成功后照常 upsert users 表（无密码列）并签发 JWT（HS256）：固定 issuer=`dh-ems`、audience=`dh-ems-api`，必含 sub / role / iat / exp / jti，`JWT_EXPIRE_HOURS` 默认且生产固定为 8，解码只允许 HS256。JWT codec 在全部环境统一拒绝短于 32 bytes 的密钥；`ENV=prod` 还必须同时满足 `MOCK_AD=0`、密钥具备足够字符多样性，并拒绝任意位置含 dev / test / change / default / example / placeholder 的占位值，否则进程启动失败。`/api/v1/auth/me` 与所有受保护 API 只接受 `Authorization: Bearer <JWT>`；缺失、格式错误、签名 / issuer / audience / 时间 / 角色异常统一 401，管理员端点对有效 viewer 返回 403。所有请求校验 422 响应只返回 type / loc / msg，不得包含 Pydantic 的 input / ctx，避免把登录密码回显给客户端。

`MOCK_AD=0` 时只允许 `ldaps://`：先用 AD_BIND_USER / AD_BIND_PASSWORD 服务账号 bind，在 AD_BASE_DN 以转义后的 sAMAccountName 精确查唯一用户及 memberOf；命中 AD_GROUP_ADMIN 时映射 admin，否则命中 AD_GROUP_VIEWER 映射 viewer，均不命中则拒绝；随后以用户 DN + 用户口令第二次 bind 完成凭据验证。使用系统 CA 严格校验证书，不允许明文 LDAP、URL 内嵌凭据、重定向或把 LDAP 异常细节返回客户端；服务 bind / 查询依赖故障统一 503；用户 bind 只有 LDAP result=49 invalidCredentials 映射为错误口令，serverDown / unavailable / 协议异常等均返回 503 且不计失败；错误用户 / 口令 / 无授权组统一 401。

登录失败计数存 Redis `dcm:auth:failures:<归一账号>`，在途验证占位存 `dcm:auth:pending:<归一账号>`（30s TTL）：验证前由 Lua 原子检查 failures + pending 并写唯一 reservation，最多 5 个并发请求可进入 Mock / LDAP；失败时将本 reservation 原子转为首次失败起 15min TTL 的计数，成功时清失败计数但只移除自己的 reservation，依赖故障只释放 reservation。第 5 次失败后锁定，锁定期间不再调用 Mock / LDAP；响应仍统一为 401，不透露账号是否存在。Redis 故障不得绕过锁定，统一 503。成功登录在同一数据库事务刷新 users.display_name / role / last_login，并写 action=login、前后角色与 socket peer client_ip 的 audit_logs；本地 enabled=false 即使 AD / Mock 凭据正确也拒绝签发 token。

手动配置同步的 sync_job 与 action=sync 审计在同一事务创建，审计身份和 socket peer client_ip 来自已经验签的 admin principal；不得接受请求头自报用户名或任意 X-Forwarded-For。

## 5.1 资产与时序查询

所有 `/api/v1/spaces|devices|points` 查询均要求有效 admin / viewer JWT。空间树只取未软删除节点，缺失父级的节点提升为根，异常父子环按 resource_id 确定性断开；`device_count` 为当前节点与全部子级的活动设备总数。设备 `space_id` 用 `UNION` 递归 CTE 包含全部子级并防环，名称 / ID 模糊查询把 `%` / `_` 当字面量；固定按 name / resource_id 排序，page 1–1000000、page_size 1–200。活动告警数包含设备本身及其活动测点告警，point_count 只含未软删除测点。

`devices.comm_status` 的 API 展示值合并 EMS 数据库状态与 Redis `dcm:devices:data-stale`：命中 stale 时返回 `comm_status=0,data_stale=true`，但绝不回写 EMS 状态；其 `comm_since` 用最后有效 `last_seen` 近似，真实通信状态变更则取最新 `device_status_log.time`。测点列表一次 HMGET `dcm:realtime:points`，只接纳 JSON 对象中的有限数字字符串与合法 Unix save_time，损坏 / NaN / Inf 缓存按 realtime=null 处理；event_rules_raw 按首个 `=` 与 `;` 解析为只读字符串对象，异常片段保留 `_raw`，不产生任何 EMS 写能力。

时序区间固定为 UTC-aware 的精确 `[start,end)`，start 不得早于当前 UTC 前 365 天且跨度最大 365 天；auto 先按跨度选 ≤24h raw、≤90d 5m、其余 1h，但 start 早于 raw 的 90 天保留边界时把原本的 raw 提升为 5m。显式 raw / 5m 分别限制 24h / 90d，且显式 raw 不接受 start 早于 90 天，防止对已淘汰数据静默返回空。聚合查询仅把完整、已闭合的桶从 cagg_5m / cagg_1h 读取，非对齐首尾桶与当前 UTC 前 1h 所在桶从 point_values 动态 time_bucket 后 `UNION ALL`，因此不会把区间外值计入聚合，当前 1h 也不受连续聚合刷新延迟影响。若 5m / 1h 查询的非对齐首尾边界早于 raw 保留边界，平台无法精确重建部分桶并返回 422，不得静默漏边或擅自扩大区间。raw 返回 source，聚合 source=null，任一非有限数据库值整点丢弃。查询固定按 time 升序；资源不存在 404、请求边界错误 422、DB / Redis / 内部状态异常统一脱敏 503。

## 6. 通知渠道 dev 规格

- `NOTIFY_MODE=fake`（dev 默认）：四渠道适配器不外发——日志只写 channel / kind / receiver_count，按正常路径落 notifications（status=sent）、并将紧凑 JSON `{"channel","receiver","text","kind"}` 逐接收人 LPUSH 到 Redis list **`fake_outbox`**。e2e 对 notifications 表 + fake_outbox 双重断言；fake 模式不得读取或尝试解密真实渠道配置。
- `NOTIFY_MODE=real`：读 app_settings 渠道参数真实外发；`ENV=prod` 必须同时设置该值，否则进程 fail closed。
- **适配器统一接口**：`async def send(kind: str, receivers: list[Receiver], text: str) -> SendResult(ok, detail, cost_ms)`。
- **渠道参数（app_settings 键，schema 已种子化）**：
  - `wecom`：默认群机器人模式 `{"mode":"group_robot","webhook_url":""}`；`webhook_url` 字段存放完整 webhook URL 的 Fernet 密文，real 模式只接受官方 `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...`（自建应用留待 M0 决定，接口预留 mode 切换）
  - `smtp`：`{"host","port":465,"user","password_enc","from"}`
  - `sms`（内部短信平台，**占位契约**，真实参数 M0 回填）：`POST {base_url}/api/send`，body `{"phones":[],"content":"","app_key":"","sign":""}` → `{"code":0,"msg_id":""}`；适配器按此实现，真实差异只改该适配器
  - `voice`：`{"provider":"none","fallback":"sms"}`，provider=none 时自动降级短信并在流水 detail 标注
- 所有模板输入在适配器边界再次拒绝空文本、NUL、`http://` / `https://` / `www.` 链接、未知 kind、缺失渠道联系方式和超过 100 个接收人。HTTP 客户端固定 10s、禁环境代理、禁重定向、响应上限 64KiB，并拒绝重复 JSON 键 / NaN / Inf；SMTP 固定隐式 TLS + 系统 CA 验证。`SendResult.detail` 只使用有限错误分类或 `fallback:sms;...`，不得包含 URL、接收人、正文、响应体或密钥，并持久化到 `notifications.detail`。
- 告警发生 / 恢复与逐成员逐渠道 `notifications` 意图在同一数据库事务提交，`dedupe_key` 唯一；流水保存最多 4096 字符的纯文本快照供重试，正文不由通知 API 回显。`init_alarm`、静默、masked、防抖子 guid 与风暴明细不建普通渠道流水；风暴只路由持久化汇总。worker 调度的风暴路由、重复提醒、实际投递各有独立异常边界，任一损坏记录或设置不得阻断其余阶段。
- 投递与告警入库解耦，单条流水初次发送失败后分别在 1 / 5 / 15 分钟执行三次重试（总尝试上限 4）。同渠道每次适配器失败累计一次，任意成功归零；达到连续 10 次后写 `notification_channel_state.circuit_open_until=now()+5min` 并产生 1 级平台自监控告警。熔断期到期只允许队首请求试探，成功清零并恢复自监控告警，失败重新熔断 5 分钟。外部供应商未提供统一幂等键，故数据库保证意图恰好一次、实际外发为至少一次语义；“供应商已收、数据库提交前进程退出”可能重发，M0 若提供供应商幂等字段再透传 `dedupe_key`。
- `recover_notice` 严格读取 `enabled / levels / channels`，种子为 1–3 级仅企微；恢复先在告警事务内取消待发提醒，再按开关路由。`remind` 严格读取 `levels / interval_min`，种子为 1–2 级每 30 分钟；只锁定活动、未确认、未关闭、未静默、非 masked、非风暴、非防抖子行。每轮重新按当前级别矩阵建流水并递增 `remind_count`；确认、关闭、恢复和快速静默在各自业务事务内把待发 / 重试中提醒改为 `cancelled`，投递前再按告警事实复核，风暴或状态竞态不得穿透发送。

### 6.0 通知交付语义（issue #57）

- 每条 `notifications` 建行时生成不可变 `delivery_id`（UUIDv4），重试复用；适配器 `send()` 接收该值，支持幂等键的供应商必须原样透传（短信占位契约为 `seq_no`）。
- 适配器以 `idempotent` 属性声明自身能力。当前只有 dev `fake` 渠道为 `True`（outbox 按 delivery id 收敛）；wecom / smtp / sms / voice 一律 `False`——群机器人与 SMTP 没有投递级去重，短信 `seq_no` 在 M0 实测确认前不得假定生效，语音重复拨打代价最高。
- `sending` claim 超过 5 分钟视为「claim 与终态之间崩溃」，结果不确定：
  - 渠道 `idempotent=True` → 回收为 `retrying`，`detail='sending_reclaimed'`，重发复用同一 delivery_id 由供应商去重；
  - 渠道 `idempotent=False` → 置终态 `unknown`，`detail='provider_outcome_unknown'`，`next_attempt_at=NULL`（受 `ck_notifications_unknown_not_due` 约束），**不自动重发**，等待人工判断后重投。
- 因此平台声明的语义是：幂等渠道 **provider-assisted idempotency**；非幂等渠道 **at-most-once 自动投递 + 人工兜底**，而不是 at-least-once。`unknown` 在通知记录 API 的 status 过滤与前端状态列可见。

- **渠道隔离与调度（issue #59）**：`deliver_due` 每轮先执行一次全表维护（陈旧 claim 回收 + 过期提醒取消），再对每个渠道并行 drain；每渠道有独立有界并发池（默认 voice 1 / sms 4 / wecom 4 / email 2），单渠道异常只记录并跳过，不影响其它渠道本轮进度。claim 排序以 kind 优先级为首要键（alarm 0 / recover · selfmon 1 / remind · storm_summary 2 / test 3），其后才是 `next_attempt_at, id`，避免测试通知与低优先级提醒挡住一级告警。调度器停机先等当前轮落地（默认 15s 上限）再取消，避免正常重启留下 `sending` 行被回收成 `unknown`。

### 6.1 Webhook 运行时

- `app_settings.webhook` 必须严格为 `{"allowed_cidrs":[...],"allowed_ports":[...]}`；种子只含 RFC1918 三段及 80 / 443。loopback、link-local、multicast、unspecified 与 `169.254.169.254/32` 即使被宽泛 `0.0.0.0/0` / `::/0` 覆盖也仍拒绝，只有把所属精确敏感子网显式加入才放行。A10 的本机接收器临时加入 `127.0.0.0/8` 和验收端口，结束后原样恢复。
- 端点 URL / 过滤条件 / HMAC secret 的新增和修改仅限 admin；secret 为 16–1024 UTF-8 bytes，Fernet 密文落库，API 永不返回明文或密文。保存、test 与每次实际投递都重新解析全部 A / AAAA；任一地址越界即拒绝。HTTP 固定 10s、禁环境代理和重定向、响应读取上限 64KiB；连接使用本轮已验证 IP，同时保留原 Host / TLS SNI，并核对实际 peer 属于本轮解析集。
- occur / recover / 平台本地 ack 不经过通知矩阵、静默、防抖或风暴抑制，按端点级别 / 事件过滤全量建立流水；初始化历史不建立。恢复先于发生时骨架不投递，发生报文补齐后以同一事务依次建立 occur / recover。canonical JSON body 最大 64KiB 并在所有重试原字节复用。

  **交付语义与去重（issue #58）**：每条 `webhook_deliveries` 建行时生成不可变 `delivery_id`（UUIDv4），同时写入数据库列与 canonical body 的顶层字段，所有重试复用同一值。请求头：
  - `X-DCM-Timestamp`：本次尝试的 Unix 秒；
  - `X-DCM-Delivery-ID`：该条投递的稳定 ID；
  - `X-DCM-Attempt`：第几次尝试，**仅供诊断，接收方不得据此去重**；
  - `X-DCM-Signature`：`hex(HMAC_SHA256(secret, "{timestamp}.{delivery_id}.{raw_body}"))`。

  签名覆盖 delivery ID，因此无法在不破坏签名的前提下单独替换头或体；发送端读取投递行时也会校验头体 ID 一致，不一致按 `invalid_delivery` 终态失败。平台提供的是 **at-least-once**：对方已受理但本进程写回 `sent` 前崩溃时会重投同一 `delivery_id`。接收方必须按该 ID 去重，建议保留窗口 ≥90 天（与流水保留期一致）。手动测试投递同样携带唯一且稳定的 ID。
- 流水初次发送失败后分别在 1 / 5 / 15min 重试，总尝试上限 4；3xx 一律失败。每次实际失败令端点 `fail_count+1`，任意成功归零；连续第 20 次失败自动停用端点、终止其余 pending / retrying 流水、写 system 配置审计并产生 `webhook_endpoint_<id>` 1 级平台自监控告警。CRUD 删除为软删除且外键不级联，流水保留 90 天；外部没有幂等协议时投递保持至少一次语义。

## 7. Mock 控制面报文（`POST /mock/<cmd>`，均返回 `{"ok":true}`）

| cmd | body |
|---|---|
| set_value | `{"point_id":"0_0001_1_1_0","value":238.6}` |
| trigger_alarm | `{"point_id":"...","level":1,"content":"可选"}` |
| flap | `{"point_id":"...","times_per_min":10,"duration_s":60}` |
| storm | `{"per_min":60,"duration_s":180}` |
| device_offline | `{"device_id":"0_0001","duration_s":300}` |
| disconnect | `{"duration_s":120}` |
| drop_recovery | `{"enabled":true}` |
| token_expire | `{}` |
| latency | `{"ms":500}` |
| schema_variant | `{"page_key":"page_num","alarms_key":"alarm","spot_req_key":"resource_id"}` |
| reset | `{}` |

另提供 `GET /mock/state` 返回当前注入状态（供 e2e 断言与排障）。

- 控制请求必须是表中精确 JSON 字段；未知资源、额外字段、类型错误与越界值均返回 HTTP 422 且不改变状态。level 为 1–5；速率为 1–6000 次/分钟；duration_s 为 1–86400；latency.ms 为 0–60000；set_value 只接受有限数。
- duration 使用单调时钟：`GET /mock/state` 返回向上取整的剩余秒数。set_value 从注入时的遥测 Unix 秒起持续覆盖当前值与后续历史，直到 reset；device_offline 在有效期内推送 `status=0, points=null`。
- trigger_alarm 立即排队一次产生报文；flap 的 `times_per_min` 表示完整产生/恢复周期数，按半周期交替；storm 按速率生成不同 guid 的 2 级产生报文。注入队列与 `MOCK_PUSH_MAX_PENDING_ALARMS` 同上限，过量计划保留游标分批推进，不允许无界积压。
- disconnect 有效期内 `/north/*` 返回 HTTP 503 且停止推送，`/mock/*` 与 health 仍可用于观察 / reset；token_expire 立即让全部活动 token 以 error_code=2 失效；latency 对每个 `/north/*` 响应和每次推送请求分别延迟。token 失效 / 重登时，未 ACK 告警脱离旧 Session 并按 guid + msg_type 有界保留，待新告警订阅会话重发；reset 才显式丢弃。
- drop_recovery 抑制规则判定与 flap 产生的 msg_type=1 在线投递，但恢复转换仍进入有界历史，`offline_alarm(is_recover=[1])` 可查询并验证对账；关闭后继续正常在线投递。schema_variant 显式设置后，推送仅使用所选 page / alarms 键，get_spot_list 仅接受所选请求键；reset 后输出恢复 page_size / alarms，并恢复 T1-02 基线的 resource_id / resource_ids 双键容错。
- reset 清空所有注入、计划、未 ACK 推送与规则判定状态，但保留仍有效的登录会话，便于 e2e 用同一会话隔离场景；已由 token_expire 失效的会话不会复活。
- Sprint 1 自测固定运行 `make mock-selftest`：通过应用 lifespan 启动后台推送循环，输出单行 JSON，`ok=true` 才通过；报告必须同时包含心跳 106→2、互踢 code 2、三类 offline_value 拒绝、三类 schema key 变体、3 台设备两页数据、直接告警推送、11 条控制指令，以及 reset 后旧 token 仍失效与两种测点请求键恢复兼容。

## 8. Mock 数据字典（生成模板，与 `docs/design_handoff_dcim_monitoring/` 同一业务世界）

空间树固定：`华东园区 / 1号楼 / 3F / {机房301, 电池间302, 配电室303}`。设备按比例分配到房间，命名 `N#类型`（如 `1#UPS`）。每类给出代表测点（名称 / 单位 / 基线 / 规则），**其余点按同模式编号衍生至满额**（如 `虚拟AI-07`，基线 50±5，无规则）：

| 类型 | 满额点数 | 代表测点（AI：基线；规则 → 级别/恢复） |
|---|---|---|
| UPS | 24 | 输出电压A/B/C相(V, 220±3, >235→L1 恢复<230)；输入电压A/B/C(V, 224±2)；输出负载率(%, 60±8, >85→L2 <80)；电池组电压(V, 432±3, <400→L2 >410)；电池后备时间(min, 42±2)；DI 旁路状态(1=旁路;0=正常, =1→L2)；DI 市电状态(1=正常;0=停电, =0→L1) |
| 精密空调 | 18 | 回风温度(℃, 23±1.5, >28→L2 <26)；送风温度(℃, 16±1)；回风湿度(%RH, 45±5, <20→L3 >30)；DI 压缩机运行(1=运行;0=停止)；DI 滤网告警(=1→L4) |
| 配电柜 | 32 | 回路电压×6(V, 220±3, >242/<198→L2)；回路电流×6(A, 30±10)；DI 主开关状态(=0→L1)；DI A/B路市电(=0→L1) |
| 温湿度 | 2 | 温度(℃, 24±1.5, >28→L3 <26)；湿度(%RH, 45±5, <20→L3 >30) |
| 蓄电池组 | 16 | 单体电压×12(V, 2.23±0.05, <2.0→L3 >2.1)；组电压(V)；环境温度(℃, >35→L3) |
| 柴油发电机 | 12 | 油位(%, 80±5, <20→L2 >30)；水温(℃)；转速(rpm)；DI 运行状态；DI 综合故障(=1→L1) |

默认 128 台配比：UPS×4、精密空调×8、配电柜×6、温湿度×80、蓄电池组×4、柴发×1、其余用"虚拟设备(8点)"补足。AI 波形 = 基线 + 幅度·sin(t/周期) + 高斯噪声；DI 每 10–60 分钟随机翻转一次（有规则的 DI 默认保持正常态，仅由注入触发）。

`MOCK_POINTS=0` 时保留模板自然点数；正数时生成器必须在保留每台设备至少一个测点的前提下，按稳定设备 ID 顺序轮询增补 `虚拟AI-NNNNN`，或从模板尾部确定性裁剪，最终总数必须精确等于目标。容量门禁固定使用 `MOCK_DEVICES=500 MOCK_POINTS=10000`，测试必须断言设备数和测点数，避免只放大设备却未达到设计测点规模。

## 9. WebSocket 消息格式（`/api/v1/ws`）

```jsonc
// C→S 首条：{"token":"<JWT>"}；订阅：{"sub":["overview","device:0_227","alarms","system"]}
{"ch":"device:0_227","type":"values","data":{"status":1,"points":[{"id":"0_227_1_1_0","v":"238.6","t":1751843960}]}}
{"ch":"alarms","type":"alarm","data":{/* Alarm 对象，openapi 同构 */}}
{"ch":"alarms","type":"update","data":{"guid":"...","acked":true}}
{"ch":"overview","type":"stats","data":{/* Overview 精简增量 */}}
{"ch":"system","type":"health","data":{/* LinkBrief */}}
```

- 平台本地告警确认 / 人工关闭绝不调用 EMS：ack 原始请求最多 100 个 guid，按首次出现去重并在一个数据库事务中 `FOR UPDATE`；未知 / `occurred=false` / 已人工关闭令整批失败，已确认项幂等跳过且不重复审计，已恢复未确认项仍允许确认。close 只接受未恢复、未人工关闭的 occurred 告警且备注 trim 后 2–4096 字符。每个实际变化与包含 socket peer IP 的前后值审计使用同一 UTC 时间原子提交；随后向 `dcm:ws:events` 发布 `alarms/update`。提交后的 Pub/Sub 失败仅记录 error type 并停止本批后续发布，不把已提交事实返回为失败；客户端沿用 ready→缓冲→REST 快照对账恢复。
- 活动告警页固定每页 10 条。级别 / 末次发生时间 / 平台确认状态排序通过 active API 的 `sort=level|time|status` 与 `order=asc|desc` 在数据库全结果集执行，禁止只对当前页局部排序；级别和确认状态的筛选计数分别以 `page_size=1` 的有界 active 查询读取 total，不以当前页条目推算。页面复用 AppShell 的 alarms 订阅，收到 alarm / update 后 300ms 静默重取列表和计数，另每 30s 对账；admin 显示本页选择、批量 / 行内确认与测点快速静默，viewer 不渲染操作入口。`silenced=true` 行按原型降灰；快速静默只接受 point 告警、固定 30 / 120 / 480 / 1440 分钟四档和 trim 后 2–512 字符必填原因，创建本地 once 规则并在同一事务标记该测点当前活动告警，绝不发送任何 EMS 写请求。
- 静默规则的 scope 仅允许平台现存且未软删除的 space / device / point；space / device 可选择包含下级，point 强制不包含下级。levels 为空表示全部级别。once 以 UTC 半开区间 `[once_start,once_end)` 判断；daily / weekly 先将告警 `event_time` 转 Asia/Shanghai，允许 `daily_start > daily_end` 跨零点，跨零点后半段归属前一日，weekly 也按此前一日星期匹配。规则的 created / updated 与操作时间先归一为 Unix 秒精度（与 EMS lifecycle 相同），告警 worker 只考虑 `enabled=true` 且 `updated_at <= event_time` 的规则，按 quick 优先、id 倒序选首条；损坏的单条规则记录不含内容的 warning 后跳过，不得阻塞告警入库。静默必须在防抖与风暴之前判定；命中后保留每个 guid 的独立告警行并设置 `silenced=true / silence_rule_id`，通知层据此抑制，到期后的新 guid 自动恢复正常处理。
- 降噪与告警业务写、原始报文和 alarm ingest outbox 使用同一事务。`debounce` / `storm` 每次从 `app_settings` 成对读取并严格校验；缺失、非有限分钟、非正整数阈值均 fail closed，不得静默使用代码默认值。静默或 `masked=true` 告警不进入防抖 / 风暴计数；其余告警先按同 resource_kind + resource_id + event_type 的事件时间 `(t-window,t]` 查最早父行，每 guid 始终独立入库，子行写 `dedup_parent_guid`，只在父行累加 `dedup_count / last_occur_at`，同 guid 重放不得二次累加。初始化历史可参与该展示聚合但绝不标记风暴。无防抖父行时再计算 1min 滑窗，当前条令全局从 50→51 或同设备从 10→11 时即设 `storm_merged=true`，窗口回落自动退出；point 的设备归属取 `points.parent_id`，未知归属仍参与全局阈值。
- `storm_merged` 明细不直接创建渠道流水。worker 按其数据库 `created_at` 从最早未汇总行起建立 `[window_start,window_start+summary_interval)` 半开窗，把 guid 行锁后生成一条持久化 `storm_summary_outbox`（总数、级别 / 设备分布、首末事件时间）并回填 `alarms.storm_summary_id`；重启后继续处理未关联行。T5-03 负责把 `routed_at IS NULL` 的汇总按通知矩阵原子路由到 `notifications` 后标记已路由，避免 T5-01 越过渠道职责。
- 静默列表 active 表示已启用且一次性规则尚未永久到期，`active_now` 才表示请求时刻正在窗口内；expired 仅包含已结束的一次性规则。新增 / 修改 / 启停 / 删除和快速静默全部仅限 admin，并在业务变更同一事务写 `audit_logs` 的 before / after、username 与 client_ip；viewer 只有列表和对象搜索读取权限。快速静默提交后的 Redis Pub/Sub 失败不得回滚数据库事实，客户端沿用 REST 对账恢复。
- 历史告警页默认查询最近 30 天、固定每页 10 条，支持 24h / 7d / 30d 与最长 365 天的 Asia/Shanghai 自定义范围；级别、V2.23 event_type、恢复、平台确认、是否包含静默及内容 / 设备 / 位置关键字组合筛选全部下推服务端。级别 / 发生时间排序使用 history API 的 `sort=level|time` 与 `order=asc|desc` 在数据库全结果集执行；收到 alarms alarm / update 后 300ms 静默刷新，另每 30s 对账。T4-04 仅按原型保留明确禁用的“导出 Excel”按钮，不发起后台任务或伪造下载；真实导出、下载中心与 7 天过期清理由 T6-02 统一接入 `/api/v1/exports`。
- 通知配置仅限 admin，矩阵更新必须一次提交且只提交 level 1–5 五行，每级映射一个既有通知组；通知组最多 100 位成员，同组姓名大小写不敏感唯一，每位成员至少一种合法联系方式。删除被矩阵引用的组返回冲突，不做级联替换。模板页只调用 worker 的实际纯文本渲染器预览，不提供模板编辑或另存一份模板事实。渠道测试必须选择既有、启用且具有目标渠道联系方式的成员，绕过告警路由但先写 `notifications(kind=test)` 与不含正文 / 接收人的配置审计，再按该流水 ID 精确投递，避免被 worker 抢占或误投其他待发项；测试消息仍拒绝链接。通知流水对所有已认证用户开放，渠道 / 状态 / kind / 关键字 / 分页全部下推服务端，API 和页面绝不返回 `notifications.text`，只返回有限 `detail / error` 分类。配置与流水页面沿用 desktop handoff 的 shell、tokens、卡片、筛选、表格、弹层与密度；mobile 的“更多”保留桌面端入口提示，bigscreen 不新增配置入口。
- 告警统计使用 `event_time [from,to)` 且单次最长 365 天，每个 `occurred=true` 的 guid 独立计数，`dedup_parent_guid` 子行不得因展示聚合而从统计中消失。`include_silenced=false` 时同时剔除 `silenced` 与 `masked`，开关打开时纳入两类；`silenced_blocked` 始终返回窗口内两类并集数量。MTTA 只取平台本地 `acked / ack_time`，MTTR 只取 `recovered / recover_time`，平均与中位数单位为秒；生命周期标志 / 时间缺失或产生后出现负时长时整次查询 fail closed，不能输出负指标。`delta_pct` 比较紧邻的上一等长周期，上一周期为 0 时返回 null。日趋势按 Asia/Shanghai 自然日连续补零，五级之和必须等于 total。Top 设备由 device 告警本身或 point.parent_id 归属得到，Top 测点只含 point 告警，次数并列按 resource_id 稳定排序，占比统一以 total 为分母。统计页 Top10 点击以资源 ID、原统计时间窗与包含口径跳转历史告警服务端关键字查询；页面复用 desktop tokens / 卡片 / 排行 / ECharts 信息密度，mobile“更多”只保留桌面端提示，bigscreen 不增加分析入口。
- 导出使用 `export_jobs` 作为耐久任务队列，创建任务与 action=`export` 审计在同一数据库事务提交；随后向 `dcm:worker:exports` Stream 写仅含 job_id 的唤醒消息，Redis 失败不得回滚已创建任务，worker 每轮仍扫描最早 queued 行并在启动时把中断的 running 恢复为 queued。所有认证用户可创建任务，但列表固定只返回本人最近 100 个且不返回 `file_path`，下载也必须按 created_by 隔离，跨用户与过期文件统一 404；未完成 / 失败下载为 409。point_data 接受 1–100 个现存 active 测点、最长 365 天并复用曲线的 raw≤24h / 5m≤90d / 1h≤365d、旧聚合边界和近 1h raw 补齐语义；alarm_list 复用历史列表的 `[from,to)`、父行聚合、级别 / 类型 / 恢复 / 确认 / 静默 / 关键字 / 排序口径。worker 用 openpyxl `write_only=True` 顺序消费数据库 stream，point_data 第 500001 行、alarm_list 第 50001 行即删除临时文件并以 `row_limit_exceeded` 失败；所有文本先移除非法 XML 控制字符并为 `= + - @` 公式前缀加单引号。文件先写 `EXPORT_DIR` 内 `.partial`，成功后原子 rename、权限 0640，再提交 row_count 与 completion+7d 的 expires_at；若提交响应丢失，必须按 job_id / file_path / row_count 回读确认，不能把已提交成功误改为失败。worker 启动时在重置 running 后按 success 记录对白名单文件，清理无引用的规范终态文件和 `.partial`，其他文件名不触碰；API / worker 通过同一持久卷共享文件。过期清理只接受 `export-<id>-<32hex>.xlsx` basename 且 resolve 后仍在根目录内，删除物理文件后清空 file_path，成功任务保留为已过期事实；下载先打开文件句柄再流式返回，中文名使用 `filename*=UTF-8''`。下载中心复用 desktop shell / tokens / 指标卡 / 高密度表格并 5s 对账，历史与趋势页面按当前窗口创建任务；mobile“更多”仅标桌面端入口，bigscreen 不增加下载功能。
- 握手后必须在 5s 内用**首条文本消息**提交唯一字段 `token`；query string / Cookie 出现 `token` / `access_token` / `jwt`，或握手带 Authorization header，一律关闭 4401，防止客户端误把 JWT 留在访问日志。首帧验签失败或超时同样关闭 4401；连接存续到该 JWT 的 `exp` 时服务端主动关闭 4401，客户端必须重新登录或使用仍有效的新凭据重连。随后 5s 内提交唯一字段 `sub`，必须是 1–100 个无重复合法频道；格式 / 频道错误关闭 4400。只有 API 已读取并校验 Redis `subscribe` 确认帧后，服务端才发送 `{"type":"ready","sub":["实际频道"]}`，不得仅以 redis-py `subscribe()` 返回作为就绪；后续 `sub` 原子替换频道集合并再次发送 ready。合法频道仅 `overview`、`alarms`、`system`、`device:<resource_id>`；admin / viewer 均只有平台只读订阅能力。
- 单个入站 frame 与应用层消息上限均为 8 KiB；Uvicorn 队列 32、ping interval / timeout 均为 20s。全局最多 500 条连接，计数包含尚未鉴权 / 订阅的连接，防止用 10s 握手窗口绕过上限。
- API 进程只建立一条惰性 Redis `dcm:ws:events` pub/sub 订阅并按频道扇出；Redis 消息必须恰含 `ch/type/data`，`data` 为对象、总长 ≤1 MiB、JSON 嵌套 ≤64 层，重复键 / NaN / Inf / 超深或损坏消息直接丢弃且不得记录 payload。每客户端出站队列固定 32，单次发送 2s；队满或发送超时移除客户端并关闭 1013，任何慢客户端不得阻塞 pub/sub。
- Redis subscribe / get / close 单次操作限 2s；监听异常按 1→60s 退避，仅连续稳定 60s 后重置退避，并关闭全部已订阅客户端 1012，让 desktop / mobile / bigscreen 显式进入断流 / 数据陈旧状态。退避期间新客户端在完成鉴权与订阅校验后关闭 1012，不能由连接请求打断退避或让新连接假在线；listener 的启动、停止与重建必须串行，应用停机后不得由新连接隐式复活。Pub/Sub 不提供历史重放：客户端首次连接或重连必须先提交订阅并等 ready，从此开始缓冲增量，再通过 REST 取得快照，最后按 save_time / 告警生命周期时间合并缓冲事件；不得采用“先快照、后订阅”的丢事件顺序。应用停机同样关闭 1012。

- `/api/v1/system/health` 对 admin / viewer 开放，以 Asia/Shanghai 自然日聚合当天测点行数与告警产生 / 恢复，以 Redis 读取 active token 是否存在、会话建立、最后健康心跳、连续健康次数、数据 / 告警推送、补数后对账、两条入口 Stream 积压、新鲜度与备份标记，并读取通知熔断、Webhook 连续失败和导出卷磁盘占用。响应只返回 token 是否形成有效在线会话，绝不返回 token 本身或凭据；5s 状态页轮询用带当日 TTL 的 Redis max 记录“今日观测峰值”，该可选指标写失败不得令健康读取失败。worker 以同一 `EXPORT_DIR` 每 60s 检查持久卷，使用率严格 `>85%` 时产生 level=1 的 `platform:disk_usage`，降至 85% 或以下恢复；探测失败仅记录异常类型并继续下轮，不泄漏挂载路径或令 worker 退出。`/api/v1/system/jobs` 对两种角色返回最近各 100 条同步 / 补数任务，严格校验状态、时间、进度与有限错误文本。
- `/api/v1/settings` 仅限 admin，固定完整读取和部分更新 `ems / heartbeat / debounce / storm / remind / recover_notice / freshness / backfill / reconcile / voice / webhook / wecom / smtp / sms` 十四组；未知、缺失存量、额外字段、非有限值、非法 URL / IP / CIDR / 端口均 fail closed。EMS 密码、企微群机器人 webhook、SMTP 密码和短信 app secret 永不进入响应，响应仅含各自 `*_configured`；更新只接受对应明文并即时 Fernet 加密，省略时保留原密文。企微 URL 必须精确匹配官方 `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...`，SMTP 和短信基础参数按 OpenAPI 严格校验。心跳固定 15s / 2 次，补数固定每批 100 点且间隔 ≥2s，提醒固定 1–2 级、恢复通知固定 1–3 级企微、voice 固定 none→sms，其余范围按 OpenAPI；每个受影响设置行 `FOR UPDATE`，更新与包含可信客户端 IP、before / after 的 `config_change` 审计同事务提交，凭据审计只记录对应 `*_changed` 布尔值。只有 socket peer 命中 `API_TRUSTED_PROXIES` 才解析最多 32 跳的 X-Forwarded-For，并从右向左跳过可信代理；直连请求携带的伪造头一律忽略。collector 在启动时一次性严格读取 freshness / backfill / reconcile 三组运行参数，缺失或非法即 fail closed；这些参数保存后须重启 collector，系统设置页必须明确提示，初始化天数则由系统状态页在提交任务时即时读取。该 API 只改变平台本地 `app_settings`，不得调用 `/north/setting`、`set_event_rules` 或任何 EMS 写接口。
- `/api/v1/audit` 仅限 admin，默认 `[now-30d,now)`、最长 365 天、page_size≤100；username 使用大小写不敏感精确匹配，action 精确匹配，全部筛选与分页下推数据库并按 `created_at DESC,id DESC` 稳定排序。响应递归遮蔽 password / secret / token / auth / credential / webhook URL / app key 等敏感键，JSON 大小、深度、数组与文本均有界，损坏存量令查询 fail closed。系统状态页沿用 handoff 的双列白卡、连接 / heart / 会话与 V2.23 错误码信息密度，但不展示 token、重登 / 登出和无事实源请求日志，改为真实同步 / 补数任务表；设置与审计页复用 desktop shell / tokens / 卡片 / 筛选 / 高密度表格，mobile“更多”只提示桌面端功能，bigscreen 不增加管理入口。

## 10. e2e 执行细节

- 入口 `tests/e2e/run.sh`：compose 起环境 → 等 healthz → pytest。A6 由 run.sh 内 `docker compose restart api collector worker` 实现（pytest 标记 external）。
- 时间敏感场景：pytest fixture 先 `PUT /api/v1/settings` 将 `debounce.window_min=0.2`、`storm.summary_interval_min=0.2`、`remind.interval_min=0.2`（分钟为单位允许小数），跑完 reset。
- A14 使用 `frontend/e2e/` 的 Playwright 固定浏览器版本和已提交截图：desktop 1440×900，mobile 393×852 / 430×932，bigscreen 1920×1080 / 1280×720；除时钟、实时值、GUID 与热力色等非确定数据外，不得遮蔽结构、密度、色板边界或交互区域。desktop 逐路由截图，mobile 同时验证搜索、边缘返回、下拉刷新与趋势触控，bigscreen 验证固定画布缩放、60 格热力图和无处置动作。
- `A13-smoke`：`tests/perf/smoke.sh`，以 `MOCK_DEVICES=500 MOCK_POINTS=10000` 启动独立 Compose 项目，等待稳态后短时采样全部 §7.1 指标；告警延迟窗口固定为 `alarm_msg_log.received_at → notifications.sent_at`，对应平台收到 EMS 推送至通知发出，不包含 Mock 内等待下一推送周期；进入 Sprint 6 开发 DoD。
- `A13-soak`：`tests/perf/soak.sh`，同规模连续运行 ≥24h，输出含时间窗、样本量、P95、最大队列深度和失败计数的报告；人工 / 夜间触发，不入常规 CI，也不属于目标模式完成条件。

## 11. 前端工程约定

vite proxy：`/api` 与 `/api/v1/ws`(ws:true) → `http://api:8000`。UI 唯一事实源是 `docs/design_handoff_dcim_monitoring/`，一期范围映射与不可变 hash 见 `docs/UI_BASELINE.md`。

- 主 HTML 的内联样式是视觉具体值：抽取到 `src/styles/tokens.css` 与 Vue 基础组件，不移植 `support.js`，不把 mock 逻辑复制到生产代码。
- 桌面 shell 以原型的 246px 深色侧栏 + 60px 顶栏为准；正文最小 1366×768，1440×900 为主要截图对照尺寸。字体使用 Barlow / Noto Sans SC，数字与展示标题分别使用 JetBrains Mono / Barlow Semi Condensed 的等价加载方式。
- ECharts 按需引入；替代原型手写 SVG 时保持线宽、色板、标签密度、统计摘要和留白，不得因换图表库而重设计。
- mobile 与 desktop 使用同一 Vue 应用和数据层；视口 `<640px` 启用原型移动 shell，生产不实现“手机端”预览外框。四个底部 tab、六屏路由、全屏详情 sheet、pull-to-refresh、edge swipe-back、告警搜索与趋势 touch-cursor 的具体阈值以 `docs/UI_BASELINE.md` 为准。
- 活动与历史告警搜索共用服务端 `q` 契约，覆盖 guid / 对象 ID、内容、路径、来源和 V2.23 中文类型名（通信中断、过高报警、不正常值、过低报警、错误数据、事件、故障、停止采集）；活动页输入静默 300ms 后查询并把页码复位到 1，搜索结果及级别 / 处理状态计数使用同一 `q`。移动活动告警卡只进入全屏详情 sheet，不显示桌面批量选择或行内菜单；sheet 复用 46px 起始 / 92px 关闭的边缘返回，admin 动作只映射平台 `/alarms/ack`、`/alarms/{guid}/close` 和 quick silence，viewer 不渲染动作。
- mobile 浏览器验收固定使用 393×852 与 430×932；必须覆盖 safe-area、软键盘下的搜索框、横向溢出、文本截断和只读角色。达到或超过 640px 时回到 desktop shell，不能出现两个 shell 同时挂载。
- bigscreen 是独立只读路由，内部设计画布固定 1920×1080，外层仅按 `min(vw/1920, vh/1080)` 等比缩放并居中，禁止 responsive reflow；1920×1080 是像素对照基准，较小视口只验证缩放与无裁切。
- bigscreen 的子系统、连接状态、活动告警与事件 ticker 复用 `/overview` + `overview / alarms` WebSocket；`GET /api/v1/bigscreen` 只补充原型所需的房间热力与 PUE / IT 负载 / 冷通道均温 / UPS 负载四项 KPI，admin / viewer 均只读。房间从直接挂载设备中按 AI 温度测点数量降序、名称 / ID 稳定选择；热力图最多返回 60 个真实 `℃ / °C` 且名称含“温度”的测点，前端固定补到 12×5，不足格只显示 `—`。PUE、IT 负载与 UPS 负载只从明确命名的 AI 测点聚合；无匹配或无有限实时值返回 null，绝不复制 / 插值 / 伪造数值。Redis `dcm:realtime:points` 保存时间达到 60s 或超前超过 5s 即标 stale；KPI 优先只聚合新鲜样本，全部陈旧时保留最近值并显式标记。大屏每 30s REST 对账并在 overview/stats 增量后 300ms 刷新；首个概览快照前连接灯只能显示同步中 / 等待快照，断流后必须显示最近快照与告警，不得短暂伪报绿色。
- realtime 对 AO / 可写点只展示 access 与实时值，不渲染可执行控制表单；rules 写页面不进入一期。浏览器只调用 `/api/v1/*` 与 `/api/v1/ws`，不得使用原型说明中的 `/north/set_event_rules`、`/north/setting` 或直连 EMS 推送端点。
- mobile 告警动作只复用平台本地确认 / 关闭 / 静默 API 及其 RBAC / 审计；bigscreen 不渲染任何处置动作。端到端测试必须拦截并断言三个 shell 均未发出 EMS 写请求。
- 原型未覆盖的静默、通知、Webhook、统计、下载、审计页复用同一 shell、tokens、卡片、表格、筛选与弹层模式，不另建视觉体系。

## 12. 网络与外连安全边界

### 12.1 EMS 推送入口

- `/north/online_data_push` 与 `/north/online_alarm_push` 必须在应用层强制校验来源 IP；反向代理或防火墙 ACL 只是纵深防御，不能作为唯一校验点。
- `app_settings.ems.allowed_sources` 存放字面 IP 或 CIDR。dev 种子只允许 Compose 网络中解析出的 mock-ems 地址；prod 为空时接收端 fail-closed，并产生配置自监控告警。
- 只信任显式配置的反向代理，未启用可信代理时使用 socket peer IP；启用时只接受最后一跳可信代理写入的转发头，禁止直接信任任意 `X-Forwarded-For`。
- token 头存在时使用常量时间比较；来源或 token 校验失败不得入 Redis Stream，并按 V2.23 错误 envelope 返回，日志不记录 token。
- **无 active_token 时不再无限期只认来源 IP（issue #55）**。两条独立路径：
  - 配置了 `app_settings.ems.push_hmac_secret_enc`（Fernet 密文、明文 ≥32 bytes）时，每个推送必须携带 `X-DCM-Timestamp` / `X-DCM-Nonce` / `X-DCM-Signature`，签名覆盖 `timestamp\nnonce\nMETHOD\npath\nsha256(body)`，时钟偏差 ±300s，nonce 以 `SET NX EX 600` 落 Redis 拒绝重放。该凭据独立于 EMS 登录会话，断线重连期间照常可用，因此不需要宽限期。
  - 未配置签名密钥时，退化窗口以 `push_grace_s`（默认 300s、上限 86400、0 表示立即 fail-closed）为界，从 `dcm:ems:last_healthy_at` 起算；从未健康过则直接拒绝。进入与超出退化窗口各产生一次 level=1 平台自监控告警（边沿触发，不随请求量刷屏），超出后返回 `error_code=2, error_msg="token required"`。
- 签名只能在读到请求体后校验，但仍早于 JSON 解析，因此非法签名不会导致解析攻击者提供的 JSON。
- **授权策略缓存有最大陈旧时间（issue #60）**：TTL 30s 内直接使用；超过 TTL 返回旧值并触发后台刷新；`last_success_at` 超过 `max_stale_s`（默认 300s）后，`env != dev` 一律以 `error_code=1, error_msg="authorization policy is stale"` 拒绝，并发一次边沿触发的 level=1 自监控告警，刷新成功后复位。dev 永不 fail-closed，避免数据库离线阻塞本地开发。`status` 属性暴露 loaded / age_s / refresh_failures / fail_closed，不含任何 CIDR。跨进程生效：API 改设置后 collector 最多在 `cache_ttl_s`（30s）内收敛，`invalidate()` 供同进程立即失效。
- socket peer / 可信代理链与可选 token 必须在读取请求体前完成校验。单次数据页或告警批请求体上限固定为 4 MiB；先校验 `Content-Length`，无该头时按 ASGI chunk 累加前检查，超限以 V2.23 失败 envelope 拒绝且不调用入队。
- **时延契约按阶段拆分（issue #56）**，不再用单一硬截止覆盖网络上传：`authorize`（策略 + 来源 IP + token，含 Redis）300ms、`read`（请求体读取，含网络传输）5s、`process`（JSON 解析 + 规范化 + Lua 入队）500ms。超时 envelope 的 `error_msg` 带阶段名（`authorize timeout` / `read timeout` / `process timeout`），使慢链路、Redis 抖动与解析开销可区分；阶段计数写 Redis Hash `dcm:collector:push-timeouts`。ACK 总时延是观测 SLO 而非强制截止：`body_bytes` / `read_ms` / `parse_ms` / `ack_ms` 随既有 `dcm:collector:{data,alarm}-push` 状态写入同一次 HSET，不增加 ACK 路径往返。4 MiB 上限与 180ms 截止此前互相冲突——100 Mbps 链路上仅传输就可能超预算。
- **别名冲突确定性拒绝、结构化上限（issue #65）**：`resource_id` / `resource_ids`、`alarms` / `alarm`、`page_size` / `page_num` 同时出现且取值不一致时一律拒绝，不再「优先取其一」——静默挑一个赢家会让携带两个不同资源的报文被当成其中一个接受，且无从判断发送方本意。字节上限之外补结构上限：单页 ≤500 设备、单设备 ≤500 测点、单页 ≤20000 测点、单批 ≤500 告警、标识符 ≤256 字符、文本 ≤4096 字符、JSON 嵌套 ≤32 层；单次 Redis EVAL 的 items 数同样以 500 为硬上限，超出要求 EMS 分页。请求体使用严格 JSON 解码：重复 key、`NaN` / `Infinity` 与非 UTF-8 一律拒绝（默认解码器保留重复 key 的最后一个，会让两个解析器对同一段字节得出不同结论）。Mock EMS 的 `MOCK_PUSH_PAGE_DEVICES` 受同一设备上限约束。
- 实时数据与告警分别写入 `dcm:ingress:data` / `dcm:ingress:alarm`。Lua 先用 EXISTS 筛出尚未去重的 candidates，再以 `XLEN + candidates` 检查硬高水位（data 32 项、alarm 1024 项），最后按 `XADD → SET EX` 写新增项；达到容量时不写 Stream、不写幂等键并返回可重试失败 envelope，EMS 保留同一页 / 生命周期重试，绝不先成功 ACK；已经入队的重复项即使 Stream 已满也返回成功 ACK，避免无限重试。Redis 异常时宁可重试后重复、不得先留下幂等键而丢消息；数据 `(period,page_no)` 幂等键保留 2 天，告警生命周期键保留 90 天。入口同时执行 300s 未来时钟偏差与 `save_time <= period + 300s` 校验，异常报文不入队。
- 配置漂移检查只运行一个后台 worker，ACK 路径只投递轻量资源 ID 观测。**待处理观测按 key 合并而非排队（issue #66）**：数据页以 `(period, page_no)` 为 key 后到覆盖先到，告警观测全部并入一条累积条目（resource_ids 去重、上限 4096）。因此同一资源的重复观测不占用容量，未知资源高峰也不会造成无界内存增长。合并后仍达到 32 条上限时**拒绝新观测而非淘汰最旧的**——首次出现的资源正是最该保留的那条；被拒数量计入 `dropped_drift_observations`，并产生一次边沿触发的 level=1 平台自监控告警（队列排空后复位）。漂移检测因此是最终一致：进程内观测在重启时丢失，由每日定时全量比对与手动同步兜底。分页完整性同时最多跟踪 4 个未完成 period；新 period 到来时淘汰最旧 period，迟到的更旧 period 不重新占位。上述漂移观测不影响已经成功入 Stream 的原始推送。

### 12.0 模块边界（issue #71）

按稳定边界渐进拆分，不做一次性大改；每步都保持行为测试为绿。

```
api/protocols.py   服务 Protocol（API 依赖接口，不依赖实现）
api/schemas.py     Pydantic 请求模型（契约形状）
api/application.py 装配 + 路由 + 异常映射
       │
       └── services/ws_outbox.py       WS 事件出箱（写入与投递分离）
           services/pagination.py      分页边界与游标

worker/notification_rendering.py  纯文本模板（PRD D13：无链接、有界）
worker/notification_pipeline.py   路由 + claim/重试状态机 + 渠道熔断 + 调度
```

依赖方向单向：`notification_pipeline → notification_rendering`。存储值的校验
留在管线，渲染只接收**已校验**的值（`level` / `occurred_at` / `alarm_count` 等
以关键字参数传入），因此渲染模块不反向依赖管线的校验器，也就不存在循环导入。
`summary_level()` 由渲染模块导出而非在管线重复实现——它读的是同一份已校验的
level_counts。

`scripts/check_module_size.py` 是**棘轮**而非目标：阈值只设在各文件当前行数略上方，
只有变得更差才失败。进一步拆分后应下调；上调必须在提交里说明理由。

### 12.1.1 日志脱敏（issue #69）

- 结构化脱敏入口是 `app.core.logging.redact()`：递归处理 dict / list / set / dataclass /
  Pydantic 模型，按**规范化后的键名**（小写、去分隔符）匹配敏感集合与后缀规则，
  因此 `AppSecret` / `app_secret` / `APP-SECRET` 与 `ems_password_enc` /
  `wecom_webhook_url` 都会命中。`SecretStr` 恒返回 `[REDACTED]`，bytes 只记长度，
  异常降级为 `类型: 已脱敏文本`，递归深度 8 层、宽度 200 项封顶。
- URL 用 `redact_url()`：只保留 scheme / host / path，丢弃 userinfo（DSN 口令）
  与白名单外的全部 query 值（webhook key）。
- 字符串阶段的正则是**兜底**，用于第三方库已经格式化好的消息：WebSocket query、
  URL userinfo、`Authorization` 头（整个头值，不只是 `Bearer` 这个词）、
  `xxx_password|secret|token|api_key|app_key|credential = value` 赋值、
  以及 query 中的 token / key / secret / password / sign。
- 记录外部请求异常时只输出安全分类与计数（如 `error_type`、`receiver_count`），
  不要直接记 request / response 对象；诊断字段（guid、channel、attempt、cost_ms、
  error 分类）必须保留——过度脱敏会让日志失去用处，同样是失败模式。

### 12.1.2 历史分页边界（issue #64）

- 页码分页保留但**有界**：`page ≤ 1000` 且 `page × page_size` 的偏移上限 10000。
  超出以 422 拒绝，而不是让 PostgreSQL 扫描并丢弃两千万行。告警历史、审计、
  通知记录、Webhook 投递四处共用 `app.services.pagination.bounded_offset()`。
- 告警历史额外支持 **keyset 游标**：`GET /api/v1/alarms?cursor=...`，要求
  `sort=time&order=desc`（游标只描述该默认降序遍历中的位置，换排序会静默返回错行）。
  游标是 `(event_time, guid)` 的 base64url 不透明编码，服务端严格结构校验；
  响应返回 `next_cursor`，并**不返回** `total` / `page`——遍历途中的总数没有意义，
  且省掉每页一次 count。`next_cursor=null` 表示遍历结束。
- 游标遍历在并发插入下不重不漏：新告警落在降序遍历的头部，而 OFFSET 会因此把
  后续每一页整体位移。全量取数一律走导出任务，不要用深分页拼。

### 12.2 Webhook SSRF

- URL 只允许 `http` / `https`，禁止用户名密码、非白名单端口和空 hostname。保存、测试和每次重试前解析全部 A / AAAA；所有解析结果都必须落在 `app_settings.webhook.allowed_cidrs`，任一地址越界即拒绝。
- 每次投递重新解析并把实际连接地址与本次解析集核对，防止 DNS 重绑定；默认拒绝 loopback、link-local、multicast、未指定地址和云元数据地址，除非该精确网段显式进入白名单。
- HTTP 客户端禁止跟随重定向；任何 3xx 均按失败记录，避免从已批准 URL 跳往公网或元数据服务。

## 13. 生产 TLS 输入

prod 编排只挂载外部提供的内部 CA 证书与私钥，路径由 `TLS_CERT_PATH` / `TLS_KEY_PATH` 指定，仓库不生成、不提交生产私钥。后端的 `SSL_CERT_FILE` 固定指向 `OUTBOUND_CA_BUNDLE_PATH` 对应的 Compose secret；该 PEM 必须同时包含系统公有根与企业内部根，以严格校验 LDAPS、EMS 和通知 HTTPS，不允许关闭证书校验。无人值守开发阶段允许用临时测试证书验证 nginx 配置、HTTPS 与服务隔离；真实内网 CA 签发、主机名匹配和终端信任链验证属于发布门禁。

## 14. 生产静态交付与备份

- `deploy/docker-compose.prod.yml` 不包含 mock-ems 或 Vite。宿主机只发布
  Nginx HTTPS 与 collector 的 EMS 推送接收端口；PostgreSQL、Redis 与
  API 不发布端口，数据库和队列只加入 `internal` core 网络。后端进程
  另接 egress 网络访问 EMS、LDAPS 和通知目标。
- 前端生产镜像必须自托管原型同族同字重字体：Barlow 400/500/600/700、
  Barlow Semi Condensed 500/600/700、JetBrains Mono 400/500/600、
  Noto Sans SC 400/500/700。Nginx CSP 固定 `font-src 'self'`，生产验收
  阻断非同源请求并逐字重等待 `document.fonts`，不得用系统字体代替。
- PostgreSQL 固定 `archive_mode=on`，WAL 写入 `backup-data`；backup
  服务启动立即执行一次 `pg_basebackup`，成功前必须通过
  `pg_verifybackup` 与 `backup_manifest` 校验，之后默认每 86400 秒执行。
  基线默认保留 7 天、WAL 默认 14 天，生产可显式延长；本期只验收该本地
  卷的恢复链，不据此承诺站点级灾备。
- 按用户决定，异地备份不属于本期要求。`make restore-drill` 从显式
  `BACKUP_PATH` 只读加载本地备份副本，在无网络临时容器和临时卷中恢复
  最新基线 / WAL，检查迁移账本、表、最新测点与活动告警并输出 RTO
  报告；该证据只证明本地恢复链，不得称为异地灾备。
- 生产凭据只通过 Compose secrets 与 `*_FILE` 进入容器；后端镜像以
  UID/GID 10001 非 root 运行，Nginx 以 101 非 root 监听容器内 8443，
  业务容器默认只读文件系统、drop ALL capabilities、
  `no-new-privileges`、进程上限、健康检查、`restart: always` 和有界
  `local` 日志轮转。Nginx 在固定 edge IP 上作为 API 唯一可信代理。
- `migrate` 服务在后端前串行应用编号 SQL；`schema_migrations` 保存版本、
  SHA-256、应用时间和用户，同版本内容发生漂移即停止发布。发布镜像与
  基础服务固定 digest，GitHub Actions 固定 commit SHA；
  `make security-scan` 用 digest 固定的 Trivy 对后端和 Nginx 镜像执行
  HIGH / CRITICAL 全量报告，并对供应商已有修复版本的 HIGH / CRITICAL
  执行失败门禁；`affected` / `fix_deferred` 等未修复上游项保留在日志，
  由后续基础镜像 digest 更新消化，不得把它们伪报为已修复。
- `make prod-verify` 使用独立 Compose 项目和一次性占位 CA，验证 TLS、
  CSP、静态字体零外连、真实宿主端口映射、迁移账本、WAL 切换、本地
  全备和隔离恢复，退出时无条件删除临时容器与卷。`make release-ci`
  组合开发 CI、生产恢复验收与镜像漏洞门禁；这些命令不能替代真实内部
  CA、真机 EMS、A9 与 A13-soak 人工发布门禁。
