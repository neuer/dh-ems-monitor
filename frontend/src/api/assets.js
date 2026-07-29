import { apiClient } from "./client.js";

// 取值引用 tokens.css 的 --space-type-* 变量；消费方只把 typeStyle 放进
// inline style（SpaceTree.vue :style 展开自定义属性），var() 引用安全。
const SPACE_TYPES = {
  [-1]: {
    name: "未知",
    short: "·",
    background: "var(--space-type-unknown-bg)",
    color: "var(--space-type-unknown-color)",
  },
  1: {
    name: "区域",
    short: "区",
    background: "var(--space-type-1-bg)",
    color: "var(--space-type-1-color)",
  },
  2: {
    name: "园区",
    short: "园",
    background: "var(--space-type-2-bg)",
    color: "var(--space-type-2-color)",
  },
  3: {
    name: "楼宇",
    short: "栋",
    background: "var(--space-type-3-bg)",
    color: "var(--space-type-3-color)",
  },
  4: {
    name: "楼层",
    short: "层",
    background: "var(--space-type-4-bg)",
    color: "var(--space-type-4-color)",
  },
  5: {
    name: "房间",
    short: "房",
    background: "var(--space-type-5-bg)",
    color: "var(--space-type-5-color)",
  },
  6: {
    name: "机柜列",
    short: "列",
    background: "var(--space-type-6-bg)",
    color: "var(--space-type-6-color)",
  },
  7: {
    name: "机柜位",
    short: "位",
    background: "var(--space-type-7-bg)",
    color: "var(--space-type-7-color)",
  },
};

export async function fetchSpaceTree() {
  const response = await apiClient.get("/spaces/tree");
  return normalizeSpaceTree(response.data);
}

export async function fetchDevices(filters) {
  requireObject(filters, "device filters");
  requireBoundedInteger(filters.page, "page", 1, 1_000_000);
  requireBoundedInteger(filters.pageSize, "page size", 1, 200);
  if (![null, 0, 1].includes(filters.commStatus)) {
    throw new TypeError("invalid comm status");
  }
  const params = {
    page: filters.page,
    page_size: filters.pageSize,
  };
  if (filters.spaceId) params.space_id = filters.spaceId;
  if (filters.q) params.q = filters.q;
  if (filters.deviceType) params.device_type = filters.deviceType;
  if (filters.commStatus !== null) {
    params.comm_status = filters.commStatus;
  }
  const response = await apiClient.get("/devices", { params });
  return normalizeDevicePage(response.data);
}

export function normalizeSpaceTree(payload) {
  if (!Array.isArray(payload)) throw new TypeError("invalid space tree");
  const seen = new Set();
  let nodeCount = 0;

  function visit(node, ancestors, depth) {
    requireObject(node, "space node");
    if (depth > 32 || ++nodeCount > 10_000) {
      throw new TypeError("invalid space tree bounds");
    }
    const id = requireText(node.resource_id, "space resource_id");
    if (seen.has(id)) throw new TypeError("duplicate space resource_id");
    seen.add(id);
    const name = requireText(node.name, "space name");
    const spaceType = requireInteger(node.space_type, "space_type");
    const type = SPACE_TYPES[spaceType] || {
      name: "空间",
      short: "·",
      background: "var(--space-type-unknown-bg)",
      color: "var(--space-type-unknown-color)",
    };
    const deviceCount = requireCount(
      node.device_count,
      "space device_count",
    );
    if (!Array.isArray(node.children)) {
      throw new TypeError("invalid space children");
    }
    const pathParts = [...ancestors, name];
    return {
      id,
      resourceId: id,
      name,
      type: type.name,
      spaceType,
      spaceTypeName: type.name,
      shortType: type.short,
      typeStyle: {
        "--space-type-bg": type.background,
        "--space-type-color": type.color,
      },
      deviceCount,
      path: pathParts.join(" / "),
      children: node.children.map((child) =>
        visit(child, pathParts, depth + 1),
      ),
    };
  }

  return payload.map((node) => visit(node, [], 1));
}

export function normalizeDevicePage(payload) {
  requireObject(payload, "device page");
  const total = requireCount(payload.total, "device total");
  const page = requirePositiveCount(payload.page, "device page");
  const pageSize = requirePositiveCount(
    payload.page_size,
    "device page_size",
  );
  const summary = requireObject(payload.summary, "device summary");
  const normalizedSummary = {
    devices: requireCount(summary.devices, "summary devices"),
    online: requireCount(summary.online, "summary online"),
    offline: requireCount(summary.offline, "summary offline"),
    point_count: requireCount(
      summary.point_count,
      "summary point_count",
    ),
    active_alarms: requireCount(
      summary.active_alarms,
      "summary active_alarms",
    ),
  };
  if (
    normalizedSummary.devices !== total ||
    normalizedSummary.online + normalizedSummary.offline !== total
  ) {
    throw new TypeError("invalid device summary");
  }
  if (!Array.isArray(payload.items) || payload.items.length > pageSize) {
    throw new TypeError("invalid device items");
  }
  const ids = new Set();
  const items = payload.items.map((item) => {
    requireObject(item, "device");
    const resourceId = requireText(
      item.resource_id,
      "device resource_id",
    );
    if (ids.has(resourceId)) {
      throw new TypeError("duplicate device resource_id");
    }
    ids.add(resourceId);
    if (![0, 1].includes(item.comm_status)) {
      throw new TypeError("invalid device comm_status");
    }
    for (const field of ["data_stale", "is_deleted"]) {
      if (typeof item[field] !== "boolean") {
        throw new TypeError(`invalid device ${field}`);
      }
    }
    for (const field of ["comm_since", "last_seen"]) {
      if (item[field] !== null) requireDate(item[field], field);
    }
    return {
      resource_id: resourceId,
      name: requireText(item.name, "device name"),
      device_type: optionalText(item.device_type, "device type"),
      parent_id: optionalText(item.parent_id, "device parent_id"),
      location: optionalText(item.location, "device location"),
      comm_status: item.comm_status,
      data_stale: item.data_stale,
      comm_since: item.comm_since,
      last_seen: item.last_seen,
      active_alarms: requireCount(
        item.active_alarms,
        "device active_alarms",
      ),
      point_count: requireCount(
        item.point_count,
        "device point_count",
      ),
      is_deleted: item.is_deleted,
    };
  });
  return {
    total,
    page,
    page_size: pageSize,
    summary: normalizedSummary,
    items,
  };
}

function requireObject(value, field) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function requireText(value, field) {
  if (typeof value !== "string" || value.trim().length === 0) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function optionalText(value, field) {
  if (value === null) return null;
  return requireText(value, field);
}

function requireCount(value, field) {
  if (!Number.isInteger(value) || value < 0) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function requireInteger(value, field) {
  if (!Number.isInteger(value)) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function requireBoundedInteger(value, field, minimum, maximum) {
  if (
    !Number.isInteger(value) ||
    value < minimum ||
    value > maximum
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function requirePositiveCount(value, field) {
  const count = requireCount(value, field);
  if (count === 0) throw new TypeError(`invalid ${field}`);
  return count;
}

function requireDate(value, field) {
  if (typeof value !== "string" || !Number.isFinite(Date.parse(value))) {
    throw new TypeError(`invalid ${field}`);
  }
}
