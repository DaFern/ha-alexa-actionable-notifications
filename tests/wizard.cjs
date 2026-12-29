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

async function open(t, data) {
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
    if (origin !== "https://guide.test") return request.abort();
    if (files[pathname]) {
      const [contentType, file] = files[pathname];
      return request.respond({contentType, body: fs.readFileSync(path.join(app, file))});
    }
    if (pathname === "/favicon.ico") return request.respond({status: 204});
    if (!(pathname in data) || request.method() !== "GET") {
      errors.push(`Unexpected request: ${request.method()} ${pathname}`);
      return request.abort();
    }
    return request.respond({contentType: "application/json", body: JSON.stringify(data[pathname])});
  });
  await page.goto("https://guide.test/");
  await page.waitForSelector("article:not([hidden])");
  return page;
}

test("Prepare gates all steps, refreshes on return and carries the companion name into the model", async t => {
  const data = {"/settings.json": settings, "/prerequisites.json": {media: "missing", companion: "missing"}};
  const page = await open(t, data);
  await page.waitForSelector("#mediaInstall:not([hidden])");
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
  await page.click("#next");
  await page.click("#next");
  await page.click("#next");
  await page.waitForSelector("#region", {visible: true});
  await page.select("#region", "https://layla.amazon.com/");
  await page.click("#next");
  await page.waitForSelector("#apply:enabled", {visible: true});
  assert.equal(await page.$eval("#reviewName", el => el.textContent), "my helper");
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

test("mobile rebuild banner downloads the active model independently of draft edits", async t => {
  const options = {...settings.options, skill_id: "amzn1.ask.skill.test", ha_url: "https://example.org"};
  const model_status = {version: 2, locale: "en-GB", pending: true, automatic: false,
    status: "unverified", warning: "", detail: "Check build", notice: "Rebuild required: new intent"};
  const page = await open(t, {"/settings.json": {...settings, configured: true, options, model_status},
    "/echoes.json": {status: "ready", echoes: []}});
  assert.match(await page.$eval("#buildState", el => el.textContent), /Check rebuild · Model v2 · en-GB/);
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
