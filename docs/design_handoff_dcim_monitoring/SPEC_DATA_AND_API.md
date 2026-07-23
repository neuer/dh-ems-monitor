# DCIM — Data Model, Enums, State Machine & API Contract

Authoritative integration spec for the AI agent. All enum keys/hex are taken verbatim from the prototype and mirror a real northbound gateway. Preserve keys exactly; they are wire values, not display strings.

---

## Enums

### Alarm level (`lv` / rule `level`) — 1 highest
| key | name | hex | bg (12–15% tint) |
|---|---|---|---|
| `1` | 紧急 | `#e5322f` | `rgba(229,50,47,.12)` |
| `2` | 严重 | `#f5701a` | `rgba(245,112,26,.12)` |
| `3` | 重要 | `#e69a00` | `rgba(230,154,0,.14)` |
| `4` | 次要 | `#b79300` | `rgba(183,147,0,.15)` |
| `5` | 提示 | `#2f8fed` | `rgba(47,143,237,.12)` |

Default sort: `level` ascending (1 first).

### Alarm status (`st`)
| key | name | hex | bg |
|---|---|---|---|
| `new` | 未受理 | `#e5322f` | `rgba(229,50,47,.12)` |
| `ing` | 处理中 | `#e69a00` | `rgba(230,154,0,.14)` |
| `acc` | 已受理 | `#2f8fed` | `rgba(47,143,237,.12)` |
| `cfm` | 已确认 | `#0f9d8f` | `rgba(15,157,143,.12)` |
| `rec` | 已恢复 | `#8a94a3` | `rgba(138,148,163,.14)` |

"Active alarm count" (badges, KPI) = alarms where `st !== 'rec'`.

### Alarm type / event type (`et` / rule `alarm_type`)
| key | name |
|---|---|
| `0` | 通信中断 |
| `2` | 过高报警 |
| `3` | 不正常值 |
| `4` | 过低报警 |
| `5` | 错误数据 |
| `7` | 事件 |
| `21` | 故障 |
| `30` | 停止采集 |

### Spot / point type (`sp`)
| key | name | note |
|---|---|---|
| `1` | 模拟量 AI | analog, numeric value + unit; renders sparkline |
| `2` | 状态量 DI | discrete; value decoded via `map` (see below) |
| `3` | 控制量 AO | writable setpoint (`ac: 'rw'`); shows control-write UI |

### Rule comparison operators
`>`  `<`  `=`  `<>`  `<=`  `>=`

---

## Schemas

### Alarm
```
{
  guid: string,          // unique id, e.g. "26014ead-100"
  lv: '1'..'5',          // level key
  et: string,            // event/alarm type key
  dev: string,           // device display name, e.g. "2#冷水机组"
  rid: string,           // resource id (point), e.g. "0_311_1_4_0" (see Resource ID)
  loc: string,           // path, e.g. "project_root/cs/chill/0_311"
  source: string,        // human path, e.g. "制冷站/冷水机组2#"
  snap: string,          // trigger value snapshot incl. unit, e.g. "2.41 MPa" or "—"
  t: string,             // time "HH:MM:SS" (real API: full timestamp)
  content: string,       // headline, e.g. "冷凝压力过高"
  suggest: string,       // remediation hint
  st: 'new'|'ing'|'acc'|'cfm'|'rec',
  masked: boolean,       // suppressed flag
  // lifecycle fields, filled as it progresses:
  accept_by, accept_time, accept_des,
  confirm_by, confirm_time, confirm_type (1=real,3=false), confirm_des,
  recover_by, recover_time, recover_des, is_recover (0|1)
}
```

### History record
```
{
  guid, lv, et, dev, src, snap, content,
  time: "YYYY-MM-DD HH:MM:SS",
  recover: 0|1,          // recovered?
  accept: 0|1|2,         // 0 未处理 / 1 处理中 / 2 已处理
  masked: 0|1
}
```

### Event rule
```
{
  id: string,            // e.g. "159825166542495"
  rid: string,           // resource id the rule binds to
  point: string,         // point display name
  dev: string,
  event_generator: string, // e.g. "DefEventGenerator"
  operator: op, operand: string,               // trigger condition
  restore_operator: op, restore_operand: string, // restore/clear condition
  alarm_type: et key,
  level: lv key,
  twinkle_time: string,  // flap-suppression seconds
  continuous_time: string, // must-hold seconds before firing
  content: string, suggest: string,
  disabled: 'true'|'false'  // 'true' = suppressed
}
```

### Device & point
```
Device {
  id, name, type,        // e.g. "UPS设备","精密空调","冷水机组"
  sys,                   // subsystem: 供配电/制冷暖通/环境动力/安防...
  room,                  // room id (topology leaf)
  status: 0|1,           // 1 = 通信正常, 0 = 中断
  points: Point[]
}
Point {
  id,                    // = resource id (rid)
  name, sp (1|2|3), u (unit), ac ('r'|'rw'),
  // analog(sp1/3): base, amp  (real API: live value)
  // discrete(sp2): map "0=正常;1=旁路供电", val, bad(boolean)
}
```

### Topology tree
`园区 → 楼宇 → 楼层 → 机房/区域`. Node `{ id, name, type ('园区'|'楼宇'|'楼层'|'机房'|'区域'), children? }`. Room (`机房`) is the selectable leaf that lists devices and (optionally) a heat-map.

### Subsystem health (overview)
```
{ name, en, abbr, health: 0..100, dev: count, onl: online count, alarm: active count }
health color: >=95 #37c98f, >=85 #e69a00, else #e5322f
```

---

## Alarm lifecycle state machine

States: `new → acc → cfm → rec` (with `ing` as an in-progress variant of pre-acceptance).

```
             accept()                 confirm(type)                 recover()
  new ─────────────────▶ acc ───────────────────────▶ cfm ───────────────────▶ rec
  ing ────────┘           │  confirm(1)=真实告警        │
                          │  confirm(3)=误告警(false)    │
  (recover() is allowed from any state except rec)
```

Progress index used by the lifecycle stepper UI: `{ new:0, ing:0, acc:1, cfm:2, rec:3 }`.

**Action availability:**
- `受理 accept()` — enabled when `st ∈ {new, ing}`. Sets `st='acc'`, stamps `accept_by/time/des`.
- `确认真实 confirm(1)` / `误告警 confirm(3)` — enabled when `st==='acc'`. Sets `st='cfm'`, stamps `confirm_*` (`confirm_type` 1 or 3).
- `标记已恢复 recover()` — enabled when `st!=='rec'`. Sets `st='rec'`, `is_recover=1`, stamps `recover_*`.
- `屏蔽 toggleMask()` — toggles `masked`.

Map these to real API mutations (see below); keep the guards identical.

---

## Resource ID format

Dot/underscore path identifying a point, e.g. `0_311_1_4_0`, `0_227_2_1_0`, `33_0_20`. Interpreted as `channel_device_group_index_sub` (device-side numbering). Treat as an opaque stable key for subscribe/read/write and rule binding. `loc` (`project_root/...`) is the hierarchical path; `source` is the human-readable path.

---

## Backend / API contract (northbound gateway)

The prototype's `system` page + request log imply this gateway. Base path `/north`. All calls are `POST`; responses carry a `code` (see error codes). Auth is token-based; connection is long-lived with a heartbeat and push subscriptions.

| endpoint | purpose |
|---|---|
| `/north/login` | auth → returns TOKEN (prototype shows `admin`, token string, ip `192.168.1.2`, port `3000`, version `20170714124155`) |
| `/north/heart` | heartbeat; expected cadence ~12s; missing → error `106 heart timeout` |
| `/north/get_spot_list` | fetch device/point (spot) catalog → build device tree & point lists |
| `/north/online_data_subscribe` | subscribe to live analog/discrete values |
| `/north/online_data_push` | server→client live value push (drives realtime/overview/trend live values) |
| `/north/online_alarm_subscribe` | subscribe to alarm stream |
| `/north/online_alarm_push` | server→client alarm push (drives alarm center + big-screen stream) |
| `/north/offline_value` | historical values (drives trend/history) |
| `/north/set_event_rules` | create/update event rules (drives rule editor save) |

Implementation notes for the agent:
- Replace the 1s mock tick with the **push subscriptions** (`online_data_push`, `online_alarm_push`) over WebSocket/SSE; fall back to polling only if push is unavailable.
- The `liveData` prototype prop = a client-side "pause live updates" toggle; keep it.
- Lifecycle actions (accept/confirm/recover/mask) need real mutation endpoints — not present in the prototype log; confirm the exact routes with the backend team, but wire the UI guards per the state machine above.
- Rule save maps to `/north/set_event_rules` with the full rule schema.

### Error codes (`code`)
| code | slug | 说明 |
|---|---|---|
| 0 | ok | 访问成功 |
| 1 | abnormal parameter | 参数异常（JSON 无法解析 / 缺参数） |
| 2 | abnormal TOKEN | TOKEN 异常 |
| 3 | abnormal version | 版本号异常 |
| 4 | other error | 其它错误（含 error_msg） |
| 5 | unknown error | 未知错误 |
| 100 | user name or password is wrong | 用户名或密码错误 |
| 101 | resource_id does not exist | 请求的资源 ID 不存在 |
| 102 | time format is not correct | 时间格式不正确 |
| 104 | abnormal value | 值异常 |
| 105 | setting failure | 设置失败 |
| 106 | heart timeout | 心跳超时 |

Surface non-zero codes as user-facing errors; `106` should trigger a reconnect/heartbeat-recovery flow and a "连接中断" indicator on the system page.

---

## Value formatting rules
- Analog display precision by unit: `MPa`,`Hz` → 2 dp; `%RH`,`kW` → 0 dp; else 1 dp.
- Discrete display: decode `val` through `map` (`"0=正常;1=旁路供电"`), color `bad ? #e5322f : #0c9a6e`.
- Numbers/IDs/timestamps render in `JetBrains Mono`; large hero numbers in `Barlow Semi Condensed`.
- PUE, load %, temperatures etc. are KPI tiles on overview.

## Pagination & defaults
- Page size **10** (alarm, history, rules).
- Default landing: 监控总览 (configurable).
- Heartbeat display cadence 12s; big-screen canvas 1920×1080; mobile breakpoint 640px.
