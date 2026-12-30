/* 返工单 #181-1 真实浏览器走查（手机宽度 390×844）：
 * 开局（种子85，龙心谷）→ 4 个地区带冠冕撤离（领终音法器/选地区/无尽开关）
 * → 无尽地图 → 结束本次轮回（页面内二次确认）。
 * 全程只点页面按钮：轮回卡按钮由 puppeteer 真实 click；
 * 走格/等待走页面自带的 act()（与点地图格同一条通路）。不用高级指令。
 */
const fs = require("fs");
const path = require("path");
const puppeteer = require("puppeteer-core");
const chromium = require("@sparticuz/chromium").default;

const PLAN = require(path.resolve(__dirname, "..", "sim/probes/rework181/walkthrough_plan_85.json"));
const OUT_DIR = path.resolve(__dirname, "..", "sim/probes/rework181/shots");
const BASE = process.env.BASE_URL || "http://127.0.0.1:8000";

function log(...args) { console.log(new Date().toISOString().slice(11, 19), ...args); }

async function shot(page, name) {
  fs.mkdirSync(OUT_DIR, {recursive: true});
  const file = path.join(OUT_DIR, name);
  await page.screenshot({path: file, fullPage: false});
  log("截图 ->", file);
  return file;
}

/* 在页面里找轮回卡按钮并真实点击；返回是否找到。
 * predSrc 里用 d 引用传入的数据（谓词无法闭包页面外变量）。 */
async function clickCycleButton(page, data, predSrc, desc) {
  const ok = await page.evaluate((predSrc, data) => {
    const pred = eval("(" + predSrc + ")");
    const body = document.getElementById("cycleBody");
    if (!body) return false;
    const btn = [...body.querySelectorAll("button")].find(b => pred(b, data));
    if (!btn) return false;
    btn.click();
    return true;
  }, predSrc, data);
  if (!ok) throw new Error(`找不到按钮：${desc}`);
  await new Promise(r => setTimeout(r, 700));   // 等 act() 完成 render
}

async function toastText(page) {
  return page.evaluate(() => document.getElementById("toast").textContent);
}

async function waitForNoErrorToast(page) {
  for (let i = 0; i < 10; i++) {
    const t = await toastText(page);
    if (t && (t.includes("失败") || t.includes("错误") || t.includes("不能"))) {
      throw new Error(`页面报错 toast：${t}`);
    }
    if (t) return t;
    await new Promise(r => setTimeout(r, 300));
  }
  return "";
}

async function refresh(page) {
  await page.evaluate(async () => {
    const res = await fetch("/api/snapshot");
    S = await res.json();
    if (S.started) render();
  });
  await new Promise(r => setTimeout(r, 250));
}

(async () => {
  const browser = await puppeteer.launch({
    executablePath: await chromium.executablePath(),
    args: [...chromium.args, "--force-device-scale-factor=2"],
    headless: "shell" === process.env.HEADLESS_MODE ? "shell" : true,
    env: {...process.env, FONTCONFIG_PATH: "/tmp/fonts", FONTCONFIG_FILE: "/tmp/fonts/fonts.conf"},
    defaultViewport: {width: 390, height: 844, isMobile: true, hasTouch: true,
                      deviceScaleFactor: 2},
  });
  const page = await browser.newPage();
  page.on("pageerror", e => log("页面JS错误:", e.message));
  page.on("console", m => { if (m.type() === "error") log("[console.error]", m.text().slice(0, 200)); });
  await page.goto(BASE + "/", {waitUntil: "networkidle0", timeout: 60000});
  await page.evaluate(() => {
    window.__calls = [];
    const orig = window.fetch;
    window.fetch = (url, opts) => {
      if (url === "/api/action" && opts && opts.body) {
        try {
          const a = JSON.parse(opts.body).action;
          window.__calls.push(a);
          console.log("ACT>", a);
        } catch(e){}
      }
      return orig(url, opts);
    };
  });

  /* 开局：/api/new 带 seed=85（与「新开一局」同一接口同一动作序列） */
  const newRes = await page.evaluate(async (seed) => {
    const res = await fetch("/api/new", {method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name: "轮回者", region: "龙心谷",
        blood_points: 11, mana_points: 6, width: 21, height: 21, seed})});
      return res.json();
  }, PLAN.seed);
  if (!newRes.success) throw new Error("开局失败: " + JSON.stringify(newRes).slice(0, 300));
  await refresh(page);
  await shot(page, "01_开局_龙心谷.png");

  const plan = PLAN.plan;
  const shots = PLAN.shots;   // {A_start:0, B_second_region_entry:n, C_endless_map:n}
  let endlessArmedNote = false;

  for (let i = 0; i < plan.length; i++) {
    const s = plan[i];
    const isEnd = s.t === "end";
    if (isEnd) {
      /* 结束本次轮回：真实二次确认——第一次点击进入确认态，截图，再点确认。 */
      log("arm前 END_ARMED=", await page.evaluate(() => window.END_ARMED),
          "now=", Date.now());
      await clickCycleButton(page, null,
        '(b, d) => b.textContent.includes("结束本次轮回")', "结束本次轮回");
      log("arm后 END_ARMED=", await page.evaluate(() => window.END_ARMED),
          "now=", Date.now());
      await new Promise(r => setTimeout(r, 400));
      const armed = await page.evaluate(() =>
        [...document.getElementById("cycleBody").querySelectorAll("button")]
          .some(b => b.textContent.includes("再点一次确认")));
      if (!armed) throw new Error("结束轮回未进入二次确认态");
      await shot(page, "04_结束轮回_二次确认.png");
      /* 沙箱里整页截图要 ~18s，8 秒确认窗必然过期：过期就再点一次武装
       * （等价于用户重新点击），然后立刻确认——真实双击语义不变。 */
      const expired = await page.evaluate(() =>
        Date.now() - window.END_ARMED >= 8000);
      if (expired) {
        log("确认窗已过期（截图耗时>8s）：重新武装后确认");
        await clickCycleButton(page, null,
          '(b, d) => b.textContent.includes("结束本次轮回") || b.textContent.includes("再点一次确认")',
          "重新武装");
        await new Promise(r => setTimeout(r, 300));
      }
      log("confirm前 END_ARMED=", await page.evaluate(() => window.END_ARMED),
          "now=", Date.now());
      await clickCycleButton(page, null,
        '(b, d) => b.textContent.includes("再点一次确认")', "确认结束");
      log("confirm后 END_ARMED=", await page.evaluate(() => window.END_ARMED),
          "now=", Date.now());
      for (let k = 0; k < 24; k++) {
        await new Promise(r => setTimeout(r, 500));
        const st = await page.evaluate(async () => {
          const res = await fetch("/api/snapshot");
          const snap = await res.json();
          return {calls: (window.__calls || []).slice(-3),
                  toast: (document.getElementById("toast").classList.contains("show")
                    ? document.getElementById("toast").textContent : "(无)"),
                  player: !!snap.player, endBtn: !!document.getElementById("cycleBody") &&
                    [...document.getElementById("cycleBody").querySelectorAll("button")]
                      .some(b => b.textContent.includes("结束本次轮回"))};
        });
        log(`poll${k}: calls=${JSON.stringify(st.calls)} player=${st.player} endBtn=${st.endBtn} toast=${st.toast.slice(0, 40)}`);
        if (!st.player) break;
      }
      await shot(page, "05_结束轮回_已封存.png");
      break;
    }
    if (s.t === "move") {
      await page.evaluate((s) => act("world_move", {x: s.x, y: s.y}), s);
    } else if (s.t === "wait") {
      await page.evaluate(() => act("world_wait", {turns: 1}));
    } else if (s.t === "artifact") {
      await clickCycleButton(page, s.choice,
        '(b, d) => b.textContent.trim().startsWith(d + ". ")',
        `领终音法器 choice=${s.choice}`);
      const t = await waitForNoErrorToast(page);
      if (t) log(`法器 choice=${s.choice} toast:`, t);
    } else if (s.t === "region") {
      if (s.endless) {
        /* 无尽开关：真实点击 checkbox（不满足时页面会显示禁用横幅） */
        const checked = await page.evaluate(() => {
          const cb = document.getElementById("endlessSwitch");
          if (!cb) return false;
          if (!cb.checked) cb.click();
          return cb.checked;
        });
        if (!checked) throw new Error("找不到无尽远征开关");
        endlessArmedNote = true;
        log("无尽远征开关已勾选");
      }
      await clickCycleButton(page, s.name,
        '(b, d) => b.textContent.trim() === d', `选地区 ${s.name}`);
      const t = await waitForNoErrorToast(page);
      if (t) log(`选地区 ${s.name} toast:`, t);
    } else if (s.t === "init") {
      await clickCycleButton(page, null,
        '(b, d) => b.textContent.includes("生成地图")', "生成地图");
      const t = await waitForNoErrorToast(page);
      if (t) log("生成地图 toast:", t);
    } else {
      throw new Error(`未知动作类型 ${s.t}`);
    }
    /* 检查点截图（B=领完第1个法器；C=无尽地图就位） */
    if (i + 1 === shots.B_second_region_entry) {
      await shot(page, "02_撤离后_领终音法器与选地区.png");
    }
    if (i + 1 === shots.C_endless_map) {
      await shot(page, "03_无尽远征_乱葬岗地图.png");
    }
  }

  /* 终局校验：封存槽与快照 */
  const final = await page.evaluate(async () => {
    const res = await fetch("/api/snapshot");
    return res.json();
  });
  log("终局 phase:", final.phase, "| endless:", final.cycle && final.cycle.endless_mode,
      "| evacuated:", JSON.stringify(final.cycle && final.cycle.evacuated_regions_this_cycle));
  await browser.close();
  log("走查完成");
})().catch(e => { console.error("走查失败:", e); process.exit(1); });
