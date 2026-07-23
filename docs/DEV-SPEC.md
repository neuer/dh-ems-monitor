# DEV-SPEC · 运行时具体化规格

本文件与 `CLAUDE.md`、`docs/PRD.md` 同级约束，消除自主开发中"代码之外的具体值"的自由裁量。冲突时优先级：PRD > 本文件 > 其余。

## 0. 自主运行边界（先读）

**无干预可达终点** = TASKS.md Sprint 0–6 全部 DoD：Mock 上验收 A1–A8 / A10–A12 自动化全绿 + A13 压测脚本就绪 + `docker-compose.prod.yml` 一键可起。
**必须人工的部分** = 真机阶段 R-01 / R-02（EMS 账号、防火墙、现场差异核实、灰度切换）——这是物理边界，不是文档缺口。到达终点后停下，输出交付说明。

## 1. 服务拓扑与端口（唯一事实）

| 服务 | 容器名/hostname | 容器端口 | 宿主端口(dev) | 说明 |
|---|---|---|---|---|
| timescaledb | timescaledb | 5432 | 15432 | 挂载 schema.sql 至 initdb.d |
| redis | redis | 6379 | 16379 | `--appendonly yes` |
| mock-ems | mock-ems | 9000 | 9000 | 北向接口 + `/mock/*` 控制面同端口 |
| api | api | 8000 | 8000 | FastAPI REST + WS |
| collector | collector | 8800 | 8800 | EMS 会话 + 推送接收 HTTP 服务 |
| worker | worker | — | — | 队列消费 / 告警引擎 / 通知 / 导出 |
| frontend | frontend | 5173 | 5173 | vite dev，proxy `/api`→api:8000 |
| nginx（仅 prod） | nginx | 443 | 443 | 静态 + 反代 api/ws |

**三方约定值（dev）**：EMS base_url = `http://mock-ems:9000`；平台推送接收地址 = `recv_host=collector, recv_port=8800`。首启种子（见 §3）自动写入 app_settings，mock 从 login 报文取地址回推——三处由同一组值贯通。

## 2. 进程入口约定

backend 同一镜像三入口：`python -m app.entry.api` / `app.entry.collector` / `app.entry.worker`。三个模块必须存在且可独立启动；共享 `app/core`（配置、日志、DB、Redis、加密）。

## 3. .env 与首启种子

- `.env.example` 随包提供（复制为 `.env` 即可跑 dev，所有默认值可用）。
- **首启种子行为**：api 启动时若 `app_settings.ems.base_url` 为占位值（含 `EMS_IP`），且 `ENV=dev`，则覆写为 §1 的 dev 三方约定值。生产环境绝不自动覆写。
- SECRET_KEY 的 dev 默认值是合法 Fernet key，仅限开发；`docs/OPS.md` 必须写明生产生成方式。

## 4. 依赖钉死（主版本，禁止替换）

**backend（requirements.txt）**：fastapi~=0.115 · uvicorn[standard] · sqlalchemy[asyncio]~=2.0 · asyncpg · redis~=5.0 · httpx · pydantic-settings~=2.0 · **ldap3**（纯 Python，禁用 python-ldap——需编译原生库）· cryptography（Fernet）· openpyxl · loguru · apscheduler~=3.10（AsyncIOScheduler；**不引入 Celery**）· websockets
**frontend（package.json）**：vue@3 · vite@5 · pinia · vue-router@4 · echarts@5 · axios
**镜像**：python:3.12-slim · node:20-alpine · timescale/timescaledb:2.17.2-pg16 · redis:7-alpine · nginx:1.27-alpine

## 5. MOCK_AD（开发登录）

`MOCK_AD=1` 时不连 LDAP，从环境变量取静态账号：
```
MOCK_AD_USERS=tong:admin:devpass,viewer1:viewer:devpass   # 格式 user:role:password，逗号分隔
```
登录成功后照常 upsert users 表（无密码列，密码只存在于该环境变量）并签发 JWT。`MOCK_AD=0` 走真实 LDAP bind + AD 组映射。

## 6. 通知渠道 dev 规格

- `NOTIFY_MODE=fake`（dev 默认）：四渠道适配器不外发——写日志、按正常路径落 notifications（status=sent）、并将 `{"channel","receiver","text","kind"}` LPUSH 到 Redis list **`fake_outbox`**。e2e 对 notifications 表 + fake_outbox 双重断言。
- `NOTIFY_MODE=real`：读 app_settings 渠道参数真实外发。
- **适配器统一接口**：`async def send(kind: str, receivers: list[Receiver], text: str) -> SendResult(ok, detail, cost_ms)`。
- **渠道参数（app_settings 键，schema 已种子化）**：
  - `wecom`：默认群机器人模式 `{"mode":"group_robot","webhook_url":""}`（自建应用留待 M0 决定，接口预留 mode 切换）
  - `smtp`：`{"host","port":465,"user","password_enc","from"}`
  - `sms`（内部短信平台，**占位契约**，真实参数 M0 回填）：`POST {base_url}/api/send`，body `{"phones":[],"content":"","app_key":"","sign":""}` → `{"code":0,"msg_id":""}`；适配器按此实现，真实差异只改该适配器
  - `voice`：`{"provider":"none","fallback":"sms"}`，provider=none 时自动降级短信并在流水 detail 标注

## 7. Mock 控制面报文（`POST /mock/<cmd>`，均返回 `{"ok":true}`）

| cmd | body |
|---|---|
| set_value | `{"point_id":"0_227_1_1_0","value":238.6}` |
| trigger_alarm | `{"point_id":"...","level":1,"content":"可选"}` |
| flap | `{"point_id":"...","times_per_min":10,"duration_s":60}` |
| storm | `{"per_min":60,"duration_s":180}` |
| device_offline | `{"device_id":"0_240","duration_s":300}` |
| disconnect | `{"duration_s":120}` |
| drop_recovery | `{"enabled":true}` |
| token_expire | `{}` |
| latency | `{"ms":500}` |
| schema_variant | `{"page_key":"page_num","alarms_key":"alarm","spot_req_key":"resource_id"}` |
| reset | `{}` |

另提供 `GET /mock/state` 返回当前注入状态（供 e2e 断言与排障）。

## 8. Mock 数据字典（生成模板，UI 原型同源）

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

## 9. WebSocket 消息格式（`/api/v1/ws`）

```jsonc
// C→S 首条：{"token":"<JWT>"}；订阅：{"sub":["overview","device:0_227","alarms","system"]}
{"ch":"device:0_227","type":"values","data":{"status":1,"points":[{"id":"0_227_1_1_0","v":"238.6","t":1751843960}]}}
{"ch":"alarms","type":"alarm","data":{/* Alarm 对象，openapi 同构 */}}
{"ch":"alarms","type":"update","data":{"guid":"...","acked":true}}
{"ch":"overview","type":"stats","data":{/* Overview 精简增量 */}}
{"ch":"system","type":"health","data":{/* LinkBrief */}}
```

## 10. e2e 执行细节

- 入口 `tests/e2e/run.sh`：compose 起环境 → 等 healthz → pytest。A6 由 run.sh 内 `docker compose restart api collector worker` 实现（pytest 标记 external）。
- 时间敏感场景：pytest fixture 先 `PUT /api/v1/settings` 将 `debounce.window_min=0.2`、`remind.interval_min=0.2`（分钟为单位允许小数），跑完 reset。
- A13：`tests/perf/soak.sh`，`MOCK_DEVICES=500` 重启 mock 后运行，输出 §7.1 指标报告；不入常规 CI。

## 11. 前端工程约定

vite proxy：`/api` 与 `/api/v1/ws`(ws:true) → `http://api:8000`。设计 tokens 从 `docs/ui-prototype.html` 的 `:root` 原样迁移为 `src/styles/tokens.css`。ECharts 按需引入。不做移动端适配（D13），最低 1366×768。
