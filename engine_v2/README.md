# engine_v2 · 新引擎小样（返工后）

验证「结构撑不撑得住」，不做界面、不搬其它内容。旧引擎（`engine/`）一行未改，本目录完全独立。

```bash
.venv/bin/python -m engine_v2.acceptance              # 跑验收剧本，打印逐步记录
.venv/bin/python -m pytest tests/test_engine_v2_core.py -q      # 结构
.venv/bin/python -m pytest tests/test_engine_v2_rework.py -q    # 第一轮返工
.venv/bin/python -m pytest tests/test_engine_v2_triggers.py -q  # 第二轮返工
.venv/bin/python -m pytest tests/test_engine_v2_zeroing.py -q   # 第三轮返工（归零／命零）
```

逐条对照《规则正文》的结算类条文见 `engine_v2/对照表-规则正文.md`（70 条）。

返工验收记录见 `engine_v2/验收记录.txt`（贴的是实际运行输出）。

## 一、结构

| 文件 | 作用 |
| --- | --- |
| `model.py` | 角色＝可改的格子：数值、种族、阵营、状态、持有能力、持有遗物。没有“主角”。`Cell` / `GuardedList` 只在基本动作的写作用域里能改，绕路直接抛 `OutsideBasicAction`。 |
| `ledger.py` | 账本：每笔改动记 `before`／`after`／`undo`，代价条目记 `restorable=False`（倒回不退）；随机抽取单独记一栏，倒回时作废重掷。 |
| `basic.py` | 基本动作词表：改格子、付代价、出手、生命、状态、能力、遗物、组、随机。引擎里**只有**这些动词能改状态。 |
| `sheet.py` | 结算单：`Effect`（要做的事，带 `source_uid` 记“谁造成的”）、`CostItem`（要付的代价）、事件单（`kind="event"`）。 |
| `events.py` | **通用事件总线**：17 个事件点（结算单六处 ＋ 回合／行动／归零／命零／进出场／状态十一个），监听器按注册顺序（先来后到）依次插手，能改内容／改数值／拆分／拦截／禁止。 |
| `effects.py` | 效果脚本：把数据里的 `ops` 逐条跑成基本动作；`resolve_amount` 支持 `{"ref": ...}` 取单据上的值。 |
| `game.py` | 回合与结算流程：排队、开单、付代价、执行、记账、持续递减、倒回、插手选项；`open_event` 把“不是道纹引起的事”也开成结算单。**不含任何能力名或能力专用分支。** |
| `registry.py` | 能力＝数据：时机、条件、代价、目标、动作、监听器。数据对不上仓库文档就报错。 |
| `docs.py` | 从《全道纹索引》《物品索引》《规则正文》读原文、残韵边集（类型名也由文档逐行给出）、六族清单。 |
| `data/*.json` | 全部名字与全部规则参数都在这里（能力、遗物、种族、组名、监听器）。 |

## 二、结算规则落地

1. 回始按 法限→血限→当前生命 从大到小排队；三项全同成组，首回合随机定序，之后每回合组内轮转一位（`Game.compute_order`）。
2. 出手、跳过、行动完毕按单个角色算；`持续X` 在该角色自己行动完毕时减 1，一回合只减一次。
3. 结算先发生先结算；代价付了不退；目标不合法或付不起，整张单作废且不扣代价。
4. 平分除不尽时，**每一份各自向上取整**（波及 9 点两人＝5/5；共罪 3 法力两人＝2/2）。
5. **不是道纹引起的事也开单**：回合节点、状态到期（含到期扣血）、命零、进出场、状态获得，
   都在 `game.open_event` 里开一张“事件结算单”，一样付代价、一样执行效果、一样记账。
   没人听、也没有到期动作就不开单（省得日志全是空单）。
6. **归零不是死亡**（《规则正文》177／178）：当前生命或血限**变成 0 的那一瞬**叫归零，
   归零那一刻开 `zero` 事件单，归零者仍然活着——能行动、能被选、能被回复救回；
   到**下回合回始**仍为 0 才判命零（`Game.begin_round()` 的第一步 `judge_deaths()`，
   开 `hp.zero`＋`leave` 单并置 `alive=False`）。血限归零走同一套流程。
   判死只剩这一处，结算单／事件单结束时都不判。
7. **属性上限**：上限就是上限——回复按 `blood_limit` 封顶、溢出丢弃；上限升降直接同步当前值
   （`basic.set_panel`／`effects.add_panel`），这一步不算“回复”，降到 0 即归零。

## 三、“某件事发生前后”插手机制

数据里写 `listen`，引擎只负责在事件点把单子交出去：

```json
{
  "on": "effect.before",
  "when": {"kind": "damage_group", "member": "target"},
  "action": {"type": "split_effect", "count": "members", "ceil": true}
}
```

- 事件点分两批：

| 批次 | 事件点 |
| --- | --- |
| 结算单上的六处 | `sheet.open`（开单后）／`cost.before`／`sheet.before`（代价付完、执行前）／`effect.before`／`effect.after`／`sheet.after` |
| 不是道纹引起的十一处 | `round.begin` 回始／`round.end` 回终／`turn.begin` 行动开始／`turn.end` 行动完毕／`enemy.turn.end` 敌回终／`zero` 归零（生命或血限刚变 0 那一刻）／`hp.zero` 命零（回始判死时）／`enter` 进场／`leave` 离场／`status.gain` 状态获得／`status.expire` 状态到期 |

  “敌回终”＝**敌对的单个角色**行动完毕；本小样把“敌对”实现为**阵营不同**（`Game.is_enemy`，阵营写在角色格子里，引擎不认具体阵营名），已列入第八节待裁定。
- 插手动作：`absorb`（吃掉一部分，可记到状态的数值格）、`split_effect` / `split_cost`（拆成几份，各自向上取整）、
  `add_effect`、`forbid`（整单或单项无效）、`replace_sheet_ability`（换掉整张单的道纹）、
  `grant_ability`（插手者学会）、`add_status` 等。
- 拆出来的子项带 `done_listeners` 标记，同一条监听器不会对自己的产物再跑一遍（挡住自我递归）。
- **效果记来源**：每段效果带 `source_uid`。道纹打出的效果记在发动者名下；`add_effect` 造出来的
  效果记在**触发者**名下（不是原单发动者）。追加效果打谁由数据说：
  `sheet_actor`／`listener_owner`／`effect_target`／`effect_source`（造成这段效果的人）／
  `event_actor`（事件里行动的那个人）／`subject`／`all_others`／`all`。
- **一次原始结算里，同一条“会产生新效果”的监听最多触发一次**：互相反弹才不会自己弹自己。
  只改数值／拆分的那种监听（挡下、平分）不受这条限制，每段效果都能处理。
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
随机记录作废——同样的动作再走一次会重掷。归零（`hp` 落到 0）与命零（`alive=False`）
也都是账本里的改动，倒回能一并撤销（验收二十一）。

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

## 六之二、四个“时机”试验能力（只写数据）

`data/samples/trial_triggers.json`：回息（回终回血）、夜潮（敌回终扣血，触发时另付 1 法力）、
余响（自己命零时其他角色各掉血）、焦痕（状态到期时其主人掉血）。
`registry.install_ability(...)` 装上就能跑，引擎一行没改。验收记录第九～十三节是实际运行输出。

第三轮又加两条（同样只写数据）：续命（`zero` 时回 `status.values.amount` 点血，演示“归零那一刻被救”）、
削限（1 法力＋1 出手，削目标血限 X，演示“血限归零”）。验收十七～二十一就是这两条跑出来的。

## 六之三、第三轮：归零与命零（按《规则正文·生死》重做）

| 改前（错） | 改后（对） |
| --- | --- |
| 生命到 0 当场死亡，不能还手、不能被选、不能被治疗 | 归零只是“到 0”，人还活着：能行动、能被选、能被回复救回 |
| 死亡在结算单结束时判 | 判死只在 `begin_round()` 第一步：回始仍为 0 才命零 |
| 没有“归零那一刻”的事件点 | 新增第 17 个事件点 `zero`；命零仍是 `hp.zero`（回始时） |
| 血限只是一个数字，降到 0 无所谓 | 血限降到 0 也是归零，同流程判命零 |
| 回血可以超过血限 | 回复按血限封顶、溢出丢弃；上限原文“降低等额降低当前值”照做 |
| 目标不足时 X 照样按原值算 | 目标不足降 X，0 个目标整单作废（`mapped` 模式不降） |

- 摊到哪一行：`basic.change_hp`（封顶＋先吃临时加值＋落 0 立刻触发）、
  `basic.set_panel`／`effects.add_panel`（改上限并同步当前值）、
  `Character.is_zeroed`（`hp<=0 or blood_limit<=0`）、`Game.on_zeroed`／`clear_zero`／`judge_deaths`。
- **倒回也管这两件事**：归零的 `hp` 与命零的 `alive` 都在账本里，`rewind_to_round_start()` 一并还原。
- 逐条对照见 `engine_v2/对照表-规则正文.md`：70 条＝已实现 27 · 不一致→已修 11 · 部分实现 8 · 未实现 24；
  未实现的只登记，没有自行发挥。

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
4. **“敌对”的口径**：任务清单只说“敌回终＝敌对的单个角色行动完毕”。本小样按**阵营不同**判定
   （`faction_key` 不同即敌对）；如果规则正文另有说法（比如按队伍位次或临时关系），这条要改。
5. 插手代价现在也走单上的代价项，所以**会被均摊组摊掉**（夜潮每次触发 1 法力，组里两人各付 1）。
   代价类（`relic` / `action`）在数据里排除，不参与均摊。要不要连插手代价一起摊，请裁定。
