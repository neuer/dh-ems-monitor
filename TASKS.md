# TASKS · 动环监控平台

**执行约定**
- 严格按顺序执行；完成一项将 `[ ]` 改为 `[x]`，单独 commit（格式 `feat(T2-03): 推送接收端点与幂等`）。
- 每个 Sprint 结束：`make ci`（ruff + pytest + 前端 build）全绿后才进入下一 Sprint。
- 唯一产品事实源：`docs/PRD.md`（v1.5 已确认开发基线）；EMS 协议事实源：`docs/共济基础设施监控数据接入标准V2.23.pdf`；UI 唯一事实源：`docs/design_handoff_dcim_monitoring/`，一期映射见 `docs/UI_BASELINE.md`；契约：`openapi.yaml` / `schema.sql`；行为铁律：`CLAUDE.md`。
- **一期绝不写 EMS**：desktop、mobile、bigscreen 均不得实现或调用 `/north/set_event_rules`、`/north/setting`；平台本地确认 / 关闭 / 静默仍按 PRD 权限与审计执行。
- 遇到 PRD 未覆盖的决策：选择最简单方案实现，并在 `docs/DECISIONS.md` 追加一行记录，不要停下来等确认。
- **自主运行边界**：以 `docs/AUTOPILOT.md` 为执行控制面、`docs/READINESS.md` 为开工门禁、`docs/PROGRESS.md` 为断点；无干预终点 = Sprint 0–6 全部开发 DoD（Mock 验收 + desktop / mobile / bigscreen A14 全绿 + A13-smoke + prod 编排静态验证），到达后停止并输出交付说明；A13-soak 不属于目标模式完成条件，真机阶段 R-01/R-02 必须人工（DEV-SPEC §0）。运行时具体值一律以 `docs/DEV-SPEC.md` 为准。

---

## Sprint 0 · 脚手架（0.5 周）

- [x] T0-01 Monorepo 结构：`backend/`（collector+worker+api 同包不同入口）、`frontend/`、`mock-ems/`、`deploy/`、`docs/`、`tests/e2e/`；`.gitignore`、`.editorconfig`、`Makefile`（dev / ci / test）；后端同时提交声明文件与精确版本 `requirements.lock`
- [x] T0-02 开发编排：`deploy/docker-compose.dev.yml` 与 `.env.example` **已随包提供**（端口拓扑见 DEV-SPEC §1/§3），本任务为补齐 backend / mock-ems 的 Dockerfile 使编排可起，并校验三方约定值（mock 地址 / recv_host:port）贯通
- [x] T0-03 backend 骨架：FastAPI 应用工厂、pydantic-settings 配置、结构化 JSON 日志（loguru 或 std logging+json）、`/healthz`、SQLAlchemy 2.0 async + asyncpg 会话管理
- [x] T0-04 CI：`make ci` 跑通；GitHub Actions 或本地脚本均可；前端提交并在 CI 使用 `package-lock.json` + `npm ci`，禁止无人值守流程动态漂移依赖

**DoD**：`docker compose up` 后 `/healthz` 200，schema 全部建表与策略创建成功（检查 timescaledb 日志无报错）。

---

## Sprint 1 · Mock EMS（PRD §12，1 周）

- [x] T1-01 拓扑与数据生成器（§12.3）：环境变量 `MOCK_DEVICES`（默认 128）与 `MOCK_POINTS`（默认 0=模板自然点数，正数=精确总测点数）；设备类型模板（UPS 24 点 / 精密空调 18 / 配电 32 / 温湿度 2 / 电池 16 / 柴发 12），每类带典型 event_rules 与 filter；空间树 园区→楼→层→房间；AI 正弦+噪声（按类型基线），DI 低频翻转
- [x] T1-02 北向服务端：`/north/login|logout|heart`、`get_space_list|get_device_list|get_spot_list`、`online_data_subscribe|online_alarm_subscribe`、`online_data`、`offline_value`、`offline_alarm`；协议保真：version 校验、token 请求头、心跳 30s 过期断连、同账号互踢、offline_value 硬约束（≤100 测点 / ≤1 天 / 单并发 / 最小 5min）、错误码语义（0/1/2/3/100/101/106）
- [x] T1-03 推送客户端：订阅后向登录注册的 ip:port 每 10s 全量分页 POST `online_data_push`；告警由 event_rules 对生成值**真实判定**产生/恢复（msg_type 0/1），POST `online_alarm_push`；校验 V2.23 ACK `{"error_code":0,"error_msg":"ok","data":{"status":true}}` 后再发下一页
- [x] T1-04 故障注入控制面 `POST /mock/*`（§12.4 全 11 条：set_value / trigger_alarm / flap / storm / device_offline / disconnect / drop_recovery / token_expire / latency / schema_variant / reset）
- [x] T1-05 Mock 自测：pytest 覆盖心跳过期→token 失效、互踢、offline_value 约束拒绝、schema_variant 键名切换

**DoD**：脚本演示 登录→订阅→收到分页推送→触发告警→收到告警推送 全流程；11 条控制指令可用。

---

## Sprint 2 · 采集链路（PRD §4，1 周）

- [x] T2-01 会话管理器：登录（上报 recv_host:recv_port）、心跳 15s、连续 2 次失败→断线流程（指数退避 1→60s 重连→重登→重订阅→触发补数→触发配置比对）；error_code 2/106 重登、3/100 停止并自监控告警
- [x] T2-02 配置同步：startup + 每日 02:00 + 手动 API；三接口拉取→全量比对→软删除；event_rules/filter 原串入库；结果写 sync_jobs，失败自监控告警；未知 resource_id 防抖触发比对、设备连续 3 周期缺席标记过期（PRD §4.3）
- [x] T2-03 推送接收端点（`/north/online_data_push|online_alarm_push`）：应用层强制校验 IP 白名单、token 有则校验（M0 实测定强度）→入 Redis Stream→立即返回 V2.23 ACK `{"error_code":0,"error_msg":"ok","data":{"status":true}}`（<200ms）；网络 ACL 仅作纵深防御；键名容错（page_size/page_num、alarms/alarm、resource_id/resource_ids）；(period,page_no) 与 guid 幂等
- [x] T2-04 worker 数据消费：批量 upsert point_values（executemany / COPY，冲突 DO NOTHING）；Redis 实时值缓存 hash；devices.comm_status 更新 + device_status_log + 状态变化事件；Redis pub/sub → WS 频道
- [x] T2-05 worker 告警状态机：guid 幂等 upsert；msg_type 0/1/2/3 → 对应字段并按各自生命周期时间防旧报文覆盖新状态；恢复/受理/确认先到时创建 `occurred=false` 骨架，产生到达后补齐，骨架不查询不通知；原始报文入 alarm_msg_log；恢复来源标 `ems`
- [x] T2-06 断线补偿 + 上线初始化：backfill_jobs 队列（全局串行、批 ≤100 点 ≤1 天、间隔 ≥2s）；数据标 `source=backfill`（5min 粒度写入）；`init_data_days=7` / `init_alarm_days=30` 可配；长中断按天切片、先告警后数据
- [x] T2-07 告警对账 + 自监控：每日 02:30 与每次补偿完成后，offline_alarm(is_recover) 核对活动告警，纠正的恢复标 `recover_source=reconcile`；数据新鲜度 >60s 无推送→平台自告警（resource_kind=platform, level=1）

**DoD**：对 Mock 执行 `disconnect(120)`：≤60s 产生自告警→自动恢复会话→告警补齐→数据 5min 粒度回补（= 验收 A5 雏形，写成 pytest）。

---

## Sprint 3 · API 与前端框架（PRD M2，1.5 周）

- [x] T3-01 认证授权：AD LDAP bind + AD 组→角色映射 + JWT（8h）；`MOCK_AD=1` 时本地账号表直验（开发用）；登录失败锁定 5 次/15min；登录写审计
- [x] T3-02 资产与时序 API：spaces/tree、devices（筛选分页）、device points（合并 Redis 实时值）、`points/{id}/values`（granularity 自动分层，近 1h 强制 raw）
- [x] T3-03 WebSocket 网关：首条消息 JWT 鉴权；频道 overview / device:{id} / alarms / system；来自 Redis pub/sub
- [x] T3-04 前端脚手架：Vite + Vue3 + Pinia + Router + ECharts；完整阅读 `docs/design_handoff_dcim_monitoring/`，从主 HTML 精确迁移 tokens 与基础组件（button/tag/dot/card/table/chip/modal/chart/tree）；建立 desktop / mobile / bigscreen 三种原型 shell，共享字体、色板、圆角、阴影与状态语义；不移植 `support.js`，不出现 EMS 写入口（边界见 `docs/UI_BASELINE.md`）
- [x] T3-05 概览页（FR-101~105）
- [x] T3-06 资产监控页（树 + 设备表，FR-201/202/206）
- [x] T3-07 设备详情页（测点表实时刷新 + ECharts 曲线：阈值 markLine、DI 阶梯 step:'end'、backfill 段虚线样式，FR-203~205/601/602）
- [x] T3-08 移动端 shell 与看数页面：视口 `<640px` 启用深色 app bar、活动告警角标和总览 / 告警 / 实时 / 更多四 tab；交付总览、实时、趋势和更多，更多列出历史及 desktop-only 页面标签；点位详情使用全屏 sheet，完整实现 pull-to-refresh（56px）、左边缘 swipe-back（46px 起始 / 92px 关闭）、趋势 touch-cursor、safe-area 与 ≥44px 点击区；AO / DO 只读展示，不提供控制写入

**DoD**：浏览器对 Mock 实时看数：值 10s 级刷新、曲线三档粒度切换正确；desktop 的监控总览、拓扑、实时与趋势在 1440×900 / 1366×768，mobile 的总览、实时、趋势与更多在 393×852 / 430×932 与原型逐页截图对照，无未经确认的结构或视觉改版。

---

## Sprint 4 · 告警中心（PRD M3，1 周）

- [x] T4-01 告警 API：active / history 组合查询 / 详情+时间线（聚合 alarm_msg_log、notifications、审计）
- [x] T4-02 操作：ack（批量、admin）、close（必填备注、admin）、全部写审计
- [x] T4-03 活动告警页：级别色条、筛选 pills、批量确认、行内确认/静默下拉、静默行降灰（对齐原型）
- [x] T4-04 历史告警页：组合筛选 + 分页 + "导出 Excel"按钮（任务化，Sprint 6 落地下载）
- [x] T4-05 静默规则页 + 快速静默：CRUD、once/daily/weekly 窗口（daily 跨零点）、快速静默 4 档时长+必填原因（FR-403/405）
- [x] T4-06 移动端告警与历史：告警搜索覆盖内容 / 设备 / 路径 / 类型 / 来源，筛选、排序、10 条分页与全屏详情 sheet 对齐原型；详情动作只映射平台本地确认 / 关闭 / 静默并遵守角色和审计，历史页复用同一查询契约

**DoD**：手动演练 A4（静默零通知入库）与 A12（快速静默 2h 到期恢复）通过；desktop 与 393×852 / 430×932 mobile 的活动 / 历史告警页，其筛选、搜索、排序、10 条分页、详情层级与原型交互一致，动作语义按平台本地 API 与审计实现。

---

## Sprint 5 · 降噪与通知（PRD M4，1 周）

- [x] T5-01 降噪管道（顺序：静默判定→防抖→风暴抑制）：防抖=通知层抑制——每 guid 独立入库、dedup_parent_guid 指向首条、首条累加 dedup_count，同测点+同类型 5min 窗口内不重复通知；风暴 滑窗 1min 全局>50 或单设备>10 →仅入库+每 5min 汇总通知；参数读 app_settings
- [x] T5-02 渠道适配器（统一接口 send(kind, receivers, text)）：企微群机器人 webhook、内部短信平台 HTTP、SMTP、语音 stub（voice.provider=none 时自动降级短信并在流水标注）
- [x] T5-03 路由与可靠性：矩阵路由→notifications 落库→异步发送；重试 1/5/15min×3；渠道连续失败 10 次熔断+自监控告警；恢复通知（1-3 级企微，开关）；重复提醒调度（1-2 级活动未确认每 30min，确认/恢复/静默/风暴即停，FR-508）
- [x] T5-04 Webhook：端点 CRUD（URL 内网白名单、secret 加密、全量 A/AAAA 解析、DNS 重绑定复核、禁止跟随重定向）、事件投递（occur/recover/ack，HMAC 签名头，队列化）、重试 1/5/15min、连续失败 20 次停用、test 接口、投递流水
- [x] T5-05 通知配置页（矩阵编辑 + 通知组 + 模板预览 + 渠道测试发送 FR-509）与通知记录页

**DoD**：pytest 自动化通过 A1（10s 四渠道流水）、A2（防抖计数）、A3（风暴汇总）、A10（Webhook 签名+重试）、A11（30min 重发、确认即停）。

---

## Sprint 6 · 收尾（PRD M5，1 周）

- [x] T6-01 统计 API + 统计分析页：total/MTTA(avg+median)/MTTR/by_level/by_type/Top10（点击跳转历史筛选）/daily 堆叠；include_silenced 开关
- [x] T6-02 导出：openpyxl 后台任务（point_data ≤50 万行 / alarm_list ≤5 万行）、下载中心页、文件 7 天过期清理
- [x] T6-03 系统状态页（health 全量卡片 + 任务表）、系统设置页（EMS 连接/参数，密钥脱敏）、审计日志页
- [x] T6-04 监控大屏：按原型交付固定 1920×1080 深色画布，使用 `min(vw/1920, vh/1080)` 等比缩放且不重排；保留房间热力图、子系统状态、实时告警流、事件 ticker 与断流 / 数据陈旧提示；全屏只读展示，绝不出现确认、静默、规则编辑或设备控制入口
- [x] T6-05 e2e 固化：`tests/e2e/` 覆盖 A1–A8、A10–A12 与 A14（映射 PRD §12.5；时间敏感场景将 remind/debounce 参数调小执行），纳入 CI；A6 用 compose restart 实现；按 `docs/UI_BASELINE.md` 固化 desktop / mobile / bigscreen 浏览器视觉与交互回归；`A13-smoke` 用 `MOCK_DEVICES=500 MOCK_POINTS=10000` 短时执行并进入开发 DoD；`A13-soak` 同规模连续 ≥24h，单独脚本人工/夜间触发
- [x] T6-06 交付物：`deploy/docker-compose.prod.yml`（无 mock、无 vite，nginx 静态+反代+内部 CA HTTPS）、与原型相同字体族 / 已用字重的自托管静态资产（断网 + CSP `font-src 'self'` 验证无外连 / 回退）、备份脚本（每日全备+WAL 归档）、`docs/OPS.md` 运维手册（部署/备份恢复/常见故障）
- [x] T6-07 全过程审计整改：通知供应商只写配置与可信审计 IP；生产 secrets / 非 root / 只读 / 健康检查 / 重启 / 日志 / digest 固定；迁移 checksum 账本；本地备份隔离恢复演练；CI + Trivy 门禁；1366×768 Chromium、393×852 WebKit 与可选真实 Edge；字体资产瘦身及 README / DEV-SPEC / OPS / 决策 / 任务状态漂移收口

**DoD**：PRD §11 A1–A8、A10–A12、A14 与 A13-smoke 通过；prod 编排用占位 CA 完成 TLS / 隔离 / 迁移 / 本地备份恢复验证，生产镜像漏洞门禁通过。按用户决定，异地备份不属于本期要求。A9、A13-soak、真实内网 CA 证书、真实 Edge / Safari 终端和真机联调属于人工发布门禁，不得伪报为无人值守开发结果。

---

## 全库代码审核整改

- [x] CR-01 防抖告警组按活动成员稳定展示，恢复后的父行不再吞掉新告警
- [x] CR-02 collector 共享命令流终态失败可前进，已处理消息安全裁剪
- [x] CR-03 系统设置只暴露并实际应用运行时参数
- [x] CR-04 WebSocket 在 JWT 到期时服务端关闭连接
- [x] CR-05 导出完成状态不确定时可对账并清理孤儿文件
- [x] CR-06 迁移原子性与生产数据库最小权限角色
- [x] CR-07 前端认证链路：401 不再触发 /auth/logout 无限循环（拦截器跳过 login/logout、expireSession 幂等、logout in-flight 守卫）；登出 $reset 全部领域 store 杜绝换账号数据残留；bootstrap 仅 401 清 token、并发去重
- [x] CR-08 静默规则 once 编辑崩溃修复（ISO 字符串 Date.parse）；通知组弹窗 v-model:open/宽度/testid 经 UiModal 重构（width prop、update:open、useId、多实例栈、overscroll）生效；矩阵编辑 dirty 防轮询覆盖
- [x] CR-09 测点坏值逐点丢弃+计数（droppedInvalidPoints）不再整帧/整设备冻结；统计百分比 half-up/half-even 复算移除；趋势测点上限 8 个+增量加载；曲线时间轴统一 Asia/Shanghai 格式化
- [x] CR-10 审计动作枚举补 backfill/initialize/notify_test/webhook_test 并删死映射；系统状态 hero 三态不再误报离线；登出/下载中心/导出错误跨页残留与设置 trim/端口校验/字段上限清理
- [x] CR-11 前端测试基线转绿（overview DesktopShell 用例动态占位路由+unmount、logout mock 不再穿透真实 XHR）；新增 auth/login/app-router 测试补登录页、路由守卫与认证链路覆盖
- [x] CR-12 Webhook 管理页补齐（端点 CRUD、secret 只写、级别/事件过滤、测试发送、投递流水分页，admin-only，复用桌面 shell 与 tokens）
- [x] CR-13 openapi.yaml 对齐实现：补 POST /api/v1/auth/logout、Alarm.level 去 nullable、remind.levels 加 uniqueItems
- [x] CR-14 通知认领查询参数类型回归修复：`#59` 并行 drain 的 claim SQL 中 `:channel_filter IS NULL OR channel = :channel_filter` 在 asyncpg 扩展查询协议下无法推断参数类型（AmbiguousParameterError)，全部渠道 drain 失败、A1/A3/A10–A12 超时；`:channel_filter IS NULL` 加 `CAST(... AS text)` 修复，e2e 复跑验证；A10 验签同步 DEC-067 方案（`timestamp.delivery_id.body`，receiver 捕获 `X-DCM-Delivery-ID` 并断言重试复用同一 ID);A3 适配 DEC-075 的 30s 降噪设置缓存——每轮询周期补一轮风暴直至缓存收敛后产生合并明细（原单次风暴在缓存窗口内按旧阈值处理必超时）
- [x] CR-15 perf 脚本补齐 mock 控制面令牌：issue #41 给 `/mock/*` 默认启用 `MOCK_CONTROL_TOKEN` 后,`tests/perf/smoke.sh` / `soak.sh` 的就绪等待与 `collect_metrics.py` 的 `/mock/*` 调用未带 `X-Mock-Token`,perf-smoke 全 401 失败；两个脚本 wait_http 补可选令牌头（与 run.sh 同款约定),collect_metrics 的 mock client 统一携带 `MOCK_CONTROL_TOKEN` 环境变量（默认 dev 令牌）;另将 collect_metrics 的 ACK 探针适配推送认证加固：可信代理改 `172.16.0.0/12` + `192.168.0.0/16`（满足 d847009 的 min_prefixlen≥9，替换 T6-05 遗留的广域 /8 段），推送头携带 Redis `dcm:ems:session` 的会话 token(#55 要求活动会话期间推送必须出示）

---

## 前端精细打磨

- [x] PL-01 原型对照基线：原型静态预览(自适应预览副本,原件只读)+ 双端同视口截图(桌面 1440×900 / 移动 393×852 / 大屏 1920×1080),22 份逐页偏差清单(`frontend/.polish/out/DIFFS.md` 索引)
- [x] PL-02 全局基础:tokens 补 on-primary / on-dark-bright / primary-ring / primary-focus / danger-soft(-border) / warning-soft(-border,-text) / recovered-soft / gradient-hero / shadow-sticky;修复 3 处引用未定义 CSS 变量的渲染缺陷(--color-bg / --color-text / --color-border-soft ×5);ECharts 字面值抽 `charts/chartTokens.js` 单源;UiCard 副标题右置同基线;侧栏告警徽标 0 值隐藏;大屏 ticker 去中点、间距 46px
- [x] PL-03 逐页打磨(18 视图,desktop+mobile+bigscreen):筛选/分段激活态统一深藏青+亮青(原型采样)、分页激活深藏青+白字、告警默认排序时间降序、趋势卡无轴纯净面积图+系列调色板三处联动+AI 平滑、触发值字重、实时值 display 字体、拓扑设备卡密度、系统页 hero 紧凑化+心跳条改消耗比例+错误码分色、大屏 KPI 单位/告警卡三行/图例 33℃;PRD 新增页统一 hero/指标卡/表头/行 hover/输入框/错误横幅/反馈条/复选框/分页器/空态文字,原生 confirm 换 UiModal 确认弹层;移动端补更多页告警 badge、分页隐藏数字页码
- [x] PL-04 门禁:eslint + vitest 全绿;e2e 七项目视觉基线按打磨后形态重生成;`make e2e` / `make ci` 验收

---

## 真机阶段（人工主导，Claude Code 配合改代码）

- [ ] R-01 M0 核实清单（PRD §9.1 八项）；所有现场差异回填 mock-ems 并记录其 CHANGELOG
- [ ] R-02 真机复跑 A1 / A5 / A6 / A9；上线首周通知矩阵仅开企微+邮件（D20），观察并调校降噪参数后恢复全渠道；并行观察 1–2 周后切换主界面（G1）
