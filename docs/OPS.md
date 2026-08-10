# 动环监控平台运维手册

本文只覆盖一期只读平台的生产运行。任何部署、排障或恢复操作都不得
调用 EMS `set_event_rules` 或 `/north/setting`。真实 EMS、真实内部 CA
和长时间容量验收仍由人工发布门禁控制。

## 生产部署

### 1. 宿主机与网络

- 使用 Linux x86_64/arm64 主机、Docker Engine 与 Compose v2；时间同步
  到企业 NTP，显示时区固定为 `Asia/Shanghai`。
- 只向用户网开放 `HTTPS_PORT`，只向 EMS 地址开放
  `COLLECTOR_RECV_PORT`。不得开放 PostgreSQL、Redis 或 API 容器端口。
- EMS 必须能访问采集接收端口；应用层来源 IP 白名单仍是强制校验，
  网络 ACL 只是纵深防御。
- `collector` 和 `worker` 均只能运行一个副本，禁止 `compose up --scale`。

### 2. 生产环境文件

复制 `.env.prod.example` 到仓库外的受控路径，例如
`/etc/dcm/dcm.prod.env`，权限设为 `0600`。该文件只保存非敏感参数和
敏感文件的绝对路径。分别创建数据库 owner、数据库 runtime、Redis、Fernet、JWT 与 AD 密钥
文件，目录权限 `0700`、文件权限 `0400` 或 `0600`；每个文件只含一个值
和可选的末尾换行。`database_url` / `redis_url` 文件中的密码必须百分号
编码。`postgres_password` 只供 TimescaleDB、迁移与备份使用；
`database_app_password` 使用 32–128 位字母数字，`database_url` 必须写
`dcm_app` 及同一 runtime 密码，API / collector / worker 禁止使用 owner
凭据。Fernet 密钥使用：

```sh
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

禁止复用 `.env.example` 中的开发凭据，也不要把敏感值直接写入生产
Compose 环境。EMS 连接参数和企微、SMTP、短信渠道配置不放环境变量，
部署完成后由系统设置页写入 `app_settings`；EMS 密码、企微 webhook、
SMTP 密码和短信密钥均只写不读并加密落库。

### 3. 内部 CA 与 HTTPS

由企业内部 CA 为生产域名签发服务器证书，SAN 必须包含实际访问域名。
将证书链与私钥放在宿主机受控目录，私钥权限 `0600`，并把绝对路径写入
`TLS_CERT_PATH`、`TLS_KEY_PATH`。仓库与镜像均不包含生产私钥。

另生成后端出站组合信任包，内容必须同时包含系统公有根 CA 和企业内部
根 CA，将其绝对路径写入 `OUTBOUND_CA_BUNDLE_PATH`。该组合包用于严格
校验 LDAPS、EMS HTTPS、企微和短信 HTTPS；只提供企业根会导致公网通知
证书校验失败，只提供系统公有根会导致企业内部服务校验失败。不得使用
跳过证书校验的临时参数。

占位 CA 只用于 `make prod-verify` 的编排验收；脚本生成一次性根 CA 和
证书，完成后销毁。正式上线必须由终端信任企业根 CA，并用浏览器和
`curl --cacert` 复验。Nginx 只接受 TLS 1.2/1.3，CSP 将字体限制为
`font-src 'self'`。

### 4. 首次启动与升级

```sh
docker compose --env-file /etc/dcm/dcm.prod.env \
  -f deploy/docker-compose.prod.yml config --quiet
docker compose --env-file /etc/dcm/dcm.prod.env \
  -f deploy/docker-compose.prod.yml up -d --build \
  timescaledb redis migrate api collector nginx backup
```

首次空库由 `schema.sql` 初始化，绝不使用 ORM `create_all`。`migrate`
一次性服务会在后端启动前按文件名顺序执行
`deploy/migrations/[0-9][0-9][0-9]_*.sql`，并将版本与 SHA-256 写入
`schema_migrations`。已记录脚本被改写时升级立即失败；禁止修改已发布
迁移，应新增下一个编号。迁移器会在同一事务内执行迁移正文与账本写入；
历史脚本若带顶层 `BEGIN` / `COMMIT`，执行副本会剥离该包装但 checksum
仍按只读原件计算。迁移完成后，`migrate` 服务创建或轮换 `dcm_app`
runtime 角色，只授予连接、schema usage、表 DML 和 sequence usage，
显式拒绝 schema CREATE、TRUNCATE、数据库 owner 与超级用户能力。升级前
先手动全备，再执行同一 `up` 命令。

启动后检查：

```sh
curl --cacert /etc/dcm/tls/internal-ca.crt https://dcm.example/healthz
docker compose --env-file /etc/dcm/dcm.prod.env \
  -f deploy/docker-compose.prod.yml ps
```

健康响应必须是 HTTP 200 且包含 `{"status":"ok"}`。随后配置 EMS 只读
连接、推送目标、应用层来源 IP 白名单及企微 / SMTP / 短信凭据，验证
登录、订阅、心跳和推送 ACK。通知渠道配置完整后再启动 worker：

```sh
docker compose --env-file /etc/dcm/dcm.prod.env \
  -f deploy/docker-compose.prod.yml up -d worker
```

生产 `NOTIFY_MODE=real` 会在配置缺失或密文不可解时令 worker fail-fast；
不得用 fake 模式绕过。确认 `api`、`collector`、`worker` 和 Nginx 均为
healthy，`migrate` 为 exited(0)，backup 日志存在最近一次成功校验。

### 5. 发布前自动门禁

```sh
make release-ci
```

该命令依次执行全量代码 / Mock / 浏览器 / A13-smoke 回归、生产 Compose
与本地隔离恢复演练，以及生产镜像可修复 HIGH / CRITICAL 漏洞门禁。
扫描日志仍完整列出供应商暂未提供修复的上游风险；发现已有修复版本却未
采用时立即失败。CI 工作流已提交
到 `.github/workflows/ci.yml`；仓库接入远端后必须把该工作流设为受保护
分支的必需检查。镜像基础层和 CI action 均固定到 digest / commit SHA。
任何一项失败都不得制作发布包。

## 备份

TimescaleDB 开启 `archive_mode=on`，完成的 WAL 写入 `backup-data` 卷的
`/backups/wal`。`backup` 服务启动后立即执行一次 `pg_basebackup`，
使用 `pg_verifybackup` 校验 `backup_manifest`，之后默认每 86400 秒执行。
完整基线默认保留 7 天，WAL 默认保留 14 天。

手动全备：

```sh
docker compose --env-file /etc/dcm/dcm.prod.env \
  -f deploy/docker-compose.prod.yml \
  run --rm --no-deps \
  --entrypoint /opt/dcm/backup/basebackup.sh backup
```

每天检查最新基线目录、`backup_manifest`、`pg_verifybackup`、WAL 持续增长和备份
服务日志。锁目录只在超过配置的陈旧阈值后自动接管，仍活跃的并发任务会
以退出码 75 拒绝。按用户决定，异地备份不属于本期要求；当前方案只提供
本地恢复链，不得把单个 Docker 卷称为异地灾备。

## 恢复

季度恢复演练首选：

```sh
mkdir -p /var/tmp/dcm-restore-source
docker cp dcm-prod-backup-1:/backups/. /var/tmp/dcm-restore-source
BACKUP_PATH=/var/tmp/dcm-restore-source make restore-drill
```

容器名应以实际 `docker compose ps` 结果为准。先把 `backup-data` 的只读
副本导出到独立临时目录，再显式传入该目录。
脚本只读挂载本地备份副本，在无网络临时容器和临时卷中校验
`pg_verifybackup`、回放 WAL，并检查表、迁移账本、最新测点和活动告警；
报告写入 `artifacts/restore-drills/`，目标 RTO 小于 2 小时。脚本不会修改
生产卷。人工冷备恢复仍必须在隔离主机进行，目标 PostgreSQL 主版本保持
16：

1. 停止 `api`、`collector`、`worker` 和 `backup`，保全现有数据卷。
2. 创建全新的空 PGDATA，复制选定且已通过 `pg_verifybackup` 的基线内容。
3. 将所需 WAL 放入只读恢复目录，设置所有者为 postgres（UID/GID 70）。
4. 在 `postgresql.auto.conf` 写入
   `restore_command = 'cp /restore/wal/%f %p'`；如需时间点恢复，再设置
   `recovery_target_time`（UTC）与 `recovery_target_action = 'promote'`。
5. 创建 `recovery.signal` 后只启动数据库，观察 WAL 连续回放直至提升。
6. 依次核对 schema/migration 版本、行数、最新测点时间、活动告警和审计
   日志，再启动 Redis 与三后端进程；最后重新登录/订阅 EMS 并触发补数。

不得把旧 Redis Stream 当作数据库恢复依据。恢复演练至少每季度进行一次，
并记录恢复点、RPO、RTO 与校验结果。

## 日志与留存

所有生产服务使用 Docker `local` 日志驱动，单文件上限 20 MiB、保留 30
个轮转文件，避免单容器日志耗尽磁盘。每天检查宿主磁盘使用率、最旧可查
日志时间和自监控告警；现场按实际日志速率配置独立日志采集 / 归档，保证
PRD 要求的 30 天可检索留存。轮转文件数不是“必然 30 天”，上线容量验收
必须以最旧时间戳实测，不得只看配置数字。

## 常见故障

- **HTTPS 或证书错误**：检查 SAN、证书链、客户端根 CA 信任、宿主机时间
  与证书权限；不得临时改回 HTTP。
- **字体回退或 CSP 报错**：确认页面无 Google Fonts 请求，响应头含
  `font-src 'self'`，静态字体返回 200；执行 `make prod-verify`。
- **数据库/Redis 不通**：确认 `core` 网络为 internal、URL 密码已编码、
  容器健康检查通过；不要为排障把 5432/6379 暴露到宿主机。
- **EMS 断线**：先查双向路由、白名单、账号互踢和 15 秒心跳；确认全局
  只有一个 collector。登录成功不等于推送链路成功。
- **ACK 超时或队列积压**：检查 collector/Redis/worker 状态、磁盘与
  Stream 长度。接收端必须先入队再 ACK，同步路径不得增加业务处理。
- **WAL 不增长或备份失败**：检查 `/backups` 所有权、卷空间、
  `archive_command`、`backup` 日志和 `pg_verifybackup` 结果；校验失败的
  基线不可用于恢复。
- **worker 重启循环**：生产渠道配置不完整或 `SECRET_KEY` 不匹配时会
  fail-fast；先在系统设置页补齐只写凭据，再重启 worker。不得把密钥写入
  日志或通过 API 读回验证。
- **审计来源 IP 异常**：仅 `API_TRUSTED_PROXIES` 中的固定 Nginx 地址可
  提供转发链；不要信任用户可直连的代理网段，也不要为了取
  `X-Forwarded-For` 放宽为整个 Docker 子网。
- **磁盘空间不足**：优先检查时序保留策略、导出文件、基线和 WAL；
  不得直接删除 PGDATA 或当前恢复链所需 WAL。

## 发布安全门禁（issue #70）

`make release-ci` = `ci` + `prod-verify` + `security-scan`（镜像 CVE）+
`supply-chain-scan`（本节）。工具一律按 digest 钉死，门禁改变什么必须是显式提交。

`make supply-chain-scan` 依次执行，任一失败即阻断发布：

1. **例外策略**（`scripts/check_security_exceptions.py`）——最先跑。
   `deploy/security-exceptions.yaml` 每条例外必须有 id / scope / owner（具体的人，
   不接受团队别名）/ reason / expires（≤90 天）。过期或缺字段直接失败，
   使临时豁免无法沉淀成永久豁免。
2. **秘密扫描**（Gitleaks，**全历史**）——后续提交删掉的凭据，在仓库公开后依然是
   泄露过的。误报走 `.gitleaks.toml` 按路径+规则窄放行；真实凭据下线走例外文件。
3. **Python 依赖**（Trivy 扫 `requirements.lock`，HIGH/CRITICAL 阻断）。
   Trivy 按 `requirements.txt` 文件名识别 pip 锁文件，脚本会先按该名暂存一份。
4. **npm 依赖**（`npm audit --omit=dev --audit-level=high`）。安装用的
   `npm ci --no-audit` 是为了可复现与速度，所以 advisory 检查必须是独立一步，
   否则它根本不会跑。
5. **IaC / Dockerfile 误配**（Trivy config，HIGH/CRITICAL 阻断）。
6. **SBOM**（CycloneDX）——随 release 归档，供应链事件时从制品回答，而不是重新构建。

报告（SARIF / JSON / SBOM）落在 `tmp/supply-chain/`，CI 以 artifact 保留 90 天，
失败时也上传——SARIF 正是用来定位的。`.github/dependabot.yml` 提供受控更新 PR，
让 advisory 以可评审的变更到达，而不是以一次红色发布门禁到达。

**未覆盖**：镜像 provenance / Cosign 签名。当前 CI 只在本地构建镜像、不推送到
registry，对一个不发布的镜像签名没有意义；确定 registry 后再补，属于发布拓扑决策。

## 单实例契约、leader 选举与接管（issue #68）

collector 与 worker 都是**单活**服务：collector 与 EMS 共用一个北向账号，
EMS 对同账号第二次登录会踢掉前一个会话，因此两个 collector 会无限互踢——
现象像 EMS 在抖，实际是部署错误。

- 两者各自持有 Redis 租约 `dcm:leader:{collector,worker}`（TTL 30s、每 10s 续租）。
  抢不到租约的实例**启动即失败**并退出，交给 Compose / systemd 重启，而不是带着
  半个会话继续跑。
- 租约附带单调递增的 `dcm:leader:{role}:generation`。关键 Redis 写入同时校验
  「令牌仍是我」和「代次仍是我的」：一个长 GC 暂停后恢复的旧 leader 两项都不成立，
  因此无法再造成外部副作用。EMS 会话哈希自身的 `generation`（DEC-066）是同一机制。
- 续租失败只重试；只有 key 真的不属于自己了才让位并退出。释放在关闭 Redis 之前
  执行，使备机不必等满 TTL。
- `GET /healthz` 返回 `role`：`leader` / `standby` / `lease-lost`。备机的 503 带
  `role=standby`，与「本该运行却挂了」可区分；探针不要只看状态码。

**双机接管（人工，RTO 目标 ≤2 分钟）**

1. 备机常驻但 collector / worker 处于停止状态（`docker compose stop collector worker`）。
2. 主机故障时，先确认主机 collector 确已停止或不可达——**不要在主机仍可能恢复时
   直接启动备机**：租约会挡住重复启动，但 EMS 侧会先经历一次互踢。
3. 在备机执行 `docker compose up -d collector worker`；租约在旧 TTL 到期后（≤30s）
   被接管，代次自动 +1。
4. 用 `curl -s localhost:28800/healthz | jq .role` 确认新主机为 `leader`。
5. 旧主机恢复后**先不要**直接启动；确认其为 standby 再纳入。

演练：每季度按上述步骤执行一次，记录实际 RTO 与补数窗口（断线期 10s 原始数据
不可恢复，仅 5min 粒度可补，见铁律 5）。

## 数据库连接预算与超时（issue #63）

每个服务进程持有自己的连接池，`max_overflow` 一律为 0——溢出连接是不入预算的连接，
而这份配置存在的意义就是让生产总数可计算。定义见 `backend/app/core/database.py`。

| profile | 使用者 | pool_size | pool_timeout | statement_timeout | lock_timeout | idle_in_txn |
|---|---|---|---|---|---|---|
| api | API 进程 | 10 | 5s | 10s | 3s | 15s |
| collector | collector 进程 | 5 | 2s | 5s | 2s | 10s |
| worker | worker 主链路 | 10 | 10s | 30s | 5s | 60s |
| batch | worker 内导出 / 回填 | 3 | 30s | 600s | 10s | 600s |

**生产总上界 = 10 + 5 + 10 + 3 = 28 连接**（各 1 副本），远低于 PostgreSQL 默认
`max_connections=100`，余量留给迁移、备份与运维 psql。扩副本前按此式重算：
`api×N + collector×1 + (worker + batch)×1`——collector 与 worker 是单实例契约。

- `statement_timeout` / `lock_timeout` / `idle_in_transaction_session_timeout` 以
  asyncpg `server_settings` 下发到每条连接，因此任何代码路径开出的 session 都继承，
  不依赖调用方自觉。`lock_timeout` 一律不大于 `statement_timeout`，否则锁等待会以
  更笼统的错误浮现、掩盖真正的争用。
- 导出与回填走独立 `batch` 池：它们需要 600s 级 statement 预算，正因如此才不能和
  告警实时路径共用一个池。
- 池耗尽表现为 `pool_timeout` 而非静默堆积；`/api/v1/system/health` 的
  `selfmon.db_pool` 返回 size / checked_out / checked_in / limit，`checked_out`
  持续贴近 `limit` 即为扩容或慢查询信号。池探测失败不会令健康页失败。
- 排查慢查询：先看是否被 `statement_timeout` 截断（错误分类而非 DSN 会进日志），
  再核对该 profile 的预算是否与该路径的真实工作量匹配；不要为了让某条查询通过而
  整体放宽 profile。

## 人工发布门禁

以下项目不属于无人值守开发完成证明，全部通过后才能正式上线：

- A9：停用 EMS 客户端日常使用一周，确认运维没有必须回 EMS 操作的场景；
- A13-soak：500 台设备、10000 测点连续运行至少 24 小时；
- 企业真实内部 CA 证书、终端信任链和正式域名验收；
- 真实共济 EMS 的 M0 差异核实、双向网络/防火墙与 A1/A5/A6/A9 真机复跑；
- 上线首周通知矩阵与 1–2 周并行观察。

任何人工门禁未通过时，只能报告开发与占位环境验收结果，不得标记为正式
生产可发布。
