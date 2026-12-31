/* Run against the real Web server: npm ci --prefix .uitest; node .uitest/wanjunyin.js.
 * Only arena setup uses a fixture API. Combat, the reaction, and its continuation
 * go through actual rendered controls in Chromium. Outcome values come from the
 * real responses and must also appear in the page. */
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const puppeteer = require("puppeteer-core");
const chromium = require("@sparticuz/chromium").default;

const BASE = process.env.BASE_URL || "http://127.0.0.1:8000";
const OUT = process.env.SHOT_DIR || path.resolve(__dirname, "../sim/probes/rework_target_limits/shots");
const DUEL = {
  seed: 9, manual_both: true, direct: true,
  a: {mode: "free", name: "持印者", blood_limit: 60, mana_limit: 0,
      daowen: ["杀伐"], consumables: ["万钧印"]},
  b: {mode: "free", name: "对手", blood_limit: 60, mana_limit: 1, daowen: ["杀伐"]},
};

const pathIs = (response, url) => new URL(response.url()).pathname === url;
const selector = text => `#battleBody button::-p-text(${text})`;
async function click(page, css) {
  await page.locator(css).setTimeout(5000).click();
}
async function shot(page, file) {
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({path: path.join(OUT, file)});
}
const itemUses = snapshot => snapshot.player.consumables.find(item => item.name === "万钧印").uses;
const enemy = snapshot => snapshot.battle.combatants.find(c => c.ref === "enemy:0");

async function walk(browser, answer) {
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", error => errors.push(String(error)));
  let submitted = 0;
  page.on("request", req => {
    if (req.method() === "POST" && new URL(req.url()).pathname === "/api/ui_monster_phase") submitted++;
  });
  try {
    await page.setViewport({width: 1100, height: 780, deviceScaleFactor: 1});
    await page.goto(BASE);
    const setup = await page.evaluate(async payload => (await fetch("/api/lab/duel", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
    })).json(), DUEL);
    assert.ok(setup.success, JSON.stringify(setup));
    assert.equal(itemUses(setup.snapshot), 3);
    await page.reload();
    const started = page.waitForResponse(res => pathIs(res, "/api/action"));
    await click(page, selector("开始本回合"));
    const {snapshot: before} = await (await started).json();
    assert.equal(before.battle.turn_side, "opponent_side");
    await click(page, "#battleBody .side-enemy button::-p-text(行动)");
    await click(page, selector("行动（点选目标/道纹）"));
    await page.waitForSelector("#battleBody .menu-panel select");
    assert.deepEqual(await page.select("#battleBody .menu-panel select", "阴阳"), ["阴阳"]);
    const prompted = page.waitForResponse(res => pathIs(res, "/api/ui_monster_phase"));
    await click(page, selector("发动选中道纹"));
    const {settlement_choice: choice} = await (await prompted).json();
    assert.equal(choice.holder, "持印者");
    assert.equal(choice.context.source, "对手");
    assert.equal(choice.context.remaining_uses, 3);
    assert.equal(choice.context.durability_cost, 1);
    const amount = choice.context.amount;
    assert.ok(amount > 0);
    await page.waitForSelector("#settlementDialog[open]");
    await page.keyboard.press("Escape");  // Closing isn't an answer.
    assert.ok(await page.$("#settlementDialog[open]"));
    if (answer === "decline") {  // Lost browser state can pick up the same waiting choice.
      await page.reload();
      await page.waitForSelector("#settlementDialog[open]");
    }
    const button = `#settlementDialog button[data-answer="${answer}"]`;
    await page.hover(button);
    await shot(page, `${answer}-01-prompt.png`);
    const reply = page.waitForResponse(res => pathIs(res, "/api/settlement_choice"));
    await click(page, button);
    const done = await (await reply).json();
    assert.ok(done.success, JSON.stringify(done));
    assert.equal(submitted, 1, "the enemy action is not resubmitted");
    const after = done.snapshot;
    const used = answer === "use";
    assert.deepEqual([after.player.hp, enemy(after).hp, itemUses(after)],
                     used ? [60, 60 - amount, 2] : [60 - amount, 60, 3]);
    assert.equal(enemy(after).actions_used, enemy(before).actions_used + 1);
    assert.equal(after.battle.turn_side, "player_side");
    assert.equal(after.battle.monster_pending, false);
    await page.waitForSelector("#settlementDialog[open]", {hidden: true});
    await page.waitForFunction(label => document.querySelector("#log").innerText.includes(label),
                               {}, `万钧印：已选择${used ? "用" : "不用"}`);
    await page.mouse.move(0, 0);
    await shot(page, `${answer}-02-result.png`);
    assert.deepEqual(errors, []);
    console.log(`${answer}: 待结算伤害 ${amount}；持印者 HP ${before.player.hp}→${after.player.hp}；` +
                `对手 HP ${enemy(before).hp}→${enemy(after).hp}；` +
                `耐久 ${itemUses(before)}→${itemUses(after)}；敌方提交 ${submitted} 次`);
  } finally { await page.close(); }
}

(async () => {
  await fs.mkdir(OUT, {recursive: true});
  const browser = await puppeteer.launch({
    executablePath: process.env.CHROME_BIN || await chromium.executablePath(),
    args: chromium.args, headless: "shell",
  });
  try {
    console.log(await browser.version());
    for (const answer of ["use", "decline"]) await walk(browser, answer);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
