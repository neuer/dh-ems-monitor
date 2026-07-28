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
  // Capture token before clear so logout can still revoke jti (#46).
  const token = getSessionToken();
  const expiring = window.sessionStorage.getItem("dcm.jwt.expiring");
  // Idempotent: once the token is gone and logout already consumed the
  // expiring copy, further 401s are noise and must not re-dispatch.
  if (!token && !expiring) return;
  // Keep the first captured token: it is the session still being revoked.
  if (token && !expiring) {
    window.sessionStorage.setItem("dcm.jwt.expiring", token);
  }
  clearSessionToken();
  window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
}

export function takeExpiringToken() {
  const token = window.sessionStorage.getItem("dcm.jwt.expiring");
  window.sessionStorage.removeItem("dcm.jwt.expiring");
  return token;
}
