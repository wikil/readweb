async function json(url, options) {
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "请求失败");
  return result;
}

const post = (url, body) => json(url, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

const login = document.querySelector("#login-form");
login?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const status = document.querySelector("#login-status");
  try {
    await post("/login", { token: new FormData(login).get("token") });
    location.replace("/");
  } catch (error) {
    status.textContent = error.message;
  }
});

const zone = document.querySelector("#upload-zone");
if (zone) {
  const input = zone.querySelector("input");
  const status = document.querySelector("#upload-status");
  let uploading = false;
  async function upload(file) {
    if (!file || uploading) return;
    uploading = true;
    status.textContent = "正在导入 PDF…";
    try {
      const result = await json("/api/docs", {
        method: "POST",
        headers: { "Content-Type": "application/pdf", "X-Filename": encodeURIComponent(file.name) },
        body: file,
      });
      location.assign(result.url);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      input.value = "";
      uploading = false;
    }
  }
  input.addEventListener("change", () => upload(input.files[0]));
  for (const type of ["dragenter", "dragover", "dragleave", "drop"]) {
    zone.addEventListener(type, (event) => {
      event.preventDefault();
      zone.classList.toggle("dragging", type === "dragenter" || type === "dragover");
      if (type === "drop") upload(event.dataTransfer.files[0]);
    });
  }

  for (const button of document.querySelectorAll(".delete-book")) {
    button.addEventListener("click", async () => {
      if (!confirm("删除此文档及其本地解析结果？")) return;
      try {
        await json("/api/docs/" + button.dataset.doc, { method: "DELETE" });
        button.closest("li").remove();
      } catch (error) {
        status.textContent = error.message;
      }
    });
  }

  const dialog = document.querySelector("#settings");
  const form = document.querySelector("#engine-settings");
  const fields = form.elements;
  const settingsStatus = document.querySelector("#settings-status");
  function fill(value) {
    fields.enabled.checked = value.enabled;
    fields.base_url.value = value.base_url;
    fields.api_key.value = "";
    fields.api_key.placeholder = value.api_key_tail || "可选";
    fields.max_concurrency.value = value.max_concurrency;
    fields.allow_background_p2.checked = value.allow_background_p2;
    fields.acknowledge_privacy.checked = Boolean(value.privacy_acknowledged_at);
  }
  async function openSettings() {
    if (!dialog.open) dialog.showModal();
    try {
      fill(await json("/api/settings"));
    } catch (error) {
      settingsStatus.textContent = error.message;
    }
  }
  document.querySelector("#open-settings").addEventListener("click", openSettings);
  if (location.hash === "#settings") openSettings();
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const body = {
      enabled: fields.enabled.checked,
      base_url: fields.base_url.value,
      max_concurrency: Number(fields.max_concurrency.value),
      allow_background_p2: fields.allow_background_p2.checked,
      acknowledge_privacy: fields.acknowledge_privacy.checked,
    };
    if (fields.api_key.value) body.api_key = fields.api_key.value;
    try {
      const value = await post("/api/settings", body);
      fill(value);
      settingsStatus.textContent = value.revoked_pinned_jobs
        ? `设置已保存，${value.revoked_pinned_jobs} 个手动解析任务已停止。请在阅读页重新提交。`
        : value.enabled && !value.privacy_acknowledged_at
        ? "端点已更新。请确认新地址的隐私设置后再次保存。" : "设置已保存";
    } catch (error) {
      settingsStatus.textContent = error.message;
    }
  });
  document.querySelector("#test-engine").addEventListener("click", async () => {
    settingsStatus.textContent = "正在测试已保存的服务地址…";
    try {
      const result = await post("/api/settings/test-engine", {});
      settingsStatus.textContent = result.ok ? "连接成功" : "服务未能解析测试图片";
    } catch (error) {
      settingsStatus.textContent = error.message;
    }
  });
}
