<script setup>
import { onMounted, onUpdated, ref } from "vue";

defineOptions({ name: "SpaceTree" });

const props = defineProps({
  nodes: { type: Array, required: true },
  expandedIds: { type: [Array, Set], default: () => [] },
  selectedId: { type: [String, Number], default: null },
  level: { type: Number, default: 0 },
  root: { type: Boolean, default: true },
  selectBranches: Boolean,
  ariaLabel: { type: String, default: "空间与设备" },
});

const emit = defineEmits(["toggle", "select"]);
const treeRoot = ref(null);

function expanded(id) {
  return props.expandedIds instanceof Set
    ? props.expandedIds.has(id)
    : props.expandedIds.includes(id);
}

// 节点 id 在 API 侧是字符串、部分调用方持有数字，统一按字符串比较选中态，
// 与 data-node-id / findNode 的口径一致。
function selected(id) {
  return props.selectedId != null && String(id) === String(props.selectedId);
}

function activate(node) {
  if (node.children?.length) emit("toggle", node);
  if (!node.children?.length || props.selectBranches) {
    emit("select", node);
  }
}

function findNode(nodes, id) {
  for (const node of nodes) {
    if (String(node.id) === id) return node;
    const child = findNode(node.children || [], id);
    if (child) return child;
  }
  return null;
}

function treeItems() {
  return treeRoot.value
    ? [...treeRoot.value.querySelectorAll('[role="treeitem"]')]
    : [];
}

function focusItem(item) {
  for (const candidate of treeItems()) candidate.tabIndex = candidate === item ? 0 : -1;
  item.focus();
}

function syncTabStop() {
  if (!props.root) return;
  const items = treeItems();
  if (items.length === 0) return;
  const active = items.includes(document.activeElement) ? document.activeElement : null;
  const selected = items.find(
    (item) => item.dataset.nodeId === String(props.selectedId),
  );
  const target = active || selected || items[0];
  for (const item of items) item.tabIndex = item === target ? 0 : -1;
}

function onFocusIn(event) {
  if (!props.root) return;
  const item = event.target.closest?.('[role="treeitem"]');
  if (!item || !treeRoot.value?.contains(item)) return;
  focusItem(item);
}

function parentItem(item) {
  const group = item.closest('[role="group"]');
  return group?.parentElement?.querySelector(':scope > [role="treeitem"]') || null;
}

function onTreeKeydown(event) {
  if (!props.root) return;
  const item = event.target.closest?.('[role="treeitem"]');
  const items = treeItems();
  const index = items.indexOf(item);
  if (index < 0) return;

  let target = null;
  const node = findNode(props.nodes, item.dataset.nodeId);
  switch (event.key) {
    case "ArrowDown":
      target = items[Math.min(index + 1, items.length - 1)];
      break;
    case "ArrowUp":
      target = items[Math.max(index - 1, 0)];
      break;
    case "Home":
      target = items[0];
      break;
    case "End":
      target = items.at(-1);
      break;
    case "ArrowRight":
      if (node?.children?.length && !expanded(node.id)) {
        emit("toggle", node);
      } else if (node?.children?.length) {
        target = items[index + 1] || item;
      }
      break;
    case "ArrowLeft":
      if (node?.children?.length && expanded(node.id)) {
        emit("toggle", node);
      } else {
        target = parentItem(item);
      }
      break;
    default:
      return;
  }

  event.preventDefault();
  if (target) focusItem(target);
}

onMounted(syncTabStop);
onUpdated(syncTabStop);
</script>

<template>
  <div
    ref="treeRoot"
    :role="root ? 'tree' : 'group'"
    :aria-label="root ? ariaLabel : undefined"
    class="space-tree"
    @focusin="onFocusIn"
    @keydown="onTreeKeydown"
  >
    <div v-for="(node, index) in nodes" :key="node.id" class="space-tree__branch">
      <button
        type="button"
        role="treeitem"
        :data-node-id="String(node.id)"
        class="space-tree__row"
        :class="{ 'space-tree__row--selected': selected(node.id) }"
        :style="{
          paddingLeft: `${10 + level * 15}px`,
          ...(node.typeStyle || {}),
        }"
        :aria-expanded="node.children?.length ? expanded(node.id) : undefined"
        :aria-selected="selected(node.id)"
        :aria-level="level + 1"
        :aria-posinset="index + 1"
        :aria-setsize="nodes.length"
        :tabindex="selected(node.id) || (root && index === 0 && selectedId == null) ? 0 : -1"
        @click="activate(node)"
      >
        <span class="space-tree__chevron" aria-hidden="true">
          {{ node.children?.length ? (expanded(node.id) ? "▾" : "▸") : "·" }}
        </span>
        <span class="space-tree__type">{{ node.shortType || node.type?.slice(0, 1) || "·" }}</span>
        <span class="space-tree__name">{{ node.name }}</span>
        <span v-if="node.alarmCount" class="space-tree__badge">{{ node.alarmCount }}</span>
      </button>
      <SpaceTree
        v-if="node.children?.length && expanded(node.id)"
        :nodes="node.children"
        :expanded-ids="expandedIds"
        :selected-id="selectedId"
        :level="level + 1"
        :root="false"
        :select-branches="selectBranches"
        @toggle="emit('toggle', $event)"
        @select="emit('select', $event)"
      />
    </div>
  </div>
</template>

<style scoped>
.space-tree {
  min-width: 0;
}

.space-tree__row {
  display: flex;
  width: 100%;
  min-height: 36px;
  align-items: center;
  gap: 7px;
  border: 0;
  border-radius: var(--radius-control);
  padding-block: 7px;
  padding-right: 9px;
  background: transparent;
  color: var(--color-ink);
  cursor: pointer;
  text-align: left;
  transition: background 120ms ease;
}

.space-tree__row:hover {
  background: var(--color-surface-muted);
}

.space-tree__row--selected {
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
}

.space-tree__chevron {
  width: 12px;
  flex: none;
  color: var(--color-faint);
  font-size: 11px;
}

.space-tree__type {
  flex: none;
  border-radius: 4px;
  padding: 1px 5px;
  background: var(--space-type-bg, var(--space-type-unknown-bg));
  color: var(--space-type-color, var(--space-type-unknown-color));
  font-size: 10px;
  font-weight: 600;
}

.space-tree__name {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
}

.space-tree__badge {
  flex: none;
  border-radius: var(--radius-pill);
  padding: 0 6px;
  background: var(--color-danger);
  color: var(--color-on-primary);
  font-family: var(--font-mono);
  font-size: 10px;
}
</style>
