# 万钧印：真实浏览器验收

- **环境**：Headless Chromium `158.0.8127.0`，1100×780。演武场固定种子 `9`。
- **场景**：只通过正式演武场接口预置 A 方持印者与 B 方对手各 60 生命，万钧印耐久 3。随后全部走网页按钮：开始本回合 → B 方行动 → 点选【阴阳】X=1 → 发动 → 在结算弹窗点选。没有通过调试接口改战斗值，也没有重提敌方行动。
- **恢复**：两个分支都在弹窗里按过 Esc（不视为答复）；「不用」分支在待答复时刷新页面，然后点击原选择。

| 按钮 | 持印者生命 | 对手生命 | 万钧印耐久 | 截图 |
| --- | --- | --- | --- | --- |
| 用 | 60 → 60 | 60 → 59 | 3 → 2 | [询问](shots/use-01-prompt.png) · [结算](shots/use-02-result.png) |
| 不用 | 60 → 59 | 60 → 60 | 3 → 3 | [询问](shots/decline-01-prompt.png) · [结算](shots/decline-02-result.png) |

复跑（两个终端；演武场会替换服务器当前同一局，请单独启动验收用进程）：

```bash
python3 webapp/server.py
```

```bash
npm ci --prefix .uitest
node .uitest/wanjunyin.js
```

可用 `BASE_URL` 指定服务器，`CHROME_BIN` 指定本机 Chromium 可执行文件，`SHOT_DIR` 指定截图目录。默认用锁文件中的 `@sparticuz/chromium`，宿主须有 Chromium 的共享库与 CJK 字体。服务端并发门禁、多段继续和模拟器默认答复另由 `tests/test_webapp_settlement_choices.py` 覆盖。
