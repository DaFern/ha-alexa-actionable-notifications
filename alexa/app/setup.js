"use strict";
const el = id => document.getElementById(id);
const steps = [...document.querySelectorAll("section")];
const tabs = [...document.querySelectorAll("nav button")];
const PREPARE = 0, SKILL = 1, MODEL = 2, LINK = 4, APPLY = 5, TEST = 6;
let current = PREPARE, app, model, draft, applying = false;
let ready = false, detectedName;

function needsPreparation() {
  return !app.configured && app.options.backend === "alexa_actionable_notifications";
}

function updateNavigation() {
  const blocked = needsPreparation() && !ready;
  tabs.forEach((tab, i) => tab.disabled = applying || (blocked && i !== PREPARE));
  el("next").disabled = applying || blocked;
}

function showRequirement(key, state) {
  const labels = {
    missing: "Not detected · Install in Marketplace",
    configure: "Installed · Finish setup",
    inactive: "Not loaded · Check Devices & services",
    check_name: "Check for a single integration with its original invocation name",
    loaded: "✓ Loaded",
    unknown: "Couldn’t verify",
  };
  const status = el(key + "Status");
  status.textContent = labels[state] || labels.unknown;
  status.classList.toggle("success", state === "loaded");
  el(key + "Install").hidden = state !== "missing";
  el(key + "Configure").hidden = state !== "configure";
  el(key + "Manage").hidden = !["inactive", "check_name", "unknown"].includes(state);
}

async function checkPreparation() {
  const button = el("recheck");
  if (current !== PREPARE || document.hidden || button.disabled ||
      app.options.backend !== "alexa_actionable_notifications") return;
  button.disabled = true;
  ready = false;
  updateNavigation();
  const summary = el("readyStatus");
  summary.textContent = "Checking Home Assistant…";
  let checks;
  try {
    checks = await load("./prerequisites.json", {signal: AbortSignal.timeout(25000)});
  } catch { /* A restart may temporarily interrupt ingress. */ }
  const {media = "unknown", companion = "unknown", echoes, invocation} = checks || {};
  showRequirement("media", media);
  showRequirement("companion", companion);
  const speakers = Number.isInteger(echoes) && echoes > 0;
  el("accountStatus").textContent = media !== "loaded" ? "Sign in with the Amazon account registered to your Echo." :
    speakers ? `Amazon account loaded · Available Echo speakers: ${echoes}` :
    echoes === 0 ? "No available Echo speakers found. Check your Amazon sign-in and speaker availability." :
    "Couldn’t check Echo speakers.";
  if (media === "loaded" && !speakers) el("mediaManage").hidden = false;
  el("invocationHint").textContent = invocation ? `Invocation name: ${invocation}` :
    "Set up Alexa Media Player first. Use “notification helper” as the invocation name, or choose your own.";
  el("installHelp").hidden = media === "loaded" && companion === "loaded";
  ready = media === "loaded" && companion === "loaded" && speakers && !!invocation;
  if (ready && needsPreparation()) {
    detectedName = invocation;
    el("invocation_name").value = invocation;
  }
  const unknown = media === "unknown" || companion === "unknown" || (media === "loaded" && echoes == null);
  summary.textContent = ready ? "✓ Ready to create your skill." :
    unknown ? "Couldn’t complete the checks. Wait for Home Assistant to finish starting, then check again." :
    "Complete the steps above. Checks refresh when you return to this page.";
  button.disabled = false;
  updateNavigation();
}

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
    // New installs use the app default. Preserve the backend on existing installs.
    backend: app.options.backend,
    model_locale: el("locale").value,
  };
  const {skill_id, ha_url, invocation_name} = options;
  if (!/^amzn1\.ask\.skill\.[a-zA-Z0-9-]{1,128}$/.test(skill_id))
    return ["skill_id", "Paste the skill ID from the Alexa Developer Console."];
  if (!/^https:\/\/(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(?::443)?$/.test(ha_url))
    return ["ha_url", "Enter an HTTPS address like https://ha.example.org, without a path."];
  if (!/^[a-z][a-z0-9 ]{1,59}$/.test(invocation_name) || invocation_name.includes("  "))
    return ["invocation_name", "Use 2–60 letters, numbers and single spaces for the invocation name, starting with a letter."];
  if (needsPreparation() && invocation_name !== detectedName)
    return ["invocation_name", `Use “${detectedName}” to match the integration, or check again in Prepare.`];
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
  draft = options;
}

function matches(settings, options) {
  return settings.configured && Object.entries(options).every(([k, v]) =>
    (k === "model_locale" ? settings.model_status?.locale : settings.options[k]) === v);
}

function downloadModel(source, filename) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([JSON.stringify(source, null, 2)], {type: "application/json"}));
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

let amazonTicket, amazonDeadline, amazonBusy = false;

function showExpiry() {
  if (!amazonTicket) return;
  const left = Math.max(0, Math.ceil((amazonDeadline - Date.now()) / 1000));
  el("amazonExpiry").textContent = left ?
    `Finish in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}. Keep this tab open.` :
    "Sign-in expired. Choose Cancel, then Connect to Amazon for a new sign-in.";
  if (!left) {
    el("amazonSave").disabled = true;
    el("amazonSignIn").removeAttribute("href");
    el("amazonResult").value = el("amazonSecret").value = "";
  }
}

function closeAmazon() {
  el("amazonMode").disabled = false;
  el("amazonMode").value = "auto";
  el("amazonManage").open = false;
  el("amazonMode").onchange();
  amazonTicket = undefined;
  el("amazonSignIn").removeAttribute("href");
  for (const id of ["amazonClient", "amazonSecret", "amazonResult"]) el(id).value = "";
  el("amazonGuide").hidden = el("amazonFinish").hidden = true;
  el("amazonProfile").open = false;
  el("amazonConnect").hidden = !!app.model_status?.automatic;
  el("amazonClient").disabled = el("amazonBegin").hidden = false;
}

async function amazonAction(action) {
  if (amazonBusy || submittingModel) return;
  const message = el("amazonMessage");
  const data = {action};
  if (action === "begin") {
    data.mode = el("amazonMode").value;
    data.client = el("amazonClient").value.trim();
    if (!/^amzn1\.application-oa2-client\.[A-Za-z0-9_-]{1,200}$/.test(data.client)) {
      message.textContent = "Use the Client ID beginning amzn1.application-oa2-client. from Web Settings.";
      return;
    }
  } else if (action === "finish") {
    data.ticket = amazonTicket;
    data.url = el("amazonResult").value.trim();
    data.secret = el("amazonSecret").value.trim();
    try {
      const address = new URL(data.url);
      if (!data.url.startsWith(app.model_status.return_url + "?") ||
          !address.searchParams.get("code") || !address.searchParams.get("state") || address.hash) throw new Error();
    } catch {
      message.textContent = "Copy the full address from the ask-cli tab after approving. The code alone or either setup URL won’t work.";
      el("amazonResult").focus();
      return;
    }
    if (!data.secret) { message.textContent = "Paste the Client Secret from Web Settings → Show Secret."; return; }
    el("amazonResult").value = el("amazonSecret").value = "";
  } else if (!confirm("Stop automatic checks and remove the wizard connection? Amazon permissions can be revoked separately.")) return;
  amazonBusy = true;
  el("amazonMode").disabled = true;
  message.textContent = "Working…";
  for (const id of ["amazonBegin", "amazonCancel", "amazonSave", "amazonDisconnect"]) el(id).disabled = true;
  try {
    const result = await load("./amazon-login", {
      method: "POST", headers: modelHeaders(),
      body: JSON.stringify(data), signal: AbortSignal.timeout(20000),
    });
    if (action === "begin") {
      amazonTicket = result.ticket;
      amazonDeadline = Date.now() + 600000;
      showExpiry();
      el("amazonSignIn").href = result.url;
      el("amazonClient").disabled = el("amazonBegin").hidden = true;
      el("amazonFinish").hidden = false;
      el("amazonSignIn").focus();
      message.textContent = "";
    } else {
      closeAmazon();
      buildReport({...app, model_status: result});
      message.textContent = action === "finish" ? "Authorised. Checking your skill…" :
        "Disconnected locally." + (result.legacy ? " Also clear old SMAPI fields in Configuration." : "");
    }
  } catch {
    if (action === "begin") el("amazonMode").disabled = false;
    if (action === "finish") closeAmazon();
    message.textContent = action === "begin" ? "Check the Client ID and try again." :
      "Could not confirm. Reopen the guide to check the connection before retrying. Use a fresh sign-in and the full returned URL.";
  } finally {
    amazonBusy = false;
    for (const id of ["amazonBegin", "amazonCancel", "amazonSave", "amazonDisconnect"]) el(id).disabled = false;
  }
}

let cooldownUntil = 0, submittingModel = false, refreshingModel = false;

function checkProgress() {
  const state = app?.model_status;
  if (!state?.automatic) return;
  const seconds = Math.max(0, Math.ceil((cooldownUntil - Date.now()) / 1000));
  const button = el("buildCheck");
  button.disabled = !!(submittingModel || state.checking || state.queued || seconds);
  button.textContent = submittingModel ? "Requesting…" :
    state.checking ? (state.status === "updating" ? "Updating…" : "Checking…") :
    state.queued ? (seconds ? `Queued · ${seconds}s` : "Starting…") :
    seconds ? `Check again in ${seconds}s` : "Check now";
}

function skillHealth(state) {
  if (!state) return ["review", "Skill monitoring unavailable"];
  if (state.checking || state.queued || ["building", "updating"].includes(state.status))
    return ["checking", state.status === "updating" ? "Updating Alexa skill…" :
      state.status === "building" ? "Alexa update in progress…" : "Checking Alexa skill…"];
  const checks = state.recognition;
  if (state.warning || state.status === "failed" || state.access === false ||
      checks?.failed?.length || ["failed", "unknown"].includes(state.import_result))
    return ["error", "Alexa skill needs attention"];
  if (state.offer) return ["review", "Interaction model update available"];
  if (state.matches === false || state.status === "rebuild" || state.pending)
    return ["review", "Review Alexa interaction model"];
  if (!state.locale) return ["review", "Choose your Echo language"];
  if (!state.automatic) return ["idle", "Connect Amazon for automatic checks"];
  if (state.access && state.matches && checks?.total > 0 && checks.passed === checks.total &&
      (state.status === "current" || (state.status === "unverified" && state.confirmed === "manual")))
    return ["healthy", `✓ Alexa skill healthy · ${checks.total}/${checks.total} passed`];
  if (checks?.error) return ["review", "Alexa phrase checks unavailable"];
  return ["review", "Alexa skill verification incomplete"];
}

let modelTarget, wasOpen;
function modelHeaders() {
  const headers = {"Content-Type": "application/json", "X-Setup-Boot": app.boot};
  if (!app.configured && modelTarget) headers["X-Model-Target"] = modelTarget;
  return headers;
}

async function showModel(options) {
  const guide = el("modelGuide");
  const panel = el("buildPanel");
  guide.textContent = "Checking setup…";
  if (app.configured) {
    if (!matches(app, options)) {
      guide.textContent = "These settings differ from the active skill. Use manual setup below or apply the changes before connecting.";
      return;
    }
  } else {
    modelTarget = null;
    try {
      const {skill_id, invocation_name, model_locale} = options;
      const state = await load("./prepare-model", {
        method: "POST", headers: modelHeaders(),
        body: JSON.stringify({skill_id, invocation_name, model_locale}),
      });
      if (current !== MODEL || draft !== options) return;
      if (!state.setup_target) throw new Error();
      modelTarget = state.setup_target;
      el("amazonReturn").replaceChildren();
      block("amazonReturn", "Allowed Return URLs", state.return_url);
      app.model_status = state;
    } catch {
      guide.textContent = "Automatic setup unavailable. Check the skill and language in Step 2 against any existing connection, or use manual setup below.";
      return;
    }
  }
  wasOpen = panel.open;
  el("modelSetup").append(panel);
  panel.open = true;
  buildReport(app);
}

function buildReport(settings) {
  const state = settings.model_status;
  const inline = el("modelSetup").contains(el("buildPanel"));
  if (!settings.configured && (!inline || !modelTarget || state?.setup_target !== modelTarget)) return;
  app.model_status = state;
  el("amazonPanel").hidden = !state;
  el("buildPanel").hidden = false;
  if (inline) {
    el("modelGuide").textContent = !state ? "Use manual setup below." :
      !state.automatic ? "Connect to Amazon over HTTPS to check this skill and install the model. You’ll confirm before the app replaces a starter model." :
      state.checking || state.queued || ["building", "updating"].includes(state.status) ? "Please wait while the app checks progress." :
      state.matches ? "The model matches. No upload needed. Review the checks below, then choose Next." :
      state.starter ? `Amazon starter: “${state.starter}”. Choose Back up and install to use “${draft.invocation_name}”.` :
      state.mode === "read" ? "Read only checks the skill. Use manual setup below to install the model." :
      "Review the status below before continuing.";
  }
  const [health, text] = state?.starter && state.offer ? ["review", "Starter model detected"] : skillHealth(state);
  el("buildPanel").dataset.health = health;
  el("healthText").textContent = text;
  if (!state) {
    el("buildState").textContent = "Unverified · Model monitoring unavailable";
    el("buildHelp").hidden = true;
    return;
  }
  const names = {current: "Up to date", failed: "Build failed", building: "Building", updating: "Updating",
    rebuild: "Rebuild required", unverified: "Unverified"};
  const modelOnly = state.automatic && state.status === "unverified" && typeof state.matches === "boolean";
  const evidence = state.confirmed === "manual" ? "Build confirmed manually" :
    state.confirmed === "amazon" ? "Previously verified by Amazon for this revision" : "Build status unavailable";
  const label = modelOnly ? (state.matches ? "✓ Interaction model up to date" : "Interaction model differs") :
    state.pending && state.status === "unverified" ? "Model update · Check rebuild" :
    state.confirmed === "manual" && !state.automatic ? "Manually confirmed" : names[state.status];
  el("buildState").textContent = `${inline && !state.automatic ? "Ready to connect" : label} · Model v${state.version} · ${state.locale || "Choose language"}`;
  const checks = state.recognition;
  const imports = {
    tracking: "Import in progress. Tracking automatically.",
    unknown: "Import status unavailable. Check Amazon Build History before retrying.",
    failed: "Import or language update unsuccessful. Review Amazon Build History.",
    package_only: "Package imported. Amazon omitted the language result.",
    imported: `Amazon imported the ${state.locale} model.`,
  };
  el("importProgress").hidden = !state.automatic || !imports[state.import_result];
  el("importProgress").textContent = imports[state.import_result] || "";
  el("recognition").hidden = !checks;
  el("recognition").textContent = !checks ? "" : checks.error ?
    `Phrase checks: ${checks.error}. Try Check now later.` :
    `Phrase checks: ${checks.passed}/${checks.total} passed` +
      (checks.failed.length ? ` · Review: ${checks.failed.join(", ")}` : " · All sample phrases recognised.");
  el("buildEvidence").hidden = !modelOnly;
  el("buildEvidence").textContent = evidence;
  el("buildDiagnostics").hidden = !modelOnly;
  el("buildTechnical").textContent = modelOnly ? state.detail : "";
  el("connectedConfirm").hidden = !modelOnly || !state.manual_revision;
  const explanation = state.matches ? "Amazon didn’t return build status. We’ll check again automatically in 15 minutes." :
    "Review your development model in Amazon. Updates are paused until Amazon reports a successful build.";
  el("buildDetail").textContent = (modelOnly ? explanation : state.detail) + " " + state.warning;
  el("buildDetail").hidden = inline && !state.automatic && !state.warning;
  el("buildTime").textContent = state.automatic && state.checked ?
    `Last check: ${new Date(state.checked).toLocaleString()}` : "";
  el("buildHelp").hidden = inline || !state.locale;
  el("buildNotice").textContent = `${settings.options.invocation_name} · ${state.notice}`;
  el("buildCheck").hidden = !state.automatic || !state.locale;
  el("amazonCheckHelp").hidden = !state.automatic;
  cooldownUntil = Date.now() + (state.cooldown || 0) * 1000;
  checkProgress();
  const busy = state.checking || state.queued;
  el("buildFeedback").textContent = state.queued ? "Request queued. Results will appear here." : "";
  const secure = window.isSecureContext && location.protocol === "https:";
  el("amazonLocal").hidden = secure || !state.locale || (state.automatic && !state.offer);
  el("amazonStatus").textContent = state.automatic ?
    (busy ? "Checking Amazon…" : state.access === false ? "Verification failed" : state.access ? "Connected to Amazon" : "Credentials saved") :
    !state.locale ? "Not connected · Save your Echo language first." :
    "Not connected · Optional";
  el("amazonConnect").hidden = !!state.automatic || !el("amazonGuide").hidden;
  const modes = {read: "Read only", ask: "Ask before updating", auto: "Automatic"};
  el("amazonHeading").textContent = state.automatic ? "Alexa skill health" : "Automatic Amazon verification";
  el("amazonManage").hidden = !state.automatic;
  if (state.automatic) el("amazonStatus").textContent += ` · ${modes[state.mode] || modes.read}`;
  el("amazonUpdate").hidden = !state.offer;
  el("amazonUpdate").textContent = state.starter ? "Back up and install" : "Update Amazon model";
  el("amazonUpdate").disabled = !secure;
  el("amazonConnect").disabled = !state.locale || !secure;
  el("amazonDisconnect").hidden = !state.automatic;
  if (state.automatic && state.access !== null) el("amazonMessage").textContent = "";
  el("buildAck").hidden = state.automatic || state.confirmed === "manual" || state.status !== "unverified";
  el("activeDownload").onclick = () => {
    const active = structuredClone(model);
    active.interactionModel.languageModel.invocationName = settings.options.invocation_name;
    downloadModel(active, `${state.locale}.json`);
  };
}

async function modelAction(action) {
  if (submittingModel || amazonBusy) return;
  const feedback = el("buildFeedback");
  const data = {action};
  const options = app.configured ? app.options : draft;
  if (action === "acknowledge" && app.model_status.automatic) {
    const state = app.model_status;
    if (!state.manual_revision || !confirm(`Did you verify Full Build Successful for ${options.invocation_name} (${state.locale}) after the last edit? This records your confirmation only. It does not authorise automatic updates.`)) return;
    data.revision = state.manual_revision;
  }
  if (action === "update") {
    const state = app.model_status;
    if (!state.offer || !window.isSecureContext ||
        !confirm(state.starter ?
          `Back up ${options.skill_id} and replace its ${state.locale} development starter “${state.starter}” with “${options.invocation_name}” v${state.version}? This changes Amazon now, before Apply. Nothing is published.` :
          `Replace the ${state.locale} development model for ${options.invocation_name} with v${state.version}? Any custom model edits will be lost. Review them in Amazon first. The app will back up and re-import the package.`)) return;
    data.revision = state.offer;
  }
  submittingModel = true;
  checkProgress();
  try {
    const state = await load("./model-action", {
      method: "POST", headers: modelHeaders(),
      body: JSON.stringify(data), signal: AbortSignal.timeout(15000),
    });
    buildReport({...app, model_status: state});
    if (action === "acknowledge") feedback.textContent = "Confirmation saved for this model only.";
  } catch {
    feedback.textContent = "Could not confirm the request. Reopen the guide and check the status.";
  } finally {
    submittingModel = false;
    checkProgress();
  }
}

function report(settings) {
  buildReport(settings);
  el("status").textContent = !settings.running ? "Listener unavailable" :
    settings.configured ? "App configured · See test results in step 7" : "Setup required";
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
  el("manualTrial").hidden = el("trial").hidden;
  el("otherTrial").hidden = !el("trial").hidden;
  el("freshness").textContent = "";
}

function show(index) {
  if (!app || !model || applying) return;
  // Existing installations can still test before choosing a monitored locale.
  if (needsPreparation() && !ready) index = PREPARE;
  if (index === TEST && !app.configured) index = APPLY;
  let error = index > SKILL && index !== TEST ? prepare() : null;
  if (error) index = SKILL;
  if (index === APPLY && !el("region").value) {
    index = LINK;
    error = ["region", "Choose your Amazon account region to see the Client ID."];
  }
  if (index !== LINK) el("secret").replaceChildren();
  if (el("modelSetup").contains(el("buildPanel"))) {
    if (amazonBusy || submittingModel) return;
    closeAmazon();
    document.querySelector("header").after(el("buildPanel"));
    el("buildPanel").open = wasOpen;
    el("buildPanel").hidden = !app.configured;
    if (app.configured) buildReport(app);
    else app.model_status = null;
  }
  current = index;
  if (index === MODEL) showModel(draft);
  tabs.forEach((tab, i) => {
    tab.setAttribute("aria-current", i === index ? "step" : "false");
    steps[i].hidden = i !== index;
  });
  el("back").hidden = index === PREPARE;
  el("next").hidden = index === TEST || (index === APPLY && !matches(app, draft));
  el("next").textContent = index === APPLY ? "Test →" : "Next →";
  updateNavigation();
  if (index === PREPARE) checkPreparation();
  if (index === APPLY) {
    const same = matches(app, draft);
    el("apply").disabled = same || app.apply_state !== "idle";
    el("progress").textContent = messages[app.apply_state] ||
      (same ? "These settings are already loaded. Continue to Test." : "");
  }
  if (index === TEST) refreshChecks();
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

const echoKey = "alexa-notifications.test-echo";
const testMessages = {
  integration: "Check that one loaded Alexa Actionable Notifications integration matches the invocation name. Otherwise use the manual test below.",
  unavailable: "Couldn’t load speakers. Check the app’s Home Assistant API access and refresh checks.",
  missing: "That Echo is no longer available. Choose another speaker.",
  busy: "A question is already in progress. Wait for it to finish, then refresh checks.",
  timeout: "No answer arrived within 30 seconds. Check the connection results below.",
  invalid_answer: "Alexa couldn’t match the answer. Say “tea” or “coffee” when asked.",
  cancelled: "The question was cancelled.",
  launch_failed: "Couldn’t start the question. Check Alexa Media Player and the invocation name.",
  error: "Alexa reported an error. Check the connection results below.",
  unconfirmed: "Couldn’t confirm the result. The Echo may still ask the question. Wait before sending another test.",
};

async function loadEchoes() {
  const picker = el("echo");
  let selected = picker.value;
  try { selected ||= localStorage.getItem(echoKey); } catch { /* Storage is optional. */ }
  picker.replaceChildren(new Option("Choose an Echo", ""));
  el("speakerStatus").textContent = "Finding available Echo speakers…";
  const {status, echoes} = await load("./echoes.json", {signal: AbortSignal.timeout(15000)});
  if (status !== "ready" || !echoes.length) {
    el("speakerStatus").textContent = testMessages[status] ||
      "No available Echo speakers found. Check Alexa Media Player, then refresh checks.";
    return;
  }
  for (const {id, name} of echoes) picker.add(new Option(name, id));
  if (echoes.some(e => e.id === selected)) picker.value = selected;
  el("speakerStatus").textContent = "";
  picker.disabled = false;
  el("sendTest").disabled = !picker.value;
}

async function refreshChecks() {
  if (el("refresh").disabled) return;
  el("refresh").disabled = true;
  el("echo").disabled = el("sendTest").disabled = true;
  try {
    const updated = await load("./settings.json");
    if (updated.boot !== app.boot) {
      el("freshness").textContent = "The app restarted. Reopen the guide to check the new settings.";
      return;
    }
    report(updated);
    if (!el("trial").hidden) {
      if (updated.running && updated.configured) {
        try { await loadEchoes(); }
        catch { el("speakerStatus").textContent = testMessages.unavailable; }
      } else el("speakerStatus").textContent = "Check the app configuration and listener below.";
    }
  } catch {
    el("freshness").textContent = "Couldn’t refresh. Results above may be out of date.";
  } finally {
    el("refresh").disabled = false;
  }
}

async function sendTest() {
  if (current !== TEST || el("sendTest").disabled || !el("echo").value) return;
  const echo = el("echo").value, whisper = el("whisper").checked;
  const speaker = el("echo").selectedOptions[0].textContent;
  const result = el("testResult");
  el("sendTest").disabled = el("echo").disabled = el("whisper").disabled = el("refresh").disabled = true;
  result.classList.remove("success");
  result.textContent = `Waiting for ${speaker}… Say “tea” or “coffee” after the question.`;
  try {
    const {status, option_id} = await load("./trial", {
      method: "POST", headers: {"Content-Type": "application/json", "X-Setup-Boot": app.boot},
      body: JSON.stringify({echo, whisper}), signal: AbortSignal.timeout(55000),
    });
    if (status === "answered" && ["tea", "coffee"].includes(option_id)) {
      result.textContent = `✓ ${speaker} · Answer received: ${option_id}`;
      result.classList.add("success");
    } else result.textContent = testMessages[status] || testMessages.unconfirmed;
  } catch {
    result.textContent = testMessages.unconfirmed;
  } finally {
    el("whisper").disabled = el("refresh").disabled = false;
    await refreshChecks();
  }
}

async function apply() {
  if (applying || el("apply").disabled || current !== APPLY) return;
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
    show(TEST);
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
  for (const key of ["skill_id", "ha_url", "invocation_name"]) el(key).value = app.options[key];
  for (const [code, label] of Object.entries(app.locales))
    el("locale").add(new Option(`${label} · ${code}`, code));
  if (!app.configured) app.model_status = null;
  if (app.model_status?.locale) el("locale").value = app.model_status.locale;
  block("profileFields", "Security Profile Name", "Actionable Notifications");
  block("profileFields", "Security Profile Description", "Check and update my development skill");
  block("amazonPrivacy", "Consent Privacy Notice URL", el("privacyLink").href);
  if (app.model_status?.return_url) block("amazonReturn", "Allowed Return URLs", app.model_status.return_url);
  el("amazonMode").onchange = () => {
    const mode = el("amazonMode").value;
    el("amazonSave").textContent = {
      auto: "Connect and enable automatic updates",
      ask: "Connect and ask before updates",
      read: "Connect with read-only access",
    }[mode];
    el("amazonWrite").hidden = mode === "read";
    el("amazonScope").textContent = {
      read: "Only check the development model and notify me.",
      ask: "Wait for my approval before every update.",
      auto: "Automatically install new model releases after verifying a previous version. Ask about unknown or customised models.",
    }[mode];
  };
  el("amazonUpdate").onclick = () => modelAction("update");
  el("amazonConnect").onclick = () => {
    el("amazonMode").onchange();
    el("amazonConnect").hidden = true;
    el("amazonProfile").open = true;
    el("amazonGuide").hidden = false;
    el("amazonMessage").textContent = "";
    el("amazonProfile").scrollIntoView({block: "start"});
  };
  el("amazonCancel").onclick = () => { closeAmazon(); el("amazonMessage").textContent = ""; };
  el("amazonBegin").onclick = () => amazonAction("begin");
  el("amazonSave").onclick = () => amazonAction("finish");
  el("amazonDisconnect").onclick = () => amazonAction("disconnect");
  el("buildCheck").onclick = () => modelAction("check");
  el("buildAck").onclick = () => modelAction("acknowledge");
  el("confirmRevision").onclick = () => modelAction("acknowledge");
  let nextRefresh = 0;
  setInterval(async () => {
    if (!amazonBusy && !document.hidden) showExpiry();
    if (document.hidden || applying || amazonBusy || submittingModel || !app.model_status?.automatic) return;
    checkProgress();
    const previous = app.model_status;
    if (refreshingModel || (!previous.checking && !previous.queued && Date.now() < nextRefresh)) return;
    refreshingModel = true;
    try {
      const updated = await load("./settings.json", {signal: AbortSignal.timeout(10000)});
      if (updated.boot !== app.boot) throw new Error();
      if (previous !== app.model_status || amazonBusy || submittingModel) return;
      buildReport(updated);
    } catch {
      el("buildFeedback").textContent = "Status may be stale. Reopen the guide.";
    } finally {
      refreshingModel = false;
      nextRefresh = Date.now() + 15000;
    }
  }, 1000);
  el("locale").onchange = showLocale;
  el("region").onchange = showClient;
  showLocale();
  report(app);
  el("prerequisites").hidden = app.options.backend !== "alexa_actionable_notifications";
  el("alternate").hidden = !el("prerequisites").hidden;
  el("recheck").onclick = checkPreparation;
  window.addEventListener("focus", checkPreparation);
  document.addEventListener("visibilitychange", checkPreparation);
  el("generate").onclick = () => {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    el("secret").replaceChildren();
    block("secret", "Client Secret", Array.from(bytes, b => b.toString(16).padStart(2, "0")).join(""));
  };
  el("apply").onclick = apply;
  el("refresh").onclick = refreshChecks;
  el("echo").onchange = () => {
    const echo = el("echo").value;
    el("sendTest").disabled = !echo;
    el("testResult").textContent = "";
    try { localStorage.setItem(echoKey, echo); } catch { /* Keep the in-page choice. */ }
  };
  el("sendTest").onclick = sendTest;
  block("choices", "Options", '- id: "tea"\n  label: "Tea"\n- id: "coffee"\n  label: "Coffee"');
  tabs.forEach((tab, i) => tab.onclick = () => show(i));
  el("back").onclick = () => show(current === TEST && !draft ? SKILL : current - 1);
  el("next").onclick = () => show(current + 1);
  el("download").onclick = () => downloadModel(model, el("modelFile").textContent);
  document.querySelector("article").hidden = false;
  show(app.configured ? TEST : PREPARE);
}
start().catch(() => el("status").textContent = "Could not load setup. Reopen this page through Home Assistant.");
