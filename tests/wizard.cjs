// Run with Node 22+, puppeteer-core and a local Chromium. All HTTP is intercepted.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {test, before, after} = require("node:test");
const puppeteer = require("puppeteer-core");

const app = path.resolve(__dirname, "../alexa/app");
const files = {
  "/": ["text/html", "index.html"],
  "/setup.js": ["text/javascript", "setup.js"],
  "/style.css": ["text/css", "style.css"],
  "/model.json": ["application/json", "../interactionModels/custom/en-GB.json"],
};
const settings = {
  options: {skill_id: "", ha_url: "", invocation_name: "notification helper",
    backend: "alexa_actionable_notifications"},
  running: true, configured: false, apply_state: "idle", boot: "initial",
  locales: {"en-GB": "English (UK)"}, evidence: [], path: "/alexa-notifications",
};
let browser;
before(async () => {
  browser = await puppeteer.launch({
    executablePath: process.env.CHROMIUM || "/usr/bin/chromium",
    args: process.getuid?.() === 0 ? ["--no-sandbox"] : [],
  });
});
after(async () => browser?.close());

async function open(t, data, site = "https://guide.test") {
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  await page.setViewport({width: 360, height: 760});
  page.setDefaultTimeout(4000);
  await page.setRequestInterception(true);
  page.on("request", request => {
    const {pathname, origin} = new URL(request.url());
    if (origin !== site) return request.abort();
    if (files[pathname]) {
      const [contentType, file] = files[pathname];
      return request.respond({contentType, body: fs.readFileSync(path.join(app, file))});
    }
    if (pathname === "/favicon.ico") return request.respond({status: 204});
    if (request.method() === "POST" && typeof data[pathname] === "function") {
      const body = data[pathname](JSON.parse(request.postData()), request.headers()["x-setup-boot"]);
      return request.respond({contentType: "application/json", body: JSON.stringify(body)});
    }
    if (!(pathname in data) || request.method() !== "GET") {
      errors.push(`Unexpected request: ${request.method()} ${pathname}`);
      return request.abort();
    }
    return request.respond({contentType: "application/json", body: JSON.stringify(data[pathname])});
  });
  await page.goto(site + "/");
  await page.waitForSelector("article:not([hidden])");
  return page;
}

test("Prepare gates all steps, refreshes on return and carries the companion name into the model", async t => {
  const data = {"/settings.json": settings, "/prerequisites.json": {media: "missing", companion: "missing"},
    "/prepare-model": draft => {
      assert.deepEqual(draft, {skill_id: "amzn1.ask.skill.test", invocation_name: "my helper", model_locale: "en-GB"});
      return {locale: "en-GB", setup_target: "draft", automatic: false, return_url: "https://example.org/return",
        status: "unverified", version: 1, warning: "", detail: ""};
    }};
  const page = await open(t, data);
  await page.waitForSelector("#mediaInstall:not([hidden])");
  assert.equal(await page.$eval("#buildPanel", e => e.hidden), true);
  assert.match(fs.readFileSync(path.resolve(app, "../../README.md"), "utf8"), /^## HTTPS without Nabu Casa$/m);
  const links = await page.$$eval(".httpsHelp", nodes => nodes.map(a => [a.href, a.target]));
  assert.equal(links.length, 4);
  for (const link of links) assert.deepEqual(link, [
    "https://github.com/DaFern/ha-alexa-actionable-notifications/blob/main/README.md#https-without-nabu-casa", "_blank"]);
  assert.equal(await page.$$eval("nav button:disabled", nodes => nodes.length), 6);
  assert.equal(await page.$eval("#next", next => next.disabled), true);
  assert.equal(await page.$eval("#companionInstall", link => link.href),
    "https://my.home-assistant.io/redirect/marketplace_repository/?owner=DaFern&repository=ha-alexa-actionable-notifications&category=integration");
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  data["/prerequisites.json"] = {media: "loaded", echoes: 1, companion: "configure"};
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await page.waitForSelector("#companionConfigure:not([hidden])");
  assert.equal(await page.$eval("#companionInstall", link => link.hidden), true);
  data["/prerequisites.json"] = {media: "loaded", companion: "loaded", echoes: 0, invocation: "my helper"};
  await page.click("#recheck");
  await page.waitForSelector("#mediaManage:not([hidden])");
  assert.equal(await page.$eval("#next", next => next.disabled), true);
  data["/prerequisites.json"].echoes = 1;
  await page.click("#recheck");
  await page.waitForSelector("#next:enabled");
  await page.click("#next");
  assert.equal(await page.$eval("#invocation_name", el => el.value), "my helper");
  await page.select("#locale", "en-GB");
  await page.type("#skill_id", "amzn1.ask.skill.test");
  await page.type("#ha_url", "https://example.org");
  await page.type("#invocation_name", "x");
  await page.click("#next");
  await page.waitForSelector("#locale", {visible: true});
  await page.$eval("#invocation_name", el => el.value = "my helper");
  await page.click("#next");
  assert.equal(await page.$eval("#modelName", el => el.textContent), "my helper");
  await page.waitForSelector("#modelSetup #amazonConnect:enabled", {visible: true});
  assert.equal(await page.$eval("#download", el => el.closest("details").open), false);
  await page.click("#manualModel summary");
  await page.waitForSelector("#download", {visible: true});
  await page.click("#manualModel summary");
  assert.equal(await page.$eval("#amazonReturn", el => el.textContent.includes("https://example.org/return")), true);
  await page.click("#amazonConnect");
  await page.waitForSelector("#amazonGuide", {visible: true});
  assert.equal(await page.$eval("#amazonMode", el => el.value), "auto");
  await page.click("#next");
  assert.equal(await page.$eval("#buildPanel", el => el.hidden), true);
  await page.click("#next");
  await page.click("#next");
  await page.waitForSelector("#region", {visible: true});
  await page.select("#region", "https://layla.amazon.com/");
  await page.click("#next");
  await page.waitForSelector("#apply:enabled", {visible: true});
  assert.equal(await page.$eval("#reviewName", el => el.textContent), "my helper");
});

test("Step 3 reuses a matching connection and restores compact status on Next", async t => {
  const options = {...settings.options, skill_id: "amzn1.ask.skill.test", ha_url: "https://example.org"};
  const model_status = {locale: "en-GB", version: 1, status: "current", automatic: true,
    mode: "auto", access: true, matches: true, recognition: {passed: 6, total: 6, failed: []}};
  const page = await open(t, {"/settings.json": {...settings, configured: true, options, model_status},
    "/echoes.json": {status: "ready", echoes: []}});
  await page.click("nav button:nth-child(3)");
  await page.waitForSelector("#modelSetup #recognition", {visible: true});
  assert.match(await page.$eval("#modelGuide", e => e.textContent), /No upload needed/);
  assert.match(await page.$eval("#recognition", e => e.textContent), /6\/6/);
  assert.ok(await page.$eval("#amazonUpdate", e => e.hidden));
  await page.click("#next");
  await page.waitForSelector("header + #buildPanel:not([open])", {visible: true});
});

test("Step 3 confirms the draft skill before requesting a starter import", async t => {
  const options = {...settings.options, backend: "adventures", skill_id: "amzn1.ask.skill.test", ha_url: "https://example.org"};
  const state = {locale: "en-GB", setup_target: "target", version: 1, status: "rebuild", automatic: true,
    mode: "auto", access: true, matches: false, starter: "hello world", offer: "review", return_url: "https://example.org/return"};
  const calls = [];
  const page = await open(t, {"/settings.json": {...settings, options, model_status: state},
    "/prepare-model": () => state,
    "/model-action": data => { calls.push(data); return Object.assign(state, {offer: null, queued: true}); }});
  await page.select("#locale", "en-GB");
  await page.click("nav button:nth-child(3)");
  await page.waitForSelector("#amazonUpdate", {visible: true});
  page.once("dialog", dialog => {
    assert.match(dialog.message(), /amzn1.ask.skill.test.*en-GB.*hello world.*notification helper/);
    dialog.accept();
  });
  await page.click("#amazonUpdate");
  await page.waitForSelector("#amazonUpdate", {hidden: true});
  assert.deepEqual(calls, [{action: "update", revision: "review"}]);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
});

test("an interrupted check is recoverable and does not recommend reinstalling", async t => {
  const data = {"/settings.json": settings, "/prerequisites.json": {media: "unknown", companion: "unknown"}};
  const page = await open(t, data);
  await page.waitForSelector("#mediaManage:not([hidden])");
  assert.equal(await page.$eval("#mediaInstall", link => link.hidden), true);
  data["/prerequisites.json"] = {media: "loaded", companion: "loaded", echoes: 2, invocation: "helper"};
  await page.click("#recheck");
  await page.waitForSelector("#next:enabled");
  await page.click("#next");
  data["/prerequisites.json"] = {media: "inactive", companion: "loaded", invocation: "helper"};
  await page.click("#back");
  await page.waitForSelector("#mediaManage:not([hidden])");
  assert.equal(await page.$eval("#next", next => next.disabled), true);
});

test("local mobile health is compact, survives a refresh and shows HTTPS help only when needed", async t => {
  const state = {locale: "en-GB", version: 1, status: "unverified", automatic: true,
    mode: "auto", access: true, matches: true, confirmed: "manual", warning: "", detail: "",
    recognition: {passed: 6, total: 6, failed: []}};
  const page = await open(t, {"/settings.json": {...settings, configured: true, model_status: state},
    "/echoes.json": {status: "ready", echoes: []}}, "http://guide.test");
  assert.match(await page.$eval("#healthText", e => e.textContent), /healthy · 6\/6/);
  assert.ok(await page.$eval("#buildPanel", e => !e.open && e.offsetHeight <= 55));
  assert.ok(await page.$eval("nav", e => e.getBoundingClientRect().bottom < innerHeight / 2));
  await page.click("#healthSummary");
  assert.equal(await page.$eval("#amazonLocal", e => e.hidden), true);
  await page.click("#healthSummary");
  state.recognition = {passed: 5, total: 6, failed: ["yes"]};
  await page.click("#refresh");
  await page.waitForSelector('#buildPanel[data-health="error"]:not([open])');
  Object.assign(state, {recognition: null, matches: false, status: "rebuild", offer: "review"});
  await page.click("#healthSummary");
  await page.waitForSelector("#refresh:enabled");
  await page.click("#refresh");
  await page.waitForSelector("#amazonLocal a", {visible: true});
  assert.match(await page.$eval("#healthText", e => e.textContent), /update available/);
});

test("mobile rebuild banner downloads the active model independently of draft edits", async t => {
  const options = {...settings.options, skill_id: "amzn1.ask.skill.test", ha_url: "https://example.org"};
  const model_status = {version: 2, locale: "en-GB", pending: true, automatic: false,
    status: "unverified", warning: "", detail: "Check build", notice: "Rebuild required: new intent"};
  const page = await open(t, {"/settings.json": {...settings, configured: true, options, model_status},
    "/echoes.json": {status: "ready", echoes: []}});
  assert.match(await page.$eval("#buildState", el => el.textContent), /Check rebuild · Model v2 · en-GB/);
  await page.click("#healthSummary");
  await page.click("#buildHelp summary");
  await page.waitForSelector("#buildAck", {visible: true});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  const name = await page.evaluate(async () => {
    let blob;
    URL.createObjectURL = value => { blob = value; return "blob:mock"; };
    HTMLAnchorElement.prototype.click = () => {};
    model.interactionModel.languageModel.invocationName = "draft name";
    document.getElementById("activeDownload").click();
    return JSON.parse(await blob.text()).interactionModel.languageModel.invocationName;
  });
  assert.equal(name, options.invocation_name);
});

test("guided mobile Amazon connection, check and disconnect", async t => {
  const options = {...settings.options, skill_id: "amzn1.ask.skill.test", ha_url: "https://example.org"};
  const state = {locale: "en-GB", status: "unverified", version: 1, detail: "", warning: "",
    automatic: false, return_url: "https://example.org/return"};
  const calls = [];
  const respond = (data, boot) => {
    calls.push([data.action, boot, data.ticket]);
    if (data.action === "begin") return {url: "https://www.amazon.com/ap/oa", ticket: "test"};
    state.automatic = data.action !== "disconnect";
    state.queued = data.action === "check";
    state.access = state.automatic;
    return state;
  };
  const page = await open(t, {"/settings.json": {...settings, configured: true, options, model_status: state},
    "/echoes.json": {status: "ready", echoes: []}, "/amazon-login": respond, "/model-action": respond});
  await page.waitForSelector("#refresh:enabled", {visible: true});
  await page.click("#healthSummary");
  await page.click("#amazonConnect");
  assert.equal(await page.$eval("#amazonProfile", e => e.open), true);
  assert.equal(await page.$eval("#amazonPrivacy pre", e => e.textContent),
    "https://github.com/DaFern/ha-alexa-actionable-notifications/blob/main/PRIVACY.md");
  assert.equal(await page.$eval("#amazonReturn pre", e => e.textContent), state.return_url);
  assert.equal(await page.$$eval("#amazonProfile button", buttons => buttons.length), 4);
  assert.equal(await page.$eval("#amazonMode", e => e.value), "auto");
  assert.match(await page.$eval("#amazonSave", e => e.textContent), /enable automatic updates/);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.type("#amazonClient", "amzn1.application-oa2-client.test");
  await page.click("#amazonBegin");
  await page.waitForSelector("#amazonSignIn", {visible: true});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.type("#amazonResult", "just-a-code");
  await page.click("#amazonSave");
  await page.waitForFunction(() => document.querySelector("#amazonMessage").textContent.includes("full address"));
  assert.equal(calls.length, 1);
  await page.$eval("#amazonResult", e => e.value = "");
  await page.type("#amazonResult", "https://example.org/return?code=test&state=fixture");
  await page.type("#amazonSecret", "fixture");
  await page.click("#amazonSave");
  await page.waitForSelector("#buildCheck", {visible: true});
  assert.equal(await page.$eval("#amazonProfile", e => e.hidden), false);
  assert.equal(await page.$eval("#amazonSecret", e => e.value), "");
  assert.equal(await page.$eval("#amazonResult", e => e.value), "");
  await page.click("#buildCheck");
  await page.waitForFunction(() => document.querySelector("#buildFeedback").textContent.includes("queued"));
  page.once("dialog", dialog => dialog.accept());
  await page.click("#amazonManage summary");
  await page.click("#amazonDisconnect");
  await page.waitForSelector("#amazonConnect", {visible: true});
  assert.deepEqual(calls, [["begin", "initial", undefined], ["finish", "initial", "test"],
    ["check", "initial", undefined], ["disconnect", "initial", undefined]]);
});

test("manual check shows progress, safe failure, countdown and successful retry", async t => {
  const state = {locale: "en-GB", version: 1, status: "unverified", automatic: true,
    checking: false, queued: false, cooldown: 0, detail: "", warning: ""};
  let checks = 0;
  const page = await open(t, {
    "/settings.json": {...settings, configured: true, model_status: state},
    "/echoes.json": {status: "ready", echoes: []},
    "/model-action": () => {
      checks++;
      return {...state, checking: true};
    },
  });
  await page.click("#healthSummary");
  await page.waitForSelector("#buildCheck:enabled", {visible: true});
  await page.click("#buildCheck");
  await page.waitForFunction(() => document.querySelector("#buildCheck:disabled")?.textContent === "Checking…");
  Object.assign(state, {checked: new Date().toISOString(), access: false, cooldown: 2,
    detail: "Skill access: HTTP 403."});
  await page.waitForFunction(() => document.querySelector("#buildDetail").textContent.includes("HTTP 403"));
  assert.match(await page.$eval("#buildCheck:disabled", e => e.textContent), /Check again in/);
  await page.click("#buildCheck");
  assert.equal(checks, 1);
  await page.waitForSelector("#buildCheck:enabled", {timeout: 5000});
  await page.click("#buildCheck");
  Object.assign(state, {status: "current", checked: new Date().toISOString(), access: true,
    cooldown: 30, detail: "Build verified."});
  await page.waitForFunction(() => document.querySelector("#buildDetail").textContent.includes("Build verified"));
  assert.equal(await page.$eval("#buildFeedback", e => e.textContent), "");
  assert.equal(checks, 2);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
});

test("a matching model stays connected without claiming build success", async t => {
  const state = {locale: "en-GB", version: 1, status: "unverified", automatic: true, mode: "auto",
    checked: new Date().toISOString(), access: true, matches: true, manual_revision: "exact",
    detail: "Full: manifest only", warning: "", recognition: {passed: 6, total: 6, failed: []},
    import_result: "package_only"};
  const calls = [];
  const page = await open(t, {
    "/settings.json": {...settings, configured: true, model_status: state},
    "/echoes.json": {status: "ready", echoes: []},
    "/model-action": data => {
      calls.push(data);
      return Object.assign(state, {confirmed: "manual", manual_revision: null});
    },
  });
  assert.match(await page.$eval("#healthText", e => e.textContent), /verification incomplete/);
  await page.click("#healthSummary");
  await page.waitForSelector("#confirmRevision", {visible: true});
  assert.match(await page.$eval("#amazonStatus", e => e.textContent), /Connected to Amazon/);
  assert.match(await page.$eval("#buildState", e => e.textContent), /Interaction model up to date/);
  assert.match(await page.$eval("#buildEvidence", e => e.textContent), /Build status unavailable/);
  assert.match(await page.$eval("#recognition", e => e.textContent), /6\/6 passed/);
  assert.match(await page.$eval("#importProgress", e => e.textContent), /omitted the language/);
  assert.equal(await page.$eval("#buildDiagnostics", e => e.open), false);
  page.once("dialog", dialog => dialog.dismiss());
  await page.click("#confirmRevision");
  assert.equal(calls.length, 0);
  page.once("dialog", dialog => dialog.accept());
  await page.click("#confirmRevision");
  await page.waitForSelector("#confirmRevision", {hidden: true});
  assert.deepEqual(calls, [{action: "acknowledge", revision: "exact"}]);
  assert.match(await page.$eval("#buildEvidence", e => e.textContent), /confirmed manually/);
  assert.equal(await page.$eval("#amazonDisconnect", e => e.hidden), false);
});

test("automatic is preselected and ask mode requires replacement confirmation", async t => {
  const state = {locale: "en-GB", version: 1, status: "rebuild", automatic: false,
    return_url: "https://example.org/return"};
  const calls = [];
  const page = await open(t, {
    "/settings.json": {...settings, configured: true, model_status: state},
    "/echoes.json": {status: "ready", echoes: []},
    "/amazon-login": data => {
      if (data.action === "begin") {
        assert.equal(data.mode, "ask");
        return {ticket: "fixture", url: "https://www.amazon.com/ap/oa"};
      }
      return Object.assign(state, {automatic: true, mode: "ask", offer: "reviewed"});
    },
    "/model-action": data => { calls.push(data); return {...state, offer: null}; },
  });
  await page.click("#healthSummary");
  await page.waitForSelector("#amazonConnect", {visible: true});
  await page.click("#amazonConnect");
  assert.equal(await page.$eval("#amazonMode", e => e.value), "auto");
  await page.waitForSelector("#amazonWrite", {visible: true});
  await page.select("#amazonMode", "read");
  await page.waitForSelector("#amazonWrite", {hidden: true});
  await page.select("#amazonMode", "ask");
  await page.type("#amazonClient", "amzn1.application-oa2-client.fixture");
  await page.click("#amazonBegin");
  await page.waitForSelector("#amazonSave", {visible: true});
  await page.type("#amazonResult", "https://example.org/return?code=test&state=fixture");
  await page.type("#amazonSecret", "fixture");
  await page.click("#amazonSave");
  await page.waitForSelector("#amazonUpdate", {visible: true});
  page.once("dialog", dialog => dialog.dismiss());
  await page.click("#amazonUpdate");
  assert.equal(calls.length, 0);
  page.once("dialog", dialog => dialog.accept());
  await page.click("#amazonUpdate");
  await page.waitForSelector("#amazonUpdate", {hidden: true});
  assert.deepEqual(calls, [{action: "update", revision: "reviewed"}]);
});

test("configured installations open Test directly; other backends skip companion discovery", async t => {
  for (const backend of [settings.options.backend, "adventures"]) {
    const options = {...settings.options, backend, skill_id: "amzn1.ask.skill.test", ha_url: "https://example.org"};
    const data = {"/settings.json": {...settings, configured: true, options}};
    if (backend === settings.options.backend) data["/echoes.json"] = {status: "ready", echoes: []};
    const page = await open(t, data);
    await page.waitForSelector("#refresh:enabled", {visible: true});
    assert.equal(await page.$eval("nav button:last-child", el => el.getAttribute("aria-current")), "step");
    if (backend === "adventures") {
      await page.click("nav button:first-child");
      await page.waitForSelector("#alternate", {visible: true});
      assert.equal(await page.$eval("#next", next => next.disabled), false);
    }
  }
});
