# engine_v2 · 新引擎小样（返工后）

验证「结构撑不撑得住」，不做界面、不搬其它内容。旧引擎（`engine/`）一行未改，本目录完全独立。

```bash
.venv/bin/python -m engine_v2.acceptance              # 跑验收剧本，打印逐步记录
.venv/bin/python -m pytest tests/test_engine_v2_core.py -q
.venv/bin/python -m pytest tests/test_engine_v2_rework.py -q
```

返工验收记录见 `engine_v2/验收记录.txt`（贴的是实际运行输出）。

## 一、结构

| 文件 | 作用 |
| --- | --- |
| `model.py` | 角色＝可改的格子：数值、种族、阵营、状态、持有能力、持有遗物。没有“主角”。`Cell` / `GuardedList` 只在基本动作的写作用域里能改，绕路直接抛 `OutsideBasicAction`。 |
| `ledger.py` | 账本：每笔改动记 `before`／`after`／`undo`，代价条目记 `restorable=False`（倒回不退）；随机抽取单独记一栏，倒回时作废重掷。 |
| `basic.py` | 基本动作词表：改格子、付代价、出手、生命、状态、能力、遗物、组、随机。引擎里**只有**这些动词能改状态。 |
| `sheet.py` | 结算单：`Effect`（要做的事）、`CostItem`（要付的代价）、`PHASES`（开单→付代价→执行）。 |
| `events.py` | **通用事件总线**：`sheet.before／sheet.after／cost.before／cost.after／effect.before／effect.after` 六个事件点，监听器按注册顺序（先来后到）依次插手，能改内容／改数值／拆分／拦截／禁止。 |
| `effects.py` | 效果脚本：把数据里的 `ops` 逐条跑成基本动作；`resolve_amount` 支持 `{"ref": ...}` 取单据上的值。 |
| `game.py` | 回合与结算流程：排队、开单、付代价、执行、记账、持续递减、倒回、插手选项。**不含任何能力名或能力专用分支。** |
| `registry.py` | 能力＝数据：时机、条件、代价、目标、动作、监听器。数据对不上仓库文档就报错。 |
| `docs.py` | 从《全道纹索引》《物品索引》《规则正文》读原文、残韵边集（类型名也由文档逐行给出）、六族清单。 |
| `data/*.json` | 全部名字与全部规则参数都在这里（能力、遗物、种族、组名、监听器）。 |

## 二、结算规则落地

1. 回始按 法限→血限→当前生命 从大到小排队；三项全同成组，首回合随机定序，之后每回合组内轮转一位（`Game.compute_order`）。
2. 出手、跳过、行动完毕按单个角色算；`持续X` 在该角色自己行动完毕时减 1，一回合只减一次。
3. 结算先发生先结算；代价付了不退；目标不合法或付不起，整张单作废且不扣代价。
4. 平分除不尽时，**每一份各自向上取整**（波及 9 点两人＝5/5；共罪 3 法力两人＝2/2）。

## 三、“某件事发生前后”插手机制

数据里写 `listen`，引擎只负责在事件点把单子交出去：

```json
{
  "on": "effect.before",
  "when": {"kind": "damage_group", "member": "target"},
  "action": {"type": "split_effect", "count": "members", "ceil": true}
}
```

- 事件点：`sheet.before` / `sheet.after` / `cost.before` / `cost.after` / `effect.before` / `effect.after`。
- 插手动作：`absorb`（吃掉一部分，可记到状态的数值格）、`split_effect` / `split_cost`（拆成几份，各自向上取整）、
  `add_effect`、`forbid`（整单或单项无效）、`replace_sheet_ability`（换掉整张单的道纹）、
  `grant_ability`（插手者学会）、`add_status` 等。
- 拆出来的子项带 `done_listeners` 标记，同一条监听器不会对自己的产物再跑一遍（挡住自我递归）。
- 残韵的“选哪条边”也是数据：`"choose": {"type": "edges", "exclude_held": true}`，
  横竖由引擎给候选（从发动者的道纹出发、按边集类型、排除自己已有的），插手者只能从候选里挑。

**波及、共罪、残韵全部改成数据里的监听器**，原先写在 `game.py` 里的三个专用分支已删：

| 原本的专用分支 | 现在 |
| --- | --- |
| 付代价流程里“这单属于均摊组就以组员分” | `data/abilities.json` 的 `cost.before` 监听器 |
| 效果落地流程里“这单属于平分组就平分” | `data/abilities.json` 的 `effect.before` 监听器 |
| 残韵插入窗口（一段专门的窗口函数） | `data/relics.json` 里遗物的 `sheet.before` 监听器 |

## 四、能力数据格式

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
`lose_hp`、`gain_hp`（可带 `clawback` 到期扣回）、`random_hits`、`make_group`、
`disable_abilities`、`transfer_status`、`morph_race`（种族三步）、`add_status`。

**只写数据、不改引擎**就能装上新能力：`data/samples/trial_abilities.json` 是三条真能力
（格挡／反伤／封锁），`registry.install_ability(entry)` 装上即可；
`data/samples/new_ability.json` 是“现场新增道纹”的范例，带 `extra_edges` 会自动进残韵边集。

## 五、倒回

`Game.rewind_to_round_start()`：按账本还原到本回合开始的检查点，
位置／状态／格子值回滚，**法力、生命、出手、耐久等已付代价不退**，
随机记录作废——同样的动作再走一次会重掷。

> 返工前的 bug：倒回之后 `持续X` 不再递减。原因是递减时只写了状态对象、没走账本，
> 倒回把“已经减过”的回合号留在了旧值上。现在递减一律经基本动作记账（`last_tick_round` 也进账本），
> 倒回会把回合号一并还原。

## 六、插手的四个实测 bug（已修）

| bug | 修法 |
| --- | --- |
| 平分取整 | 每一份各自向上取整（`ceil_share`），波及 9/2＝5/5、共罪 3/2＝2/2 |
| 倒回后持续不再递减 | 递减走账本（含回合号），见第五节 |
| 流动不填接收人 | 目标不合法 → 整单作废 → 不扣法力/出手 |
| 残韵 | 同一窗口可多人先后插（先来后到）；发动者本人也能插；他人插则**永久替换**发动者的道纹、插手者**学会**；自用则保留母本另学会新道纹 |

## 七、引擎里仍只为某一个能力服务的代码

这些是**动词**，参数全在数据里；第二个能力要用时不必改引擎，只是目前恰好只有一个调用者：

| 位置 | 目前的使用者 | 为什么还留着 |
| --- | --- | --- |
| `effects.py · disable_abilities` | 冰冻 | 停用道纹是通用动词（`count`／持续由数据给） |
| `effects.py · transfer_status` | 流动 | 搬状态需要源、接收人、条数，全由数据与参数给 |
| `effects.py · set_race / swap_innate_relic / revert_race / restore_innate_relic` | 变形 | 三步变形是数据里的一条 `ops` 序列，到期动作写在 `on_expire` |
| `game.py · 随机总量拆分` | 阴阳 | 上限、段数在数据里 |
| `game.py · clawback` | 再生 | 扣回动作写在数据的 `on_expire` 里 |

## 八、待裁定

1. 变形条目写的“先天遗物固定【偏执】”与《规则正文·种族》的先天遗物表不一致
   （现按《规则正文》：每族各一件、NPC 族没有），被顶掉的先天遗物标成“保留、到期换回、不算丢弃”。
2. 冰冻是“持续∞”，规则里没有自然到期（现用测试用动作 `end_status` 演示解除）。
3. 波及／均摊组本身是“持续∞”，战终怎么清（本小样未做战终）。
