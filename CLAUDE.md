# CLAUDE.md · 动环监控平台

## 你在做什么

单机房动环监控平台：接管共济 EMS 的展示与告警职能，EMS 退居采集引擎。**一期纯只读**——绝不实现、绝不调用 `set_event_rules` 与 `/north/setting`。

- 唯一产品事实源：`docs/PRD.md`（v1.5 已确认开发基线），条款冲突时以 PRD 为准
- EMS 协议事实源：`docs/共济基础设施监控数据接入标准V2.23.pdf`（原件只读保存）；协议字段、错误码与 ACK 以该 PDF 为准，产品侧容错与限制以 PRD 为准
- UI 唯一事实源：`docs/design_handoff_dcim_monitoring/`；先完整阅读目录内 `README.md`、`SPEC_DATA_AND_API.md` 与主 HTML，再按 `docs/UI_BASELINE.md` 做一期范围映射。原型经过打磨，禁止擅自重设计、简化或改动原件
- 契约：`openapi.yaml`（平台 API + EMS 推送接收）、`schema.sql`（数据库结构，初始化挂载，**不用 ORM create_all**）
- 任务顺序：`TASKS.md`，逐项执行、逐项 commit
- **运行时具体值**（自主边界、端口拓扑、依赖钉死、dev 模拟、Mock 数据字典、报文形状）：`docs/DEV-SPEC.md`，与本文件同级约束
- PRD 未覆盖的小决策：选最简单方案实现并追记 `docs/DECISIONS.md`，不要停下来等确认

## 技术栈（锁定，不要替换）

| 层 | 选型 |
|---|---|
| 后端 | Python 3.12 · FastAPI · SQLAlchemy 2.0 async + asyncpg · Redis（Stream 做推送缓冲，pub/sub 做 WS 分发） |
| 进程 | 同一镜像三入口：`api`（uvicorn）、`collector`（EMS 会话+推送接收）、`worker`（消费落库+告警引擎+通知） |
| 数据库 | TimescaleDB 2.x / PG16，结构以 schema.sql 为准；后续变更写 `deploy/migrations/*.sql` 增量脚本 |
| 前端 | Vue 3 + Vite + Pinia + Vue Router + ECharts；desktop、mobile、bigscreen 同一应用；**不引入重型 UI 组件库**，按原型 tokens 自研基础组件 |
| 部署 | Docker Compose；dev 编排含 mock-ems，prod 编排不含 |
| 测试 | pytest（asyncio）+ httpx；e2e 通过 mock 控制面驱动 |

依赖主版本钉死、锁文件要求与镜像清单见 `docs/DEV-SPEC.md` §4（要点：ldap3 而非 python-ldap；APScheduler 而非 Celery）。

## 目录结构

```
backend/app/{api,collector,worker,core,models,services,schemas}/
backend/tests/
frontend/src/{views,components,stores,api,styles}/
mock-ems/
deploy/{docker-compose.dev.yml,docker-compose.prod.yml,migrations/,nginx/}
docs/{PRD.md,DEV-SPEC.md,UI_BASELINE.md,design_handoff_dcim_monitoring/,DECISIONS.md,OPS.md}
tests/e2e/
```

## 铁律（违反即 bug）

1. **一期绝不写 EMS**：`set_event_rules`、`/north/setting` 不实现、不调用。
2. **先 ACK 后处理**：`/north/*` 接收端点在应用层强制校验来源 IP 白名单，token 有则校验（EMS 推送是否携带 token 以 M0 实测为准）；通过后立即入队，并按 V2.23 返回 `{"error_code":0,"error_msg":"ok","data":{"status":true}}`，同步路径 >200ms 视为缺陷。网络 ACL 仅作纵深防御，不能代替应用层校验。
3. **键名容错**：`page_size/page_num`、`alarms/alarm`、`resource_id/resource_ids` 同时接受（现场与文档已知不一致，PRD §9.1）。
4. **告警以 guid 幂等**；msg_type 乱序按各自生命周期时间容错 upsert。恢复 / 受理 / 确认可先于产生到达，此时先建 `occurred=false` 的骨架行，产生报文到达后补齐；骨架行不进入活动告警 API 与通知。原始报文必入 `alarm_msg_log`。防抖是**通知层抑制**：每 guid 独立成行（dedup_parent_guid 指向首条），绝不合并存储——否则被吞 guid 的恢复报文无处可落。
5. **补数约束**：offline_value 每批 ≤100 测点、≤1 天，全局严格串行、批间隔 ≥2s；写入标 `source='backfill'`；断线期原始 10s 数据不可恢复（5min 粒度），不要试图伪造。
6. **心跳 15s**；连续 2 次失败→断线流程：退避重连(1→60s)→重登→重订阅→补数→配置比对。error_code 2/106 重登；3/100 停止重试并发 1 级自监控告警。
7. **时间**：库内一律 timestamptz 存 UTC；EMS 的 Unix 秒按 UTC 解释；前端统一转 Asia/Shanghai 显示。
8. **凭据加密**：EMS 口令、短信密钥、webhook secret 用 SECRET_KEY（Fernet）加密落库；任何日志与 API 响应不得出现明文。
9. **审计**：确认 / 关闭 / 静默增删改 / 配置变更 / 手动同步 / 导出 / 登录，全部写 `audit_logs`（含前后值）。
10. **通知模板纯文本**，不含任何链接（PRD D13）；降噪顺序固定：静默 → 防抖 → 风暴。

**UI 保真边界**：desktop、mobile 和 bigscreen 均进入一期，按 `docs/UI_BASELINE.md` 像素级靠近原型；原型中的规则写入和控制量写入只保留设计参考，不得据此突破 PRD D5 / D14。原型后端建议不能覆盖平台 `openapi.yaml`。

## 环境变量（.env.example 同步维护）

```
DATABASE_URL=postgresql+asyncpg://dcm:***@timescaledb:5432/dcm
REDIS_URL=redis://redis:6379/0
SECRET_KEY=            # Fernet 主密钥（凭据加密）
JWT_SECRET=
JWT_EXPIRE_HOURS=8
AD_URL=ldaps://dc01.xtc.com
AD_BASE_DN=DC=xtc,DC=com
AD_BIND_USER=          # 服务账号
AD_BIND_PASSWORD=
AD_GROUP_ADMIN=GRP-DCM-Admin
AD_GROUP_VIEWER=GRP-DCM-Viewer
MOCK_AD=1              # dev 本地账号直验；生产置 0 走 LDAP
MOCK_AD_USERS=tong:admin:devpass,viewer1:viewer:devpass
NOTIFY_MODE=fake       # dev 渠道不外发（DEV-SPEC §6）；生产 real
ENV=dev                # dev 时首启自动种子 EMS 连接参数指向 mock（DEV-SPEC §3）
TZ_DISPLAY=Asia/Shanghai
API_TRUSTED_PROXIES=   # 仅生产固定 Nginx 地址；dev 直连保持空
# 生产敏感值改用 DATABASE_URL_FILE / REDIS_URL_FILE / SECRET_KEY_FILE /
# JWT_SECRET_FILE / AD_BIND_PASSWORD_FILE 指向 Compose secret
# EMS 连接参数不进环境变量，走 app_settings（界面可改，密文落库）
```

## 常见坑（前人血泪，直接照做）

- Timescale 唯一索引必须包含分区键 time（`ux_point_values(point_id, time)` 已含）；upsert 用 `ON CONFLICT DO NOTHING`。
- 连续聚合有刷新延迟：`granularity=auto` 时近 1 小时一律查 raw。
- EMS 推送的 `real_value` 是字符串：float 化时防御 NaN/Inf/空串，异常值丢弃并计数（参考测点 filter 的 max/min）。
- 推送分页以 `(period, page_no)` 幂等，不要等齐所有页再落库。
- 同一 EMS 账号登录互踢：collector 必须全局单实例；dev 里如果起了两个 collector，会看到相互踢下线的假故障。
- ECharts 容器从 display:none 变可见后必须 `resize()`；DI 曲线 `step:'end'` + 取 `last`。
- WS 鉴权用连接后首条消息带 JWT，不要放 query string（会进访问日志）。
- 表格、详情层、筛选和分页严格沿用 handoff 的密度、层级与交互；ECharts 替代手写 SVG 时保持同等线宽、留白和信息量。
- openpyxl 大导出用 `write_only=True` 流式写，避免内存爆。
- 中文文件名下载响应头用 `filename*=UTF-8''` 编码。

## 完成的定义（每个任务）

代码 + 该任务的 pytest + ruff 通过（前端改动另需 `npm run lint --prefix frontend`，CI 由 `make frontend-lint` 门禁）+ `TASKS.md` 勾选 + 单独 commit。Sprint 末跑 `make ci` 全绿。
