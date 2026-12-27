"use strict";
const el = id => document.getElementById(id);
const steps = [...document.querySelectorAll("section")];
const tabs = [...document.querySelectorAll("nav button")];
let current = 0, app, model;

function block(parent, label, value) {
  const row = document.createElement("div");
  row.className = "snippet";
  const title = document.createElement("strong");
  title.textContent = label;
  const code = document.createElement("pre");
  code.textContent = value;
  const copy = document.createElement("button");
  copy.textContent = "Copy";
  copy.setAttribute("aria-label", "Copy " + label);
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(value);
      copy.textContent = "Copied";
    } catch {
      const range = document.createRange();
      range.selectNodeContents(code);
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
      copy.textContent = "Selected";
    }
  };
  row.append(copy, title, code);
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
  el("trial").textContent = backend === "alexa_actionable_notifications"
    ? "In Developer Tools → Actions, choose Ask and wait for a choice. Pick the integration and an Echo, ask “What would you like?” and supply options with IDs tea and coffee and labels Tea and Coffee. Answer “coffee” and check for status answered and option_id coffee."
    : "Start a test question from the selected integration. Check that the Echo asks and the integration receives your answer.";
}

function show(index) {
  if (!app || !model) return;
  let error = index ? prepare() : null;
  if (error) index = 0;
  if (index === 4 && !el("region").value) {
    index = 3;
    error = ["region", "Choose your Amazon account region to see the Client ID."];
  }
  current = index;
  tabs.forEach((tab, i) => {
    tab.setAttribute("aria-current", i === index ? "step" : "false");
    steps[i].hidden = i !== index;
  });
  el("back").hidden = index === 0;
  el("next").hidden = index === steps.length - 1;
  if (error) {
    const [id, message] = error;
    const field = el(id);
    field.setCustomValidity(message);
    field.reportValidity();
    field.setCustomValidity("");
  } else window.scrollTo(0, 0);
}

async function load(path) {
  const result = await fetch(path, {cache: "no-store"});
  if (!result.ok) throw new Error();
  return result.json();
}

async function start() {
  [app, model] = await Promise.all([load("./settings.json"), load("./model.json")]);
  for (const [key, value] of Object.entries(app.options)) el(key).value = value;
  for (const [code, label] of Object.entries(app.locales))
    el("locale").add(new Option(`${label} · ${code}`, code));
  el("locale").onchange = showLocale;
  el("region").onchange = showClient;
  showLocale();
  el("status").textContent = app.configured ? "App configured · Check Alexa separately" : "Setup required";
  tabs.forEach((tab, i) => tab.onclick = () => show(i));
  el("back").onclick = () => show(current - 1);
  el("next").onclick = () => show(current + 1);
  el("download").onclick = () => {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([JSON.stringify(model, null, 2)], {type: "application/json"}));
    link.download = el("modelFile").textContent;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
  document.querySelector("article").hidden = false;
  show(0);
}
start().catch(() => el("status").textContent = "Could not load setup. Reopen this page through Home Assistant.");
