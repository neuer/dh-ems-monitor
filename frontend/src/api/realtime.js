export const REALTIME_EVENT = "dcm:realtime-event";

export function publishRealtimeEvent(event) {
  window.dispatchEvent(
    new CustomEvent(REALTIME_EVENT, { detail: event }),
  );
}
