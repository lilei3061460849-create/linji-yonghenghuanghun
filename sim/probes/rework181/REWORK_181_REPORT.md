# PR #181 返工单验收报告（2026-12-30）

复现脚本：本目录 `repro_02…06`（每条一脚本）。修前基线 = PR #181 首评（commit 0d1a9f8）；
修后 = 本轮返工改动。全量测试：**3917 passed / 8 skipped / 3 xfailed**（修前基线同数，
0 失败；返工期间 3 个旧测试写死断言已按新公式口径改测试、不改引擎）。

---

## 返工 #1 网页撤离死胡同（引擎给 choose_terminal_artifact / setup_choose_region 时页面无按钮）

**修复**：webapp/index.html 新增「轮回 · 地区」卡片（renderCycle）：
领终音法器（含初拥之夜 7 选项）、选下一个地区（4 地区按钮 + 无尽远征开关，
不满足时显示「尚未满足远征条件：无尽需要本轮回已撤离地区数≥3」横幅）、
生成地图、结束本次轮回（页面内二次确认，8 秒内再点一次生效）。
webapp/server.py 新增 `_cycle_view`（TERMINAL_ARTIFACTS / FIRST_EMBRACE_OPTIONS /
evacuated_regions / endless_available / can_* 一次性给前端）；
engine/handlers/available_actions.py 在 setup 相位公布 `end_current_cycle`。

**验收（真实浏览器 · 手机宽度 390×844 · 种子 85 全程计划回放）**：
- `shots/01_开局_龙心谷.png` —— 开局地图
- `shots/02_撤离后_领终音法器与选地区.png` —— 撤离龙心谷后：已撤离列表 + 无尽横幅（当前1/≥3）+ 4 地区按钮 + 结束轮回按钮
- `shots/03_无尽远征_乱葬岗地图.png` —— 勾选无尽开关→选乱葬岗→生成无尽地图
- `shots/04_结束轮回_二次确认.png` —— 红色「再点一次确认：封存本轮回并开新轮回者（不可撤销）」
- `shots/05_结束轮回_已封存.png` —— 确认后封存、状态重置
- 走查 fetch 记录：`world_move / world_wait / choose_terminal_artifact×4 / setup_choose_region×3 / world_initialize×3 / end_current_cycle`，**全程未用高级指令**；
- 服务器侧封存文件实证：`archives[0].tier = 2`（乱葬岗）、
  `artifacts_owned = ['共心环','体外心脏','黑金名片','染血嫁衣']`（四地区各一份、无重复）。
- 走查脚本与计划：`.uitest/walkthrough.js` + `walkthrough_plan_85.json`
  （计划由 `ui_walkthrough_sim.py` 扫描确定性种子 85 生成：4 地区全程无战斗/无事件中断）。

## 返工 #2 无尽开关粘住

**修前**（repro_02 基线输出）：
```
无尽内: endless_mode = True 撤离数 = 3
无尽撤离后: endless_mode = True        ← 撤离后仍粘住
重进龙心谷(不带endless参数): endless_mode = True 快照 = {'sigma': 25, ..., 'points': 75, 'endless': True, 'evacuated_count': 3}   ← 无参仍进无尽、点数 75=25×撤离数
REPRO-2 FAIL
```
**修后**：
```
无尽内: endless_mode = True 撤离数 = 3
无尽撤离后: endless_mode = False
重进龙心谷(不带endless参数): endless_mode = False 快照 = {'sigma': 25, 'headcount': 1, 'points': 50, 'region': '龙心谷', 'endless': False, 'evacuated_count': 3}
REPRO-2 PASS
```

## 返工 #3 撤离后 end_current_cycle 封进 1 号封存格（乱葬岗=2号格）

**修前**（repro_03 基线输出）：
```
撤离后 phase = setup current_region = ''
封存结果: tier = 1 （期望 2 号格）   ← current_region 被撤离清空 → 落到缺省 1 号格
封存槽占用: {1: 1}
REPRO-3 FAIL
```
**修后**（GameState 新增 `last_evacuated_region`，封存按最后撤离地区取格；
save/load 为 pickle 整对象往返，新字段已实测保留）：
```
撤离后 phase = setup current_region = ''
封存结果: tier = 2 （期望 2 号格）
封存槽占用: {2: 1}
REPRO-3 PASS
```

## 返工 #4 同地区再撤离终音法器发两份

**修前**（repro_04 基线输出）：
```
第一次撤离: pending_terminal_region = 扭曲都市
第一次领取: artifacts_owned = ['体外心脏'] phase = setup
第二次撤离: pending_terminal_region = '扭曲都市'   ← 又发一次
最终 artifacts_owned = ['体外心脏', '体外心脏']     ← 重复
REPRO-4 FAIL
```
**修后**（handlers/world.py 与 handlers/endgame.py 双侧按地区去重，
已拥有→不再发、直接完成撤离）：
```
第一次撤离: pending_terminal_region = 扭曲都市
第一次领取: artifacts_owned = ['体外心脏'] phase = setup
第二次撤离: pending_terminal_region = ''
最终 artifacts_owned = ['体外心脏']
REPRO-4 PASS
```

## 返工 #5 怪物道纹补充来源（删 REGION_EXCLUSIVE_DAOWEN 死值 → 读各地区文档行）

**修前**（repro_05 基线输出）：
```
ImportError: cannot import name 'region_monster_daowen_pools' from 'engine.monsters'
REPRO-5 FAIL
```
**修后**（engine/monsters.py `region_monster_daowen_pools` 读文档
「本地区怪物道纹：」行（_MONSTER_DAOWEN_LINE 正则 + 模块级缓存）；
apply_monster_daowen 从文档池摇选、保留文档写死 X；四地区文档行已插入；
make_monster_entity 对 name-only 定义 .get 容错）：
```
✓ 扭曲都市: 文档池=['破碎', '全力', '必中', '弱化', '增殖', '饥饿', '扭曲', '坏死', '变形', '波及']
✓ 罪孽都市: 文档池=['连击', '全力', '必中', '点金', '烁金', '假钞', '典当', '交易', '豪夺', '波及']
✓ 龙心谷: 文档池=['庇护', '连击', '全力', '必中', '淬火', '炽热', '百炼', '锈蚀', '锻造', '熔化', '回炉', '重铸', '波及']
✓ 乱葬岗: 文档池=['杀伐', '再生', '束缚', '庇护', '连击', '全力', '必中', '化尸', '勾魂', '招魂', '凋零', '立冢', '借尸', '合体', '波及']
60 只 P=150 乱葬岗怪物累计道纹含文档独有纹: ['再生', '杀伐', '束缚', '波及']
REPRO-5 PASS
```

## 返工 #6 「追求者」没按公式（现按自身 96/2）

**修前**（repro_06 基线输出）：
```
事件登记: ['获得50属性点', ...]
战始: monster_points = 20
怪物追求者面板: 96/2 → panel_cost=20（≠快照P=50），后天道纹=['全力','必中']（2条）
REPRO-6 FAIL
```
**修后**（engine/events.py 拿走口粮只登记 `{"name":"追求者"}`；
handlers/combat.py forced 消费双路径——写死面板走旧 panel_cost+apply_panel=False，
name-only 按快照 P `generate_monster(apply_panel=True)`；龙心谷.md 文案同步）：
```
事件登记: ['获得50属性点', '已登记：下一场战斗追求者将作为怪物额外出现(面板按进地区快照点数公式分配；记录于 state.forced_monsters_next_battle)']
forced_monsters_next_battle = [{'name': '追求者'}]
战始: monster_points = 50 draw_count = 1
怪物追求者面板: 252/4 → panel_cost=50（快照P=50），后天道纹=['必中', '锻造', '全力']（3条）
REPRO-6 PASS
```

## 返工 #7 文档旧规则

- 推演规范.md：删「选一个一阶副本」（→「选一个地区（4 个实装地区任选，无阶级门禁）」）、
  「带冠冕脱离只完成当前副本的通关封存」（→ 撤离/结束轮回新规则）、
  「增援队列」（→ 已废止注明：怪物按进地区快照一次性投放）、
  「四、阶级推进」整段改「四、地区与无尽远征」。
- 副本/扭曲都市.md:92：「道纹数量仍按副本阶级：一阶 3 条、二阶 5 条」→ 快照公式 ⌈P/20⌉ 条。
- 全仓同类句：死者之书.md「特殊事件·最终的冠冕」正本在
  data/rules/special_events.toml（gen_rules.py 再生成死者之书/AI_CONTEXT）——已改 TOML 源并再生成；
  全道纹索引.md 的「副本阶级：X阶」由 sim/gen_daowen_index.py 生成——已改生成器文案并再生成。
- 附带：推演规范/死者之书 的撤离规则与 #2/#3 修复口径同步。

## 返工 #8 网页顶部「碎片 undefined」

**修前**：renderHeader 渲染 `碎片 ${p.shards}`，player 视图无 shards 字段 → 顶部「碎片 undefined」。
**修后**：删除该行（碎片本就不在顶部信息组）；
webapp/server.py `_player_view` 补 `shards` 字段（调试控制台与后续 UI 可用）。

---

## `python3 tools/gate.py` 真实输出

```
=== ruff: .venv/bin/python -m ruff check . ===
All checks passed!
--- ruff: PASS (exit 0)

=== sim/gen_rules.py --check ===
OK: 「## 规则」节与事实源一致
--- sim/gen_rules.py --check: PASS (exit 0)

=== sim/gen_ai_context.py --check ===
AI_CONTEXT.md 与 index.html is up to date
--- sim/gen_ai_context.py --check: PASS (exit 0)

=== sim/gen_daowen_index.py --check ===
OK: 全道纹索引.md 与引擎一致（647 lines, 87 indexed daowen; 87 runtime）
--- sim/gen_daowen_index.py --check: PASS (exit 0)

=== 残词检查 ===
残词[四面体] PASS
残词[declare_escape] PASS
残词[保留到被打掉] PASS
残词[resolve_attack 管线] PASS
残词[化力额度分配] PASS
残词[震岳龙躯15点旧代码] PASS
残词[燃魂灯] PASS
残词[???（名称待定）] PASS
残词[拾取后不占死者之页] PASS
残词[增生药剂自残] PASS
残词[黄符已学法术] PASS

结论：可以合并
```

## 全量测试

```
.venv/bin/python -m pytest tests/ -q
3917 passed, 8 skipped, 3 xfailed in 136.52s
```
（已通过项未改坏：gate 全绿；单人四地区各 1 只怪、P=50、道纹 3、偏爱 1、
随机遗物；2 人出 2 只；快照定死；悬赏怪和「追求者」能出现在地图上。）

---

## 返工单二（2026-12-30）

PR [#184](https://github.com/lilei3061460849-create/linji-yonghenghuanghun/pull/184)。本轮修前基线为实际 PR 头 `8d774d7`；另从 #181 历史取到用户引用的 `a9b2a9b`，也用 3.11 实跑了旧签名探针。待议清单、待裁定项与引擎结算原样保留。

| 条目 | 提交 | 交付 |
| --- | --- | --- |
| 1 | `300a6ef3` | 重钉签名种子，接入 Python 3.11 / 3.12 Actions 硬失败任务 |
| 2 | `846fbdb4` | 引擎 README 撤退、普攻、负岳碑三处订正 |
| 3 | `01bdb9ad` | 核对实际脱战路径后，只更改血翼/烬翼③显示 |
| 4 | `5248858b` | 沉沦海涌潮条文校正，删除旧来源注，三生成器检查 |
| 5 | `4cf23169` | 苍白之花旧注、冲击设计备注及 B7 沿革 |
| 6 | 本节所在提交 | 完整验收与实录；相同的派生物更新由 `github-actions[bot]` 提交 `4fa1aa30` 落盘 |

### 1. 签名探针：112 → 147

在 `8d774d7` 上，两个 Python 版本的 seed 112 均为龙心谷首战 `player_dead`。仅观察 RNG 池、选中序号和行动快照（去除运行时 ID）：3.11.2 与 3.12.16 各跑 `PYTHONHASHSEED=0/1/2/random`，直到失败的 188 条随机池/选择记录及行动序列均一致。第 14 世界回合首场遭遇为「流浪轮回者·2」，先手池 `duel_priority_tie_first` 两项取第 2 项，玩家生命 90→65→0。`ace7118` 上同样失败，随机池记录一致。

另在 #181 首评 `0d1a9f8` 实跑 `112` 是四次撤离并主动封存成功（exit 0）；`a9b2a9b` 实跑是龙心谷首战失败（exit 1）。相比 `0d1a9f8`，首个分叉是第 13 条随机记录 `region_monsters:1:monster_daowen_1`：旧地域专属池剩 8 项，取第 8 项「锻造」；`8d774d7` 的龙心谷文档怪物池剩 11 项，取第 9 项「重铸」。随后偏爱、遗物和墓门卫落点的抽取都分叉，墓门卫从 `(12, 17)` 变为 `(0, 12)`。两个池都按名称排序；是 `4085bcf3`（#181 返工第 5 项）采用地区文档池后，抽取范围发生变化，并未观察到 Python 版本或哈希顺序分叉。

循 A1 `fb360930` 先例在真实链路重钉 147；脚本 11 条断言 AST 逐一相同，引擎零改动，探针存档也写入原有临时目录。3.11 另以哈希种子 1、2、随机且省略 `--seed` 复跑，输出与 CI 命令相同。147 的这条路线未遭遇地图战，真实战斗覆盖另由 seed 1 的开放世界回放提供。

**修前 · CPython 3.11.2，完整输出**

```text
Python 3.11.2 (main, Apr  8 2026, 01:58:00) [GCC 12.2.0]
$ PYTHONHASHSEED=0 python3.11 -u sim/probes/probe_three_regions_endless.py --seed 112
[1/3] 进入【龙心谷】快照={'sigma': 25, 'headcount': 1, 'points': 50, 'region': '龙心谷', 'endless': False, 'evacuated_count': 0} 出怪1
Traceback (most recent call last):
  File "/home/user/linji-yonghenghuanghun/sim/probes/probe_three_regions_endless.py", line 208, in <module>
    main()
  File "/home/user/linji-yonghenghuanghun/sim/probes/probe_three_regions_endless.py", line 165, in main
    exit_record = _walk_until_crown_exit(engine)
                  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/user/linji-yonghenghuanghun/sim/probes/probe_three_regions_endless.py", line 80, in _walk_until_crown_exit
    raise RuntimeError(f"地图战斗未正常收尾：{outcome}")
RuntimeError: 地图战斗未正常收尾：player_dead
exit=1
```

**修前 · CPython 3.12.16，完整输出**

```text
Python 3.12.16 (main, Dec 30 2026, 10:02:25) [GCC 12.2.0]
$ PYTHONHASHSEED=0 python3.12 -u sim/probes/probe_three_regions_endless.py --seed 112
[1/3] 进入【龙心谷】快照={'sigma': 25, 'headcount': 1, 'points': 50, 'region': '龙心谷', 'endless': False, 'evacuated_count': 0} 出怪1
Traceback (most recent call last):
  File "/tmp/linji-rework2/reference-8d774d7/sim/probes/probe_three_regions_endless.py", line 208, in <module>
    main()
  File "/tmp/linji-rework2/reference-8d774d7/sim/probes/probe_three_regions_endless.py", line 165, in main
    exit_record = _walk_until_crown_exit(engine)
                  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/tmp/linji-rework2/reference-8d774d7/sim/probes/probe_three_regions_endless.py", line 80, in _walk_until_crown_exit
    raise RuntimeError(f"地图战斗未正常收尾：{outcome}")
RuntimeError: 地图战斗未正常收尾：player_dead
exit=1
```

**修后 · CPython 3.11.2，完整输出**

```text
Python 3.11.2 (main, Apr  8 2026, 01:58:00) [GCC 12.2.0]
$ PYTHONHASHSEED=0 python3.11 -u sim/probes/probe_three_regions_endless.py --seed 147
[1/3] 进入【龙心谷】快照={'sigma': 25, 'headcount': 1, 'points': 50, 'region': '龙心谷', 'endless': False, 'evacuated_count': 0} 出怪1
    冠冕撤离：远征探针；本轮回已撤离=['龙心谷']
[2/3] 进入【扭曲都市】快照={'sigma': 25, 'headcount': 1, 'points': 50, 'region': '扭曲都市', 'endless': False, 'evacuated_count': 1} 出怪1
    冠冕撤离：远征探针；本轮回已撤离=['龙心谷', '扭曲都市']
[3/3] 进入【罪孽都市】快照={'sigma': 25, 'headcount': 1, 'points': 50, 'region': '罪孽都市', 'endless': False, 'evacuated_count': 2} 出怪1
    冠冕撤离：远征探针；本轮回已撤离=['龙心谷', '扭曲都市', '罪孽都市']
[无尽] 进入【乱葬岗】快照={'sigma': 25, 'headcount': 1, 'points': 75, 'region': '乱葬岗', 'endless': True, 'evacuated_count': 3}
[无尽] 怪物池=48只（应=全部实装地区合并）
[无尽] 冠冕撤离：远征探针；撤离计数 3→3（无尽不计入）
[封存] end_current_cycle：结束本次轮回 完成
PROBE(h) OK：3地区冠冕撤离 + 无尽远征 + 无尽撤离不计数 + 主动封存 全链路通过
exit=0
```

**修后 · CPython 3.12.16，完整输出**

```text
Python 3.12.16 (main, Dec 30 2026, 10:02:25) [GCC 12.2.0]
$ PYTHONHASHSEED=0 python3.12 -u sim/probes/probe_three_regions_endless.py --seed 147
[1/3] 进入【龙心谷】快照={'sigma': 25, 'headcount': 1, 'points': 50, 'region': '龙心谷', 'endless': False, 'evacuated_count': 0} 出怪1
    冠冕撤离：远征探针；本轮回已撤离=['龙心谷']
[2/3] 进入【扭曲都市】快照={'sigma': 25, 'headcount': 1, 'points': 50, 'region': '扭曲都市', 'endless': False, 'evacuated_count': 1} 出怪1
    冠冕撤离：远征探针；本轮回已撤离=['龙心谷', '扭曲都市']
[3/3] 进入【罪孽都市】快照={'sigma': 25, 'headcount': 1, 'points': 50, 'region': '罪孽都市', 'endless': False, 'evacuated_count': 2} 出怪1
    冠冕撤离：远征探针；本轮回已撤离=['龙心谷', '扭曲都市', '罪孽都市']
[无尽] 进入【乱葬岗】快照={'sigma': 25, 'headcount': 1, 'points': 75, 'region': '乱葬岗', 'endless': True, 'evacuated_count': 3}
[无尽] 怪物池=48只（应=全部实装地区合并）
[无尽] 冠冕撤离：远征探针；撤离计数 3→3（无尽不计入）
[封存] end_current_cycle：结束本次轮回 完成
PROBE(h) OK：3地区冠冕撤离 + 无尽远征 + 无尽撤离不计数 + 主动封存 全链路通过
exit=0
```

Actions 与主测共用同一 Python 矩阵，无 `continue-on-error`、跳过或吞退出码路径；首条提交实跑通过 [3.11](https://github.com/lilei3061460849-create/linji-yonghenghuanghun/actions/runs/52727559073/job/163188564392) / [3.12](https://github.com/lilei3061460849-create/linji-yonghenghuanghun/actions/runs/52727559073/job/163188564270)。

**合并保护尚需管理员启用。** `main` 无生效的必需检查规则；注册两项必需检查时 GitHub API 返回 HTTP 403 `Resource not accessible by integration`。工作流失败会报红，但本次连接无法使 GitHub 自动拒绝合并。仓库管理员需在 `main` 的规则集中把 GitHub Actions 的 `Three-region endless probe (3.11)` 和 `Three-region endless probe (3.12)` 设为必需；本 PR 保持开放。

### 2. 引擎 README

修前摘录：

```md
## 撤退机制
已实现，详见 README.md 与 AI_EXPERIENCE.md。要点：所有角色的 `action_count` 均为**基础1次**再叠加通用修正（【疯狂】+X/【无力】-X/【蓄锐·增】+X）；普攻占用一次主动出手但不消耗速度。双方每次只提交一个行动并交替出手；【跳过】结束当前方回合但不消耗出手。施法按效果步骤逐次支付1手，步骤间留敌方行动空档；已定义的自动触发法术【镇魔印】不额外占主动出手。
| `declare_fuyuebei_toll` | 负岳碑(龙心谷终音)：预声明保护某[朋友]/[员工]下次撤退 |
```

修后摘录（撤退整节删除、保留交替出手）：

```md
已实现，详见 README.md 与 AI_EXPERIENCE.md。要点：所有角色的 `action_count` 均为**基础1次**再叠加通用修正（【疯狂】+X/【无力】-X/【蓄锐·增】+X）；双方每次只提交一个行动并交替出手；【跳过】结束当前方回合但不消耗出手。施法按效果步骤逐次支付1手，步骤间留敌方行动空档；已定义的自动触发法术【镇魔印】不额外占主动出手。
| `declare_fuyuebei_toll` | 负岳碑(龙心谷终音)：当任意[朋友]或[员工]即将归零时，可以支付属性点2抵消本次伤害 |
```

负岳碑专项 `python -m pytest -q tests/test_terminal_artifacts.py -k fuyuebei`：

```text
..                                                                       [100%]
2 passed, 12 deselected in 0.26s
```

### 3. 血翼/烬翼③

先确认 M1（`任务清单.md:73`）、`物品索引.md:437/441`。`engine/handlers/items.py:92–113` 豁免出手；`engine/api.py:3208–3233` 在扣耐久前校验【不离】，两翼共用同一分支，补满传送门槛后轮回者侧走 `GameEngine._force_disengage`，敌方按共用离场语义只离场自身。普通【传送】达标经 `engine/combat.py::_escape_disengage` 和其 `_disengage_hook` 进入同一脱战实现。用转发原方法的调用观察器实跑，修前与修后脱战记录完全一致：

```text
血翼 use_relic: 门槛=5；_force_disengage=1 次；出手 0→0，法力 0→0，耐久 3→2，phase=pre_battle
血翼 use_relic: 【不离】：所有角色无法离场；_force_disengage=0 次；出手/法力/耐久/脱离层数均保持，phase=in_combat
烬翼 consume_item: 门槛=5；_force_disengage=1 次；出手 0→0，法力 0→0，耐久 3→2，phase=pre_battle
烬翼 consume_item: 【不离】：所有角色无法离场；_force_disengage=0 次；出手/法力/耐久/脱离层数均保持，phase=in_combat
直接发动【传送】达标：经 _disengage_hook 进入同一个 GameEngine._force_disengage
```

修前实际显示：

```text
血翼 display=主动使用（选一）：①你失去的生命改为回复，持续1；②获得【飞行】持续1；③立刻逃跑。你每累计失去等同于[血限]的生命，耐久+1
烬翼 display=主动使用（选一）：①你不会触发任何特殊事件，持续1；②获得【飞行】持续1；③立刻逃跑。任意怪物［命零］时，耐久+1
```

修后实际显示：

```text
血翼 display=主动使用（选一）：①你失去的生命改为回复，持续1；②获得【飞行】持续1；③立刻发动传送（不消耗出手，只耗1点耐久）。你每累计失去等同于[血限]的生命，耐久+1
烬翼 display=主动使用（选一）：①你不会触发任何特殊事件，持续1；②获得【飞行】持续1；③立刻发动传送（不消耗出手，只耗1点耐久）。任意怪物［命零］时，耐久+1
```

翼类、共用脱战和传送相关原测试：

```text
...........................................                              [100%]
43 passed in 1.22s
```

### 4. 沉沦海·涌潮

`副本/沉沦海.md:17` 的修前 / 修后：

```diff
-7.涌潮X（2026-11-02 新增，源出遗物【苍白之花】）：支付：法限X。使[目标]的[法限]变为∞（当前法力可以突破[法限]），持续X回合；到期把当前法力压回原[法限]。
+7.涌潮X：支付属性点2X，目标法力可超出法限，持续X。到期丢弃超出部分。
```

紧接着执行三生成器 `--check`：

```text
$ .venv/bin/python sim/gen_rules.py --check
OK: 「## 规则」节与事实源一致
$ .venv/bin/python sim/gen_ai_context.py --check
AI_CONTEXT.md 与 index.html is up to date
$ .venv/bin/python sim/gen_daowen_index.py --check
OK: 全道纹索引.md 与引擎一致（647 lines, 87 indexed daowen; 87 runtime）
```

### 5. 零结算改动订正

- `combat.py` 删除原「苍白之花改为纯被动」三行注释，沿用 `events.py:21` 的整件删除记录；其余历史注释保留。
- `derivatives.py` 的冲击设计文案由「代价是法力X（不是速度）。」改为「代价是法力X。」；内部键 `attack_power_to_mana_limit` 保留。
- B7 保留原迁移历史，并记 2026-12-26 §5甲删除【虚耗】及杀伐⇄虚耗转换边、2026-12-27 新增再生⇄慈悲转换边和其测试守护。

实际 AST 核对与 `tests/test_regen_cibei_20261227.py` 输出：

```text
engine/combat.py: AST identical (comments only)
engine/derivatives.py: AST identical after the single display-string edit
.........                                                                [100%]
9 passed in 0.24s
```

### 6. 复验

首次从 `4cf23169` 跑 `tools/gate.py` 时，冲击设计注记已更改，而派生索引仍是旧行；门禁如实报错。实际输出摘录：

```text
FAILED tests/test_daowen_index_guard.py::test_daowen_index_is_up_to_date_with_the_engine
1 failed, 4040 passed, 8 skipped, 3 xfailed in 160.94s (0:02:40)
DRIFT: 全道纹索引.md 与引擎/事实源不一致，请跑 python3 sim/gen_daowen_index.py
--- sim/gen_daowen_index.py --check: FAIL (exit 1)
结论：未通过，见上方 FAIL 项
```

用生成器只同步 `全道纹索引.md` 的冲击注记一行，原护栏不变：

```text
written /home/user/linji-yonghenghuanghun/全道纹索引.md: 647 lines, 87 indexed daowen; 87 runtime
..                                                                       [100%]
2 passed in 0.30s
```

索引变化后，第二次整闸揭出下游 `AI_CONTEXT.md` 的来源摘要也需更新：

```text
FAILED tests/test_ai_context.py::test_ai_context_is_exactly_up_to_date_with_its_sources
1 failed, 4040 passed, 8 skipped, 3 xfailed in 152.44s (0:02:32)
与来源不一致：/home/user/linji-yonghenghuanghun/AI_CONTEXT.md，请运行 python3 sim/gen_ai_context.py
--- sim/gen_ai_context.py --check: FAIL (exit 1)
```

再运行 `sim/gen_ai_context.py`，`AI_CONTEXT.md` 仅更新索引来源摘要；`index.html` 重生成后逐字相同。两组生成物护栏实跑：

```text
...............                                                          [100%]
15 passed in 1.01s
```

**修后最终 `python tools/gate.py`（CPython 3.11.2，exit 0；略去 pytest 进度行）**：

```text
=== pytest 全量: /home/user/linji-yonghenghuanghun/.venv/bin/python -m pytest -q ===
4041 passed, 8 skipped, 3 xfailed in 157.03s (0:02:37)
--- pytest 全量: PASS (exit 0)

=== ruff: /home/user/linji-yonghenghuanghun/.venv/bin/python -m ruff check . ===
All checks passed!
--- ruff: PASS (exit 0)

=== sim/gen_rules.py --check: /home/user/linji-yonghenghuanghun/.venv/bin/python sim/gen_rules.py --check ===
OK: 「## 规则」节与事实源一致
--- sim/gen_rules.py --check: PASS (exit 0)

=== sim/gen_ai_context.py --check: /home/user/linji-yonghenghuanghun/.venv/bin/python sim/gen_ai_context.py --check ===
AI_CONTEXT.md 与 index.html is up to date
--- sim/gen_ai_context.py --check: PASS (exit 0)

=== sim/gen_daowen_index.py --check: /home/user/linji-yonghenghuanghun/.venv/bin/python sim/gen_daowen_index.py --check ===
OK: 全道纹索引.md 与引擎一致（647 lines, 87 indexed daowen; 87 runtime）
--- sim/gen_daowen_index.py --check: PASS (exit 0)

=== 残词检查 ===
残词[四面体] PASS
残词[declare_escape] PASS
残词[保留到被打掉] PASS
残词[resolve_attack 管线] PASS
残词[化力额度分配] PASS
残词[震岳龙躯15点旧代码] PASS
残词[燃魂灯] PASS
残词[???（名称待定）] PASS
残词[拾取后不占死者之页] PASS
残词[增生药剂自残] PASS
残词[黄符已学法术] PASS

结论：可以合并
```

**修后 seed 1 开放世界回放**（CPython 3.12.16，原入口 `sim/run_open_world_replay.py`，exit 0）：

```text
seed=1 game_complete=True stop_reason='crown carried out' world_turn=33
held_world_turns=5 player_hp=62/66
initial_population={'monsters': 1, 'other_reincarnators': 2, 'special_locations': 95}
world_events=263 timeline_entries=312 ordinary_battles=1 battle_round_counts=[2] combat_event_count=10
```

同 CI 的五项位置审计（到达事件、一次资源收集、共鸣落真实遗物、拾取、移动时保留招募信号）：

```text
.....                                                                    [100%]
5 passed, 80 deselected in 1.50s
```

已实跑的 `4cf23169` [签名检查 3.11](https://github.com/lilei3061460849-create/linji-yonghenghuanghun/actions/runs/52727866143/job/163189760509) / [3.12](https://github.com/lilei3061460849-create/linji-yonghenghuanghun/actions/runs/52727866143/job/163189760693) 以及[回放与位置审计](https://github.com/lilei3061460849-create/linji-yonghenghuanghun/actions/runs/52727866109) 均通过；该中间头的全量测试因上述派生索引差异未通过。最终报告提交的 CI 结论及回放产物链接见 [PR #184](https://github.com/lilei3061460849-create/linji-yonghenghuanghun/pull/184) 评论。

---

## 任务清单 B 批7：engine_v2 对照表（基线 `bf367998`）

范围：#5 / #10 / #11 / #69 / #75 / #79。以下分项记录专项实跑；全量门禁另记。

### #10：先筛合格项，再掷随机池

样本：`engine_v2/data/samples/random_pools.json`。通过相同的注册器把两份样本装入引擎；发现的三项候选由调用方显式提交中间项，校验候选后走取得动词。偏爱样本只演示抽取；正式事件池留内容批。

**修前**（在 `bf367998` 加载同一份样本数据）：

```text
basic.random_pool: False
试验·发现 用了没登记的动作：random_pool
试验·怪物偏爱 用了没登记的动作：random_pool
随机记录字段: seq, round_no, who, what, value
```

**修后**（`.venv/bin/python -c 'from engine_v2.acceptance import demo_random_pools; demo_random_pools()'`）：

```text
发现：候选=['mercy_flat', 'morph_race', 'heal_square']；提交并取得=morph_race
偏爱：候选=['贪婪的偏爱', '永恒的偏爱']
旧骰 (seq, 种子, 序号, 池大小, 结果)=[(7, 24, 4, 4, 'mercy_flat'), (8, 24, 3, 3, 'morph_race'), (9, 24, 1, 2, 'heal_square'), (12, 24, 2, 5, '贪婪的偏爱'), (13, 24, 2, 4, '永恒的偏爱')]
倒回：作废 5 骰；旧候选撤销；新骰=[(17, 24, 2, 4, 'freeze_abilities'), (18, 24, 1, 3, 'heal_square'), (19, 24, 1, 2, 'morph_race')]
```

发现池排除了已持有的 `dmg_square` 与已失忆的 `transfer_status`，偏爱取两项且无重复。`seed` 是实际初始化骰流的整数；`result_index` 是当次合格池内从 1 起的位置，`seq` 是单调的账本位置。并列定序、整数随机、随机代价、失忆和异变免疫也走相同记账入口；倒回撤销候选与取得，重掷接续骰流。专项：`pytest -q tests/test_engine_v2_*.py` → **175 passed**；Ruff 对改动代码通过。

### #69：满页选择仅影响额外获得步

正文「残韵·6」的自用空页校验在候选边阶段执行。对他人插入时，目标一换一和核心耐久按原顺序走；额外获得的选择使用 `params.choices.resonance_overflow[施法者 UID]`，提交 `{"action":"decline"}` 或 `{"action":"replace","ability":"自身后天道纹键"}`。测试同时覆盖遗物占页、先天换入、怪物免页及目标同名。缺交和非法保持施法者原页，和显式放弃分别记录。

**修前**（`bf367998` 运行同一测试夹具，节选）：

```text
replace: 单据=heal_square 持有者=['heal_square'] 插手者=['transfer_status', 'random_volley'] 耐久=2
missing: 单据=heal_square 持有者=['heal_square'] 插手者=['transfer_status', 'random_volley'] 耐久=2
self: 单据=heal_square 持有者=['dmg_square', 'random_volley', 'heal_square'] 插手者=['dmg_square', 'random_volley', 'heal_square'] 耐久=2
```

**修后**（`pytest -q -s tests/test_engine_v2_resonance_overflow.py`，节选）：

```text
replace: 单据=heal_square 持有者=['heal_square'] 插手者=['random_volley', 'heal_square'] 耐久=2
missing: 单据=heal_square 持有者=['heal_square'] 插手者=['transfer_status', 'random_volley'] 耐久=2
self: 单据=dmg_square 持有者=['dmg_square', 'random_volley'] 耐久=3
11 passed in 0.25s
```

同轮 `pytest -q tests/test_engine_v2_*.py` → **186 passed**；Ruff 对改动代码通过。

### #5：正式数值向上取整，档位和候选域保持精确

复核入口：`python sim/probes/rework181/audit_v2_rounding.py`，在基线和修后各跑一遍。扫描了 v2 下全部 Python AST（基线 12 个／本提交 13 个，包括验收和文档加载）与全部 JSON（6／7 个），另解析 v2 读取的 `lethal_events.toml`、`special_events.toml`。审计覆盖 `/ // % ** << >>` 及其赋值形式、开方、取整、比率构造、浮点字面量与 `int()` 入参。对输出按计算含义逐项分类：

| 实跑/读取点 | 计算性质与口径 |
|---|---|
| `registry.eval_expr`（`CostSpec.amount`、`TargetSpec.count_for`、`effects.resolve_amount/resolve_remains`、法术 X 与冷却等共用） | 基线 `//` 向下、`/` 报不支持；两种写法统一精确 ceil。`%` 仍表示余数。JSON 现有配置没有额外的分数表达式。 |
| `events.ceil_share` 的伤害和代价两条调用 | 正式平均份数各 ceil；共用 `arithmetic.ceil_div`。 |
| `basic.panel_cost`、`debt_limit`、`Game.settle_death_output` | 血限÷6 向上；法限×2 整数；死亡产出再 ceil 20%。`acceptance.demo_direct_death_output` 的 `(+4)//5` 是独立验算值。 |
| `SpecialEvents._scaled` 四个调用 | 迷失 ×2.0、出生异变 ×0.5、救赎正生命阈值 ×0.2、雕塑耐久 ×0.05，均 `ceil(value * Fraction(str(ratio)))`；事件接纳的半面板两值各 ceil。TOML 的癌变 ×0.8 只随表装载，本体未接 v2。 |
| `Game.generate_monster` | `(P-1)//2` 是至少预留一档正血限时可抽的最大整数法限；P=4 只可给 1，取 2 会耗尽血限预算。 |
| `basic.set_status_value`、`SpecialEvents.grant_mutation_immunities` | 商数数已经跨过的完整阈值；50 层一档，49 层仍为 0 档。 |
| `basic.apply_fake_to_panel`、`Game.compute_order` | 前者先验偶数再求精确档数，后者按回合取余轮换；沿用原路径。 |
| `Game._fixed_hits` → `arithmetic.ceil_sqrt` | 整数开方提供平方候选边界；最近平方是离散选择（《物品索引》亦明确区分“最近的平方数”），保持原最近点。`fixed_total` 在 v2 数据只见雕塑 `damage_per_durability=16`，四段不变；这里未接嫁衣本体。 |
| `Game._random_parts` | `X*X` 只是总量上界，直接掷整数总量及 `X-1` 个整数切点；逐段作差，总和精确等于所掷总量，既非比例也非等分。 |
| 其它 AST 项 | `Registry` 的 `/` 是路径拼接。19 处 `int()` 是状态/资源计数、表达式常量或引用、冷却/出手 X、扣耐久提交、事件效果字段的整数读取；绑定事件字段是 `damage_per_durability=16` / `shield_per_durability=20`，比例由 `_scaled` 单独读取。没有其它已接入的分数结算分支。 |

**修前**（`bf367998`）：

```text
X//2 (X=3) => 1
SpecError 表达式里出现不允许的写法：X/2
-X//2 (X=3) => -2
fixed_total=5, default segments: [2, 2]
fixed_total=16, default segments: [4, 4, 4, 4]
```

**修后**（`pytest -q -s tests/test_engine_v2_rounding.py`）：

```text
X/2 (X=3) => 2
X//2 (X=3) => 2
-X//2 (X=3) => -1
X/-2 (X=3) => -1
X%2 (X=3) => 1
X/2 (X=4) => 2
X=3：两目标，各受 2，法力 10→8
平方：⌈√(10^50+1)⌉= 10000000000000000000000001 ；最近平方预设 D=5 [2, 2] ；雕塑 D=16 [4, 4, 4, 4]
点数 P=4 的合法法限＝1；25×50%→13；81×20%→17；⌈81/6⌉+20＝34
阴阳 seed=0: 总量=6 切点=[0, 2] 段=[0, 2, 4]
阴阳 seed=7: 总量=2 切点=[1, 2] 段=[1, 1, 0]
阴阳 seed=24: 总量=9 切点=[2, 3] 段=[2, 1, 6]
阴阳 seed=147: 总量=6 切点=[3, 4] 段=[3, 1, 2]
10 passed in 0.21s
```

平分实跑另见 `demo_bug_rounding`：9 点伤害为 5/5、3 法力为 2/2。`pytest -q tests/test_engine_v2_*.py` → **196 passed**；Ruff 对改动代码通过。

### #75／#79：性格、先天件与遗物操作守卫（同一项实现）

**修前**（`bf367998` 实跑获得、战终）：

```text
获得: a resonance_core personality= 字段缺失 battles= 字段缺失
获得: b free_crystal personality= 字段缺失 battles= 字段缺失
获得: a free_crystal personality= 字段缺失 battles= 字段缺失
战终: True 定型骰= []
丢弃/拾取/豪夺/封印/明灭入口: False
```

**修后**（`pytest -q -s tests/test_engine_v2_relic_personality.py`）：

```text
战终定型（拾取 b→a，实际骰）=[('b', '定型：earlier', 3, 2, 'mad'), ('a', '定型：later', 3, 5, 'obsessed')]；先天=paranoid/0/a
倒回：作废2骰、猜疑回0；重打= ['obsessed', 'mad']
mad: 主动=True 被动=False 余耐久=2 抵扣后实付法力=1
fearful: 主动=False 被动=True 余耐久=3 抵扣后实付法力=0
obsessed: 主动=True 被动=True 余耐久=None 抵扣后实付法力=0
排他：先定型件留栏、后拾件落地保持猜疑；丢弃解锁，回旧主复原性格并再次排他
偏执：丢弃/外部豪夺、封印、明灭均拒绝、外部零扣费；原主支付生命12切换
易手：旧主 mad/1 → 夺取者 suspicion/0 → 到期原实例归原主 mad/1
变形换回：种族件同一实例=True、耐久=1、专属持有=True
9 passed in 0.25s
```

入栏统一查遗物栏锁和普通遗物页数；落地保留原实例。先天件直接绑定、免页，通过独立的种族置换／归还恢复旧件，专属件保持。恐惧和痴迷的耐久豁免经过主动、被动与抵扣链路；疯狂仍走正常主动出手。明灭与豪夺用索引原定代价，封印只接入通用动词。旧引擎的【血之诅咒】内容与唯一豪夺口子保持原样。

专项共 **205 passed**（整个 v2）；重跑 `python -m engine_v2.acceptance` 成功。验收五调整夹具：两个插手者用明定面板固定先后，重复学习试例改用尚未持有目标道纹的人；原有插手代价均摊代码与规则未改。

### #10 验收补钉：单次选择同样可倒回

`choose_from_pool` 校验当前单据的候选并消费此份候选。新增断言：拒绝池外值、拒绝重复提交、倒回后旧单据候选撤销。基本动作以不同选项为池位置，相同候选先归并。补钉后 `pytest -q tests/test_engine_v2_random_pool.py tests/test_engine_v2_relic_personality.py` → **17 passed**。同种子结果不变；消费也记账，所以后续账本序号增加一笔：

```text
发现：候选=['mercy_flat', 'morph_race', 'heal_square']；提交并取得=morph_race
偏爱：候选=['贪婪的偏爱', '永恒的偏爱']
旧骰 (seq, 种子, 序号, 池大小, 结果)=[(7, 24, 4, 4, 'mercy_flat'), (8, 24, 3, 3, 'morph_race'), (9, 24, 1, 2, 'heal_square'), (13, 24, 2, 5, '贪婪的偏爱'), (14, 24, 2, 4, '永恒的偏爱')]
倒回：作废 5 骰；旧候选撤销；新骰=[(18, 24, 2, 4, 'freeze_abilities'), (19, 24, 1, 3, 'heal_square'), (20, 24, 1, 2, 'morph_race')]
```

### #11：声明逐项入账，程序先判

依据：《规则正文》总则「声明」及「时间倒回」，以及“已确认的规则、先例由程序裁定，只有首次出现而且程序判不了的情形才问”的执行口径。沿用旧引擎 `Interrupt` 的推进边界，不移植旧库的近似搜索，也不增设跨回合补算。

**修前**（`bf367998`）：开单可带声明文本，但引擎忽略，账本无声明，回终后径直进入第 2 回合；加载修后的同版数据样本报 `试验·逐项声明 听了没有登记的事件：declaration.judged`。

**修后**（`.venv/bin/python -c 'from engine_v2.acceptance import demo_declarations; demo_declarations()'`）：

```text
开单公开：[('d1', '我的生命是999'), ('d2', '首次出现的情形'), ('d3', '我在场')]；生命=20
回终：[('d1', True, 'rule'), ('d2', None, None), ('d3', False, 'rule')]；生命=21
尝试推进：请先提交待判声明的裁定：d2；仍在第1回合
补裁 d2：只结算此项，生命=23，仍在第1回合
倒回重打：[('d4', True, 'rule'), ('d5', True, 'precedent'), ('d6', False, 'rule')]；生命=23
```

同一批的规则正误分别回复 2、受伤 1；首次未知时不触发任何正误效果。样本故意把「生命是999」裁正确、「我在场」裁错，证明程序用的是裁定而非字面事实。专项 **21 passed**：覆盖同文本不同项可分别判正误，按实降 X、主动遗物和独立事件登记、已有裁定拒绝重复提交、相同精确先例自动判而不同目标不套用、战终待决、倒回清本回合判定与效果且代价不退。正式条目（包括条目允许的改判规则）、旧库和 UI 不在这次改动内。

#75/#79 附复核：清单 C3 的免出手写法在 2026-12-24；现行正文 `5698ebf`（2026-12-27）明确「疯狂」只停被动，主动使用不受影响，并与旧引擎主动使用入口同口径。本轮不新增免出手；性格夹具实际断言主动出手 -1，恐惧不走主动、不扣出手。

### 阶段与对照表

- `e43f601` 五项阶段门禁退出 0：**4079 passed / 8 skipped / 3 xfailed**，Ruff、三生成器与残词扫描通过；Actions **9/9**。Seed 1 世界第 33 回合持冠合法撤离，1 场战斗、2 回合、10 事件；位置审计 **5 passed**。以上是 #11 接入前的阶段结果。
- #11 接入后 v2 专项全量 **226 passed**；验收四十三与四十四见 `engine_v2/验收记录.txt`。对照表 83 条＝**70 已实现 / 11 已修 / 0 部分 / 0 未实现 / 2 裁定层**；不将正式内容迁移计为完成。


## 任务清单 B 批8：造物／尸体／召唤（待验收）

修前：批7交付头 `170643e`。实现与核查均在 Arena 绑定的 `arena/ba68ed48-linji-yonghenghuanghun`，沿用 [#184](https://github.com/lilei3061460849-create/linji-yonghenghuanghun/pull/184)，保持开放。批8由该基线往上逐项提交；不是独立分支或独立 PR。

| 交付项 | 提交 | 阶段 v2 专项全量 | 实跑证据 |
| --- | --- | --- | --- |
| I · 统一入场、长明芯、指挥与战终消散 | `16fd21e` | 239 passed | 对照 84–86／验收四十五 |
| II · 模板尸体、真实死亡及生前快照 | `8b6e883` | 244 passed | 对照 87／验收四十六 |
| IIIa · 招魂真实死亡记录显选、降 X 与共用入场 | `e123513` | 247 passed | 对照 88／验收四十七；模板资格待裁 |
| IIIb · 勾魂实例转移、复制及归还 | `308df6b` | 252 passed | 对照 89／验收四十八；保留次数用通用状态夹具 |
| IIIc · 合体并入面板、状态和遗物 | `c05f27b` | 257 passed | 对照 90／验收四十九；冲突组合待裁 |
| IV · 再生余额和实际战终复核 | `504eac0` | 257 passed | 对照 53／验收五十；只核查 |

### 修前／修后实跑

修前在 `git archive 170643e` 的独立快照实例化 v2，逐项调用 `Registry.spec_for_name`、检查长明芯及 `Game.corpses`：

```text
召唤 数据里没有这个能力：召唤
呼唤 数据里没有这个能力：呼唤
立冢 数据里没有这个能力：立冢
招魂 数据里没有这个能力：招魂
勾魂 数据里没有这个能力：勾魂
合体 数据里没有这个能力：合体
借尸 数据里没有这个能力：借尸
化尸 数据里没有这个能力：化尸
长明芯已登记： False
独立尸体账本： False
```

以下摘自 `PYTHONHASHSEED=0 python -m engine_v2.acceptance` 的修后输出，完整实录见 [`engine_v2/验收记录.txt`](../../../engine_v2/验收记录.txt)。

**I · 召唤／呼唤**：数量和配点由数据规格决定，同一入口装出生道纹和功能遗物，再进入队尾。实测遗物按实例占页，豪夺／明灭／封印沿用原动词；双阵营与真实死亡产出有专项。指挥以造物为实际发动者，自主行动的调用端可提供性格决策。

```text
召唤3：实付6，NPC 法限0/血限18，队尾 creation:1
召唤5：实付10，NPC 法限2/血限6，队尾 creation:2
呼唤2 实付2：队尾 [(1, 6), (1, 6)]，每只各有独立实例
长明芯：指挥前后主人出手 1→1，造物出手 1→0、法力 1→1
回终自动单（持有者/X/目标）：[('creation:2', 1, 'b'), ('creation:3', 1, 'b'), ('creation:4', 1, 'b')]；零法限单位未出单，随机目标已记骰
实际战终：造物在场 0；固定商人仍在场 True
```

**II · 立冢**：模板只进入尸体账；实际死亡另写独立编号，真实死亡与普通离场沿用原本的结算路径。记录保存源角色、源类型、原因、种族和四值，归零前与正式判死前各自入账。

```text
立冢2 实付6：[('corpse:1', 'template', True, 5), ('corpse:2', 'template', True, 5)]；队列不变
归零：生命 5→0，仍存活；尸体条数仍为 2
次回始命零：corpse:3，归零前 PanelSnapshot(blood_limit=90, hp=5, mana_limit=2, mana=2)，死亡判定前 PanelSnapshot(blood_limit=90, hp=0, mana_limit=2, mana=2)
倒回次回始：撤销真实死亡记录，两个模板记录保留，归零者回队列
```

**IIIa · 招魂**：`choices.targets.corpses` 显式提交互异编号。候选不足沿用通用降 X；只消费所选记录。同名角色和重复编号由专项覆盖。立冢索引提到可用于招魂，而招魂条文写「本场已死亡」；两个来源已分账，模板入口待统一口径。

```text
空池：X=0，法力=32、出手=1，未付代价
显式选 corpse:1：X 3→1，法力 32→30；乙（魂）生命=12，队尾进场
同一记录再次选取作废；倒回恢复可选、撤销入场，已付法力仍为 30
```

**IIIb · 勾魂**：传入来源目标、`choices.targets.recipient` 和 `choices.abilities[来源UID]`。扣前检查在场、道纹数及承载页数，搬原实例；接收者原有同名时保留原持有关系。用通用保留次数夹具实测副本、原纹及余次数，未在本批迁移【出土】。专项还实跑了串接转移、扣前拒绝、战终和倒回。

```text
勾魂1：法力 31→26，再生原实例 b→creation:1，造物占页
行动完毕：持续∞，原实例仍在造物栏
实际战终：原道纹实例归还，造物消散
```

**IIIc · 合体**：同阵营、非施法者的已选造物，首目标接收聚合值。对应状态的层数和剩余时长相加，∞ 保持∞；格挡批次沿用各自计时，独立的转移／遗物到期记录携带原实例。倒回同时还原 `owner_uid`、队列、面板与持有栏，并保留实际已支付的法力和耐久。专项额外复核四值 `30+20 / 30+15 / 2+3 / 1+2 → 50/45/5/3`、降 X、满页扣前拒绝，以及并入前已转移道纹战终归还。

```text
合体2：法力 30→20；血限/生命/法限/法力 = 12/10/2/2
同型层数 5、剩余 5；持有实例 2；并入者存活=True、在场=False、尸体记录=0
回终：两件遗物在栏，共触发一次，实际 X=2
倒回：creation:2 回到队列，状态与遗物实例归原持有者，施法者法力 20
```

边界：当前目标域沿用 v1 己方、非施法者范围，v2 改为显式选择。跨阵营／包含施法者的目标组合、种族覆盖、绑定／排他遗物和相冲突道纹实例的归属留待裁定。当前代码和表格按已验证范围交付。

### IV · 再生（只核查）

依据为《规则正文·伤害与状态》、全道纹索引条目和用户确认的「先花临时生命、到期或战终只清余量」。`python -m sim.probes.rework181.audit_batch8_regen` 从实际发动进入 v1 战终、v2 显式到期及 v2 真实战终。三个场景在 `170643e` 与 `504eac0` 的输出经 `cmp` 一致；表中为结束后的生命。

| 血限 66；起始→加成→失血后 | 正文余额口径 | v1 真实战终 | v2 显式到期 | v2 真实战终 |
| --- | ---: | ---: | ---: | ---: |
| X1：1→2→1 | 1 | 0（命零） | 1 | 1 |
| X2：64→66→65 | 64 | 63 | 64 | 65 |
| X1：1→2→2（未失血） | 1 | 1 | 1 | 2 |

实跑节选（第二组）：

```text
血限66，起始64，X=2，失血=1
v1 真实战终：64→66→65→63；全额记账=2，存活=True，阶段=pre_battle
v2 显式到期：64→66→65→64；临时余额=1，存活=True，战终=False
v2 真实战终：64→66→65→65；临时余额=1，存活=True，战终=True
正文余额口径的结果：64
```

v1 收回实加全额；v2 显式走到期事件，真实战终当前只从状态栏撤下该状态。#53 转列「部分实现」，两代的再生行为都保留原样。

延期项：【借尸】【化尸】待重做；暂停中的变形设计、冻结题及 v1 移除均保留原范围。

### 验证与回放（实现／核查头 `504eac0`）

- `PYTHONHASHSEED=0 python tools/gate.py` 退出 0（本地 Python 3.11.2）：**4131 passed / 8 skipped / 3 xfailed**，Ruff、三生成器 `--check`、11 项残词检查全过。`python -m engine_v2.acceptance` 退出 0，重跑与提交的实录逐字一致。交付报告提交只新增本节证据；现头 CI 见 #184 检查。
- 对照表实际 90 行：**75 已实现 / 10 已修 / 3 部分实现 / 0 未实现 / 2 裁定层**。行标签逐项计数与表尾、验收二十二自动汇总一致；三项「部分实现」为 #53、#88、#90。
- seed 1 本地调用 `run_playthrough` → `validate_complete_playthrough` → `write_replay(..., out_dir=...)`：第 33 世界回合持冠足 5 回合撤离，HP 62/66，1 场真实地图战、2 战斗回合、10 战斗事件；263 个世界事件、312 条时间线。五项位置审计 **5 passed / 80 deselected**；本地回放生成到临时目录。[该提交的 CI 回放](https://github.com/lilei3061460849-create/linji-yonghenghuanghun/actions/runs/52770051979) 已通过，[回放产物](https://github.com/lilei3061460849-create/linji-yonghenghuanghun/actions/runs/52770051979/artifacts/18248419642) 由 Actions 保存。
- 签名探针 `PYTHONHASHSEED=0 python -u sim/probes/probe_three_regions_endless.py --seed 147`：龙心谷→扭曲都市→罪孽都市各 P50，带冠撤离；乱葬岗无尽 P75、48 只怪物池、撤离计数 3→3；主动封存完成，实跑输出 `PROBE(h) OK`。该提交的 Actions [Python 3.11](https://github.com/lilei3061460849-create/linji-yonghenghuanghun/actions/runs/52770052015/job/163332320244) 与 [Python 3.12](https://github.com/lilei3061460849-create/linji-yonghenghuanghun/actions/runs/52770052015/job/163332320640) 的固定种子探针步骤均为 `success`；本地记录与云端结论分别核查。
