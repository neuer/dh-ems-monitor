<script setup>
defineOptions({ name: "UiButton" });

defineProps({
  variant: {
    type: String,
    default: "secondary",
    validator: (value) =>
      ["primary", "secondary", "dark", "danger", "ghost"].includes(value),
  },
  size: {
    type: String,
    default: "medium",
    validator: (value) => ["small", "medium", "large"].includes(value),
  },
  type: { type: String, default: "button" },
  disabled: Boolean,
  loading: Boolean,
  block: Boolean,
});
</script>

<template>
  <button
    :type="type"
    class="ui-button"
    :class="[`ui-button--${variant}`, `ui-button--${size}`, { 'ui-button--block': block }]"
    :disabled="disabled || loading"
    :aria-busy="loading || undefined"
  >
    <span v-if="loading" class="ui-button__spinner" aria-hidden="true" />
    <slot name="icon" />
    <span class="ui-button__label"><slot /></span>
  </button>
</template>

<style scoped>
.ui-button {
  display: inline-flex;
  min-width: 0;
  min-height: 40px;
  align-items: center;
  justify-content: center;
  gap: 7px;
  border: 1px solid transparent;
  border-radius: var(--radius-control);
  padding: 0 15px;
  cursor: pointer;
  font-weight: 600;
  line-height: 1;
  transition:
    color var(--transition-fast),
    border-color var(--transition-fast),
    background var(--transition-fast);
}

.ui-button:disabled {
  cursor: not-allowed;
  opacity: 0.48;
}

.ui-button--primary {
  background: var(--color-primary);
  color: var(--color-on-primary);
}

.ui-button--primary:hover:not(:disabled) {
  background: var(--color-primary-hover);
}

.ui-button--secondary {
  border-color: var(--color-border);
  background: var(--color-surface);
  color: var(--color-muted);
}

.ui-button--secondary:hover:not(:disabled) {
  background: var(--color-surface-muted);
}

.ui-button--dark {
  background: var(--color-sidebar);
  color: var(--color-on-dark-accent);
}

.ui-button--dark:hover:not(:disabled) {
  background: var(--color-sidebar-raised);
}

.ui-button--danger {
  border-color: var(--color-danger-soft-border);
  background: var(--color-danger-soft);
  color: var(--color-error-text);
}

.ui-button--danger:hover:not(:disabled) {
  background: var(--level-1-soft);
}

.ui-button--ghost {
  background: transparent;
  color: var(--color-muted);
}

.ui-button--ghost:hover:not(:disabled) {
  background: var(--color-surface-subtle);
}

.ui-button--small {
  min-height: 34px;
  padding-inline: 12px;
  font-size: 12px;
}

.ui-button--medium {
  font-size: 13px;
}

.ui-button--large {
  min-height: 44px;
  padding-inline: 18px;
  border-radius: var(--radius-button);
  font-size: 14px;
}

.ui-button--block {
  width: 100%;
}

.ui-button__label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ui-button__spinner {
  width: 14px;
  height: 14px;
  border: 2px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: ui-button-spin 0.8s linear infinite;
}

@keyframes ui-button-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 639px) {
  .ui-button {
    min-height: 44px;
  }
}
</style>
