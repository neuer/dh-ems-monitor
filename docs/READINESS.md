# READINESS · 目标模式开工门禁

## 当前判定

`NO-GO`

仓库侧协议与规格收口已具备自动验证入口，但当前还不能启动“无人值守完成 Sprint 0–6”的完整目标：

| 状态 | 检查项 | 说明 / 解除方式 |
|---|---|---|
| READY | PRD 基线 | v1.4 已确认，所有活跃契约统一引用 |
| READY | EMS 协议 | `共济基础设施监控数据接入标准V2.23.pdf` 已入仓，只读作为协议事实源 |
| READY | Git 基线 | 仓库已初始化，规格包基线 commit 为 `38a18f7` |
| READY | 自主控制面 | AUTOPILOT、PROGRESS、预检和规格验证脚本已定义 |
| BLOCKED | `BLOCKED_UI_PROTOTYPE` | `docs/ui-prototype.html` 尚未提供；补入后重跑预检，不允许目标模式自行臆造视觉 tokens |
| DYNAMIC | 本机资源 | `scripts/preflight.py` 实时检查 Docker、端口、工具版本、工作树和可用磁盘；任一失败均保持 NO-GO |

## 判定规则

唯一机器判定命令：

```bash
python3 scripts/preflight.py
```

- 退出码 0：输出 `READY`，可按 AUTOPILOT 启动完整开发目标。
- 退出码 2：输出 `BLOCKED`，先处理列出的阻塞。
- 退出码 1：预检自身错误，按阻塞处理并修复脚本。

UI 原型补入后还必须满足：

- 工作树干净；
- Python ≥3.12、宿主 Node ≥20、Git、Docker Compose 可用且 Docker daemon 在线；实际前端运行时仍由 `node:20-alpine` 镜像钉死；
- 默认或 `.env` 覆盖后的宿主端口均未占用；
- 仓库所在磁盘可用空间 ≥25 GiB。

预检只读，不会停止进程、清理 Docker、创建 `.env` 或修改系统配置。
