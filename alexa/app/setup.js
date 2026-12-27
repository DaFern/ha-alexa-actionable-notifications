"use strict";
const el = id => document.getElementById(id);
const steps = [...document.querySelectorAll("section")];
const tabs = [...document.querySelectorAll("nav button")];
let current = 0, app, model, draft, applying = false;

async function copyText(code) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(code.textContent);
      return true;
    } catch { /* Embedded browsers may deny the modern clipboard API. */ }
  }
  // Local HTTP often lacks navigator.clipboard. Keep this fallback in the
  // click handler, with a real selection for manual copying if denied.
  const selection = window.getSelection();
  const range = document.createRange();
  range.selectNodeContents(code);
  selection.removeAllRanges();
  selection.addRange(range);
  try {
    if (document.execCommand("copy")) {
      selection.removeAllRanges();
      return true;
    }
  } catch { /* Leave the value selected. */ }
  return false;
}

function block(parent, label, value) {
  const row = document.createElement("div");
  row.className = "snippet";
  const title = document.createElement("strong");
  title.textContent = label;
  const code = document.createElement("pre");
  code.textContent = value;
  const copy = document.createElement("button");
  const hint = document.createElement("small");
  hint.setAttribute("role", "status");
  copy.textContent = "Copy";
  copy.setAttribute("aria-label", "Copy " + label);
  let reset;
  copy.onclick = async () => {
    clearTimeout(reset);
    const copied = await copyText(code);
    copy.classList.toggle("success", copied);
    copy.textContent = copied ? "✓ Copied" : "Copy";
    hint.textContent = copied ? "" : "Automatic copy blocked. Press Ctrl+C or ⌘C, or touch and hold the text and choose Copy.";
    copy.setAttribute("aria-label", (copied ? "Copied " : "Copy ") + label);
    reset = setTimeout(() => {
      copy.classList.remove("success");
      copy.textContent = "Copy";
      copy.setAttribute("aria-label", "Copy " + label);
    }, 2400);
  };
  row.append(copy, title, code, hint);
  el(parent).append(row);
}

function showLocale() {
  const locale = el("locale").value;
  const label = app.locales[locale];
  el("primaryLocale").textContent = label || "the Echo language selected above";
  el("reviewLocale").textContent = label ? `${label} · ${locale}` : "Choose an Echo language above";
  el("modelLocale").textContent = el("editorLocale").textContent = label || "";
  el("modelFile").textContent = `${locale}.json`;
  el("download").textContent = `Download ${locale}.json ↓`;
}

function showClient() {
  el("client").replaceChildren();
  const region = el("region").value;
  if (region) block("client", "Client ID", region);
}

function prepare() {
  if (!el("locale").value) return ["locale", "Choose the language set on your Echo."];
  const options = {
    skill_id: el("skill_id").value.trim(),
    ha_url: el("ha_url").value.trim().toLowerCase().replace(/\/+$/, ""),
    invocation_name: el("invocation_name").value.trim().toLowerCase(),
    backend: el("backend").value,
  };
  const {skill_id, ha_url, invocation_name, backend} = options;
  if (!/^amzn1\.ask\.skill\.[a-zA-Z0-9-]{1,128}$/.test(skill_id))
    return ["skill_id", "Paste the skill ID from the Alexa Developer Console."];
  if (!/^https:\/\/(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(?::443)?$/.test(ha_url))
    return ["ha_url", "Enter an HTTPS address like https://ha.example.org, without a path."];
  if (!/^[a-z][a-z0-9 ]{1,59}$/.test(invocation_name) || invocation_name.includes("  "))
    return ["invocation_name", "Use 2–60 letters, numbers and single spaces for the invocation name, starting with a letter."];
  model.interactionModel.languageModel.invocationName = invocation_name;
  el("modelName").textContent = invocation_name;
  for (const id of ["endpoint", "proxy", "oauth", "config"]) el(id).replaceChildren();
  block("endpoint", "Skill endpoint", ha_url + app.path);
  block("proxy", "NGINX location", `location = ${app.path} {
    limit_except POST { deny all; }
    client_max_body_size 256k;
    proxy_pass http://${app.hostname}:8590;
}`);
  block("oauth", "Authorization URI", ha_url + "/auth/authorize");
  block("oauth", "Access token URI", ha_url + "/auth/token");
  showClient();
  block("config", "App configuration", Object.entries(options)
    .map(([key, value]) => `${key}: ${JSON.stringify(value)}`).join("\n"));
  el("reviewId").textContent = skill_id;
  el("reviewUrl").textContent = ha_url;
  el("reviewName").textContent = invocation_name;
  el("reviewBackend").textContent = el("backend").selectedOptions[0].textContent;
  draft = options;
}

function matches(settings, options) {
  return settings.configured && Object.entries(options).every(([k, v]) => settings.options[k] === v);
}

function report(settings) {
  el("status").textContent = !settings.running ? "Listener unavailable" :
    settings.configured ? "App configured · See test results in step 6" : "Setup required";
  const checks = {
    running: [settings.running, "Running", "Listener unavailable"],
    configured: [settings.configured, "Loaded", "Setup required"],
    signed: [settings.evidence.includes("signed"), "Signed request received", "Waiting for Alexa"],
    linked: [settings.evidence.includes("linked"), "Question claimed", "Waiting for a question"],
    answered: [settings.evidence.includes("answered"), "Answer delivered", "Waiting for a reply"],
  };
  for (const [id, [ok, success, waiting]] of Object.entries(checks)) {
    el(id).textContent = ok ? "✓ " + success : waiting;
    el(id).classList.toggle("success", ok);
  }
  el("trial").hidden = settings.options.backend !== "alexa_actionable_notifications";
  el("otherTrial").hidden = !el("trial").hidden;
  el("freshness").textContent = "";
}

function show(index) {
  if (!app || !model || applying) return;
  // Returning users can test the running configuration without reselecting
  // console-only choices (language and region).
  if (index === 5 && !app.configured) index = 4;
  let error = index && index !== 5 ? prepare() : null;
  if (error) index = 0;
  if (index === 4 && !el("region").value) {
    index = 3;
    error = ["region", "Choose your Amazon account region to see the Client ID."];
  }
  if (index !== 3) el("secret").replaceChildren();
  current = index;
  tabs.forEach((tab, i) => {
    tab.setAttribute("aria-current", i === index ? "step" : "false");
    steps[i].hidden = i !== index;
  });
  el("back").hidden = index === 0;
  el("next").hidden = index === 5 || (index === 4 && !matches(app, draft));
  el("next").textContent = index === 4 ? "Test →" : "Next →";
  if (index === 4) {
    const same = matches(app, draft);
    el("apply").disabled = same || app.apply_state !== "idle";
    el("progress").textContent = messages[app.apply_state] ||
      (same ? "These settings are already loaded. Continue to Test." : "");
  }
  if (index === 5) refreshChecks();
  if (error) {
    const [id, message] = error;
    const field = el(id);
    field.setCustomValidity(message);
    field.reportValidity();
    field.setCustomValidity("");
  } else window.scrollTo(0, 0);
}

async function load(path, options = {}) {
  const result = await fetch(path, {cache: "no-store", redirect: "error",
    signal: AbortSignal.timeout(10000), ...options});
  if (!result.ok) throw new Error();
  return result.json();
}

const messages = {
  conflict: "Settings changed outside this guide. Review Configuration in Home Assistant and restart the app to load the current settings.",
  unavailable: "Couldn’t read Supervisor settings. Use Advanced for manual setup.",
  busy: "Another save is in progress. Reopen the guide after the restart.",
  unconfirmed: "Save not confirmed. Check the app’s Configuration tab before trying again.",
  restarting: "Saved. Waiting for the notifications app to restart…",
  restart_unconfirmed: "Settings saved. Restart not confirmed. Check the app in Home Assistant and restart it if needed.",
};

async function refreshChecks() {
  el("refresh").disabled = true;
  try {
    const updated = await load("./settings.json");
    if (updated.boot !== app.boot) {
      el("freshness").textContent = "The app restarted. Reopen the guide to check the new settings.";
      return;
    }
    report(updated);
  } catch {
    el("freshness").textContent = "Couldn’t refresh. Results above may be out of date.";
  } finally {
    el("refresh").disabled = false;
  }
}

async function apply() {
  if (applying || el("apply").disabled || current !== 4) return;
  applying = true;
  const controls = [...tabs, el("back"), el("next"), el("apply")];
  controls.forEach(control => control.disabled = true);
  const progress = el("progress");
  progress.textContent = "Saving and checking settings…";
  let restarted;
  try {
    restarted = await saveAndReconnect(progress);
  } finally {
    applying = false;
    controls.forEach(control => control.disabled = false);
    el("apply").disabled = true;
  }
  if (restarted) {
    app = restarted;
    report(app);
    show(5);
  }
}

async function saveAndReconnect(progress) {
  try {
    const {state} = await load("./apply", {
      method: "POST", headers: {"Content-Type": "application/json", "X-Setup-Boot": app.boot},
      body: JSON.stringify(draft), signal: AbortSignal.timeout(28000),
    });
    app.apply_state = state;
    progress.textContent = messages[state] || messages.unconfirmed;
    if (state !== "restarting") return;
  } catch {
    // The app can stop before the response arrives. Only retry reads.
    app.apply_state = "unconfirmed";
    progress.textContent = "Connection interrupted. Checking whether the app restarted…";
  }
  const deadline = Date.now() + 60000;
  while (Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 1500));
    let updated;
    try {
      updated = await load("./settings.json", {signal: AbortSignal.timeout(3500)});
    } catch { continue; }
    if (updated.boot !== app.boot) {
      if (!matches(updated, draft)) {
        progress.textContent = "The app restarted with different settings. Reopen the guide and review Configuration.";
        return;
      }
      if (!updated.running) continue;
      return updated;
    }
    if (["restart_unconfirmed", "unconfirmed", "conflict"].includes(updated.apply_state)) {
      progress.textContent = messages[updated.apply_state];
      return;
    }
    if (updated.apply_state === "restarting") app.apply_state = "restarting";
  }
  progress.textContent = app.apply_state === "restarting" ? messages.restart_unconfirmed : messages.unconfirmed;
}

async function start() {
  [app, model] = await Promise.all([load("./settings.json"), load("./model.json")]);
  for (const [key, value] of Object.entries(app.options)) el(key).value = value;
  for (const [code, label] of Object.entries(app.locales))
    el("locale").add(new Option(`${label} · ${code}`, code));
  el("locale").onchange = showLocale;
  el("region").onchange = showClient;
  showLocale();
  report(app);
  el("generate").onclick = () => {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    el("secret").replaceChildren();
    block("secret", "Client Secret", Array.from(bytes, b => b.toString(16).padStart(2, "0")).join(""));
  };
  el("apply").onclick = apply;
  el("refresh").onclick = refreshChecks;
  block("choices", "Options", '- id: "tea"\n  label: "Tea"\n- id: "coffee"\n  label: "Coffee"');
  tabs.forEach((tab, i) => tab.onclick = () => show(i));
  el("back").onclick = () => show(current === 5 && !draft ? 0 : current - 1);
  el("next").onclick = () => show(current + 1);
  el("download").onclick = () => {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([JSON.stringify(model, null, 2)], {type: "application/json"}));
    link.download = el("modelFile").textContent;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
  document.querySelector("article").hidden = false;
  show(app.configured ? 5 : 0);
}
start().catch(() => el("status").textContent = "Could not load setup. Reopen this page through Home Assistant.");
