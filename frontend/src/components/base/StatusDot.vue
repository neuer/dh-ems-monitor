<script setup>
defineOptions({ name: "StatusDot" });

defineProps({
  tone: {
    type: String,
    default: "success",
    validator: (value) => ["success", "warning", "danger", "info", "muted"].includes(value),
  },
  pulse: Boolean,
  label: { type: String, default: "" },
});
</script>

<template>
  <span class="status-dot-wrap">
    <span
      class="status-dot"
      :class="[`status-dot--${tone}`, { 'status-dot--pulse': pulse }]"
      aria-hidden="true"
    />
    <span v-if="label" class="status-dot__label">{{ label }}</span>
    <span v-else class="sr-only">{{ tone }}</span>
  </span>
</template>

<style scoped>
.status-dot-wrap {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.status-dot {
  width: 8px;
  height: 8px;
  flex: none;
  border-radius: 50%;
  background: var(--color-success);
}

.status-dot--success {
  background: var(--color-success);
  box-shadow: 0 0 7px var(--color-success);
}

.status-dot--warning {
  background: var(--color-warning);
}

.status-dot--danger {
  background: var(--color-danger);
}

.status-dot--info {
  background: var(--color-info);
}

.status-dot--muted {
  background: var(--color-disabled);
}

.status-dot--pulse {
  animation: dv-blink 2.4s infinite;
}

.status-dot__label {
  color: var(--color-muted);
  font-size: 12px;
}
</style>
