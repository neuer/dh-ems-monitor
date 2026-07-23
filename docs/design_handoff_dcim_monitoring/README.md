# Handoff: 数据中心监控预警系统 (DCIM Monitoring & Alarm System)

> **Audience: an AI coding agent.** This document is self-sufficient. Read it top to bottom before writing code. Pair it with `SPEC_DATA_AND_API.md` (data schemas, enums, state machines, backend contract) and the bundled source file.

---

## 0. Agent brief (read first)

**What you are receiving:** a single-file HTML *design prototype* (`监控预警系统.dc.html`) that fully demonstrates the intended look, layout, data structures, and interactions of a DCIM (Data Center Infrastructure Management) monitoring & alarm product. It runs on a small in-house component runtime (`support.js`) and uses **mock data generated in-memory**.

**Your task:** recreate this design in the **target codebase's real environment** (React / Vue / SwiftUI / native — whatever exists), using that codebase's established component library, styling system, routing, and data layer. If no environment exists yet, pick the most appropriate stack for a real-time dashboard (recommendation: React + TypeScript + a charting lib + WebSocket/SSE for live push).

**Do NOT:**
- Ship the HTML/`support.js` as-is. They are a reference, not production code.
- Reimplement `support.js`. It is a bespoke template runtime; ignore its mechanics and read only *what the UI does*.
- Copy the mock data generators. Replace them with the real API (see `SPEC_DATA_AND_API.md`).

**Do:**
- Match the visual design **pixel-closely** (this is a hi-fi prototype — see §2).
- Preserve the **data model, enums, and alarm lifecycle state machine exactly** (§ in SPEC) — they mirror a real northbound gateway API.
- Preserve the interaction contracts described in §5–§6 (sorting, pagination, filters, mobile gestures).

**Definition of done (acceptance criteria):**
1. All 9 desktop views + 6 mobile screens render with the documented layout and tokens.
2. Alarm lifecycle actions (受理 / 确认 / 误报 / 恢复) drive the exact state transitions in SPEC §3.
3. Tables (alarm / history / rules) support column-sort + pagination (page size 10).
4. Mobile: bottom-tab nav, full-screen detail sheets, pull-to-refresh, edge swipe-back, alarm search, trend touch-cursor.
5. Live values update on a 1s tick; alarm/data arrive via push subscription (mock → real).
6. No hard-coded secrets; API base URL, token, and polling/subscription config are injectable.

---

## 1. Overview

A hybrid DCIM UI in two halves:

- **Dark "command" surface** — a fixed 1920×1080 big-screen overview (`bigscreen`): room heat-map, live alarm stream, scrolling event ticker. Meant for a NOC wall display.
- **Light "operations" surface** — the day-to-day management app: overview dashboard, alarm center, space/device topology, realtime point inspection, trend analysis, alarm history, event-rule config, and a system/connection page.

It also has a **mobile app** layer (the focus of recent work) covering the on-call subset: overview, alarm center, realtime, plus trend & history under a "更多" (More) tab.

Nine functional subsystems are modeled: 供配电 (power), 制冷暖通 (HVAC), 环境动力 (environment), 消防 (fire), 安防 (security), and supporting infra.

## 2. Fidelity

**High-fidelity (hi-fi).** Final colors, typography, spacing, and interactions are all specified. Recreate the UI pixel-closely using the target codebase's libraries. Where this doc gives a hex or px value, treat it as authoritative. The one thing that is *not* final is the data itself (mocked).

## 3. Architecture of the prototype (for reference only)

- **`监控预警系统.dc.html`** — the entire app. A "Design Component": markup template + a `class Component extends DCLogic` logic class + a `data-props` JSON block. All styling is **inline** (no stylesheets except font `@font-face`/`@keyframes` and scrollbar resets in a small `<helmet><style>`).
- **`support.js`** — the runtime that renders the template and binds the logic. **Not part of the deliverable.**
- **State** lives in the logic class `this.state`; the view is chosen by a single `view` string; `renderVals()` computes every value the template binds to. Treat `renderVals()` as the spec for "what data each screen needs."
- **Tweakable props** (host-injected): `预览` (preview mode: `手机端` framed phone / `手机全屏` full-bleed phone / `自适应` responsive / `桌面端` desktop), `defaultLanding` (监控总览 / 监控大屏 / 告警中心), `liveData` (boolean — freezes the 1s tick when false). In a real app these become: a responsive breakpoint system, a default route, and a "live/paused" toggle.

## 4. Screens / Views

Router key → screen. Desktop shows the full set; mobile exposes the subset noted.

| key | 名称 | Purpose | Mobile? |
|---|---|---|---|
| `overview` | 监控总览 | At-a-glance health: KPI row, subsystem health rings/bars, recent alarms, mini-trends | ✅ tab 总览 |
| `bigscreen` | 监控大屏 | NOC wall board (fixed 1920×1080, scaled to fit): room heat-map, live alarm list, event ticker | Desktop only (listed under 更多) |
| `alarm` | 告警中心 | Triage table: status + level filters, sortable/paginated list, detail with lifecycle + actions | ✅ tab 告警 |
| `topo` | 空间与设备拓扑 | Tree (园区→楼宇→楼层→机房) + selected-room devices + room heat-map | Desktop only |
| `realtime` | 实时数据·测点 | Device picker → live point list → point detail (sparkline + control write) | ✅ tab 实时 |
| `trend` | 历史趋势分析 | Range seg + point multi-select → per-point trend cards | ✅ under 更多 |
| `history` | 历史告警查询 | Level/type/recover/accept filters → sortable/paginated history table | ✅ under 更多 |
| `rules` | 告警规则配置 | Rule table + add/edit modal (threshold + restore + level + type + suppress) | Desktop only |
| `system` | 系统与连接 | Connection status, token/IP/port/version, heartbeat, request log, error-code reference | Desktop only |

Detailed layout per screen: see the corresponding block in `renderVals()` (objects `ov`, `ac`, `tp`, `rt`, `tr`, `hi`, `ru`, `sy`) and the template `<sc-if>` for that view. Each object name maps 1:1 to its screen.

### Responsive rules
- **Big screen** (`bigscreen`): design canvas is exactly **1920×1080**, uniformly scaled by `min(vw/1920, vh/1080)` — never reflowed.
- **Desktop panels**: min-widths 900–920px; below that, cards stack / scroll horizontally rather than compress.
- **Mobile**: shown when preview = phone modes, or `自适应` and viewport `< 640px`.

## 5. Mobile shell & interactions (recent work — implement precisely)

- **Chrome:** dark app bar (`#0d1526`) with title + EN subtitle + alarm bell (badge = active alarm count). Bottom tab bar (white) with 4 tabs: 总览 / 告警 / 实时 / 更多.
- **Fullscreen mode** (`手机全屏`): edge-to-edge, integrated dark status bar (clock + signal/wifi/battery, white icons) merged with the app bar, `env(safe-area-inset-*)` insets, and a bottom home-indicator pill. Framed mode (`手机端`) draws a phone bezel instead.
- **Detail sheets** (alarm detail, point detail): full-screen overlays (`position:absolute; inset:0; z-index:40`) that slide in from the right (`dvslide` 0.22s). Back via header `‹` **or edge swipe-back**.
- **Pull-to-refresh:** on any list scroller at `scrollTop<=0`, pulling down shows a pill (下拉刷新 → 释放刷新 → 正在刷新…). Threshold **56px**; travel damped ×0.5, capped 88px; release ≥56 triggers refresh (~850ms), then a "已更新" toast. Refresh re-fetches live values.
- **Swipe-back:** touch starting within **46px of the sheet's left edge**, dragged right; sheet follows the finger (`translateX`); release past **92px** closes it, else springs back. A drag starting mid-screen must NOT close (verified).
- **Trend touch-cursor:** touch/drag along a trend chart shows a dashed vertical crosshair + a white dot on the series + a value/time tooltip (e.g. `45.26 % · -14h`). Chart SVG uses `touch-action:pan-y` so vertical scroll still works. Each card also shows a 5-tick time axis (`-24h … 现在`, scaling with the selected range).
- **Alarm search:** text box above the filter chips; live-filters by content / device / path / type / source; page resets to 1 on query change; clear (×) button.
- **Tap targets:** all filter chips / pagination / icon buttons are ≥ **44px** min-height (reset button 40px).
- **"更多" tab:** lists mobile-available screens (总览/告警/实时/趋势/历史) and desktop-only ones (大屏/拓扑/规则/系统) tagged "桌面端"; tapping a desktop-only item shows a toast advising desktop use.

## 6. Table interactions (desktop + mobile)

- **Sort:** click a column header to sort; toggles asc/desc; first click on `level` sorts ascending (1=紧急 first), first click on `time` sorts descending (newest first). Sorting resets page to 1.
- **Pagination:** page size **10** for alarm, history, and rules. Prev/next + numbered pages; disabled styling at ends.
- **Alarm filters:** status (all/new/ing/acc/cfm/rec) + level (all/1–5), each showing live counts.
- **History filters:** multi-select level, multi-select type, recover (all/0/1), accept (all/0/1/2), plus reset.

## 7. Design tokens

**Fonts** (load equivalents in the target app):
- Display / large numbers: **`Barlow Semi Condensed`** (700).
- Mono (IDs, timestamps, codes, metrics): **`JetBrains Mono`**.
- Body: system sans (fallback stack).

**Core palette:**
| token | hex | use |
|---|---|---|
| ink / command bg | `#0d1526` | dark surfaces, app bar, active chips |
| deep panel | `#17263f` / `#243449`→`#0b0f16` | gradients on dark |
| teal primary | `#0f9d8f` | primary actions, active nav, success-ish |
| teal bright | `#28e0c8` / `#7defe0` | logo gradient, on-dark accent text |
| blue | `#2f8fed` | 受理 action, DI/info tags |
| panel | `#ffffff` | light cards |
| app bg | `#eef1f5` / `#f7f8fa` | light page background, inputs |
| border | `#e4e8ee` / `#eceff3` | card & divider borders |
| text | `#16202e` | primary text |
| muted | `#64708a` / `#9aa4b2` / `#b4bcc7` | secondary/tertiary text |
| success | `#37c98f` | healthy status dot |
| warn | `#e5701a` / `#e69a00` | warning values |

**Severity / status / type colors:** see `SPEC_DATA_AND_API.md` §Enums (authoritative hex per level & status).

**Radius:** cards 12–18px; chips/pills 8px (segmented) or 20px (rounded); inputs 9–12px; big cards 18px; sheets none (full-bleed).
**Shadow:** cards `0 1px 3px rgba(20,32,50,.04)`; floating/pill `0 4px 14px rgba(20,32,50,.12)`; sheet drag `-14px 0 34px rgba(0,0,0,.22)`; bezel `0 26px 60px rgba(0,0,0,.55)`.
**Keyframes:** `dvfade` (enter fade+rise), `dvslide` (sheet slide-in), `dvblink`, `dvticker` (event ticker), `dvhot` (pulsing alarm), `ptrspin` (refresh spinner).
**Motion:** hover/nav transitions ~.1–.2s; sheet .22–.24s; PTR .25s.

## 8. Assets

No external images. All iconography is inline SVG (bell, search, chevrons, status-bar glyphs, sparklines). Charts are hand-built SVG paths from numeric series. In the target app, substitute the codebase's icon set and charting library; keep stroke weights and the flat, data-dense style.

## 9. Files in this bundle

- `监控预警系统.dc.html` — the full prototype (all screens + logic). Primary reference.
- `support.js` — prototype runtime. **Reference only; do not port.**
- `SPEC_DATA_AND_API.md` — data schemas, enums, alarm lifecycle state machine, and the backend/API contract (endpoints, error codes, resource-id format). **This is where you get the real integration surface.**
- `监控大屏总览方案.dc.html` — an earlier big-screen layout exploration (optional context).

## 10. Suggested implementation order

1. Data layer + types from `SPEC_DATA_AND_API.md` (enums, schemas, API client, live subscription).
2. Shared primitives: severity/status badge, KPI card, sortable table, pagination, filter chip, sparkline/trend chart, tree.
3. Desktop views in the §4 order.
4. Alarm lifecycle actions + detail.
5. Rule editor modal.
6. Mobile shell (tabs, sheets) + the §5 gestures.
7. Big-screen board (scaled canvas) last.
