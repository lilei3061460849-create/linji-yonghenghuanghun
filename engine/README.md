# 第四宇宙 · 临济·第四宇宙 游戏引擎

## 核心架构

```
AI（决策者）──→ GameEngine API ──→ 计算/随机数
                    │
                    ├── 遇到可判定情况 → 返回结果 → AI继续决策
                    │
                    └── 遇到特殊事件 → 抛出Interrupt → DM裁定
                                                      │
                                                      ├── 存入数据库
                                                      └── 下次自动匹配
```

## 核心原则

1. **AI是决策者，程序是事实源** — 所有数值计算、随机数必须通过引擎
2. **中断机制** — 程序无法判定时（许愿/逃跑等），抛出Interrupt等待DM
3. **先例数据库** — DM裁定存入SQLite，下次类似场景自动匹配
4. **自由规则（含自由控X）** — 道纹的X值由AI在合法范围内自由指定；「没被禁止的取值同样允许」，所以 X 不必单列一条规则

## 结算中的可选反应

调用端可用 `GameEngine.set_settlement_chooser(chooser)` 接收引擎在结算中实际发出的 `SettlementChoice`。按 `holder_id` 将请求交给该角色的控制端（人或 NPC 策略），从 `options` 返还一个选项。请求包含 `question`、`default` 与当下的 `context`；答复后从原结算位置继续，不需重提行动。回答者只提交选项，不重入引擎执行行动。未接入答复端或返回 `None` 时使用请求的默认项；行动预演不向真实控制端提问。交互式命令行已接入此入口。

例如万钧印在可改道的每段伤害前询问持有者（包括怪物、朋友、员工），只有回答 `use` 才扣当前持有条目的耐久并改道；未接答复端或明确 `decline` 时按原落点结算。网页玩家持有时暂停等本人点「用／不用」，刷新页可接回待答复；网页和正式模拟中的非玩家持有者由入口策略回答 `use`（不改变底层默认项）。预演不会调用网页答复或实战策略。

## 正文事实源

- `规则正文.md`：通用规则、通用道纹与通用事件的唯一精确事实源；`README.md` 只作入口与 AI/维护速览，`推演规范.md` 保存新手、战斗与战报的操作规范。
- `AI_CONTEXT.md`：由 `sim/gen_ai_context.py` 生成的外部 AI 单文件聚合物；便于 raw URL 消费，**不是**规则事实源。
- `AI_EXPERIENCE.md`：AI 知识库、协作规范、推演铁律与工程验证准则，不承载通用规则正文。
- `法术索引.md`：法术设计原则、法术执行规则（循环与中断）、法术阶级规则、法术大全与自创法术标准语法的唯一完整说明。
- `死者之书.md`：法术大全数据的引擎事实源（`RuleSync.extract_spells_from_file` 读取此文件）与「## 死者之页」（生平＋遗言）格式；法术效果正文的可读性权威说明见 `法术索引.md`。
- `物品索引.md`：遗物、消耗品与法器。
- `副本索引.md`：副本清单；其链接的已实现副本文档进入运行时，未实现草案只参与文档校验。

`RuleSync()`默认同时跟踪 规则正文.md、死者之书.md、物品索引.md、副本索引.md 四份正文（`法术索引.md` 是展示层文档，不参与规则抽取）；README.md 仅入口，不得再从 README 推断通用规则、物品或副本怪物。

## 文件结构

```
engine/
├── __init__.py          # 包初始化

├── enums.py             # 枚举/常量（阶段、触发时点、代价类型等）
├── models.py            # 数据模型（Entity, Spell, Relic, GameState；Entity.is_proliferated = 癌变旧名增生 的兼容字段，is_cancer 为别名）
├── dice.py              # 随机数引擎（池系统，auto_roll 默认引擎自生成并结算，可传 seed 复现）
├── dungeons.py          # 副本清单解析（已实现/未实现状态）与运行时草案隔离
├── monsters.py          # 怪物池解析（从副本索引加载36怪物面板）与出怪（战始抽怪）公式
├── gamedata.py          # 静态数据（怪物池/遗物池/事件池常量，MONSTER_POOLS 等）
├── events.py            # 事件池（parse_events、EventPool，通用 10 + 三副本专属）
├── daowen.py            # 道纹公式入口（当前全部 DaoWenEngine.calculate_* 与 ResonanceEngine；增殖为道纹，癌变为机制，二者无关）
├── rule_engine.py       # 统一数值规则事实源/执行器（第一阶段：加害、龙鳞、固执受击伤害链；文案与运行共源）
├── combat.py            # 战斗计算引擎（伤害/回合/目标选择/响应窗口/多路径 癌变/雕塑/还债，PROLIFERATION_THRESHOLD 为癌变阈值，CANCER_THRESHOLD 别名）
├── battle_report.py     # 战报渲染（推演格式逐回合输出）
├── ai_player.py         # 统一 AI 玩家入口（开局/事件/战斗/校验/长期记忆）；2026-09-29 起全部决策由 LLM backend 给出
├── ai_memory.py         # 当前轮回者的身世、经历、性格证据与遗言压缩
├── ai_rules.py         # 生产侧本地规则助手（遗物/法器/友方道纹X与怪物阶段提交的启发式）。engine/ 生产路径唯一可用的"非 LLM 决策"来源，严禁 import ai_tactics/ai_preview/sim
├── ai_tactics.py        # 规则型战术 AI（TacticalAI）。游戏中已停用；2026-10-02 起与生产路径隔离，仅供 sim/probes/测试直接实例化（engine/ 不引用它）
├── ai_preview.py        # TacticalAI 的行动后果预演层；同属隔离的实验/模拟工具，生产路径不引用
├── dm_rulings.py        # DM 裁定库（SQLite + FTS，先例匹配）
├── document_sources.py  # 文档事实源文件名（规则正文/推演规范/README入口）
├── rule_sync.py         # 多事实源同步（规则正文/死者之书/物品索引/副本索引）
├── document_validation.py # Markdown标题、文件链接与锚点校验（含资源设计标准 11 项标记）
├── custom_resources.py  # 自定义资源 v1：JSON 声明 → 道纹注册表/Mechanism/consume_item
│                        #   复用 verbs/Phase/relic_active；校验四条设计标准；示例见 data/custom_resources/examples
├── death_book.py        # 《死者之书》死者之页读写（生平自动总结＋遗言自定义；审核后只改 ## 死者之页）
├── personality.py       # 角色性格特征（实例级，行为推断"先射箭后画靶"，命零即清除；不写模板不跨实例继承）
├── validator.py         # 规则校验器（20 条内置检查，违规入库 + 已迁移机制护栏）
├── mechanisms/          # 最小可行机制系统（MVP）：Verb/Mechanism/Trigger/Condition/Target
│                        #   已声明机制：加害（原 JiahaiHook）、龙鳞（原 LonglinHook）、固执（伤害规则见 rule_engine.py）；洞察·结算（原 round_start 内嵌块，回始循环已全部声明化；自愈 2026-10-11、衰败 2026-10-11、狂暴·标记 2026-10-03 随道纹删除；畸变·标记/畸变·结算 2026-12-20 随攻击面板退役删除）、焦黑发丝（原 _on_entity_death 内嵌块）、洗劫·夺属性点（原伤害管线内嵌块）、帮派令/缄默面具（原 process_relics 战始 if）。新机制优先写声明层，勿回核心管线加 if。
├── action_registry.py   # 行动注册表：action 名 → 处理器方法 + 分组/阶段元信息（唯一查表入口）
├── rollback.py          # EngineSnapshot：一次行动失败/抛异常要回滚哪些状态的唯一清单
├── handlers/            # 按组搬出的 action 处理器（mixin 挂回 GameEngine，方法体只搬位置不改逻辑）
│   ├── world.py         # 开放世界地图（移动/等待/视野/交涉/建议/造物指令）
│   ├── combat.py        # 战斗回合（战始/战终、两阶段攻击、怪物阶段、回合、重开）
│   ├── daowen.py        # 道纹与法术（发动/施法/定义法术/残韵/点档/炼心）
│   ├── items.py         # 遗物与消耗品（使用/启用/发现与放弃）
│   ├── opening.py       # 开局与局外（属性/残韵核心/副本/初始道纹/赎罪/医生/属性点赎回）
│   ├── endgame.py       # 终音法器与龙族（死斗遗物/初拥/龙征/吞食/断尾…）
│   ├── companions.py    # 同伴与雇佣（部署/遣散/发薪/雇佣道纹/还债）
│   ├── rulings.py       # 事件与裁定（事件结算/读死者之书）
│   ├── resources.py     # 自定义资源（声明/激活/列出）
│   ├── available_actions.py # AI 可见行动清单构建器（只读，不注册 action）
│   ├── setup.py / economy.py / duel.py # 更早的函数式 handle_* 处理器（新代码优先用上面的 mixin 范式）
└── api.py               # GameEngine 主类 — AI 唯一交互入口；现只留状态/事务/存档/裁定与未迁出的私有辅助
```

> **2026-08-11 F7 订正**：五章「全程自动触发」已与「特殊事件（全局触发）」14 项对齐（补 凡庸/癌变/迷失/还债/雕塑/救赎）；「增生」全量更名为「癌变」（旧名 增生 保留为兼容字段 `is_proliferated`/`PROLIFERATION_THRESHOLD`/`proliferation`），「增殖」为独立道纹（血限+2X）二者无关。

## 行动注册表与 handlers 分层（2026-11-03）

`engine/api.py` 曾是一万行的单文件，`_dispatch_action` 是 93 条 `elif` 的字符串路由。
现在分成两层，**行为完全不变**（只搬方法位置、不重写逻辑）：

| 层 | 位置 | 职责 |
| --- | --- | --- |
| 路由 | `engine/action_registry.py` | `ACTION_REGISTRY` 记录 action → 处理器方法名 + 分组/允许阶段元信息 |
| 处理器 | `engine/handlers/*.py` | 每个模块一个 `XxxHandlersMixin`，用 `@ACTION_REGISTRY.action(...)` 声明归属 |
| 宿主 | `engine/api.py::GameEngine` | 多继承这些 mixin，主类上仍只有**一个** `self._action_*` 属性 |

`_dispatch_action` 的路由顺序：**注册表优先**，未注册的继续走旧 `if/elif`（迁移期并存，随时可回退）。
`allowed_phases` 只是**声明式元信息**（供文档/清单/测试核对），真正的阶段门禁仍在 `_phase_error`。

新增一个 action：

```python
# engine/handlers/<组>.py
@ACTION_REGISTRY.action("my_action", group="world")
def _action_my_action(self, params: dict) -> dict:
    ...
```

然后在 `_dispatch_action` 里**不再需要**加分支；清单用 `python3 tools/gen_action_inventory.py` 重新生成
（输出 `内部/行动分组清单-<日期>.md`，含"未注册/未归类"检查）。

搬迁约定（踩过的坑）：

1. 方法体原样剪切，**保留 4 空格类体缩进**拼进 mixin，不要反缩进再重新缩进；
2. 方法体里的 `from .xxx import` 搬到 `engine/handlers/` 后必须升一级为 `from ..xxx import`；
3. `@staticmethod` / `@property` 必须与 `def` 一起搬走——只搬 `def` 会让装饰器残留在 `api.py`
   并贴到下一个方法上（真发生过：`_restore_state_in_place` 被 `@staticmethod` 误伤，全量测试 1041 例红）；
4. 搬完先跑 `ruff check --select F821 engine/`：漏掉的顶层 import 靠它兜；
5. 类体里 `DRAFT_ARTIFACTS = (...)` 这类**类级常量**会引用模块级名字（如 `BANNER_NAME`），
   跟着搬时要一起补 import，否则 `import engine.api` 直接 `NameError`。

源码级护栏测试若要断言"某个共享口径被调用"，请扫 `engine/api.py` + `engine/handlers/*.py`
（例如 `tests/test_settlement_single_source.py::_read_action_handlers`），不要再只看 `api.py`。

### 事务回滚契约

一次 `execute_action` 是原子的：失败或抛异常都不得留下半截状态。
"哪些状态要回滚"集中写在 `engine/rollback.py::EngineSnapshot`（唯一清单），
`capture` / `restore` 成对使用，**不要再在 handler 里手写 deepcopy**。

清单：`state`（GameState 深拷贝）、`combat_runtime`、`event_pool`（triggered 集合 + current）、
`dice`、`pending_interrupts`。刻意不回滚：`_last_result`（失败按设计改写）、
`_action_history`（只在成功后追加）、`combat.resolution`（`begin_action/end_action` 自配对）。

已知偏离：`shards_peak` 只升不降（`__setattr__` 夹回旧值），失败行动中途抬高的峰值回滚后仍保留，
由 `tests/test_engine_rollback.py::test_rollback_never_lowers_monotonic_shards_peak` 固定。
新增引擎级可变状态时，先判断它是否"行动中途会变、失败必须回退"，是就加进清单并补测试。

## 机制系统

`engine/mechanisms/` 提供最小可行机制声明层，验证 Effect / Trigger / Condition / Target / Verb 思路：

- **Mechanism** = 【什么时候】when + 【对谁】target + 【满足什么条件】condition + 【做什么】effect + priority。
  定义全局唯一（`MECHANISMS`），机制自身状态按实体存放（`entity._mechanism_states[机制名]`）。
- **Trigger**：复用 `CombatEventType`（事件路径，经 `CombatEngine._emit` 分发）与 `Phase`（管线相位路径，
  经 `CombatHookManager` 既有分发路径执行）。不新建第二套事件枚举。
- **Condition**：`has_status / side_has / is_alive / entity_type / hp_at_least / events_this_round /
  entity_has_relic / player_run_relic_active / all_ / any_ / not_` 等最小组合子。
- **Target**：`SELF / TARGET / SOURCE / ALL / ALL_ALLIES / ALL_ENEMIES / RANDOM_ENEMY / DEAD_ENTITY`。
- **Verb**：damage / heal / hp_loss / blood_limit / cost / status / speed / shield / mutation /
  mana / shards / direct_damage / mapping / reset_fields / depart / execute——实现体全部是现有统一结算入口或旧数据操作的薄包装，不新增游戏逻辑。

当前 Mechanism 声明层含【加害】【龙鳞】【固执】三个受击伤害适配器；三者的实际条件、阶段、运算和玩家摘要由 `engine/rule_engine.py` 中的稳定 ID 规则定义驱动，并经 `MechanismHookAdapter` 接入原 Hook 路径。固定 priority（20/30/40）仅是缺少状态排序锚点时的后备；有效持续状态按当前道纹序列位置排序；缺少序列锚点时才回退到 priority。回始循环已全部声明化：
【洞察·结算】(30)——经 `_dispatch_phase(Phase.ROUND_START)`
回始原位分发（洞察经 2026-08-19 新增的通用 `mana` 动词：获得含上限钳制、失去下限 0）。
2026-10-13 核对：`MECHANISMS` 实际注册 25 个机制（2026-12-20 起再减 畸变·标记/畸变·结算 两个）；
【勾魂】并未注册为机制（本行旧文写的「勾魂(40)」是过期描述，已按实测删除）；
【自愈】【衰败】随道纹删除，【狂暴·标记】2026-10-03 随道纹删除，
【畸变·标记】【畸变·结算】2026-12-20 随攻击面板退役删除（【畸变】状态不再有任何结算，旧档读入丢弃）。
——经
`_dispatch_phase(Phase.ROUND_END)` 回终第一循环顶部、凡庸 tick 之前原位分发（锚定语义，
见机制迁移台账）；【焦黑发丝】（priority=10，怪物命零→玩家获得2点法力）——第一个生产事件
机制：经 `TriggerBus` 订阅 `ENTITY_DIED`，`_emit` 显式传实体对象；【帮派令】（priority=10）
——经 `_dispatch_phase(Phase.BATTLE_START)` 战始原位分发，条件复用通用
`relic_active("帮派令")`。旧类/旧 if 均已删除。护栏：`validator.check_migrated_mechanism_guards()` 禁止已迁移机制
在核心管线重新出现同名硬编码分支；扫描范围 = `engine/combat.py` + 全部 `combat_parts/*.py`
+ `engine/combat_hooks.py` + `engine/api.py` + 全部 `engine/handlers/*.py`（新文件自动纳入），
由 `tests/test_mechanism_guard_ci.py` 兜底：既断言当前零违规，也用"造一条违规"的禁令测试
证明护栏真的会报，并断言 `combat_parts/`、`handlers/` 下的每个文件都在扫描范围内。`批量迁移见审计报告《机制系统化可扩展性审计》。

2026-10-13 六项挂起迁移：血族血脉/赤族诅咒在凡庸之后的独立逐实体相位；皮衣在回始最前段和回终追踪清理前；防弹插板在战始选择处理之后；龙族血脉乘区经原 Hook 桥且不在 incoming 重复执行；三相残韵盘战终复用已序列化的战斗运行态。原数值、封存口径、死亡/回复上下文和选择协议不变。映射与验证见 `../内部/archive/mechanism_migration_2026-10-13.md`。

## 道纹统一数值规则系统（第一阶段）

`engine/rule_engine.py` 是本阶段三个伤害规则的统一事实源。每条定义包含稳定规则 ID、道纹/状态 ID、事件与阶段、目标角色、条件组、当前值读写语义、运算符与参数来源、排序后备值；`DaoWenEngine.calculate_*` 的摘要和 `sim/gen_daowen_index.py` 的索引条目直接读取同一份定义。`MechanismHookAdapter` 只作为旧 Hook 分发接口的兼容壳，不保留第二份数值公式。

本阶段只迁移【加害】（ADD）、【龙鳞】（减法并下限钳制为0）、【固执】（倍率前当前值上限为1，并在倍率后封顶最终失血为1），用于验证统一阶段中的不同运算及顺序涌现；其它道纹继续运行旧实现，按 `daowen_migration_status(name)` 显示 `legacy` 和统一的未迁移原因。不得让旧实现与规则适配器同时写同一个结算值。

伤害数值链字段不可互换：

- `original_damage`：CombatEngine 入口收到的原始伤害；`incoming_damage`：倍率等上游修正后、格挡前数值；
- `current_damage`：格挡后进入规则阶段的当前值。每条规则读取前序规则刚写回的值，不重读快照；中间值变成0仍继续遍历；
- `post_rule_damage`：规则链结束、失血倍率应用前的数值；`damage_after_life_loss_multiplier`：应用【第一杯】等倍率后的待扣数值；
- `shield_absorbed`：格挡吸收量；`actual_life_loss`：受击前后生命值差。`damage_after_life_loss_multiplier` 保留倍率后、最终封顶前的待扣数值；`actual_damage` 表示最终待扣数值，过量伤害时仍可能大于实际 HP 下降量。

规则阶段为「完成格挡处理后（包括无视格挡）、失血倍率前、扣生命值前」；代价伤害不进入本阶段，格挡完全吸收的非代价事件不调用持续状态调整。固执在该阶段先限制当前待结算伤害，并在失血倍率之后再次封顶，确保非代价受击的最终实际失血不超过1点；直接失血途径不进入这条受击规则。未经规则引擎接入的直接 `Entity.take_damage` 调用保留兼容分支，正式 CombatEngine 路径传入统一调整器，因此不会双算；规则/数值校验失败时已消耗的护盾会回滚。

数值契约：伤害输入保持 Python 任意精度整数；负整数沿用 no-op，不会反向治疗；`None`、`bool`、浮点数、NaN 与 ±Infinity明确拒绝，防止隐式转型和非标准 JSON 数值。失血倍率必须是至少为1的有限整数。状态 `duration=-1` 表示永久，与伤害数值域无关。伤害结算返回 `damage_resolution`、`rule_trace` 和独立的 `preview_rule_trace`；trace 记录实际执行与未执行条件，不伪造规则写入，超出运行时 JSON 整数转换阈值的 trace 数值以十进制字符串序列化。濒死保护预演和正式扣血使用不同 context，允许各执行一次但不会把预演当作第二次提交。规则 ID 在同一 context 内重复执行会报错，失败执行不会污染上下文；延迟事件只入队、不得在当前规则链递归触发。

扩展规范：先定义新的 Operator/Condition/ValueRef/Stage，再从唯一战斗入口接线；复杂效果可注册 `CUSTOM` 运算器或 `DEFER` 队列项，结果只能改写明确声明的值，条件、排序、trace、重入保险仍由统一执行器负责。新增阶段前必须核对原始/当前/最终数值边界、preview/commit、副作用次数、存档兼容与 JSON 表示，并给出旧路径停用点和回归测试；不以道纹名称写组合分支。

## AI交互流程

### 1. 获取状态
```python
state = engine.get_state()
# 返回：当前状态、可用行动、待处理中断、上次结果
# state["state"]["personality_traits"] 含存活角色的性格特征（结构化，实例级）
```

### 2. 执行行动
```python
result = engine.execute_action("use_daowen", {
    "daowen_name": "杀伐",
    "x": 5,
    "target": "千手蜈蚣"
})
```

### 3. 处理中断
```python
# 如果result中有interrupt，需要DM裁定
if result.get("interrupt"):
    # 提交DM裁定
    engine.submit_ruling(
        interrupt_type="许愿",
        ruling_text="利用蒸汽遮蔽视线",
        ruling_data={"effect": "怪物下回合无法选中目标"}
    )
```

### 4. 查询先例
```python
# AI可以在触发特殊事件前查询是否有先例
precedent = engine.check_precedent("许愿", {"target": "千手蜈蚣"})
if precedent["found"]:
    # 直接应用先例
    ...
```

### 5. 随机数
```python
# 游戏内实际随机行动（探索/共鸣/开局遗物等）均由引擎内部调用 DiceEngine.auto_roll()
# 直接生成随机数并结算，AI拿到的是已经确定的结果，无需再向玩家索要数字：
result = engine.execute_action("pre_battle_action", {"sub_action": "探索"})
# result["result"]["event"] 已经是引擎自动摇出的具体事件名

# 需要可复现的随机结果时（例如回归测试），在构造引擎时传入固定种子：
engine = GameEngine(rng_seed=12345)
```

## 角色性格特征

原则"先射箭，后画靶"：创建角色不预设人格；性格只能由实际发生的行为逐渐推断
（`update_personality`，每条证据=维度+方向±1+行为依据）；单次行为不贴死标签
（首条置信度封顶 0.30、强度减半），后续行为可持续修正（反向证据削置信度）。

```python
engine.update_personality(entity, "risk_preference", +1, evidence="第1场主动选择死斗")
engine.get_personality(entity)          # 结构化条目（value/strength/confidence/evidence_count/last_evidence）
engine.format_personality_for_ai(entity)  # 供 AI 使用的文字摘要（含"倾向非强制"提示）
engine.remove_personality(entity)       # 手工清除（幂等）
```

数据归属：`GameState.personality_traits`，键为 `Entity.runtime_id`（实例级，
同名不同实例互不共享）；不写入角色模板，不跨副本/轮回/实例继承。随 GameState
的 deepcopy 事务快照与 pickle 存档自然往返。命零时由统一死亡管线
`CombatEngine._on_entity_death` 自动清除——死亡角色的性格对 AI 与一切查询接口
均不可读。性格只是行为倾向参考，绝不构成对角色决策的强制规则。

## 出手预算校验

已实现，详见 README.md 与 AI_EXPERIENCE.md。要点：所有角色的 `action_count` 均为**基础1次**再叠加通用修正（【疯狂】+X/【无力】-X）；不分敌我单人排队，每次提交一个行动，轮到的角色可连续行动；【跳过】只结束自己且不消耗出手。施法按效果步骤逐次支付1手，步骤间给队列中下一个敌对角色一次空档；已定义的自动触发法术【镇魔印】不额外占主动出手。
消耗/不消耗出手的动作清单见下表备注。

## 最终的冠冕（开放地图世界事件）

已实现，详见 README.md 与 AI_EXPERIENCE.md。要点：默认流程是开放地图，最终死斗已删除，冠冕脱离即完整通关。
数值唯一事实源为 `data/rules/special_events.toml`（`zui_zhong_guanmian` 的 `spawn_world_turns` /
`hold_world_turns`），`engine/world.py` 的 `CROWN_SPAWN_WORLD_TURNS` / `CROWN_HOLD_WORLD_TURNS`
由此读取。冠冕在世界回合推进时排期，延迟若干世界回合后在随机可通行非水格刷新；任何存活单位
踩中即持有，持有者连续存活满持有回合（期间不在遭遇战中）即带冠冕脱离副本，死亡或离场时
冠冕掉回地图且计时清零。玩家带冠冕脱离＝通关：领终音法器后封存，不产生阶级推进；
非玩家单位带冠冕脱离＝冠冕被夺，副本关闭，留置玩家困死（`crown_lost`）。`battle_end`
不会自动触发封存；最终死斗系统已整套删除（无擂主队列、无第8场），通关只走冠冕脱离。

## 三副本终音法器 / 初拥之夜 / 真龙之心

已实现，详见 README.md 与 AI_EXPERIENCE.md。要点：玩家带冠冕脱离后按`current_region`从`GameEngine.TERMINAL_ARTIFACTS`
对应列表中选1件（`choose_terminal_artifact`），选到"猩红尖牙"会先强制触发初拥之夜
（`GameEngine.FIRST_EMBRACE_OPTIONS`9选1，`choose_first_embrace`）完成后才真正封存；
"真龙之心"解锁后进入龙族项目系统：`GameEngine.DRAGON_TRAITS` 7 件遗物 + `DRAGON_CONSUMABLE_TRAITS` 的消耗品【烬翼】。2026-10-23 起废除「龙性」货币：玩家实际支付的数值型【代价】自动记入 `state.dragon_cost_points`（只作兑换门槛，不可花用），满 12 点换 1 件。

## 行动类型一览

| 行动类型 | 说明 |
|---------|------|
| `setup_attributes` | 分配初始25属性点，并从通用一·二组发现3种初始道纹候选 |
| `setup_choose_initial_daowen` | 从发现候选中显式选择1种作为初始道纹 |
| `resolve_redemption` | 救赎触发后选择接纳为待命员工（自定义员工名）或终结 |
| `setup_choose_resonance` | 获得残韵核心（三种残韵合并后不再选类型） |
| `setup_choose_region` | 选择副本；完成后默认下一步为 `world_initialize` |
| `world_initialize` | 默认副本入口：按当前副本区域初始化 21×21 开放地图 |
| `world_move` / `world_wait` / `world_interact` | 开放地图移动、等待与交互；地图遭遇使用带 `world_encounter_id` 的 `battle_start` |
| `world_suggest_ally` | 向朋友/员工/造物**提建议**（follow/guard/explore/hold）；不改变其位置，是否照做由该单位按 `world.suggestion_acceptance_percent` 自行判定，拒绝时行为与守点原样保留。范围5格，守卫可带 `x`/`y` |
| `pre_battle_action` | 局外行动；旧线性模式仅在显式指定时使用 |
| `use_daowen` | 发动道纹（可指定[朋友]/[员工]的actor_ref听从指令，由其自身支付法力并消耗出手；初拥专属【真理】需提交target_ref与statement，冷却2场且不消耗出手） |
| `define_spell` | 统一自定义施法：用 `spell_name` 定义法术大全条目，或用 `spell` 定义新法术；所有法术类型均由此入口表达（1出手） |
| `cast` | 施法。`kind=daowen`（默认）=发动单个道纹；`kind=spell`=统一自定义施法；带 `flow` = **瞬发法术**：一次出手依次发动多种道纹（只扣1出手，每步都是一次发动道纹，逐步按真实法力结算，中断保留已结算步骤、出手不退，不写入角色法术列表）。见 法术索引.md §5.4 |
| `use_resonance` | 使用残韵（消耗残韵核心耐久1；类型只决定变化方向） |
| `attack` | 普通攻击（attacker可指定为已部署[朋友]/[员工]，目标自动限定为对方阵营） |
| `deploy_employee` | 派遣[员工]出战(出战支援，不消耗轮回者出手) |
| `dismiss_employee` | 解雇[员工]（自由行动，无代价） |
| `pay_employee_wage` | 战终对某[员工]的工资做出pay/refuse决策 |
| `choose_hired_daowen` | 雇佣diy后，从3个发现的转化道纹候选中选择1个 |
| `submit_ruling`（死者之页） | 轮回者命零后审核其页：`action=approve/edit/reject`；生平由引擎自动总结（`summarize_life`），玩家只自定义`text`（≤20字），通过或修改后写入`死者之书.md`的「## 死者之页」节 |
| `choose_terminal_artifact` | 带冠冕脱离后按副本领取终音法器并封存(choice=序号) |
| `choose_first_embrace` | 初拥之夜8选1(choice=1~8，1~7限选1次，8可重复)；选项3 发放消耗品【血翼】3/3，不占遗物位 |
| `define_resource` | 声明一条自定义资源（道纹/遗物/法器/消耗品）；`spec` 或 `specs`，默认就地授予。这是「当场设计」的唯一入口，不占出手 |
| `activate_resource` | 主动激活自定义法器（默认不占出手；`costs_action=true` 才占） |
| `list_resources` | 列出已注册的自定义资源 |
| `use_black_card` | 黑金名片(罪孽都市终音)：敌方血限减半，等量属性点(允许负债，上限⌈血限÷6+法限×2⌉) |
| `use_crime_vault` | 罪业金库(罪孽都市终音)：消耗X属性点(≤2%当前属性点)换2X格挡 |
| `fire_godfather_revolver` | 教父左轮(罪孽都市终音)：对target造成30%血限×本场使用次数的伤害（每场6发，[战始]回满） |
| `select_shared_dragon_heart` | 共心环(龙心谷终音)：选定本场共享的龙心类型 |
| `declare_fuyuebei_toll` | 负岳碑(龙心谷终音)：当任意[朋友]或[员工]即将归零时，可以支付属性点2抵消本次伤害 |
| `unlock_dragon_trait` | 真龙之心：代价累积满12点解锁1种龙族遗物(trait)；trait=烬翼 时改发消耗品【烬翼】5/5。震岳龙躯为常驻被动，无独立 action |
| `consume_item` | 使用消耗品；翼类（血翼/烬翼）必须带 `mode`：血翼 `lifesteal`／`fly`／`flee`，烬翼 `suppress`／`fly`／`flee`，每次耗1点耐久 |
| `devour_monster` | 吞骸龙胃：吞噬已命零的怪物，回复12+可选龙心+6耐久 |
| `declare_tail_sacrifice` | 断尾求生：预声明命零时愿意移除的其他龙族遗物 |
| `enslave_as_chizu` | 初拥之夜·血族尖牙：血限20，将生命低于自身的目标转化为赤族 |
| `blood_feast` | 初拥之夜·血食：命零一名赤族，回复等量生命 |
| `choose_diandang_daowen` | 领取【典当】发现：从当前组3选1里选1种获得，不消耗出手 |
| `prepare_attack` | 攻击准备：绑定目标并处理合法的法术反应；闪避／招架不属于提交字段 |
| `consume_item` | 使用消耗品 |
| `declare_wish` | 声明许愿：轮回者向"某人"祈求（消耗1出手） |
| `declare_evolution` | 怪物进化：发动【原初X】（支付异变5X，借[目标]身上自身未拥有的随机X种道纹） |
| `round_start` | 回始结算 |
| `round_end` | 回终结算 |
| `battle_start` | 战始（配方式出怪：N=随机(1,上界), S=随机(1,N), 增援 R_i/T_i 随机；上界一阶=max(1,战斗场数-3)、二阶及以上=12；从当前副本池随机抽取允许重复；战斗背景纯叙事不做机制化；无尽模式出怪池=所有副本合并、面板按轮次递增） |
| `battle_end` | 战终 |

## 运行

```bash
# 交互式命令行
python main.py

# API演示
python main.py --api

# 回归锁（不是对局本身）。全部由 pytest 收集，不再维护第二份"该跑哪些测试"的手工清单。
python -m pytest tests -q
# 单个文件也支持直跑（内部同样转交 pytest）：
python tests/test_engine.py
```

用户说「测试」时，默认由 AI 通过 `GameEngine.execute_action` 逐步点选手操并按 README《六、战斗推演格式》写战报。禁止把 `TacticalAI`（已被隔离的实验工具）、`sim/pick_best_report.py`、sim 批量通关当作默认测试。`pytest` 只锁定回归。`报告.md` 只保留最新一次轮回记录。

### 回响：即时延长既有持续状态

`use_daowen` 传入 `daowen_name="回响"`、`x`、目标引用，法力消耗5X。
目标只有一种有效持续状态时可省略选择；否则用 `status_index` 指定其公开状态列表的零基索引。
波及组各对象可通过 `status_indices={target_ref: index}` 分别选择，增加的总持续量X平分而不是复制。
法术每步提交支持相同选择字段（触发决策也可放在该步`extra`中）；怪物显式道纹选择亦支持。
选择在支付前验证并锁定原状态，前置反应移除它后不改投其他状态；∞持续仍用-1表示，∞+X仍是∞。
这只是即时改既有持续时间，不创建名为回响的新状态，也不改变原状态数值、来源或作用域。

### 出土：原次道纹变化保留原纹

生命10X后为自身建立X次变化保留规则，次数在状态value中，不按回合递减。
当前接线覆盖普通残韵及同魂笔，按被改变的持有者消耗次数，不消耗残韵施放者的规则。
原道纹实例（包括冷却等历史）保留；结果同名不重复。保留后若新增种类无空页，变化拒绝，原纹、次数和主残韵核心耐久不变。
这里不是第二次发动；未接入的感染等变化路径仍须另行对接，不能视为已经覆盖。

### 不死：生命下限而非回复

冷却X，使显式目标生命无法降至1以下，持续X。生命下降的写入边界和伤害实际失血账本共同执行下限；不消耗法力维持，不计作回复。到期只解除下限，不恢复旧生命快照。
独立离场（例如癌变）或迷失强制死亡不是普通失血，不因此免疫；死亡初始化也不被错误复活。

### 篡改：显式控制者目标提交

生命3X，使目标接下来X次发动道纹的目标由施法者选择。受控角色发动时提交
`tamper={"controller_id": 控制者runtime_id, "target_ref": 新目标引用}`。
多目标道纹还须由控制者提交完整`target_refs`，并与实际提交的目标列表一一对应；不再提交闪避／招架决策。
它不改变发动者、X、支付者或定义中的合法目标范围。次数在成功发动后扣除，X=0、非法/付不起不扣；不随回合减少。
不同控制者不能同时拥有选择权，后生效控制者覆盖先控制者；身份随完整快照保存，不按名字猜测。

### 催化：冷却道纹的单次即时调用

催化X支付冷却2X。提交`catalysis_steps=[{"name":"不死","x":2,"target_ref":"player:0"}]`，
选择目标持有者X种互不重复、正在冷却的道纹及各自的普通发动决策。目标可为自身。
调用不额外占持有者出手，不解除封印或唯一限制；原实例冷却不清空，其余流程复用普通单步。
波及分摊发动种数而非复制：以持有者引用为键提交候选列表，各预选最多可能份额，按实际随机平分份额取列表前N项。
真理须额外提交`statement`并通过相同句数校验，仍进入DM裁定队列，不伪造自动成功的真理状态。
冷却属于道纹发动支付；催化不扩大调用者的合法范围、固定X或怪物冷却道纹X上限。闪避／招架已废止，不再形成对应分支。

### 相反效果：输出约束覆盖与自然窗口排序分离

`effect_overrides`按同一明确冲突域的实际施加先后折叠，后生效覆盖先生效，不比较X、资源种类或∞。
目前接入攻击力（全力/龙族利爪）；高爆手雷只影响本回合出手预算。
跨过相反约束后的重施不与早先同名数值错误合并，避免被覆盖的旧减益复活。
旧效果未被删除，后效果到期时仅剩仍有效的约束；不回滚生命/资源或恢复历史状态。
`effect_sequence`仅服务此覆盖关系，自然窗口仍按道纹位置结算，不拿施加时间重排所有正常状态。
尚未实现的饥饿等道纹不因存在此框架就算实装。

### 退役节点与雇佣发现

雇佣发现只从现行可执行转化道纹中无放回抽取最多3种，池不足3时不抽空池、不拿退役节点补数。
空候选时拒绝且不创建员工、退回本次精力。此为雇佣发现接线，不是原初“借用不足X种”的新增裁定。
追求者与赴火者按当前副本文档面板创建，不再从旧事件硬编码复活逆鳞/固执道纹，也不擅自补替代物。

### 增殖的生效血限与基础账本

`effective_blood_limit()`在无限血限约束生效时返回`math.inf`，基础`blood_limit`仍供既有账本/到期路径使用。
生命夹顶、血限可支付容量、血限压迫和怪物支付校验统一读取生效血限，不把有限基础数值当作当前上限。
抽象计算器未提供状态时不再以999伪装无限；显式有限上限与实际支付校验仍保留。
这不等于永生或∞当前生命已经实装；不据此推断其正常失血、回复或解除组合。

道纹数值代价由 `pay_daowen_numeric_cost` 统一按发动流程结算；已废止的闪避／招架不再改变费用或效果，目标选择与庇护拦截依道纹正常规则处理。

战斗行动schema、怪物两阶段选项及法术槽位会公开篡改的控制者身份和催化的冷却候选/提交要求，
只列选项、不代选目标/X，也不会在只读查询时给道纹写选择token。
净化上限探测会使用场上合法目标已拥有的数值代价作只读费用探针，实际发动仍须显式提交所选代价。

持续时间0不挂通用状态，只有显式-1代表持续∞；衰变沙漏把不死X=1降至0时，
原声明冷却照付，但不能把零持续误转成永久生命下限。
