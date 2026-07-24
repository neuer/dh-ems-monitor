const TOKEN_KEY = "dcm.jwt";
export const SESSION_EXPIRED_EVENT = "dcm:session-expired";

export function getSessionToken() {
  return window.sessionStorage.getItem(TOKEN_KEY);
}

export function setSessionToken(token) {
  if (typeof token !== "string" || token.length === 0) {
    throw new TypeError("invalid session token");
  }
  window.sessionStorage.setItem(TOKEN_KEY, token);
}

export function clearSessionToken() {
  window.sessionStorage.removeItem(TOKEN_KEY);
}

export function expireSession() {
  clearSessionToken();
  window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
}
