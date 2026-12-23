import { preserveReadingPosition } from "./reader_layout.mjs";

const THEME_KEY = "readweb-theme";
const FONT_SIZE_KEY = "readweb-font-size";
const MEASURE_KEY = "readweb-measure";

const THEMES = ["system", "light", "dark"];
const FONT_SIZES = ["16px", "18px", "20px", "22px"];
const MEASURES = ["58ch", "66ch", "74ch"];

const darkMedia = matchMedia("(prefers-color-scheme: dark)");

function read(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}

function save(key, value) {
  try {
    if (value == null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {}
}

export function getThemePreference() {
  const value = read(THEME_KEY);
  return THEMES.includes(value) ? value : "system";
}

export function effectiveTheme(pref = getThemePreference()) {
  if (pref === "dark" || pref === "light") return pref;
  return darkMedia.matches ? "dark" : "light";
}

export function applyTheme(theme) {
  const next = THEMES.includes(theme) ? theme : "system";
  const root = document.documentElement;
  if (next === "system") {
    delete root.dataset.theme;
    root.style.colorScheme = "light dark";
  } else {
    root.dataset.theme = next;
    root.style.colorScheme = next;
  }
  const effective = effectiveTheme(next);
  document.dispatchEvent(new CustomEvent("readweb:theme", {
    detail: { theme: next, effective },
  }));
  return next;
}

export function getFontSizePreference() {
  const value = read(FONT_SIZE_KEY);
  return FONT_SIZES.includes(value) ? value : "18px";
}

export function getMeasurePreference() {
  const value = read(MEASURE_KEY);
  return MEASURES.includes(value) ? value : "66ch";
}

function applyTypography({ fontSize, measure }) {
  const root = document.documentElement;
  if (fontSize && FONT_SIZES.includes(fontSize)) {
    root.style.setProperty("--reader-font-size", fontSize);
  }
  if (measure && MEASURES.includes(measure)) {
    root.style.setProperty("--reader-measure", measure);
  }
}

export function applyStoredPrefs() {
  applyTheme(getThemePreference());
  const fontSize = read(FONT_SIZE_KEY);
  const measure = read(MEASURE_KEY);
  applyTypography({
    fontSize: FONT_SIZES.includes(fontSize) ? fontSize : null,
    measure: MEASURES.includes(measure) ? measure : null,
  });
}

function positionPopover(popover, trigger) {
  const rect = trigger.getBoundingClientRect();
  const width = popover.offsetWidth || 260;
  const left = Math.max(8, Math.min(rect.right - width, innerWidth - width - 8));
  popover.style.left = left + "px";
  popover.style.top = Math.min(innerHeight - 16, rect.bottom + 6) + "px";
}

export function startPrefs({ triggerSelector = "#prefs-toggle", panelSelector = "#prefs-popover" } = {}) {
  const panel = document.querySelector(panelSelector);
  const trigger = document.querySelector(triggerSelector);
  if (!panel) return null;

  let currentTheme = getThemePreference();
  let currentSize = read(FONT_SIZE_KEY);
  if (!FONT_SIZES.includes(currentSize)) currentSize = "18px";
  let currentMeasure = read(MEASURE_KEY);
  if (!MEASURES.includes(currentMeasure)) currentMeasure = "66ch";

  function syncButtons() {
    for (const btn of panel.querySelectorAll("[data-pref-theme]")) {
      btn.setAttribute("aria-pressed", String(btn.dataset.prefTheme === currentTheme));
    }
    for (const btn of panel.querySelectorAll("[data-pref-size]")) {
      btn.setAttribute("aria-pressed", String(btn.dataset.prefSize === currentSize));
    }
    for (const btn of panel.querySelectorAll("[data-pref-measure]")) {
      btn.setAttribute("aria-pressed", String(btn.dataset.prefMeasure === currentMeasure));
    }
  }

  function setTheme(value) {
    currentTheme = applyTheme(value);
    save(THEME_KEY, currentTheme === "system" ? null : currentTheme);
    syncButtons();
  }

  function setSize(value) {
    if (!FONT_SIZES.includes(value)) return;
    currentSize = value;
    save(FONT_SIZE_KEY, value === "18px" ? null : value);
    preserveReadingPosition(() => {
      applyTypography({ fontSize: value });
    });
    syncButtons();
    document.dispatchEvent(new CustomEvent("readweb:layout", { detail: { prefs: true } }));
  }

  function setMeasure(value) {
    if (!MEASURES.includes(value)) return;
    currentMeasure = value;
    save(MEASURE_KEY, value === "66ch" ? null : value);
    preserveReadingPosition(() => {
      applyTypography({ measure: value });
    });
    syncButtons();
    document.dispatchEvent(new CustomEvent("readweb:layout", { detail: { prefs: true } }));
  }

  function open(anchorEl = trigger) {
    syncButtons();
    if (panel.popover && !panel.matches(":popover-open")) {
      panel.showPopover();
    } else if (!panel.popover) {
      panel.hidden = false;
    }
    if (anchorEl) positionPopover(panel, anchorEl);
  }

  panel.addEventListener("click", (event) => {
    const btn = event.target.closest("button");
    if (!btn) return;
    if (btn.dataset.prefTheme) setTheme(btn.dataset.prefTheme);
    if (btn.dataset.prefSize) setSize(btn.dataset.prefSize);
    if (btn.dataset.prefMeasure) setMeasure(btn.dataset.prefMeasure);
  });

  if (trigger) {
    trigger.addEventListener("click", () => {
      if (panel.matches(":popover-open")) {
        panel.hidePopover();
      } else {
        open(trigger);
      }
    });
    panel.addEventListener("beforetoggle", (event) => {
      trigger.setAttribute("aria-expanded", String(event.newState === "open"));
    });
  }

  darkMedia.addEventListener("change", () => {
    if (currentTheme === "system") {
      document.dispatchEvent(new CustomEvent("readweb:theme", {
        detail: { theme: "system", effective: effectiveTheme("system") },
      }));
    }
  });

  applyTheme(currentTheme);
  if (FONT_SIZES.includes(read(FONT_SIZE_KEY))) applyTypography({ fontSize: currentSize });
  if (MEASURES.includes(read(MEASURE_KEY))) applyTypography({ measure: currentMeasure });
  syncButtons();

  return { open, setTheme, setSize, setMeasure };
}
