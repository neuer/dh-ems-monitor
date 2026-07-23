# UI_BASELINE · 原型保真与一期范围映射

本文件把 `docs/design_handoff_dcim_monitoring/` 登记为 UI 唯一事实源，并定义 desktop、mobile、bigscreen 的一期保真边界与原型写功能冲突处理。

## 1. 权威顺序

- `PRD_SCOPE_WINS`：产品范围、一期只读边界、角色、审计、安全与平台 API 以 `docs/PRD.md`、`openapi.yaml`、`schema.sql` 为准。
- `UI_BEHAVIOR_SOURCE`：在 PRD 范围内，信息架构、布局、颜色、字号、间距、组件形态、表格排序分页、筛选、详情层级和图表交互，以本目录的原型和说明为准。
- `DESIGN_FIDELITY_LOCK`：原型经过确认，不允许自主重设计、换主题、简化数据密度、替换导航结构或删除已纳入一期的交互。确需偏离时必须停止并取得用户明确确认。

“尽可能保留”不允许突破一期铁律：不能因为原型展示了写操作，就实现 EMS 写接口；也不能把原型中的通用后端建议替换项目已确认的架构。

## 2. 原件与用途

原件只读保存，不直接编辑，不作为生产代码复制：

| 文件 | SHA-256 | 用途 |
|---|---|---|
| `README.md` | `fb580cd956a55895e2fa9f1c7ffb8fe86b77bc7744197b604f8bea9de061dd9d` | 9 个桌面视图、6 个移动视图、交互与 tokens 总说明 |
| `SPEC_DATA_AND_API.md` | `9d36a75cc25d1285581f5b75bfa0940055c581fca49f006b72d1be7897898b2a` | UI 数据形状、枚举、状态展示和原型集成背景 |
| `support.js` | `c60c49083997f51a592df118c0068475337afd20b8cfd8e1cd9d5eb0c7e254f6` | 仅用于运行原型；不得移植或重写到 Vue 应用 |
| `监控预警系统.dc.html` | `2006dd5ff95b0b77ca08a5a179caad9f5dac4be49d8fc537278c0723d1c7253e` | 主要高保真视觉与交互基准 |

`.DS_Store` 是 macOS 元数据，不属于设计输入且不入 Git。原型 README 提到的可选旧稿 `监控大屏总览方案.dc.html` 未随目录提供；主 HTML 已完整包含 bigscreen 视图，因此不构成一期实现输入缺口。

## 3. 一期实现映射

| 原型能力 | 一期处理 | 保真要求 |
|---|---|---|
| `overview` 监控总览 | 实现 | 246px 深色侧栏、60px 顶栏、KPI、子系统健康度、告警分布、最新告警和趋势卡按原型落地 |
| `alarm` 告警中心 | 实现 | 级别 / 状态筛选、排序、10 条分页、详情和生命周期视觉保留；动作语义改接平台本地确认、关闭、静默，绝不写 EMS |
| `topo` 空间设备拓扑 | 实现 | 树、房间摘要、设备卡和热力图布局保留；数据来自平台 API |
| `realtime` 实时数据 | 只读实现 | 设备选择、测点表、详情与曲线保留；控制量只展示 `access`，不显示可执行写入按钮，不调用 `/north/setting` |
| `trend` 历史趋势 | 实现 | 时间范围、多测点选择、统计摘要和图表交互保留；数据来自 `/api/v1/points/{id}/values` |
| `history` 历史告警 | 实现 | 多条件筛选、排序和分页保留；导出接平台后台任务 |
| `system` 系统与连接 | 实现 | 连接卡、任务 / 调用状态和错误信息的视觉语言保留；token、密码和 secret 永远脱敏，不展示原型明文 |
| `rules` 告警规则配置 | 一期不实现写页面 | 设计原件完整保留供二期使用；一期仅在测点详情只读展示 EMS `event_rules`，不得调用 `/north/set_event_rules` |
| `bigscreen` 监控大屏 | 一期实现 | 固定 1920×1080 深色画布，按 `min(vw/1920, vh/1080)` 等比缩放且不重排；房间热力图、子系统状态、实时告警流和事件 ticker 按原型保留；全程只读 |
| `mobile` 六个移动视图 | 一期实现 | 总览 / 告警 / 实时 / 更多 / 趋势 / 历史完整交付；四 tab、全屏详情 sheet、下拉刷新、边缘返回、告警搜索、趋势触摸游标和 safe-area 按原型实现 |

原型未覆盖但 PRD 要求的静默规则、通知配置 / 流水、Webhook、统计、导出下载、审计页面，必须复用同一桌面 shell、tokens、卡片、筛选、表格、弹层与信息密度；不得另起一套视觉语言。

## 4. 后端契约冲突处理

- 原型 `SPEC_DATA_AND_API.md` 中 `/north/*` 是其通用网关背景，不是浏览器直连契约。本项目浏览器只调用 `openapi.yaml` 的 `/api/v1/*`，实时数据经 `/api/v1/ws` 首帧 JWT 鉴权后接收。
- `/north/online_data_push` 与 `/north/online_alarm_push` 只由 collector 接收；前端不直连 EMS。
- 原型出现的 `/north/set_event_rules`、`/north/setting`、AO 控制写入和 EMS 规则保存全部属于二期，Phase 1 不实现、不调用。
- 原型的 `new / ing / acc / cfm / rec` 用于视觉状态表达；实际数据必须映射 PRD 的恢复维度、平台确认维度、EMS 参考字段和人工关闭，不得反向修改数据库状态模型去迎合 mock 字段。
- 告警受理 / 确认 / 恢复 / 屏蔽按钮的样式和生命周期展示可复用，但一期动作必须映射已有平台 API 权限与审计语义；没有契约的动作不得伪造成功。
- mobile 告警页与 desktop 共用平台本地确认 / 关闭 / 静默 API；只读角色不显示动作入口。mobile 实时页不渲染原型中的控制写入表单，bigscreen 不提供任何处置动作。

## 5. 前端验收

- 目标栈仍为 Vue 3 + Vite + Pinia + Vue Router + ECharts，不移植 `support.js`，不引入重型 UI 库。
- 字体、颜色、圆角、阴影、动画、246px / 60px shell、表格密度和图表样式从主 HTML 精确提取为 tokens 与基础组件。
- desktop 每个一期页面在 1440×900 及最低 1366×768 做浏览器截图对照；监控总览、告警中心、拓扑、实时、趋势、历史和系统页分别留存验收证据。
- mobile 在 393×852 与 430×932 两个视口逐屏对照总览、告警、实时、更多、趋势和历史；`<640px` 进入移动 shell，达到或超过 640px 不误入移动布局。
- mobile 交互回归覆盖四个底部 tab、全屏详情 sheet、pull-to-refresh（56px 阈值、0.5 阻尼、88px 上限）、edge swipe-back（46px 内起始、92px 关闭）、告警搜索清空 / 翻页复位、趋势 touch-cursor、safe-area 与 ≥44px 点击区。
- bigscreen 在 1920×1080 做像素对照，并在较小等比例视口验证 `min(vw/1920, vh/1080)` 缩放、无重排 / 裁切；实时告警、ticker、断流和数据陈旧状态必须可见。
- 通用交互回归覆盖筛选计数、排序方向、10 条分页、详情开关、曲线 resize、WebSocket 增量、角色权限；desktop、mobile、bigscreen 全部断言不存在 EMS 写请求。
- 原型原件 hash 变化、设计基线缺失或出现未经授权的视觉偏离，均阻断任务完成声明。
