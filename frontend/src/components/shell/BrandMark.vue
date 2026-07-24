<script setup>
defineOptions({ name: "BrandMark" });

defineProps({
  size: { type: Number, default: 32 },
});
</script>

<template>
  <span
    class="brand-mark"
    :style="{ width: `${size}px`, height: `${size}px`, fontSize: `${Math.max(10, size * 0.28)}px` }"
    aria-hidden="true"
  >
    DCIM
  </span>
</template>

<style scoped>
.brand-mark {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-control);
  background: linear-gradient(135deg, var(--color-primary-bright), #1a8fd6);
  color: #04121a;
  font-family: var(--font-display);
  font-weight: 700;
  line-height: 1;
}
</style>
