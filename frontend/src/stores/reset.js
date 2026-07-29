import { useAlarmStore } from "./alarms.js";
import { useAssetsStore } from "./assets.js";
import { useBigscreenStore } from "./bigscreen.js";
import { useDeviceStore } from "./device.js";
import { useExportStore } from "./exports.js";
import { useHistoryStore } from "./history.js";
import { useInterfaceStore } from "./interface.js";
import { useNotificationStore } from "./notifications.js";
import { useOverviewStore } from "./overview.js";
import { useSilenceStore } from "./silences.js";
import { useStatisticsStore } from "./statistics.js";
import { useSystemStore } from "./system.js";
import { useTrendStore } from "./trends.js";
import { useWebhookStore } from "./webhooks.js";

// Store composables are resolved lazily inside resetDomainStores(), so this
// module never touches the active Pinia at import time and cannot form an
// import cycle with the domain stores.
//
// Each entry lists the stop methods that must run BEFORE $reset(): $reset()
// only restores state (nulling timer/socket/listener handles), while the real
// intervals, WebSockets, and window listeners would keep firing after logout.
// Every stop method is idempotent, so calling it on an idle store is safe.
const domainStores = [
  [useAlarmStore, "stop"],
  [useSilenceStore, "stop"],
  [useNotificationStore, "stopConfig", "stopLogs"],
  [useAssetsStore, "stop"],
  [useSystemStore, "stopStatus"],
  [useExportStore, "stop"],
  [useOverviewStore, "stop"],
  [useDeviceStore, "stop"],
  [useHistoryStore, "stop"],
  [useTrendStore, "stop"],
  [useStatisticsStore, "stop"],
  [useBigscreenStore, "stop"],
  [useInterfaceStore],
  [useWebhookStore, "stop"],
];

// Clear every domain store on logout so the next session never sees stale
// alarms, filters, or connection state from the previous user.
export function resetDomainStores() {
  for (const [useStore, ...stops] of domainStores) {
    const store = useStore();
    for (const stop of stops) store[stop]();
    store.$reset();
  }
}
