const API_BASE = import.meta.env?.VITE_API_BASE_URL || "http://127.0.0.1:8081";

export function parsePageResponse(payload, resource = "Resource") {
  if (!payload || !Array.isArray(payload.items)) {
    throw new Error(`${resource} API response is invalid: expected an "items" array.`);
  }
  return payload;
}

export async function api(path, options = {}, token) {
  const headers = new Headers(options.headers || {});
  headers.set("Accept", "application/json");
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (options.body) headers.set("Content-Type", "application/json");

  const response = await fetch(`${API_BASE}${path}`, { ...options, headers });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: "Request failed" }));
    if (response.status === 401 && headers.has("Authorization") && typeof window !== "undefined") {
      window.dispatchEvent(new Event("store-session-expired"));
    }
    const detail = typeof body.detail === "string"
      ? body.detail
      : Array.isArray(body.detail)
        ? body.detail.map((issue) => issue.msg).join("; ")
        : "Request failed";
    const error = new Error(detail || "Request failed");
    error.status = response.status;
    throw error;
  }
  if (response.status === 204) return null;
  return response.json();
}
