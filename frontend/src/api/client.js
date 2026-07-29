import axios from "axios";

import { expireSession, getSessionToken } from "./session.js";

export const apiClient = axios.create({
  baseURL: "/api/v1",
  timeout: 10_000,
  headers: { Accept: "application/json" },
});

apiClient.interceptors.request.use((config) => {
  const token = getSessionToken();
  // An explicit Authorization header (logout revoking the expiring token)
  // always wins over the ambient session token.
  if (token && !config.headers.Authorization) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

apiClient.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error?.response?.status === 401) {
      const url = error.config?.url ?? "";
      // Login/logout 401s are credential feedback, not session expiry;
      // expiring here would loop (logout -> 401 -> expire -> logout).
      if (!url.includes("/auth/login") && !url.includes("/auth/logout")) {
        // A 401 condemns the token the request carried, not whatever token
        // is in session storage now: a slow request sent under the previous
        // token must not expire the session the user has since logged into.
        // Headerless errors (custom adapters in tests) still count as the
        // live session.
        const header = error.config?.headers?.Authorization;
        const token = getSessionToken();
        if (
          typeof header !== "string"
          || (token !== null && header === `Bearer ${token}`)
        ) {
          expireSession();
        }
      }
    }
    return Promise.reject(error);
  },
);
