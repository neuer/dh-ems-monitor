#!/bin/sh
set -eu

# 复制协议只在 Compose internal core 网络可达，仍强制 SCRAM 口令认证。
# 该规则仅用于 pg_basebackup/WAL 基线，不改变业务数据库连接授权。
{
  printf '\n# DCM backup service (internal network only)\n'
  printf 'host replication all 0.0.0.0/0 scram-sha-256\n'
  printf 'host replication all ::/0 scram-sha-256\n'
} >> "$PGDATA/pg_hba.conf"
