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
`/etc/dcm/dcm.prod.env`，权限设为 `0600`。分别生成数据库、Redis、
JWT 与 AD 服务账号凭据；URL 中的密码必须百分号编码后再写入
`DATABASE_URL` / `REDIS_URL`。Fernet 密钥使用：

```sh
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

禁止复用 `.env.example` 中的开发凭据。EMS 连接参数不放环境变量，
部署完成后由系统设置页写入 `app_settings`，密文落库。

### 3. 内部 CA 与 HTTPS

由企业内部 CA 为生产域名签发服务器证书，SAN 必须包含实际访问域名。
将证书链与私钥放在宿主机受控目录，私钥权限 `0600`，并把绝对路径写入
`TLS_CERT_PATH`、`TLS_KEY_PATH`。仓库与镜像均不包含生产私钥。

占位 CA 只用于 `make prod-verify` 的静态编排验收；脚本生成一次性根 CA
和证书，完成后销毁对应 Compose 卷。正式上线必须由客户端信任企业根
CA，并用浏览器和 `curl --cacert` 复验。Nginx 只接受 TLS 1.2/1.3，
CSP 将字体限制为 `font-src 'self'`。

### 4. 首次启动与升级

```sh
docker compose --env-file /etc/dcm/dcm.prod.env \
  -f deploy/docker-compose.prod.yml config --quiet
docker compose --env-file /etc/dcm/dcm.prod.env \
  -f deploy/docker-compose.prod.yml up -d --build
```

首次空库由 `schema.sql` 初始化，绝不使用 ORM `create_all`。已有库升级时，
先备份，再按文件名顺序执行尚未应用的 `deploy/migrations/*.sql`，并记录
变更编号。启动后检查：

```sh
curl --cacert /etc/dcm/tls/internal-ca.crt https://dcm.example/healthz
docker compose --env-file /etc/dcm/dcm.prod.env \
  -f deploy/docker-compose.prod.yml ps
```

健康响应必须是 HTTP 200 且包含 `{"status":"ok"}`。随后配置 EMS 只读
连接、推送目标和应用层来源 IP 白名单，验证登录、订阅、心跳和推送 ACK。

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

每天检查最新基线目录、`backup_manifest.sha256`、WAL 持续增长和备份服务
日志。`backup-data` 必须再复制到独立介质或远端备份库；单个 Docker 卷
不是灾备。

## 恢复

恢复必须在隔离主机演练，目标 PostgreSQL 主版本保持 16：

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
- **磁盘空间不足**：优先检查时序保留策略、导出文件、基线和 WAL；
  不得直接删除 PGDATA 或当前恢复链所需 WAL。

## 人工发布门禁

以下项目不属于无人值守开发完成证明，全部通过后才能正式上线：

- A9：现场断网期间 10 分钟以上、恢复后的完整补数验收；
- A13-soak：500 台设备、10000 测点连续运行至少 24 小时；
- 企业真实内部 CA 证书、终端信任链和正式域名验收；
- 真实共济 EMS 的 M0 差异核实、双向网络/防火墙与 A1/A5/A6/A9 真机复跑；
- 上线首周通知矩阵与 1–2 周并行观察。

任何人工门禁未通过时，只能报告开发与占位环境验收结果，不得标记为正式
生产可发布。
