<script setup>
defineOptions({ name: "BigscreenFoundationView" });

const subsystems = [
  { short: "PWR", name: "供配电", health: 96, color: "#37c98f" },
  { short: "HVAC", name: "制冷暖通", health: 88, color: "#e69a00" },
  { short: "ENV", name: "环境动力", health: 99, color: "#37c98f" },
  { short: "FIRE", name: "消防", health: 100, color: "#37c98f" },
  { short: "SEC", name: "安防", health: 94, color: "#e69a00" },
];
const kpis = [
  { name: "PUE", value: "—", unit: "" },
  { name: "IT 负载率", value: "—", unit: "%" },
  { name: "冷通道均温", value: "—", unit: "℃" },
  { name: "UPS 负载", value: "—", unit: "%" },
];
const heat = Array.from({ length: 60 }, (_, index) => ({
  id: index,
  value: "—",
  color: `rgba(32, ${104 + (index % 12) * 3}, ${132 + (index % 5) * 4}, .${4 + (index % 4)})`,
}));
const alarms = [
  { level: "重要", type: "系统事件", device: "实时告警通道", status: "等待接入" },
  { level: "提示", type: "数据状态", device: "平台数据通道", status: "等待接入" },
  { level: "提示", type: "连接状态", device: "WebSocket 分发", status: "等待接入" },
];
</script>

<template>
  <div class="bigscreen-foundation">
    <section class="bigscreen-foundation__subsystems">
      <header>子系统健康度 <span>SUBSYSTEM</span></header>
      <article v-for="item in subsystems" :key="item.short">
        <div class="bigscreen-foundation__subsystem-head">
          <span>{{ item.short }}</span>
          <strong>{{ item.name }}</strong>
          <b :style="{ color: item.color }">{{ item.health }}<i>%</i></b>
        </div>
        <div class="bigscreen-foundation__bar">
          <span :style="{ width: `${item.health}%`, background: item.color }" />
        </div>
        <footer><span>设备 <b>—/—</b></span><span>告警 <b>—</b></span></footer>
      </article>
    </section>

    <section class="bigscreen-foundation__center">
      <article class="bigscreen-foundation__heat">
        <header>
          <strong>机房热力总览 · 冷通道温度分布</strong>
          <span>20℃ <i /> 33℃</span>
        </header>
        <div>
          <span
            v-for="cell in heat"
            :key="cell.id"
            :style="{ background: cell.color }"
          >
            {{ cell.value }}
          </span>
        </div>
      </article>
      <div class="bigscreen-foundation__kpis">
        <article v-for="item in kpis" :key="item.name">
          <span>{{ item.name }}</span>
          <strong>{{ item.value }}<i>{{ item.unit }}</i></strong>
          <small>等待实时数据接入</small>
        </article>
      </div>
    </section>

    <section class="bigscreen-foundation__alarms">
      <header>
        <strong>活动告警 <span>ACTIVE</span></strong>
        <span>未恢复 <b>—</b></span>
      </header>
      <div>
        <article v-for="alarm in alarms" :key="alarm.device">
          <header><span>{{ alarm.level }}</span><small>{{ alarm.type }}</small><time>--:--:--</time></header>
          <strong>{{ alarm.device }}</strong>
          <footer><span>平台只读通道</span><b>{{ alarm.status }}</b></footer>
        </article>
      </div>
    </section>
  </div>
</template>

<style scoped>
.bigscreen-foundation {
  display: flex;
  height: 100%;
  min-height: 0;
  gap: 16px;
  padding: 18px 24px;
}

.bigscreen-foundation__subsystems {
  display: flex;
  width: 322px;
  flex: none;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
}

.bigscreen-foundation__subsystems > header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  color: #7fa0bb;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 2px;
}

.bigscreen-foundation__subsystems > header span {
  color: #4f6a82;
  font-family: var(--font-mono);
  font-size: 10px;
}

.bigscreen-foundation__subsystems > article,
.bigscreen-foundation__heat,
.bigscreen-foundation__kpis article {
  border: 1px solid rgba(120, 180, 220, 0.14);
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.05), rgba(255, 255, 255, 0.015));
}

.bigscreen-foundation__subsystems > article {
  display: flex;
  flex: 1;
  flex-direction: column;
  justify-content: center;
  gap: 9px;
  border-radius: 12px;
  padding: 0 16px;
}

.bigscreen-foundation__subsystem-head {
  display: flex;
  align-items: center;
  gap: 12px;
}

.bigscreen-foundation__subsystem-head > span {
  display: grid;
  width: 36px;
  height: 36px;
  place-items: center;
  border: 1px solid rgba(40, 224, 200, 0.28);
  border-radius: 8px;
  background: rgba(40, 224, 200, 0.1);
  color: #28e0c8;
  font-family: var(--font-display);
  font-size: 11px;
  font-weight: 700;
}

.bigscreen-foundation__subsystem-head > strong {
  flex: 1;
  color: #eaf4ff;
  font-size: 16px;
}

.bigscreen-foundation__subsystem-head > b {
  font-family: var(--font-display);
  font-size: 27px;
  line-height: 1;
}

.bigscreen-foundation__subsystem-head i,
.bigscreen-foundation__kpis i {
  font-size: 13px;
  font-style: normal;
}

.bigscreen-foundation__bar {
  height: 6px;
  overflow: hidden;
  border-radius: 3px;
  background: rgba(255, 255, 255, 0.08);
}

.bigscreen-foundation__bar span {
  display: block;
  height: 100%;
  border-radius: 3px;
}

.bigscreen-foundation__subsystems article > footer {
  display: flex;
  justify-content: space-between;
  color: #8aa6bd;
  font-size: 12px;
}

.bigscreen-foundation__subsystems footer b {
  color: #cfe0ee;
  font-family: var(--font-mono);
}

.bigscreen-foundation__center {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  gap: 14px;
}

.bigscreen-foundation__heat {
  display: flex;
  min-height: 0;
  flex: 1;
  flex-direction: column;
  gap: 14px;
  border-radius: 14px;
  padding: 18px 20px;
}

.bigscreen-foundation__heat > header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.bigscreen-foundation__heat > header strong {
  color: #eaf4ff;
  font-size: 17px;
}

.bigscreen-foundation__heat > header span {
  display: flex;
  align-items: center;
  gap: 9px;
  color: #8aa6bd;
  font-family: var(--font-mono);
  font-size: 11px;
}

.bigscreen-foundation__heat > header i {
  width: 150px;
  height: 8px;
  border-radius: 4px;
  background: linear-gradient(90deg, rgb(24, 86, 104), rgb(32, 150, 142), rgb(214, 182, 74), rgb(224, 124, 58), rgb(226, 58, 74));
}

.bigscreen-foundation__heat > div {
  display: grid;
  min-height: 0;
  flex: 1;
  grid-template-columns: repeat(12, 1fr);
  gap: 5px;
}

.bigscreen-foundation__heat > div span {
  display: grid;
  place-items: center;
  border-radius: 5px;
  color: rgba(255, 255, 255, 0.85);
  font-family: var(--font-mono);
  font-size: 11px;
}

.bigscreen-foundation__kpis {
  display: grid;
  flex: none;
  grid-template-columns: repeat(4, 1fr);
  gap: 14px;
}

.bigscreen-foundation__kpis article {
  border-radius: 12px;
  padding: 14px 18px;
}

.bigscreen-foundation__kpis article > span {
  color: #8aa6bd;
  font-size: 13px;
}

.bigscreen-foundation__kpis strong {
  display: block;
  color: #eaf4ff;
  font-family: var(--font-display);
  font-size: 42px;
  line-height: 1.1;
}

.bigscreen-foundation__kpis small {
  color: #6a86a0;
  font-size: 11px;
}

.bigscreen-foundation__alarms {
  display: flex;
  width: 466px;
  flex: none;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
}

.bigscreen-foundation__alarms > header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
}

.bigscreen-foundation__alarms > header strong {
  color: #eaf4ff;
  font-size: 15px;
}

.bigscreen-foundation__alarms > header strong span {
  color: #7d97ae;
  font-family: var(--font-mono);
  font-size: 11px;
}

.bigscreen-foundation__alarms > header > span {
  color: #8aa6bd;
  font-size: 13px;
}

.bigscreen-foundation__alarms > header b {
  color: #ff3b5c;
  font-family: var(--font-mono);
  font-size: 16px;
}

.bigscreen-foundation__alarms > div {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 12px;
}

.bigscreen-foundation__alarms article {
  display: flex;
  flex: 1;
  flex-direction: column;
  justify-content: center;
  gap: 8px;
  border: 1px solid rgba(120, 180, 220, 0.12);
  border-radius: 10px;
  padding: 11px 14px;
  background: linear-gradient(90deg, rgba(255, 255, 255, 0.055), rgba(255, 255, 255, 0.02));
}

.bigscreen-foundation__alarms article header,
.bigscreen-foundation__alarms article footer {
  display: flex;
  align-items: center;
  gap: 10px;
}

.bigscreen-foundation__alarms article header span {
  border-radius: 5px;
  padding: 2px 8px;
  background: #e69a00;
  color: #0a0e17;
  font-size: 11px;
  font-weight: 700;
}

.bigscreen-foundation__alarms article header small {
  color: #9fb8cc;
  font-size: 12px;
}

.bigscreen-foundation__alarms article time {
  margin-left: auto;
  color: #8aa6bd;
  font-family: var(--font-mono);
  font-size: 12px;
}

.bigscreen-foundation__alarms article > strong {
  color: #eaf4ff;
  font-size: 15px;
}

.bigscreen-foundation__alarms article footer {
  color: #8aa6bd;
  font-size: 12px;
}

.bigscreen-foundation__alarms article footer b {
  margin-left: auto;
  border-radius: var(--radius-pill);
  padding: 2px 9px;
  background: rgba(15, 157, 143, 0.12);
  color: #37c98f;
  font-size: 11px;
}
</style>
