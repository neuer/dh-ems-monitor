<script setup>
defineOptions({ name: "DataTable" });

const props = defineProps({
  columns: { type: Array, required: true },
  rows: { type: Array, default: () => [] },
  rowKey: { type: String, default: "id" },
  emptyText: { type: String, default: "暂无数据" },
  stickyHeader: Boolean,
  selectedKey: { type: [String, Number], default: null },
  interactiveRows: Boolean,
  label: { type: String, default: "数据表格，可横向滚动" },
});

const emit = defineEmits(["row-click", "sort"]);

function activateRow(row) {
  if (props.interactiveRows) emit("row-click", row);
}
</script>

<template>
  <div class="data-table" role="region" tabindex="0" :aria-label="label">
    <table>
      <thead :class="{ 'data-table__head--sticky': stickyHeader }">
        <tr>
          <th
            v-for="column in columns"
            :key="column.key"
            :style="{ width: column.width, textAlign: column.align || 'left' }"
            :aria-sort="column.ariaSort"
          >
            <button
              v-if="column.sortable"
              type="button"
              class="data-table__sort"
              @click="$emit('sort', column.key)"
            >
              {{ column.label }}
              <span aria-hidden="true">{{ column.sortMark || "↕" }}</span>
            </button>
            <template v-else>{{ column.label }}</template>
          </th>
        </tr>
      </thead>
      <tbody>
        <tr v-if="rows.length === 0">
          <td :colspan="columns.length" class="data-table__empty">{{ emptyText }}</td>
        </tr>
        <tr
          v-for="row in rows"
          v-else
          :key="row[rowKey]"
          :class="{
            'data-table__row--interactive': interactiveRows,
            'data-table__row--selected': row[rowKey] === selectedKey,
          }"
          :tabindex="interactiveRows ? 0 : undefined"
          :aria-selected="interactiveRows ? row[rowKey] === selectedKey : undefined"
          @click="activateRow(row)"
          @keydown.enter="activateRow(row)"
          @keydown.space.prevent="activateRow(row)"
        >
          <td
            v-for="column in columns"
            :key="column.key"
            :style="{ textAlign: column.align || 'left' }"
          >
            <slot :name="`cell-${column.key}`" :row="row" :value="row[column.key]">
              {{ row[column.key] }}
            </slot>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.data-table {
  width: 100%;
  overflow: auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

table {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
}

th,
td {
  padding: 12px 18px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

th {
  border-bottom: 1px solid var(--color-border);
  background: var(--color-surface-muted);
  color: var(--color-recovered);
  font-size: 12px;
  font-weight: 600;
}

.data-table__head--sticky {
  position: sticky;
  z-index: 1;
  top: 0;
}

td {
  border-bottom: 1px solid var(--color-divider);
  font-size: 13px;
}

.data-table__row--interactive {
  cursor: pointer;
  transition: background 120ms ease;
}

.data-table__row--interactive:hover,
.data-table__row--selected {
  background: var(--color-row-hover);
}

.data-table__row--interactive:focus-visible {
  position: relative;
  z-index: 1;
  outline-offset: -3px;
}

tbody tr:last-child td {
  border-bottom: 0;
}

.data-table__sort {
  border: 0;
  padding: 0;
  background: transparent;
  color: inherit;
  cursor: pointer;
  font: inherit;
  font-weight: inherit;
}

.data-table__empty {
  height: 160px;
  color: var(--color-disabled);
  text-align: center;
}
</style>
