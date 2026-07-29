export const desktopNavigation = [
  {
    label: "监控",
    items: [
      { name: "overview", label: "监控总览", icon: "overview" },
      { name: "bigscreen", label: "监控大屏", icon: "screen" },
      { name: "alarms", label: "告警中心", icon: "alarm", badge: "alarms" },
    ],
  },
  {
    label: "资源",
    items: [
      { name: "topology", label: "空间设备拓扑", icon: "topology" },
      { name: "realtime", label: "实时数据", icon: "realtime" },
    ],
  },
  {
    label: "分析",
    items: [
      { name: "trends", label: "历史趋势分析", icon: "trend" },
      { name: "history", label: "历史告警查询", icon: "history" },
      { name: "statistics", label: "告警统计分析", icon: "statistics" },
      { name: "downloads", label: "下载中心", icon: "download" },
    ],
  },
  {
    label: "配置",
    items: [
      { name: "silences", label: "维护静默", icon: "silence" },
      {
        name: "notification-config",
        label: "通知配置",
        icon: "notification",
        adminOnly: true,
      },
      {
        name: "notification-logs",
        label: "通知记录",
        icon: "notification-log",
      },
      {
        name: "webhooks",
        label: "Webhook 管理",
        icon: "webhook",
        adminOnly: true,
      },
      { name: "system", label: "系统与连接", icon: "system" },
      {
        name: "settings",
        label: "系统设置",
        icon: "settings",
        adminOnly: true,
      },
      {
        name: "audit",
        label: "审计日志",
        icon: "audit",
        adminOnly: true,
      },
    ],
  },
];

export const mobileNavigation = [
  { name: "overview", label: "总览", icon: "overview" },
  { name: "alarms", label: "告警", icon: "alarm", badge: "alarms" },
  { name: "realtime", label: "实时", icon: "realtime" },
  { name: "more", label: "更多", icon: "more" },
];

// 移动端可达页面的单一事实源：AppShell 的移动端路由白名单、MobileShell 的
// 标题与"更多"分组高亮都从这份清单派生。tab: true 表示底部 tab 直达，
// 其余页面归在"更多"分组下。
export const mobilePages = [
  { name: "overview", title: "监控总览", titleEn: "OVERVIEW", tab: true },
  { name: "alarms", title: "告警中心", titleEn: "ALARM CENTER", tab: true },
  { name: "realtime", title: "实时数据", titleEn: "REALTIME", tab: true },
  { name: "more", title: "更多", titleEn: "MORE", tab: true },
  { name: "trends", title: "历史趋势", titleEn: "TREND ANALYSIS" },
  { name: "history", title: "历史告警查询", titleEn: "ALARM HISTORY" },
];

export const moreNavigation = [
  { name: "overview", label: "监控总览", titleEn: "OVERVIEW" },
  { name: "alarms", label: "告警中心", titleEn: "ALARM CENTER" },
  { name: "realtime", label: "实时数据", titleEn: "REALTIME" },
  { name: "trends", label: "历史趋势分析", titleEn: "TREND" },
  { name: "history", label: "历史告警查询", titleEn: "HISTORY" },
  {
    name: "statistics",
    label: "告警统计分析",
    titleEn: "ALARM INTELLIGENCE",
    desktop: true,
  },
  {
    name: "downloads",
    label: "下载中心",
    titleEn: "EXPORT OPERATIONS",
    desktop: true,
  },
  { name: "silences", label: "维护静默", titleEn: "SILENCE", desktop: true },
  {
    name: "notification-config",
    label: "通知配置",
    titleEn: "NOTIFICATION",
    desktop: true,
    adminOnly: true,
  },
  {
    name: "notification-logs",
    label: "通知记录",
    titleEn: "DELIVERY RECORDS",
    desktop: true,
  },
  {
    name: "webhooks",
    label: "Webhook 管理",
    titleEn: "WEBHOOKS",
    desktop: true,
    adminOnly: true,
  },
  { name: "bigscreen", label: "监控大屏", titleEn: "COMMAND", desktop: true },
  { name: "topology", label: "空间设备拓扑", titleEn: "TOPOLOGY", desktop: true },
  { name: "system", label: "系统与连接", titleEn: "SYSTEM", desktop: true },
  {
    name: "settings",
    label: "系统设置",
    titleEn: "SYSTEM SETTINGS",
    desktop: true,
    adminOnly: true,
  },
  {
    name: "audit",
    label: "审计日志",
    titleEn: "AUDIT TRAIL",
    desktop: true,
    adminOnly: true,
  },
];
