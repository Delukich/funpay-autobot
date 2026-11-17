// Helpers shared by all pages.

// ---------- Translations ----------
// Texts are written in Ukrainian and translated through the catalog in
// window.I18N (see app/core/i18n.py: the same algorithm). A text without a
// translation is shown as it is.
const I18N = window.I18N || { lang: "uk", messages: {} };
const LANG = I18N.lang;
const LOCALE = { uk: "uk-UA", en: "en-GB" }[LANG] || "uk-UA";
const CYRILLIC = /[А-Яа-яІіЇїЄєҐґ]/;
const PLACEHOLDER = /\{(\d+)\}/g;
const escapeRegExp = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const exactMessages = new Map();
const patternMessages = [];
for (const [source, target] of Object.entries(I18N.messages)) {
  if (/\{\d+\}/.test(source)) {
    let regex = "";
    let last = 0;
    for (const match of source.matchAll(PLACEHOLDER)) {
      regex += escapeRegExp(source.slice(last, match.index)) + "([\\s\\S]+?)";
      last = match.index + match[0].length;
    }
    regex += escapeRegExp(source.slice(last));
    patternMessages.push({ regex: new RegExp(`^${regex}$`), target, weight: source.replace(PLACEHOLDER, "").length });
  } else {
    exactMessages.set(source, target);
  }
}
patternMessages.sort((a, b) => b.weight - a.weight);
const translationCache = new Map();

function translateText(text, depth = 0) {
  if (typeof text !== "string" || !text || !CYRILLIC.test(text)) return text;
  if (translationCache.has(text)) return translationCache.get(text);
  const result = translateUncached(text, depth);
  translationCache.set(text, result);
  return result;
}

function translateUncached(text, depth) {
  const core = text.trim();
  if (core !== text) {
    const start = text.indexOf(core);
    return text.slice(0, start) + translateText(core, depth) + text.slice(start + core.length);
  }
  if (exactMessages.has(text)) return exactMessages.get(text);
  if (depth < 3) {
    for (const { regex, target } of patternMessages) {
      const match = regex.exec(text);
      if (match) {
        const args = match.slice(1).map((part) => translateText(part, depth + 1));
        return target.replace(PLACEHOLDER, (whole, index) => (index < args.length ? args[index] : whole));
      }
    }
    for (const separator of ["\n", " · ", ", "]) {
      if (text.includes(separator)) {
        return text.split(separator).map((part) => translateText(part, depth + 1)).join(separator);
      }
    }
  }
  return text;
}

// t("Текст") or t("Показано {0} із {1}", shown, total).
function t(text, ...args) {
  const translated = LANG === "uk" ? text : translateText(text);
  return args.length
    ? translated.replace(PLACEHOLDER, (whole, index) => (index < args.length ? args[index] : whole))
    : translated;
}

// Pages build most of their text in scripts (textContent, append, confirm...).
// In a translated interface these browser calls run the text through the
// catalog, so the page code can stay language-agnostic.
if (LANG !== "uk") {
  const textContent = Object.getOwnPropertyDescriptor(Node.prototype, "textContent");
  Object.defineProperty(Node.prototype, "textContent", {
    ...textContent,
    set(value) {
      textContent.set.call(this, typeof value === "string" ? translateText(value) : value);
    },
  });

  const translateNodes = (nodes) => nodes.map((node) => (typeof node === "string" ? translateText(node) : node));
  for (const prototype of [Element.prototype, DocumentFragment.prototype]) {
    for (const method of ["append", "prepend", "replaceChildren"]) {
      const original = prototype[method];
      prototype[method] = function (...nodes) {
        return original.apply(this, translateNodes(nodes));
      };
    }
  }

  const createTextNode = Document.prototype.createTextNode;
  Document.prototype.createTextNode = function (text) {
    return createTextNode.call(this, translateText(String(text)));
  };

  for (const name of ["confirm", "alert"]) {
    const original = window[name].bind(window);
    window[name] = (message) => original(translateText(String(message)));
  }

  for (const [prototype, property] of [
    [HTMLInputElement.prototype, "placeholder"],
    [HTMLTextAreaElement.prototype, "placeholder"],
    [HTMLElement.prototype, "title"],
  ]) {
    const descriptor = Object.getOwnPropertyDescriptor(prototype, property);
    Object.defineProperty(prototype, property, {
      ...descriptor,
      set(value) {
        descriptor.set.call(this, translateText(String(value)));
      },
    });
  }
}

// Language switch in the menu.
document.addEventListener("DOMContentLoaded", () => {
  for (const button of document.querySelectorAll("[data-language]")) {
    button.addEventListener("click", async () => {
      if (button.dataset.language === LANG) return;
      await fetch("/api/language", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ language: button.dataset.language }),
      });
      location.reload();
    });
  }
});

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
    const error = new Error(message || t("Помилка HTTP {0}.", response.status));
    error.status = response.status;
    throw error;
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
      banner.textContent = t(data.message);
      banner.hidden = false;
    }
  } catch (error) {
    // The banner is only a hint; the page works without it.
  }
}
document.addEventListener("DOMContentLoaded", showSessionBanner);

function setMessage(element, text, kind = "") {
  element.textContent = t(text);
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
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString(LOCALE);
}

// Creates an element: el("td", { className: "x" }, "text", childNode).
function el(tag, props = {}, ...children) {
  const element = document.createElement(tag);
  Object.assign(element, props);
  // Texts shown to the person are translated; ids, classes and values are not.
  for (const name of ["textContent", "placeholder", "title", "ariaLabel"]) {
    if (typeof props[name] === "string") element[name] = t(props[name]);
  }
  for (const child of children) {
    if (child === null || child === undefined) continue;
    element.append(typeof child === "string" ? t(child) : child);
  }
  return element;
}

// Phones: the menu is a row of tabs that scrolls sideways; keep the current page in view.
(function revealCurrentTab() {
  const nav = document.querySelector(".app-sidebar nav");
  const current = nav && nav.querySelector('[aria-current="page"]');
  if (!current || nav.scrollWidth <= nav.clientWidth) return;
  nav.scrollLeft = current.offsetLeft - (nav.clientWidth - current.offsetWidth) / 2;
})();
