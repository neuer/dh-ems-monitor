# 动环监控平台 · 交付包

**版本**：PRD v1.4（20 项决策）· UI 原型 v1.0 · 配套包 v1.2 · 2026-07-07
**数据源**：共济基础设施监控数据接入标准 V2.23（北向 HTTP 接口）

## 目录结构（即目标仓库结构，解压即用）

| 文件 | 说明 |
|---|---|
| `CLAUDE.md` | Claude Code 项目指令：技术栈锁定、10 条行为铁律、环境变量、常见坑 |
| `TASKS.md` | 7 个 Sprint 任务清单（约 6 周），每 Sprint 带 DoD 并映射验收场景 |
| `schema.sql` | TimescaleDB 结构（18 表 + 超表/压缩/连续聚合/保留策略 + 种子数据），初始化挂载 |
| `openapi.yaml` | 平台 REST 契约（34 路径/31 schema）+ WebSocket 约定 + EMS 推送接收端点 + Webhook 签名规范 |
| `docs/DEV-SPEC.md` | **运行时具体化规格**：自主运行边界、端口拓扑、依赖钉死、dev 模拟（MOCK_AD / NOTIFY_MODE=fake）、Mock 数据字典、控制面与 WS 报文契约 |
| `deploy/docker-compose.dev.yml` | 开发编排成品（与 DEV-SPEC §1 一致，补 Dockerfile 即可起） |
| `.env.example` | 全量环境变量成品，`cp .env.example .env` 即可运行 dev |
| `docs/PRD.md` | 需求规格 v1.4 —— **唯一事实源**（含决策记录 D1–D20、Mock EMS 规范 §12） |
| `docs/ui-prototype.html` | 高保真 UI 原型，浏览器直接打开；含设计 tokens 与"给 Claude Code 的实现要点"页 |
| `docs/archive/` | PRD 历史版本 v1.0–v1.3（仅存档，勿作为开发依据） |

## 开工三步

1. `git init dcm && cd dcm`，将本包全部内容解压至仓库根目录。
2. `cp .env.example .env`（dev 默认值开箱可跑；SECRET_KEY / JWT_SECRET 上生产必换，生成方式见文件内注释）。
3. 启动 Claude Code，输入：**「阅读 CLAUDE.md 与 docs/PRD.md，从 TASKS.md 的 Sprint 0 开始执行」**。

## 尚待回填

- **实际设备 / 测点规模** → `docs/PRD.md` §7.1 容量表 + Mock 压测参数 `MOCK_DEVICES`。
- 语音服务商、企微通知方式、EMS version 串、北向账号与防火墙 → PRD §9.1 M0 核实清单（真机阶段，人工主导）。
