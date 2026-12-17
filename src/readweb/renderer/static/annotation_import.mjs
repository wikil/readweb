// Shared by the shelf and the reader. Never retry a hash conflict silently.
export async function importAnnotations(doc, file) {
  if (!file) return;
  const url = "/api/docs/" + doc + "/annotations/import";
  const options = { method: "POST", headers: { "Content-Type": "application/json" }, body: file };
  let response = await fetch(url, options);
  if (response.status === 409) {
    const { detail } = await response.json();
    if (!confirm("文件与当前书籍的 SHA-256 不同。\n当前 " + detail.expected +
        "\n导入 " + detail.received + "\n请确认是同一本书。继续导入可能无法定位部分引文。")) return;
    response = await fetch(url + "?allow_hash_mismatch=true", options);
  }
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "导入失败");
  const channel = new BroadcastChannel("readweb-ann:" + doc);
  channel.postMessage("refresh");
  channel.close();
  return `已导入 ${result.imported} 条，更新 ${result.updated} 条，跳过 ${result.skipped} 条（冲突 ${result.conflicts} 条）`;
}
