# 动环监控平台 · 交付包

**版本**：PRD v1.5 已确认开发基线（21 项决策）· 规格收口版 · 2026-07-23

**数据源**：仓内《共济基础设施监控数据接入标准 V2.23》PDF 原件（北向 HTTP 接口）

## 目录结构（即目标仓库结构，解压即用）

| 文件 | 说明 |
|---|---|
| `CLAUDE.md` | Claude Code 项目指令：技术栈锁定、10 条行为铁律、环境变量、常见坑 |
| `TASKS.md` | 7 个 Sprint 任务清单（约 6–7 周），每 Sprint 带 DoD 并映射验收场景 |
| `schema.sql` | TimescaleDB 结构（20 表 + 超表/压缩/连续聚合/保留策略 + 种子数据），初始化挂载 |
| `openapi.yaml` | 平台 REST 契约（37 路径 / 35 schema）+ WebSocket 约定 + EMS 推送接收端点 + Webhook 签名规范 |
| `docs/DEV-SPEC.md` | **运行时具体化规格**：自主运行边界、端口拓扑、依赖钉死、dev 模拟（MOCK_AD / NOTIFY_MODE=fake）、Mock 数据字典、控制面与 WS 报文契约 |
| `docs/AUTOPILOT.md` | 目标模式的顺序、恢复、停止条件和完成声明 |
| `docs/READINESS.md` / `docs/PROGRESS.md` | 开工机器门禁与中断恢复断点 |
| `docs/UI_BASELINE.md` | UI 原型保真锁、原件 hash 与一期范围映射 |
| `deploy/docker-compose.dev.yml` | 开发编排成品（与 DEV-SPEC §1 一致，补 Dockerfile 即可起） |
| `.env.example` | 全量环境变量成品，`cp .env.example .env` 即可运行 dev |
| `docs/PRD.md` | 需求规格 v1.5 —— **唯一事实源**（含决策记录 D1–D21、Mock EMS 规范 §12） |
| `docs/共济基础设施监控数据接入标准V2.23.pdf` | EMS 协议事实源原件，只读保留 |
| `docs/design_handoff_dcim_monitoring/` | 高保真 UI handoff：主原型、交互说明、数据说明与只读运行时；原件不得擅自修改 |
| `docs/archive/` | PRD 历史版本 v1.0–v1.3（仅存档，勿作为开发依据） |

## 开工门禁

仓库已建立 Git 基线。先执行：

```bash
python3 scripts/preflight.py
python3 scripts/verify_spec.py
```

两条命令都返回 0 后，再按 `docs/AUTOPILOT.md` 从 TASKS 的第一个未完成项开始。复制 `.env.example` 为 `.env` 属于 Sprint 0；dev 默认凭据只限本地，生产必须更换。

## 当前准备状态

- V2.23 协议、PRD v1.5、OpenAPI、schema、UI handoff、任务边界和无人值守控制面已对齐并可自动回归。
- `docs/design_handoff_dcim_monitoring/` 已作为 UI 唯一事实源；desktop、mobile、bigscreen 均进入一期并按原型保真，规则写入与控制量写入仍严格禁止，映射见 `docs/UI_BASELINE.md`。
- 本机 Docker、端口、Git 工作树和磁盘空间均由预检实时判断；预检不会清理或停止其他项目。

## 尚待回填

- **实际设备 / 测点规模** → `docs/PRD.md` §7.1 容量表；开发门禁固定模拟 500 设备 / 1 万测点，现场规模仍需 M0 复核。
- 语音服务商、企微通知方式、EMS version 串、北向账号与防火墙 → PRD §9.1 M0 核实清单（真机阶段，人工主导）。
