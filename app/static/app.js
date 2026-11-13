// Helpers shared by all pages.

// Calls the JSON API. Objects in `options.body` are sent as JSON.
// Throws Error with the server's message on a non-2xx response.
async function requestJson(url, options = {}) {
  const init = { ...options };

  if (init.body !== undefined && typeof init.body !== "string") {
    init.body = JSON.stringify(init.body);
    init.headers = { "Content-Type": "application/json", ...(init.headers || {}) };
  }

  const response = await fetch(url, init);

  if (response.status === 204) return null;

  const contentType = response.headers.get("content-type") || "";
  const data = contentType.includes("application/json")
    ? await response.json()
    : null;

  if (!response.ok) {
    const detail = data?.detail;
    const message = Array.isArray(detail)
      ? detail.map((item) => item.msg).join("; ")
      : detail;
    throw new Error(message || `Помилка HTTP ${response.status}.`);
  }

  return data;
}

// Shows a status line; kind is "error", "success" or empty.
// A red banner on every page when FunPay no longer accepts the saved key.
async function showSessionBanner() {
  const banner = document.getElementById("session-banner");
  if (!banner) return;
  try {
    const response = await fetch("/api/settings/funpay/session");
    const data = await response.json();
    if (data.ok === false) {
      banner.textContent = data.message;
      banner.hidden = false;
    }
  } catch (error) {
    // The banner is only a hint; the page works without it.
  }
}
document.addEventListener("DOMContentLoaded", showSessionBanner);

function setMessage(element, text, kind = "") {
  element.textContent = text;
  element.classList.toggle("is-error", kind === "error");
  element.classList.toggle("is-success", kind === "success");
}

function formatMoney(value, currency = "") {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return `${amount.toFixed(2)} ${currency}`.trim();
}

function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("uk-UA");
}

// Creates an element: el("td", { className: "x" }, "text", childNode).
function el(tag, props = {}, ...children) {
  const element = document.createElement(tag);
  Object.assign(element, props);
  for (const child of children) {
    if (child !== null && child !== undefined) element.append(child);
  }
  return element;
}
