const puppeteer = require("puppeteer-core");
const chromium = require("@sparticuz/chromium").default;
(async () => {
  const browser = await puppeteer.launch({
    executablePath: await chromium.executablePath(),
    args: [...chromium.args],
    headless: true,
    env: {...process.env, FONTCONFIG_PATH: "/tmp/fonts", FONTCONFIG_FILE: "/tmp/fonts/fonts.conf"},
    defaultViewport: {width: 390, height: 844, isMobile: true, hasTouch: true},
  });
  const page = await browser.newPage();
  page.on("pageerror", e => console.log("页面JS错误:", e.message));
  page.on("console", m => console.log("[console]", m.text()));
  await page.goto("http://127.0.0.1:8000/", {waitUntil: "networkidle0"});
  // 拦截 fetch 记录动作
  await page.evaluate(async () => {
    window.__calls = [];
    const orig = window.fetch;
    window.fetch = (url, opts) => {
      if (url === "/api/action" && opts && opts.body) {
        try { window.__calls.push(JSON.parse(opts.body).action); } catch(e){}
      }
      return orig(url, opts);
    };
    // 真实开局快照 + 打开 can_end_cycle 开关，让真实 renderCycle 渲染结束按钮
    const res = await fetch("/api/new", {method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name: "探针", region: "龙心谷", blood_points: 11,
        mana_points: 6, seed: 6})});
    const data = await res.json();
    S = data.snapshot;
    S.cycle.can_end_cycle = true;
    render();
  });
  const texts1 = await page.evaluate(() =>
    [...document.getElementById("cycleBody").querySelectorAll("button")].map(b => b.textContent));
  console.log("按钮：", JSON.stringify(texts1));
  await page.click("#cycleBody button");            // 点结束（进入确认态）
  await new Promise(r => setTimeout(r, 300));
  const texts2 = await page.evaluate(() =>
    [...document.getElementById("cycleBody").querySelectorAll("button")].map(b => b.textContent));
  console.log("确认态按钮：", JSON.stringify(texts2));
  await page.evaluate(() => {
    const b = [...document.getElementById("cycleBody").querySelectorAll("button")]
      .find(b => b.textContent.includes("再点一次确认"));
    b.click();
  });
  await new Promise(r => setTimeout(r, 1200));
  const calls = await page.evaluate(() => window.__calls);
  const toast = await page.evaluate(() => document.getElementById("toast").textContent);
  console.log("fetch 动作：", JSON.stringify(calls), "| toast:", toast);
  await browser.close();
})().catch(e => { console.error("探针失败:", e); process.exit(1); });
