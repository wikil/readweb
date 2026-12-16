// Exercise the actual settings event handlers without a browser or network.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";

const script = readFileSync(new URL("../src/readweb/renderer/static/workbench.js", import.meta.url), "utf8");

function element() {
  return {
    value: "", checked: false, listeners: {},
    addEventListener(name, handler) { this.listeners[name] = handler; },
    replaceChildren(...options) { this.value = options[0]?.value ?? ""; },
    add() {},
    querySelector: element,
    showModal() { this.open = true; },
  };
}

for (const oxrEnabled of [false, true]) {
  const nodes = new Map();
  const document = {
    querySelector(id) {
      if (!nodes.has(id)) nodes.set(id, element());
      return nodes.get(id);
    },
    querySelectorAll() { return []; },
  };
  const form = document.querySelector("#engine-settings");
  const fields = form.elements = [];
  for (const key of ["provider", "default_engine", "base_url", "api_key", "max_concurrency",
    "enabled", "allow_background_p2", "acknowledge_privacy"]) {
    fields[key] = element();
    fields.push(fields[key]);
  }
  const config = {
    default_engine: "oxr-api", local_engines: {},
    providers: ["oxr-api", "deepseek-ocr"].map((id, index) => ({
      id, available: index === 0 && oxrEnabled, requires_api_key: index === 1,
      settings: {base_url: "https://ocr.example", max_concurrency: 2},
    })),
  };
  let submitted;
  const fetch = async (url, options) => {
    assert.equal(url, "/api/settings");
    if (options) submitted = JSON.parse(options.body);
    return {ok: true, json: async () => config};
  };
  runInNewContext(script, {
    document, fetch, URL, location: {hash: ""},
    Option: class { constructor(label, value) { this.value = value; } },
  });
  await document.querySelector("#open-settings").listeners.click();
  fields.provider.value = "deepseek-ocr";
  fields.provider.listeners.change();
  fields.enabled.checked = true;
  fields.api_key.value = "synthetic";
  form.listeners.input({target: fields.api_key});
  assert.equal(fields.default_engine.value, "oxr-api");
  fields.acknowledge_privacy.checked = true;
  form.listeners.input({target: fields.acknowledge_privacy});
  const expected = oxrEnabled ? "oxr-api" : "deepseek-ocr";
  assert.equal(fields.default_engine.value, expected);
  await form.listeners.submit({preventDefault() {}});
  assert.equal(submitted.default_engine, expected);
}
