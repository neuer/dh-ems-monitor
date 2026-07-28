<script setup>
defineOptions({ name: "NavIcon" });

defineProps({
  name: { type: String, required: true },
  size: { type: Number, default: 20 },
});
</script>

<template>
  <svg
    v-if="name !== 'more'"
    :width="size"
    :height="size"
    viewBox="0 0 20 20"
    fill="none"
    stroke="currentColor"
    stroke-width="1.7"
    aria-hidden="true"
  >
    <template v-if="name === 'overview'">
      <rect x="2.5" y="2.5" width="6" height="6" rx="1" />
      <rect x="11.5" y="2.5" width="6" height="6" rx="1" />
      <rect x="2.5" y="11.5" width="6" height="6" rx="1" />
      <rect x="11.5" y="11.5" width="6" height="6" rx="1" />
    </template>
    <template v-else-if="name === 'screen'">
      <rect x="2" y="3.5" width="16" height="10" rx="1.5" />
      <line x1="7" y1="17" x2="13" y2="17" />
      <line x1="10" y1="13.5" x2="10" y2="17" />
    </template>
    <template v-else-if="name === 'alarm'">
      <path d="M10 2.5v2M4 9a6 6 0 0 1 12 0c0 5 1.5 6 1.5 6h-15S4 14 4 9Z" />
      <path d="M8 17a2 2 0 0 0 4 0" />
    </template>
    <template v-else-if="name === 'topology'">
      <rect x="7.5" y="2.5" width="5" height="4" rx="1" />
      <rect x="2.5" y="13.5" width="5" height="4" rx="1" />
      <rect x="12.5" y="13.5" width="5" height="4" rx="1" />
      <path d="M10 6.5v4M10 10.5H5v3M10 10.5h5v3" />
    </template>
    <path v-else-if="name === 'realtime'" d="M2 10h4l2-6 4 12 2-6h4" />
    <template v-else-if="name === 'trend'">
      <path d="M3 3v14h14" />
      <path d="M6 13l3.5-4 3 2.5L17 6" />
    </template>
    <template v-else-if="name === 'history'">
      <circle cx="10" cy="10" r="7.5" />
      <path d="M10 5.5V10l3 2" />
    </template>
    <template v-else-if="name === 'statistics'">
      <path d="M3 17V9h3v8M8.5 17V5h3v12M14 17V2.5h3V17" />
      <path d="M2 17.5h16" />
    </template>
    <template v-else-if="name === 'download'">
      <path d="M10 2.5v10M6.5 9.5 10 13l3.5-3.5" />
      <path d="M3 14.5v3h14v-3" />
    </template>
    <template v-else-if="name === 'silence'">
      <path d="M14.8 13.6A7 7 0 0 1 6.4 5.2a7 7 0 1 0 8.4 8.4Z" />
      <path d="M13.5 4.5h4M15.5 2.5v4" />
    </template>
    <template v-else-if="name === 'notification'">
      <path d="M10 2.5v2M4.5 9a5.5 5.5 0 0 1 11 0c0 4.2 1.5 5.5 1.5 5.5H3S4.5 13.2 4.5 9Z" />
      <path d="M8 17a2 2 0 0 0 4 0M14.5 3.5l2 2M16.5 3.5l-2 2" />
    </template>
    <template v-else-if="name === 'notification-log'">
      <rect x="3" y="3" width="14" height="14" rx="2" />
      <path d="M6 7h8M6 10h8M6 13h5" />
    </template>
    <template v-else-if="name === 'system'">
      <path d="M8 12l-3.5 3.5a2.5 2.5 0 0 1-3.5-3.5L4.5 8.5M12 8l3.5-3.5a2.5 2.5 0 0 1 3.5 3.5L15.5 11.5" />
      <line x1="8" y1="12" x2="12" y2="8" />
    </template>
    <template v-else-if="name === 'settings'">
      <circle cx="10" cy="10" r="2.5" />
      <path d="M10 2.2v2M10 15.8v2M2.2 10h2M15.8 10h2M4.5 4.5l1.4 1.4M14.1 14.1l1.4 1.4M15.5 4.5l-1.4 1.4M5.9 14.1l-1.4 1.4" />
    </template>
    <template v-else-if="name === 'audit'">
      <rect x="3" y="2.5" width="14" height="15" rx="2" />
      <path d="M6 6h8M6 9.5h8M6 13h5" />
    </template>
    <template v-else-if="name === 'webhook'">
      <circle cx="10" cy="10" r="7.5" />
      <path d="M2.5 10h15M10 2.5c2.8 2.2 2.8 12.8 0 15M10 2.5c-2.8 2.2-2.8 12.8 0 15" />
    </template>
  </svg>
  <svg
    v-else
    :width="size"
    :height="size"
    viewBox="0 0 20 20"
    fill="currentColor"
    aria-hidden="true"
  >
    <circle cx="4" cy="10" r="1.7" />
    <circle cx="10" cy="10" r="1.7" />
    <circle cx="16" cy="10" r="1.7" />
  </svg>
</template>
