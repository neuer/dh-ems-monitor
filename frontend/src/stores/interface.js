import { defineStore } from "pinia";

export const useInterfaceStore = defineStore("interface", {
  state: () => ({
    activeAlarmCount: 0,
    connections: [
      { key: "平台", value: "就绪", healthy: true },
      { key: "数据", value: "等待接入", healthy: true },
      { key: "告警", value: "等待接入", healthy: true },
    ],
  }),
});
