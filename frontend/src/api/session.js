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
  if (token) {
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
