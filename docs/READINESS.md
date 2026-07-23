# READINESS · 目标模式开工门禁

## 当前判定

`READY`

仓库侧协议、产品规格、UI handoff 与无人值守控制面已闭合；完整目标能否启动仍以当次机器预检为准：

| 状态 | 检查项 | 说明 / 解除方式 |
|---|---|---|
| READY | PRD 基线 | v1.5 已确认，所有活跃契约统一引用 |
| READY | EMS 协议 | `共济基础设施监控数据接入标准V2.23.pdf` 已入仓，只读作为协议事实源 |
| READY | Git 基线 | 仓库已初始化，规格包基线 commit 为 `38a18f7` |
| READY | 自主控制面 | AUTOPILOT、PROGRESS、预检和规格验证脚本已定义 |
| READY | UI handoff | `docs/design_handoff_dcim_monitoring/` 四个有效原型文件已登记并锁定 hash；一期映射见 `docs/UI_BASELINE.md` |
| READY | UI 范围 | mobile + bigscreen 已进入一期并纳入任务与 A14；规则写入 / 控制量写入仍禁止，所有一期页面必须保真 |
| DYNAMIC | 本机资源 | `scripts/preflight.py` 实时检查 Docker、端口、工具版本、工作树和可用磁盘；任一失败均回到 BLOCKED |

## 判定规则

唯一机器判定命令：

```bash
python3 scripts/preflight.py
```

- 退出码 0：输出 `READY`，可按 AUTOPILOT 启动完整开发目标。
- 退出码 2：输出 `BLOCKED`，先处理列出的阻塞。
- 退出码 1：预检自身错误，按阻塞处理并修复脚本。

每次启动仍必须满足：

- 工作树干净；
- Python ≥3.12、宿主 Node ≥20、Git、Docker Compose 可用且 Docker daemon 在线；实际前端运行时仍由 `node:20-alpine` 镜像钉死；
- 默认或 `.env` 覆盖后的宿主端口均未占用；
- 仓库所在磁盘可用空间 ≥25 GiB。

预检只读，不会停止进程、清理 Docker、创建 `.env` 或修改系统配置。
