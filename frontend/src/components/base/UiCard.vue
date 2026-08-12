<script setup>
defineOptions({ name: "UiCard" });

defineProps({
  title: { type: String, default: "" },
  subtitle: { type: String, default: "" },
  padded: { type: Boolean, default: true },
  interactive: Boolean,
});
</script>

<template>
  <section
    class="ui-card"
    :class="{
      'ui-card--padded': padded,
      'ui-card--interactive': interactive,
    }"
  >
    <header v-if="title || subtitle || $slots.header || $slots.actions" class="ui-card__header">
      <slot name="header">
        <div class="ui-card__heading">
          <h2 v-if="title" class="ui-card__title">{{ title }}</h2>
        </div>
      </slot>
      <p v-if="subtitle" class="ui-card__subtitle">{{ subtitle }}</p>
      <div v-if="$slots.actions" class="ui-card__actions">
        <slot name="actions" />
      </div>
    </header>
    <div class="ui-card__body">
      <slot />
    </div>
    <footer v-if="$slots.footer" class="ui-card__footer">
      <slot name="footer" />
    </footer>
  </section>
</template>

<style scoped>
.ui-card {
  min-width: 0;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.ui-card--padded {
  padding: 20px 22px;
}

.ui-card--interactive {
  transition:
    border-color var(--transition-fast),
    box-shadow var(--transition-fast);
}

.ui-card--interactive:hover {
  border-color: var(--color-primary-border);
  box-shadow: var(--shadow-hover);
}

.ui-card__header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
}

.ui-card__heading {
  min-width: 0;
}

.ui-card__title {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
}

.ui-card__subtitle {
  margin: 0 0 0 auto;
  color: var(--color-faint);
  font-size: 12px;
  text-align: right;
}

.ui-card__subtitle + .ui-card__actions {
  margin-left: 12px;
}

.ui-card__actions {
  flex: none;
}

.ui-card__footer {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--color-divider);
}

@media (max-width: 639px) {
  .ui-card--padded {
    padding: 16px;
  }

  .ui-card__title {
    font-size: 15px;
  }
}
</style>
