// Apply the browser's choice before the first stylesheet or a sign-in request.
(() => {
  "use strict";
  const key = "cirno.theme";
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  const pickers = [];
  const valid = value => ["light", "dark"].includes(value) ? value : "system";
  let choice = valid(document.documentElement.dataset.initialTheme);
  try {
    choice = valid(localStorage.getItem(key));
  } catch {
    // Storage may be disabled. Switching still works within the current tab.
  }

  function apply() {
    const resolved = choice === "system" ? (system.matches ? "dark" : "light") : choice;
    const root = document.documentElement;
    if (root.dataset.theme && root.dataset.theme !== resolved) {
      // The original buttons animate on hover. Swap their palette in the
      // same frame as the page so labels stay legible during the change.
      root.classList.add("themeSwap");
      requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove("themeSwap")));
    }
    root.dataset.theme = resolved;
    for (const picker of pickers) {
      const select = picker.querySelector("select");
      select.value = choice;
      picker.querySelector("use").setAttribute("href", "#theme-" + choice);
      picker.title = "外观 · " + select.selectedOptions[0].textContent;
    }
  }
  apply();
  if (system.addEventListener) system.addEventListener("change", apply);
  else system.addListener(apply);
  window.addEventListener("storage", event => {
    if (event.key !== key && event.key !== null) return;
    choice = valid(event.newValue);
    apply();
  });

  document.addEventListener("DOMContentLoaded", () => {
    const template = document.getElementById("themeControl");
    for (const picker of document.querySelectorAll(".themePicker")) {
      picker.append(template.content.cloneNode(true));
      pickers.push(picker);
      picker.querySelector("select").addEventListener("change", event => {
        choice = valid(event.target.value);
        apply();
        try {
          localStorage.setItem(key, choice);
        } catch {
          // Private browsing can allow reads but refuse writes.
        }
      });
    }
    apply();
  });
})();
