import { inject, onBeforeUnmount, onMounted } from "vue";

export const MOBILE_REFRESH_KEY = Symbol("dcm-mobile-refresh");

export function pullOffset(deltaY) {
  if (!Number.isFinite(deltaY) || deltaY <= 0) return 0;
  return Math.min(deltaY * 0.5, 88);
}

export function shouldTriggerRefresh(offset) {
  return Number.isFinite(offset) && offset >= 56;
}

export function edgeSwipeOffset({
  startX,
  startY,
  currentX,
  currentY,
  left = 0,
}) {
  for (const value of [
    startX,
    startY,
    currentX,
    currentY,
    left,
  ]) {
    if (!Number.isFinite(value)) return null;
  }
  if (startX - left > 46) return null;
  const deltaX = currentX - startX;
  const deltaY = currentY - startY;
  if (Math.abs(deltaY) > Math.abs(deltaX) + 6) return null;
  return Math.min(Math.max(deltaX, 0), 420);
}

export function shouldCloseEdgeSwipe(offset) {
  return Number.isFinite(offset) && offset > 92;
}

export function useMobileRefresh(handler) {
  if (typeof handler !== "function") {
    throw new TypeError("mobile refresh handler must be a function");
  }
  const register = inject(MOBILE_REFRESH_KEY, null);
  let unregister = null;
  onMounted(() => {
    unregister = register?.(handler) ?? null;
  });
  onBeforeUnmount(() => {
    unregister?.();
    unregister = null;
  });
}
