<script>
// 模块级打开实例栈：Esc 与焦点陷阱只对栈顶（最上层）弹层生效。
const openModalStack = [];

// 背景滚动锁：栈从空到非空才加锁、清空才解锁，多层/嵌套弹层共用同一把锁，
// 只记住第一次加锁前的 overflow，恢复时原样写回。
let savedBodyOverflow = null;

function lockBodyScroll() {
  if (savedBodyOverflow !== null) return;
  savedBodyOverflow = document.body.style.overflow;
  document.body.style.overflow = "hidden";
}

function unlockBodyScroll() {
  if (savedBodyOverflow === null) return;
  document.body.style.overflow = savedBodyOverflow;
  savedBodyOverflow = null;
}
</script>

<script setup>
import { nextTick, onBeforeUnmount, ref, useId, watch } from "vue";

defineOptions({ name: "UiModal" });

const props = defineProps({
  open: Boolean,
  title: { type: String, required: true },
  description: { type: String, default: "" },
  closeLabel: { type: String, default: "关闭" },
  dismissible: { type: Boolean, default: true },
  width: { type: String, default: "560px" },
});

const emit = defineEmits(["close", "update:open"]);
const panel = ref(null);
const descriptionId = useId();
const stackToken = Symbol("ui-modal");
let previousFocus = null;

function close() {
  if (!props.dismissible) return;
  emit("close");
  emit("update:open", false);
}

function enterStack() {
  if (openModalStack.includes(stackToken)) return;
  if (openModalStack.length === 0) lockBodyScroll();
  openModalStack.push(stackToken);
}

function leaveStack() {
  const index = openModalStack.indexOf(stackToken);
  if (index === -1) return;
  openModalStack.splice(index, 1);
  if (openModalStack.length === 0) unlockBodyScroll();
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
  if (openModalStack.at(-1) !== stackToken) return;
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
      enterStack();
      previousFocus = document.activeElement;
      document.addEventListener("keydown", onKeydown);
      await nextTick();
      const [firstFocusable] = focusableElements();
      (firstFocusable || panel.value)?.focus();
      return;
    }
    leaveStack();
    document.removeEventListener("keydown", onKeydown);
    previousFocus?.focus?.();
    previousFocus = null;
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  leaveStack();
  document.removeEventListener("keydown", onKeydown);
  previousFocus?.focus?.();
  previousFocus = null;
});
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
          :aria-describedby="description ? descriptionId : undefined"
          :style="{ width: `min(${width}, 100%)` }"
          tabindex="-1"
        >
          <header class="ui-modal__header">
            <div>
              <h2>{{ title }}</h2>
              <p v-if="description" :id="descriptionId">{{ description }}</p>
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
  z-index: var(--z-modal);
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(13, 21, 38, 0.5);
}

.ui-modal__panel {
  max-height: min(88vh, 760px);
  overflow: auto;
  overscroll-behavior: contain;
  border-radius: var(--radius-modal);
  background: var(--color-surface);
  box-shadow: var(--shadow-modal);
}

.ui-modal__header {
  display: flex;
  align-items: flex-start;
  gap: 18px;
  padding: 20px 24px;
  border-bottom: 1px solid var(--color-border-light);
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
  border-top: 1px solid var(--color-border-light);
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
