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

// FunPay account currency (every offer price on FunPay is in it).
function accountCurrency() {
  return (window.PRICE_CONTEXT && window.PRICE_CONTEXT.currency) || "";
}

function priceMultiplier() {
  const value = Number(window.PRICE_CONTEXT && window.PRICE_CONTEXT.multiplier);
  return Number.isFinite(value) && value > 0 ? value : 1;
}

// "12345.6" -> "12 345.6" (narrow no-break spaces between thousands).
function groupThousands(text) {
  const [whole, fraction] = String(text).split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, "\u202f");
  return fraction === undefined ? grouped : `${grouped}.${fraction}`;
}

// Whole numbers for counters: 27190 -> "27 190".
function formatCount(value) {
  const number = Number(value);
  return Number.isFinite(number) ? groupThousands(String(Math.round(number))) : "—";
}

// Without an explicit currency the account currency is shown.
function formatMoney(value, currency = "") {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return "—";
  return `${groupThousands(amount.toFixed(2))} ${currency || accountCurrency()}`.trim();
}

// "(₽)" for price labels; empty while the currency is unknown.
function currencySuffix() {
  const currency = accountCurrency();
  return currency ? ` (${currency})` : "";
}

document.addEventListener("DOMContentLoaded", () => {
  for (const label of document.querySelectorAll("[data-currency-label]")) {
    label.textContent = currencySuffix();
  }
});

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
