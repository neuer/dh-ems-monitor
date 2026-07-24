<script setup>
import { nextTick, onBeforeUnmount, ref, watch } from "vue";

defineOptions({ name: "UiModal" });

const props = defineProps({
  open: Boolean,
  title: { type: String, required: true },
  description: { type: String, default: "" },
  closeLabel: { type: String, default: "关闭" },
  dismissible: { type: Boolean, default: true },
});

const emit = defineEmits(["close"]);
const panel = ref(null);
let previousFocus = null;

function close() {
  if (props.dismissible) emit("close");
}

function focusableElements() {
  if (!panel.value) return [];
  return [
    ...panel.value.querySelectorAll(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    ),
  ];
}

function onKeydown(event) {
  if (event.key === "Escape") {
    close();
    return;
  }
  if (event.key !== "Tab" || !panel.value) return;

  const focusable = focusableElements();
  if (focusable.length === 0) {
    event.preventDefault();
    panel.value.focus();
    return;
  }

  const first = focusable[0];
  const last = focusable.at(-1);
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

watch(
  () => props.open,
  async (open) => {
    if (open) {
      previousFocus = document.activeElement;
      document.addEventListener("keydown", onKeydown);
      await nextTick();
      const [firstFocusable] = focusableElements();
      (firstFocusable || panel.value)?.focus();
      return;
    }
    document.removeEventListener("keydown", onKeydown);
    previousFocus?.focus?.();
    previousFocus = null;
  },
  { immediate: true },
);

onBeforeUnmount(() => document.removeEventListener("keydown", onKeydown));
</script>

<template>
  <Teleport to="body">
    <Transition name="ui-modal">
      <div v-if="open" class="ui-modal" @mousedown.self="close">
        <section
          ref="panel"
          class="ui-modal__panel"
          role="dialog"
          aria-modal="true"
          :aria-label="title"
          :aria-describedby="description ? 'ui-modal-description' : undefined"
          tabindex="-1"
        >
          <header class="ui-modal__header">
            <div>
              <h2>{{ title }}</h2>
              <p v-if="description" id="ui-modal-description">{{ description }}</p>
            </div>
            <button
              v-if="dismissible"
              type="button"
              class="ui-modal__close"
              :aria-label="closeLabel"
              @click="close"
            >
              ×
            </button>
          </header>
          <div class="ui-modal__body">
            <slot />
          </div>
          <footer v-if="$slots.footer" class="ui-modal__footer">
            <slot name="footer" />
          </footer>
        </section>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.ui-modal {
  position: fixed;
  z-index: 100;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(13, 21, 38, 0.5);
}

.ui-modal__panel {
  width: min(560px, 100%);
  max-height: min(88vh, 760px);
  overflow: auto;
  border-radius: var(--radius-modal);
  background: var(--color-surface);
  box-shadow: var(--shadow-modal);
}

.ui-modal__header {
  display: flex;
  align-items: flex-start;
  gap: 18px;
  padding: 20px 24px;
  border-bottom: 1px solid #eceff3;
}

.ui-modal__header h2 {
  margin: 0;
  font-size: 17px;
}

.ui-modal__header p {
  margin: 4px 0 0;
  color: var(--color-faint);
  font-size: 12px;
}

.ui-modal__close {
  width: 34px;
  height: 34px;
  margin: -7px -8px -7px auto;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--color-faint);
  cursor: pointer;
  font-size: 22px;
}

.ui-modal__close:hover {
  background: var(--color-surface-subtle);
}

.ui-modal__body {
  padding: 22px 24px;
}

.ui-modal__footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  padding: 16px 24px;
  border-top: 1px solid #eceff3;
}

.ui-modal-enter-active,
.ui-modal-leave-active {
  transition: opacity 200ms ease;
}

.ui-modal-enter-active .ui-modal__panel,
.ui-modal-leave-active .ui-modal__panel {
  transition: transform 200ms ease;
}

.ui-modal-enter-from,
.ui-modal-leave-to {
  opacity: 0;
}

.ui-modal-enter-from .ui-modal__panel,
.ui-modal-leave-to .ui-modal__panel {
  transform: translateY(6px);
}

@media (max-width: 639px) {
  .ui-modal {
    align-items: flex-end;
    padding: 0;
  }

  .ui-modal__panel {
    width: 100%;
    max-height: 92vh;
    border-radius: var(--radius-modal) var(--radius-modal) 0 0;
    padding-bottom: env(safe-area-inset-bottom, 0px);
  }
}
</style>
