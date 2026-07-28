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

// Store composables are resolved lazily inside resetDomainStores(), so this
// module never touches the active Pinia at import time and cannot form an
// import cycle with the domain stores.
const domainStores = [
  useAlarmStore,
  useSilenceStore,
  useNotificationStore,
  useAssetsStore,
  useSystemStore,
  useExportStore,
  useOverviewStore,
  useDeviceStore,
  useHistoryStore,
  useTrendStore,
  useStatisticsStore,
  useBigscreenStore,
  useInterfaceStore,
];

// Clear every domain store on logout so the next session never sees stale
// alarms, filters, or connection state from the previous user.
export function resetDomainStores() {
  for (const useStore of domainStores) {
    useStore().$reset();
  }
}
