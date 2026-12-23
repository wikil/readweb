// Shelf & Login client logic. Engine settings dialog lives in engine_settings.mjs.
import { initEngineSettings, initEngineSwitcher } from "./engine_settings.mjs";

async function json(url, options) {
  const response = await fetch(url, options);
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "请求失败");
  return result;
}

const post = (url, body) => json(url, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

// Login page
const login = document.querySelector("#login-form");
login?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const status = document.querySelector("#login-status");
  try {
    await post("/login", { token: new FormData(login).get("token") });
    location.replace("/");
  } catch (error) {
    if (status) status.textContent = error.message;
  }
});

// Library Shelf
const shelfRoot = document.querySelector("[data-shelf-root]");
if (shelfRoot) {
  const statusBar = document.querySelector("#upload-status-bar");
  const statusText = document.querySelector("#upload-status");
  const progressTrack = document.querySelector("#upload-progress-track");
  const progressFill = document.querySelector("#upload-progress-fill");
  const dropOverlay = document.querySelector("#drop-overlay");
  const fileInputs = [...document.querySelectorAll('input[type="file"][accept*="pdf"]')];

  function showStatus(text, { tone = "", progress = null } = {}) {
    if (statusText) statusText.textContent = text || "";
    if (statusBar) {
      statusBar.hidden = !text;
      statusBar.dataset.tone = tone;
    }
    if (progressTrack && progressFill) {
      if (progress === null) {
        progressTrack.hidden = true;
        progressFill.style.width = "0%";
      } else {
        progressTrack.hidden = false;
        progressFill.style.width = `${Math.max(0, Math.min(100, progress))}%`;
      }
    }
  }

  // Close open <details class="ui-menu-wrap"> when clicking outside or pressing Escape
  document.addEventListener("click", (event) => {
    for (const menu of document.querySelectorAll("details.ui-menu-wrap[open]")) {
      if (!menu.contains(event.target)) menu.open = false;
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    for (const menu of document.querySelectorAll("details.ui-menu-wrap[open]")) {
      menu.open = false;
    }
  });

  // Logout (private auth mode)
  const logoutBtn = document.querySelector("#logout-btn");
  logoutBtn?.addEventListener("click", async () => {
    try {
      await fetch("/logout", { method: "POST" });
    } finally {
      location.replace("/login");
    }
  });

  // Engine settings dialog + quick-switcher dropdown + status capsule sync
  const shelfMenu = document.querySelector("#shelf-menu");
  const engineController = initEngineSettings({
    autoOpenHash: true,
    triggers: [],
    onSaved(_config, info) {
      // Keep empty-shelf step 1 synced without requiring a reload
      const step1 = document.querySelector(".empty-step");
      if (step1 && info.enabledFirst) {
        step1.dataset.done = "true";
        const num = step1.querySelector(".empty-step-num");
        const title = step1.querySelector(".empty-step-title");
        const btn = step1.querySelector("[data-open-settings]");
        if (num) num.textContent = "✓";
        if (title) title.textContent = "已开启识别服务";
        if (btn) {
          btn.textContent = "管理服务";
          btn.className = "btn-secondary btn-sm";
        }
      }
    },
  });
  const engineSwitcher = initEngineSwitcher({
    engineController,
    onOpenMenu() {
      if (shelfMenu) shelfMenu.open = false;
    },
    onError(error) {
      showStatus(error?.message || "切换识别服务失败，请重试。", { tone: "error" });
    },
    onMigrated() {
      showStatus("已同步更新书架中其他书籍的默认识别服务。", { tone: "ok" });
    },
  });
  shelfMenu?.addEventListener("toggle", () => {
    if (shelfMenu.open) engineSwitcher?.close();
  });
  for (const btn of document.querySelectorAll("[data-open-settings]")) {
    btn.addEventListener("click", () => engineController?.open());
  }

  // Upload queue using XHR for real upload progress
  let importing = false;

  function uploadOne(file, index, total) {
    const prefix = total > 1 ? `(${index + 1}/${total}) ` : "";
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/docs");
      xhr.setRequestHeader("Content-Type", "application/pdf");
      xhr.setRequestHeader("X-Filename", encodeURIComponent(file.name));
      xhr.upload.addEventListener("progress", (event) => {
        if (!event.lengthComputable) return;
        const pct = Math.round((event.loaded / event.total) * 100);
        if (pct >= 100) {
          showStatus(`${prefix}正在读取目录与页面信息…`, { progress: 100 });
        } else {
          showStatus(`${prefix}上传中 ${pct}% · ${file.name}`, { progress: pct });
        }
      });
      xhr.upload.addEventListener("load", () => {
        showStatus(`${prefix}正在读取目录与页面信息…`, { progress: 100 });
      });
      xhr.addEventListener("load", () => {
        let data = {};
        try {
          data = JSON.parse(xhr.responseText || "{}");
        } catch { /* ignore */ }
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(data);
        } else {
          reject(new Error(typeof data.detail === "string" ? data.detail : `导入失败（HTTP ${xhr.status}）`));
        }
      });
      xhr.addEventListener("error", () => reject(new Error("网络错误，导入失败。")));
      xhr.addEventListener("abort", () => reject(new Error("已取消导入。")));
      showStatus(`${prefix}准备上传 · ${file.name}`, { progress: 0 });
      xhr.send(file);
    });
  }

  async function importFiles(fileList) {
    const files = [...(fileList || [])].filter(f =>
      f && (f.type === "application/pdf" || /\.pdf$/i.test(f.name))
    );
    if (!files.length) {
      if (fileList?.length) showStatus("请选择 PDF 文件。", { tone: "error" });
      return;
    }
    if (importing) return;
    importing = true;
    const errors = [];
    let lastResult = null;
    let succeeded = 0;
    try {
      for (let i = 0; i < files.length; i++) {
        try {
          lastResult = await uploadOne(files[i], i, files.length);
          succeeded += 1;
        } catch (error) {
          errors.push(`${files[i].name}：${error.message}`);
        }
      }
      if (files.length === 1 && lastResult?.url && !errors.length) {
        location.assign(lastResult.url);
        return;
      }
      if (errors.length) {
        showStatus(`成功导入 ${succeeded} 本，${errors.length} 本失败（${errors.join("；")}）`, {
          tone: "error",
          progress: null,
        });
      } else {
        showStatus(`已成功导入 ${succeeded} 本 PDF，正在刷新书架…`, {
          tone: "ok",
          progress: null,
        });
        location.reload();
      }
    } finally {
      importing = false;
      for (const input of fileInputs) input.value = "";
    }
  }

  for (const input of fileInputs) {
    input.addEventListener("change", () => importFiles(input.files));
  }

  // Full-window drag-and-drop overlay (prevents browser replacing page with PDF)
  let dragDepth = 0;
  function hasFiles(event) {
    return event.dataTransfer?.types && [...event.dataTransfer.types].includes("Files");
  }
  window.addEventListener("dragenter", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    dragDepth += 1;
    if (dropOverlay) dropOverlay.hidden = false;
  });
  window.addEventListener("dragover", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
  });
  window.addEventListener("dragleave", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0 && dropOverlay) dropOverlay.hidden = true;
  });
  window.addEventListener("drop", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    dragDepth = 0;
    if (dropOverlay) dropOverlay.hidden = true;
    importFiles(event.dataTransfer.files);
  });

  // Instant title search (> 6 books)
  const searchInput = document.querySelector("#shelf-search");
  const grid = document.querySelector("#shelf-grid");
  const searchEmpty = document.querySelector("#shelf-search-empty");
  searchInput?.addEventListener("input", () => {
    const query = searchInput.value.trim().toLowerCase();
    let visible = 0;
    for (const card of grid?.querySelectorAll(".shelf-card") || []) {
      const match = !query || (card.dataset.title || "").includes(query);
      card.hidden = !match;
      if (match) visible += 1;
    }
    if (searchEmpty) searchEmpty.hidden = visible > 0;
  });

  // Import notes JSON from card menu
  for (const field of document.querySelectorAll(".notes-import input")) {
    field.onchange = async () => {
      const menu = field.closest("details.ui-menu-wrap");
      if (menu) menu.open = false;
      try {
        const { importAnnotations } = await import("./annotation_import.mjs");
        const msg = await importAnnotations(field.dataset.doc, field.files[0]);
        if (msg) showStatus(msg, { tone: "ok" });
      } catch (error) {
        showStatus(error.message, { tone: "error" });
      } finally {
        field.value = "";
      }
    };
  }

  // Delete book dialog
  const warning = document.querySelector("#delete-dialog");
  for (const button of document.querySelectorAll(".delete-book")) {
    button.addEventListener("click", async () => {
      const menu = button.closest("details.ui-menu-wrap");
      if (menu) menu.open = false;
      const docId = button.dataset.doc;
      const url = "/api/docs/" + docId;
      try {
        const { total } = await json(url + "/annotations");
        if (!warning || warning.open) return;
        const card = button.closest(".shelf-card");
        const titleEl = warning.querySelector("#delete-dialog-book");
        const descEl = warning.querySelector("#delete-dialog-desc");
        const link = warning.querySelector("#delete-dialog-export");
        if (titleEl) titleEl.textContent = card?.querySelector(".shelf-card-title")?.textContent?.trim() || "";
        if (descEl) {
          descEl.textContent = total
            ? `该书包含 ${total} 条高亮或笔记，删除后不可恢复。`
            : "确认删除此文档及其本地解析结果？";
        }
        if (link) {
          link.hidden = !total;
          link.href = url + "/annotations/export?format=markdown";
        }
        warning.returnValue = "";
        warning.onclose = async () => {
          if (warning.returnValue !== "delete") return;
          try {
            await json(url, { method: "DELETE" });
            card?.remove();
            const remaining = document.querySelectorAll(".shelf-card").length;
            const heading = document.querySelector("#all-books-heading");
            if (heading) heading.textContent = `全部书籍（${remaining}）`;
            const spotlightLink = document.querySelector(".spotlight-cover");
            if (remaining === 0 || (spotlightLink && spotlightLink.getAttribute("href")?.includes(`/read/${docId}`))) {
              location.reload();
              return;
            }
            showStatus("已删除文档。", { tone: "ok" });
          } catch (error) {
            showStatus(error.message, { tone: "error" });
          }
        };
        warning.showModal();
      } catch (error) {
        showStatus(error.message, { tone: "error" });
      }
    });
  }
}
