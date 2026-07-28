import { createRouter, createWebHistory } from "vue-router";

import { useAuthStore } from "../stores/auth.js";

const FoundationView = () => import("../views/FoundationView.vue");
const BigscreenView = () => import("../views/BigscreenView.vue");
const OverviewView = () => import("../views/OverviewView.vue");
const AssetView = () => import("../views/AssetView.vue");
const RealtimeView = () => import("../views/RealtimeView.vue");
const TrendView = () => import("../views/TrendView.vue");
const AlarmView = () => import("../views/AlarmView.vue");
const HistoryView = () => import("../views/HistoryView.vue");
const StatisticsView = () => import("../views/StatisticsView.vue");
const DownloadCenterView = () =>
  import("../views/DownloadCenterView.vue");
const SilenceView = () => import("../views/SilenceView.vue");
const NotificationConfigView = () =>
  import("../views/NotificationConfigView.vue");
const NotificationLogView = () =>
  import("../views/NotificationLogView.vue");
const WebhookView = () => import("../views/WebhookView.vue");
const SystemStatusView = () => import("../views/SystemStatusView.vue");
const SystemSettingsView = () =>
  import("../views/SystemSettingsView.vue");
const AuditLogView = () => import("../views/AuditLogView.vue");

const routes = [
  {
    path: "/",
    name: "overview",
    component: OverviewView,
    meta: { title: "监控总览", titleEn: "OVERVIEW", section: "monitor" },
  },
  {
    path: "/alarms",
    name: "alarms",
    component: AlarmView,
    meta: { title: "告警中心", titleEn: "ALARM CENTER", section: "monitor" },
  },
  {
    path: "/topology",
    name: "topology",
    component: AssetView,
    meta: { title: "空间与设备拓扑", titleEn: "TOPOLOGY", section: "resource" },
  },
  {
    path: "/realtime",
    name: "realtime",
    component: RealtimeView,
    meta: { title: "实时数据 · 测点", titleEn: "REALTIME", section: "resource" },
  },
  {
    path: "/trends",
    name: "trends",
    component: TrendView,
    meta: { title: "历史趋势分析", titleEn: "TREND", section: "analysis" },
  },
  {
    path: "/history",
    name: "history",
    component: HistoryView,
    meta: { title: "历史告警查询", titleEn: "HISTORY", section: "analysis" },
  },
  {
    path: "/statistics",
    name: "statistics",
    component: StatisticsView,
    meta: {
      title: "告警统计分析",
      titleEn: "ALARM INTELLIGENCE",
      section: "analysis",
    },
  },
  {
    path: "/downloads",
    name: "downloads",
    component: DownloadCenterView,
    meta: {
      title: "下载中心",
      titleEn: "EXPORT OPERATIONS",
      section: "analysis",
    },
  },
  {
    path: "/system",
    name: "system",
    component: SystemStatusView,
    meta: { title: "系统与连接", titleEn: "SYSTEM", section: "configuration" },
  },
  {
    path: "/settings",
    name: "settings",
    component: SystemSettingsView,
    meta: {
      title: "系统设置",
      titleEn: "SYSTEM SETTINGS",
      section: "configuration",
      adminOnly: true,
    },
  },
  {
    path: "/audit",
    name: "audit",
    component: AuditLogView,
    meta: {
      title: "审计日志",
      titleEn: "AUDIT TRAIL",
      section: "configuration",
      adminOnly: true,
    },
  },
  {
    path: "/silences",
    name: "silences",
    component: SilenceView,
    meta: {
      title: "维护静默",
      titleEn: "SILENCE",
      section: "configuration",
    },
  },
  {
    path: "/notification-config",
    name: "notification-config",
    component: NotificationConfigView,
    meta: {
      title: "通知配置",
      titleEn: "NOTIFICATION",
      section: "configuration",
      adminOnly: true,
    },
  },
  {
    path: "/notification-logs",
    name: "notification-logs",
    component: NotificationLogView,
    meta: {
      title: "通知记录",
      titleEn: "DELIVERY RECORDS",
      section: "configuration",
    },
  },
  {
    path: "/webhooks",
    name: "webhooks",
    component: WebhookView,
    meta: {
      title: "Webhook 管理",
      titleEn: "WEBHOOKS",
      section: "configuration",
      adminOnly: true,
    },
  },
  {
    path: "/more",
    name: "more",
    component: FoundationView,
    meta: { title: "更多", titleEn: "MORE", section: "mobile" },
  },
  {
    path: "/bigscreen",
    name: "bigscreen",
    component: BigscreenView,
    meta: {
      title: "监控大屏",
      titleEn: "COMMAND CENTER",
      section: "monitor",
      shell: "bigscreen",
    },
  },
  { path: "/:pathMatch(.*)*", redirect: "/" },
];

const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior: () => ({ top: 0 }),
});

router.beforeEach(async (to) => {
  // Keep this guard resilient: unit tests may mount shells without full app setup.
  try {
    const auth = useAuthStore();
    if (!auth.initialized) {
      await auth.bootstrap();
    }
    // Issue #26: admin-only routes need a client-side guard in addition to API 403.
    if (to.meta?.adminOnly && auth.user?.role !== "admin") {
      return { name: "overview" };
    }
  } catch {
    return true;
  }
  return true;
});

export default router;
