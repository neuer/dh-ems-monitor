<script setup>
defineOptions({ name: "UiTag" });

defineProps({
  tone: {
    type: String,
    default: "neutral",
    validator: (value) =>
      ["neutral", "primary", "info", "success", "warning", "danger", "level-1", "level-2", "level-3", "level-4", "level-5"].includes(
        value,
      ),
  },
  pill: Boolean,
});
</script>

<template>
  <span class="ui-tag" :class="[`ui-tag--${tone}`, { 'ui-tag--pill': pill }]">
    <slot />
  </span>
</template>

<style scoped>
.ui-tag {
  display: inline-flex;
  min-height: 22px;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-tag);
  padding: 2px 9px;
  background: var(--color-surface-subtle);
  color: var(--color-muted);
  font-size: 11px;
  font-weight: 700;
  line-height: 1.2;
  white-space: nowrap;
}

.ui-tag--pill {
  border-radius: var(--radius-pill);
}

.ui-tag--primary,
.ui-tag--success {
  background: rgba(15, 157, 143, 0.12);
  color: var(--color-primary-hover);
}

.ui-tag--info {
  background: rgba(47, 143, 237, 0.12);
  color: var(--color-info);
}

.ui-tag--warning {
  background: var(--level-3-soft);
  color: var(--color-warning);
}

.ui-tag--danger,
.ui-tag--level-1 {
  background: var(--level-1-soft);
  color: var(--level-1);
}

.ui-tag--level-2 {
  background: var(--level-2-soft);
  color: var(--level-2);
}

.ui-tag--level-3 {
  background: var(--level-3-soft);
  color: var(--level-3);
}

.ui-tag--level-4 {
  background: var(--level-4-soft);
  color: var(--level-4);
}

.ui-tag--level-5 {
  background: var(--level-5-soft);
  color: var(--level-5);
}
</style>
