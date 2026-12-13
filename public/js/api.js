// Shared helpers for every page: token storage, API calls, and formatting.
const GOL = (() => {
  const TOKEN_KEY = "gol_token";

  const getToken = () => localStorage.getItem(TOKEN_KEY);
  const setToken = (token) => localStorage.setItem(TOKEN_KEY, token);
  const clearToken = () => localStorage.removeItem(TOKEN_KEY);

  const money = (n) => `KSh ${Number(n || 0).toLocaleString("en-KE")}`;

  const fmtDate = (iso) =>
    iso ? new Date(iso).toLocaleDateString("en-KE", { day: "numeric", month: "short", year: "numeric" }) : "";

  const esc = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));

  async function api(path, { method = "GET", body, auth = true } = {}) {
    const headers = { "Content-Type": "application/json" };
    const token = getToken();
    if (auth && token) headers.Authorization = `Bearer ${token}`;

    const res = await fetch(`/api${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await res.json().catch(() => null);

    if (!res.ok) {
      let message = `Request failed (${res.status})`;
      if (data && typeof data.detail === "string") message = data.detail;
      else if (data && Array.isArray(data.detail)) message = data.detail.map((d) => d.msg).join("; ");
      const error = new Error(message);
      error.status = res.status;
      throw error;
    }
    return data;
  }

  // Returns the /me payload, or redirects to the login page when there is no valid session.
  async function loadSession() {
    if (!getToken()) {
      location.replace("/login");
      return null;
    }
    try {
      return await api("/me");
    } catch (error) {
      if (error.status === 401) {
        clearToken();
        location.replace("/login");
        return null;
      }
      throw error;
    }
  }

  function logout() {
    clearToken();
    location.replace("/login");
  }

  function showMessage(el, text, kind = "error") {
    el.textContent = text || "";
    el.className = `alert alert-${kind}`;
    el.hidden = !text;
  }

  return { api, getToken, setToken, clearToken, loadSession, logout, money, fmtDate, esc, showMessage };
})();
