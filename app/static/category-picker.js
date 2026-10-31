// Search-and-select widget for a FunPay subcategory.
//
// Markup:
//   <div class="category-picker" id="...">
//     <input type="search" class="category-picker-input" />
//     <div class="category-picker-selected" hidden></div>
//     <ul class="category-picker-results" hidden></ul>
//   </div>
//
// Usage: const picker = new CategoryPicker(element, { onChange });
//        picker.value, picker.setCategory(category), picker.clear()

class CategoryPicker {
  static MIN_QUERY_LENGTH = 2;
  static DEBOUNCE_MS = 250;

  static formatLabel(category) {
    const game = category.game;
    const region = game.region ? ` (${game.region})` : "";
    return `${game.name}${region} → ${category.name}`;
  }

  constructor(root, { onChange } = {}) {
    this.root = root;
    this.input = root.querySelector(".category-picker-input");
    this.selected = root.querySelector(".category-picker-selected");
    this.results = root.querySelector(".category-picker-results");
    this.onChange = onChange;
    this.category = null;
    this.disabled = false;
    this.timer = null;
    this.requestId = 0;

    this.input.setAttribute("autocomplete", "off");
    this.input.addEventListener("input", () => this.scheduleSearch());
    this.input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        // Pick the first result instead of submitting the form.
        event.preventDefault();
        this.results.querySelector("button")?.click();
      } else if (event.key === "Escape") {
        this.hideResults();
      }
    });
    document.addEventListener("click", (event) => {
      if (!this.root.contains(event.target)) this.hideResults();
    });

    this.render();
  }

  get value() {
    return this.category ? this.category.id : null;
  }

  setCategory(category) {
    this.category = category || null;
    this.input.value = "";
    this.hideResults();
    this.render();
  }

  clear() {
    this.setCategory(null);
  }

  setDisabled(disabled) {
    this.disabled = disabled;
    this.input.disabled = disabled;
    this.render();
  }

  select(category) {
    this.setCategory(category);
    this.onChange?.(category);
  }

  render() {
    this.selected.replaceChildren();
    this.selected.hidden = this.category === null;
    if (this.category === null) return;

    const label = document.createElement("span");
    label.textContent = CategoryPicker.formatLabel(this.category);
    this.selected.append(label);

    if (!this.category.is_active || !this.category.game.is_active) {
      const warning = document.createElement("span");
      warning.className = "category-picker-warning";
      warning.textContent = "Недоступна на FunPay";
      this.selected.append(warning);
    }

    const clearButton = document.createElement("button");
    clearButton.type = "button";
    clearButton.className = "category-picker-clear";
    clearButton.textContent = "Прибрати";
    clearButton.disabled = this.disabled;
    clearButton.addEventListener("click", () => this.select(null));
    this.selected.append(clearButton);
  }

  scheduleSearch() {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.search(), CategoryPicker.DEBOUNCE_MS);
  }

  async search() {
    const query = this.input.value.trim();

    if (query.length < CategoryPicker.MIN_QUERY_LENGTH) {
      this.hideResults();
      return;
    }

    const requestId = ++this.requestId;
    let items;

    try {
      const params = new URLSearchParams({ q: query, limit: "30" });
      const response = await fetch(`/api/categories?${params}`);
      if (!response.ok) throw new Error();
      items = await response.json();
    } catch {
      this.showMessage("Не вдалося завантажити категорії.");
      return;
    }

    // Ignore responses to outdated queries.
    if (requestId !== this.requestId) return;

    if (!items.length) {
      this.showMessage(
        "Нічого не знайдено. Якщо каталог порожній, синхронізуй його в налаштуваннях.",
      );
      return;
    }

    this.results.replaceChildren();
    for (const item of items) {
      const option = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = CategoryPicker.formatLabel(item);
      button.addEventListener("click", () => this.select(item));
      option.append(button);
      this.results.append(option);
    }
    this.results.hidden = false;
  }

  showMessage(text) {
    const item = document.createElement("li");
    item.className = "category-picker-empty";
    item.textContent = text;
    this.results.replaceChildren(item);
    this.results.hidden = false;
  }

  hideResults() {
    this.results.hidden = true;
    this.results.replaceChildren();
  }
}
