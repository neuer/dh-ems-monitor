const HTML_ESCAPES = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

// ECharts tooltips render formatter output as raw HTML. Any string sourced
// from EMS configuration (mapper labels, units, point names) must pass
// through this before interpolation, or a crafted config value becomes
// stored XSS in the monitoring pages.
export function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (char) => HTML_ESCAPES[char]);
}
