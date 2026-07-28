import { apiClient } from "./client.js";

export async function authenticate(username, password) {
  const response = await apiClient.post("/auth/login", {
    username,
    password,
  });
  const payload = response.data;
  if (
    !payload ||
    typeof payload.token !== "string" ||
    payload.token.length === 0
  ) {
    throw new TypeError("invalid authentication response");
  }
  return {
    token: payload.token,
    user: normalizeUser(payload.user),
  };
}

export async function fetchCurrentUser() {
  const response = await apiClient.get("/auth/me");
  return normalizeUser(response.data);
}

export async function revokeSession(token) {
  // No token means nothing to revoke; the backend answers 401 anyway.
  if (typeof token !== "string" || token.length === 0) return;
  try {
    await apiClient.post("/auth/logout", null, {
      headers: { Authorization: `Bearer ${token}` },
    });
  } catch {
    // Best-effort server revoke; client always clears local token.
  }
}

function normalizeUser(user) {
  if (
    !user ||
    typeof user.username !== "string" ||
    typeof user.display_name !== "string" ||
    !["admin", "viewer"].includes(user.role)
  ) {
    throw new TypeError("invalid user response");
  }
  return { ...user };
}
