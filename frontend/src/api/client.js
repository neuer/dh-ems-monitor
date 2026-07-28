import axios from "axios";

import { expireSession, getSessionToken } from "./session.js";

export const apiClient = axios.create({
  baseURL: "/api/v1",
  timeout: 10_000,
  headers: { Accept: "application/json" },
});

apiClient.interceptors.request.use((config) => {
  const token = getSessionToken();
  if (token) config.headers.Authorization = `Bearer ${token}`;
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
        expireSession();
      }
    }
    return Promise.reject(error);
  },
);
