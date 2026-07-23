# AUTOPILOT · 目标模式无人值守执行协议

本文件只定义 Sprint 0–6 的开发执行闭环，不扩大产品范围。产品事实以 `docs/PRD.md` v1.5 为准，EMS 报文以仓内 V2.23 PDF 为准；任何冲突按 `AGENTS.md` 的优先级处理。

## 1. 启动门禁

在仓库根目录依次执行：

```bash
python3 scripts/preflight.py
python3 scripts/verify_spec.py
```

两条命令都返回 0、`git status --short` 为空，才允许启动“完成 Sprint 0–6 开发 DoD”的目标。预检返回 2 表示存在已知阻塞，禁止通过降低阈值、跳过文件或停止其他项目来伪造 READY。

UI 输入已登记为 `docs/design_handoff_dcim_monitoring/`。进入 T3-04 前必须完整阅读该目录与 `docs/UI_BASELINE.md`；原型文件只读，desktop、mobile、bigscreen 均以保真复刻为目标，不得自行改版。

## 2. 固定执行顺序

1. 读取 `AGENTS.md`、PRD、DEV-SPEC、TASKS、READINESS、PROGRESS 和当前任务涉及的契约；前端任务还必须完整读取 `docs/UI_BASELINE.md` 与 `docs/design_handoff_dcim_monitoring/`。
2. 只选择 TASKS 中第一个未完成任务；在 `docs/PROGRESS.md` 记录任务、开始时间和基线提交。
3. 先写能证明缺口的失败测试并运行，保存 RED 证据。
4. 实现最小闭环；一期任何代码都不得实现或调用 `set_event_rules`、`/north/setting`。
5. 运行该任务的 pytest、ruff、相关前端测试 / build、契约检查；修复到全绿。
6. 更新 TASKS 勾选与 PROGRESS 证据，执行 `git diff --check`，确认没有明文凭据和无关改动。
7. 一个任务一个 commit，格式遵循 TASKS；提交后确认工作树干净，再进入下一项。
8. 每个 Sprint 末运行 `make ci`，未全绿不得进入下一 Sprint。

不得并行执行有依赖关系的 TASKS 项，不得跨过失败测试继续堆叠实现。PRD 未覆盖的小决策按最简单方案处理，并在 `docs/DECISIONS.md` 追加记录后继续。

## 3. 断点恢复

进程中断或上下文压缩后，不从记忆猜测进度。依次检查：

```bash
git status --short
git log -5 --oneline
python3 scripts/verify_spec.py
```

然后读取 `docs/PROGRESS.md` 中唯一的 `IN_PROGRESS` 任务和其验证命令。若工作树有未解释的用户改动，保留改动并停止；若改动属于当前任务，先重跑最近的失败测试再继续。禁止用 reset、checkout 或删除文件来“恢复干净状态”。

## 4. 自动恢复与重试边界

- 短暂命令失败可在确认根因后重试，最多 3 次；相同错误连续 3 次必须记录为 BLOCKED 并停止。
- 端口占用只允许修改本仓库 `.env` 的宿主端口映射，不得停止、重配或删除其他项目的进程、容器、镜像、卷。
- 依赖下载失败可重试；不得解除锁文件、切换技术栈或使用未审查的镜像标签绕过。
- 测试失败按根因修复；不得删测试、放宽断言或把失败场景标记为跳过来达成 DoD。
- 数据库结构只从 `schema.sql` 初始化，后续变更写增量 migration；不得用 ORM `create_all` 代替。

## 5. 必须停止并交还人工的条件

- `scripts/preflight.py` 任一 BLOCKED 项，或磁盘可用空间低于门槛。
- UI handoff 文件缺失、hash 变化，或实现需要偏离已确认的视觉 / 交互基线。
- 需要真实 EMS 账号、防火墙、北向独占会话、真实通知外发、生产密钥或内部 CA 签发。
- 需要写 EMS、删除外部资源、改动其他仓库 / worktree，或发现与 PRD 冲突且无法用最简单方案消解。
- 发现疑似密钥、个人信息、未知用户改动，或测试结果与 PROGRESS 记录不一致。
- A13-soak、R-01、R-02：这些是人工 / 时间门禁，不属于目标模式完成条件。

停止时必须输出：最后完成任务与 commit、当前失败证据、已尝试恢复、剩余人工动作；不得声称 Sprint 或项目完成。

## 6. 完成声明

目标模式只可在下列证据同时存在时声明“开发完成”：

- Sprint 0–6 TASKS 全部勾选，每项有独立 commit；
- `make ci`、A1–A8 / A10–A12、desktop / mobile / bigscreen 的 A14、A13-smoke 全绿；
- dev / prod Compose 静态配置通过，prod 不含 mock，临时测试证书的 HTTPS 验证通过；
- `docs/PROGRESS.md` 无 `IN_PROGRESS`，工作树干净。

A9、A13-soak、真实 EMS 联调、真实内网 CA 与通知灰度只能报告为发布门禁状态，不能混入开发完成结论。
