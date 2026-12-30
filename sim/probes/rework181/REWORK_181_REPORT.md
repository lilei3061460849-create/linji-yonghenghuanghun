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
