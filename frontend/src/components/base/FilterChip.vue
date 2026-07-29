<script setup>
defineOptions({ name: "FilterChip" });

defineProps({
  active: Boolean,
  count: { type: [Number, String], default: null },
  dotColor: { type: String, default: "" },
  compact: Boolean,
});

defineEmits(["click"]);
</script>

<template>
  <button
    type="button"
    class="filter-chip"
    :class="{ 'filter-chip--active': active, 'filter-chip--compact': compact }"
    :aria-pressed="active"
    @click="$emit('click', $event)"
  >
    <span v-if="dotColor" class="filter-chip__dot" :style="{ background: dotColor }" />
    <span><slot /></span>
    <span v-if="count !== null" class="filter-chip__count">{{ count }}</span>
  </button>
</template>

<style scoped>
.filter-chip {
  display: inline-flex;
  min-height: 38px;
  flex: none;
  align-items: center;
  justify-content: center;
  gap: 7px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-pill);
  padding: 0 13px;
  background: var(--color-surface);
  color: var(--color-muted);
  cursor: pointer;
  font-size: 13px;
  white-space: nowrap;
  transition:
    color var(--transition-fast),
    border-color var(--transition-fast),
    background var(--transition-fast);
}

.filter-chip:hover {
  border-color: var(--color-input-border-hover);
}

.filter-chip--active {
  border-color: var(--color-primary-border);
  background: #eef7f6;
  color: var(--color-primary-hover);
}

.filter-chip--compact {
  min-height: 34px;
  font-size: 12px;
}

.filter-chip__dot {
  width: 8px;
  height: 8px;
  flex: none;
  border-radius: 50%;
}

.filter-chip__count {
  font-family: var(--font-mono);
  font-size: 11px;
  opacity: 0.8;
}

@media (max-width: 639px) {
  .filter-chip,
  .filter-chip--compact {
    min-height: 44px;
  }
}
</style>
