# engine_v2 · 新引擎小样

验证「结构撑不撑得住」，不做界面、不搬其它内容。旧引擎（`engine/`）一行未改，本目录完全独立。

```bash
.venv/bin/python -m engine_v2.acceptance      # 跑验收剧本，打印逐步记录
.venv/bin/python -m pytest tests/test_engine_v2_core.py -q
```

## 一、结构

| 文件 | 作用 |
| --- | --- |
| `model.py` | 角色＝可改的格子：数值、种族、阵营、状态、持有能力、持有遗物。没有“主角”。`Cell` / `GuardedList` 只在基本动作的写作用域里能改，绕路直接抛 `OutsideBasicAction`。 |
| `ledger.py` | 账本：每笔改动记 `before`／`after`／`undo`，代价条目记 `restorable=False`（倒回不退）；随机抽取单独记一栏，倒回时作废重掷。 |
| `basic.py` | 基本动作词表：改格子、付代价、出手、生命、状态、能力、遗物、组、随机。引擎里**只有**这些动词能改状态。 |
| `game.py` | 结算单（`Sheet`）：开单 → 付代价 → 插手 → 执行 → 记账 → 触发；排队、回合、残韵插入窗口、平分、持续递减、倒回。 |
| `registry.py` | 能力＝数据：时机、条件（目标模式）、代价、目标、动作。数据对不上仓库文档就报错。 |
| `docs.py` | 从《全道纹索引》《物品索引》《规则正文》读原文、残韵边集、六族清单。 |
| `data/*.json` | 全部名字都在这里（能力、遗物、种族、组名）。引擎代码里一个名字都不写，`tests/test_engine_v2_core.py` 有扫描测试。 |

## 二、结算规则落地

1. 回始按 法限→血限→当前生命 从大到小排队；三项全同成组，首回合随机定序，之后每回合组内轮转一位（`Game.compute_order`）。
2. 出手、跳过、行动完毕按单个角色算；`持续X` 在该角色自己行动完毕时减 1，一回合只减一次（`Game._tick_durations` 用 `ticked_round` 挡住重复）。`Game.has_valid_action` 只认“要占出手且现在做得了”的行动。
3. 结算先发生先结算；代价付了不退；目标不合法或付不起，整张单作废且不扣出手。

## 三、能力数据格式

```json
{
  "key": "dmg_square",              // 引擎只认键
  "heading": "杀伐",                 // 名字与原文从《全道纹索引》按标题读
  "timing": "active",
  "cost": [{"resource": "mana", "expr": "X"}],
  "target": {"mode": "explicit", "count": "1"},
  "duration": null,                 // null / "inf" / "X"
  "ops": [{"op": "lose_hp", "amount": "X*X"}]
}
```

动作词表（数据只能点这些，不能自带代码）：
`lose_hp`、`gain_hp`（可带 `clawback` 到期扣回）、`random_hits`、`make_group`（`spread` / `shared_cost`）、
`disable_abilities`、`move_status`、`morph_race`。

**现场新增道纹**：只往数据里写一条（`data/samples/new_ability.json` 是范例），
`registry.install_ability(...)` 装上即可；带 `extra_edges` 就自动进残韵边集，
波及组与残韵对它无差别生效。验收剧本第六节就是照这个做的。

## 四、倒回

`Game.rewind_to_round_start()`：按账本还原到本回合开始的检查点，
位置／状态／格子值回滚，**法力、生命、出手、耐久等已付代价不退**，
随机记录作废——同样的动作再走一次会重掷。

## 五、本次只靠基本动作拼不出来、补了什么

- 格子读写：`set_cell` / `add_int`（每次一条账本，记 before）。
- 付代价：`pay`（法力／生命／冷却／属性点；`restorable=False`）。
- 出手：`spend_action` / `gain_action`（按单个角色记）。
- 生命与状态：`change_hp` / `add_status` / `remove_status` / `move_status` / `set_status_field`。
- 能力与遗物：`grant_ability` / `remove_ability` / `set_ability_disabled` / `grant_relic` / `set_relic_field`。
- 组：`add_group`（平分组、均摊组）。
- 随机：`draw`（必须进账本，倒回作废重掷）。

## 六、待裁定

1. 平分除不尽的余数归属（现按排队顺序一位一位发）。
2. 变形条目写的“先天遗物固定【偏执】”与《规则正文·种族》的先天遗物表不一致
   （现按《规则正文》：每族各一件、NPC 族没有），被顶掉的先天遗物标成“保留、到期换回、不算丢弃”。
3. 冰冻是“持续∞”，规则里没有自然到期（现用测试用动作 `end_status` 演示解除）。
4. 波及／均摊组本身是“持续∞”，战终怎么清（本小样未做战终）。
