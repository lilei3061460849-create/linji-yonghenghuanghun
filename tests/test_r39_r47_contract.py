"""R39-R47 与 D01-D07 重新审计契约：正常、边界、非法输入。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import pytest

from tests.attack_support import arm_attacker
from tests.setup_support import finish_initial_daowen
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.action_registry import ACTION_REGISTRY
from engine.api import GameEngine
from engine.combat import CombatEngine
from engine.daowen import DaoWenEngine
from engine.dice import DiceEngine
from engine.mechanisms import Phase
from engine.models import Consumable, DaoWen, DaoWenInstance, Entity, GameState, Relic, Spell


def _engine(tmp_path, seed=17):
    return GameEngine(
        db_path=str(tmp_path / "rules.db"), save_dir=str(tmp_path / "saves"),
        death_book_path=str(tmp_path / "death.md"),
        sealed_candidate_path=str(tmp_path / "sealed.json"), rng_seed=seed,
    )


def _combat(engine, *, attack_count=1, enemy_attack_count=0):
    # DM裁定 2026-09-10：轮回者攻次=当前速度、攻力=当前法力，写 attack_count/attack_power
    # 面板无效。把 attack_count 参数映射到当前速度，参数才能继续驱动攻次。
    # 速限保留 6（疲惫/闪避要留余量），只把**当前速度**映射为攻次。
    # 当前法力保持 20：多条断言依赖它（如缄默面具 +40 法力 → 60）；
    # 代价是攻力=当前法力=20，普攻伤害断言按 20 计。
    player = Entity("P", "轮回者", blood_limit=100, current_hp=100,
                    mana_limit=20, current_mana=20,
                    speed_limit=6, current_speed=attack_count,
                    attack_count=attack_count, attack_power=5)
    enemy = Entity("M", "怪物", blood_limit=100, current_hp=100,
                   attack_count=enemy_attack_count, attack_power=3)
    engine.state.player = player
    engine.state.enemies = [enemy]
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    engine.state.current_round = 1
    # 裁定 B（2026-12-02）：攻击＝【太极】付 2 出手；本文件验的是两阶段协议本身
    # （prepare/resolve/token/存档回放），夹具让双方都能攻击一次（【太极】＋出手 2）。
    arm_attacker(player)
    arm_attacker(enemy)
    return player, enemy


def _decline_spells(option):
    return {timing: {spell["spell_name"]: {"use": False}
                     for spell in option.get("spell_options", {}).get(timing, [])}
            for timing in ("before", "after")}


def _resolve_empty_monster_phase(engine):
    """把本轮驱动到回终：玩家侧显式跳过，怪物侧逐动直到双方余手耗尽。

    2026-12-09 攻击流程删除：怪物侧唯一行动=发动道纹（取直伤【阴阳】——固定
    单体、不召唤新单位，回终断言不受干扰）；夹具 arm_attacker 给怪物 2 手预算，
    所以要循环到耗尽而不是只 resolve 一次。
    """
    from engine.monster_phase_submit import daowen_submission
    if engine.state.duel_turn != "opponent_side":
        skipped = engine.execute_action("skip", {"actor_ref": "player:0"})
        assert skipped["success"], skipped
        if engine.state.combat_subphase == "await_round_end":
            return skipped
    last = None
    for _ in range(8):  # 安全阀：单回合出手有限（本夹具最多 2+2）
        if engine.state.combat_subphase == "await_round_end":
            return last or {"success": True}
        if engine.state.duel_turn != "opponent_side":
            skipped = engine.execute_action("skip", {"actor_ref": "player:0"})
            last = skipped
            if not skipped.get("success"):
                return skipped
            continue
        prepared = engine.execute_action("prepare_monster_phase", {})
        assert prepared["success"], prepared
        if prepared["result"].get("token") is None:
            return prepared
        choices = []
        for actor in prepared["result"]["actors"]:
            options = actor.get("daowen_options") or []
            pick = next((o for o in options if o.get("name") == "阴阳"), options[0])
            choices.append({"actor_ref": actor["actor_ref"],
                            "daowen": daowen_submission(pick),
                            "attack_actions": []})
        last = engine.execute_action("resolve_monster_phase", {
            "token": prepared["result"]["token"], "choices": choices,
        })
        assert last["success"], last
    return last


# R39：战斗子阶段

def test_r39_normal_subphase_lifecycle(tmp_path):
    engine = _engine(tmp_path); _combat(engine)
    engine.state.combat_subphase = "await_round_start"
    assert engine.execute_action("round_start", {"relic_choices": {}})["success"]
    assert engine.state.combat_subphase == "player_actions"
    assert _resolve_empty_monster_phase(engine)["success"]
    assert engine.state.combat_subphase == "await_round_end"
    assert engine.execute_action("round_end", {})["success"]
    assert engine.state.combat_subphase == "await_round_start"


def test_r39_boundary_empty_enemy_phase_still_advances(tmp_path):
    engine = _engine(tmp_path); _combat(engine); engine.state.enemies = []
    result = _resolve_empty_monster_phase(engine)
    assert result["success"] and engine.state.combat_subphase == "await_round_end"


def test_r39_illegal_repeated_transitions_are_atomic(tmp_path):
    engine = _engine(tmp_path); player, _ = _combat(engine)
    engine.state.combat_subphase = "await_round_start"
    assert engine.execute_action("round_start", {"relic_choices": {}})["success"]
    before = (engine.state.current_round, player.current_mana)
    denied = engine.execute_action("round_start", {"relic_choices": {}})
    assert not denied["success"] and (engine.state.current_round, player.current_mana) == before
    assert not engine.execute_action("round_end", {})["success"]


# R40：两阶段攻击

def test_r40_normal_attack_prepare_resolve(tmp_path):
    """R40「两阶段攻击」已随 2026-12-09 攻击流程删除：prepare_attack=未知行动类型；
    玩家直伤经 use_dowen 单阶段结算，一次行动付 1 出手。"""
    engine = _engine(tmp_path); player, enemy = _combat(engine)
    assert not engine.execute_action("prepare_attack", {"actor_ref": "player:0"})["success"]
    result = engine.execute_action("use_daowen", {
        "daowen_name": "阴阳", "x": 5, "target_ref": "enemy:0",
        "hit_damages": [4, 4, 4, 4, 4],   # 合计 20 ≤ X²=25，对齐旧 20 点伤害断言
    })
    assert result["success"] and enemy.current_hp == 80
    assert player.actions_used_this_round == 1, "一次道纹行动付 1 出手"


def test_r40_boundary_zero_hit_attack_consumes_one_action(tmp_path):
    """R40 边界（零击攻击付清出手）已随攻击流程删除；
    现行边界：被拒绝的行动不消耗出手（资源门禁只在成功时记账）。"""
    engine = _engine(tmp_path); player, _ = _combat(engine, attack_count=0)
    bad = engine.execute_action("use_daowen", {"daowen_name": "阴阳", "x": 1,
                                               "target_ref": "enemy:99"})
    assert not bad["success"]
    assert player.actions_used_this_round == 0


def test_r40_illegal_unbound_and_outside_snapshot_rejected(tmp_path):
    """R40 非法输入：旧 attack/dodge_decision 入口已删除（未知行动类型）；
    道纹越界目标被拒且零副作用（不掉血、不耗出手）。
    （待提交 token 不被非法提交吞掉的契约由怪物阶段承接：
      tests/test_monster_phase_transaction.py。）"""
    engine = _engine(tmp_path); player, enemy = _combat(engine)
    assert not engine.execute_action("attack", {})["success"]
    assert not engine.execute_action("dodge_decision", {
        "attacker": "P", "target": "M", "dodge": False,
    })["success"]
    hp = enemy.current_hp
    bad = engine.execute_action("use_daowen", {"daowen_name": "阴阳", "x": 1,
                                               "target_ref": "friend:99"})
    assert not bad["success"] and enemy.current_hp == hp
    assert player.actions_used_this_round == 0


# R41：可执行 action schema

def test_r41_normal_advertised_setup_action_executes(tmp_path):
    engine = _engine(tmp_path)
    action = engine.get_available_actions()["actions"][0]
    assert action["action_type"] == "setup_attributes"
    result = engine.execute_action(action["action_type"], {
        "name": "P", "blood_points": 11, "speed_points": 8, "mana_points": 6,
    })
    assert result["success"]


def test_r41_boundary_daowen_max_uses_real_cost(tmp_path):
    engine = _engine(tmp_path); player, _ = _combat(engine)
    player.current_mana = 4
    player.dao_wen["杀伐"] = DaoWenInstance(DaoWen("杀伐", "", "消耗", "X", ""))
    # 2026-11-01：出生自带【透支】也会各占一条 use_daowen 选项，按名字取【杀伐】。
    action = next(a for a in engine.get_available_actions()["actions"]
                  if a.get("action_type") == "use_daowen"
                  and a["params_schema"].get("daowen_name") == "杀伐")
    assert action["params_schema"]["x"]["maximum"] == 4


def test_r41_illegal_legacy_action_names_not_advertised(tmp_path):
    engine = _engine(tmp_path); _combat(engine)
    actions = engine.get_available_actions()["actions"]
    names = {entry.get("action_type") for entry in actions}
    assert None not in names
    assert not ({"daowen", "spell", "consumable", "attack", "dodge_decision"} & names)
    dispatcher = (Path(__file__).resolve().parents[1] / "engine" / "api.py").read_text(encoding="utf-8")
    # 2026-11-03：路由分两条路——已迁到 engine/handlers/ 的组由 ACTION_REGISTRY 查表，
    # 未迁的仍在 api.py 的旧 if/elif 里。两条任一命中即算"已接线"。
    assert all(name in ACTION_REGISTRY or f'action_type == "{name}"' in dispatcher
               for name in names - {"skip"})
    # skip 与旧别名 rest 共用同一分发分支，不是未接线动作。
    assert "skip" in names and 'action_type in {"skip", "rest"}' in dispatcher


# R42：显式法术反应

def _spell_combat():
    state = GameState()
    player = Entity("P", "轮回者", blood_limit=60, current_hp=60,
                    mana_limit=20, current_mana=20, speed_limit=3, current_speed=3)
    player.dao_wen["庇护"] = DaoWenInstance(DaoWen("庇护", "", "消耗", "X", ""))
    player.spells = [Spell("后发制人", ["庇护"], "受到伤害前", "")]
    enemy = Entity("M", "怪物", blood_limit=50, current_hp=50, attack_count=1, attack_power=8)
    state.player = player; state.enemies = [enemy]
    return state, player, enemy, CombatEngine(state, DiceEngine(seed=3))


def test_r42_normal_explicit_spell_x_resolves():
    state, player, enemy, combat = _spell_combat()
    result = combat.resolve_attack(enemy, player, spell_choices={
        "before": {"后发制人": {"use": True, "steps": [
            {"x": 4, "target_ref": "player:0", "dodge": False},
        ]}}, "after": {},
    })
    # 庇护（2026-12-02 §六）免疫的是「被敌方选中」：本击已被选中、8 伤照常落地，
    # 法力照付（X=4），余次 4 挂在身上等下一次被选中。
    assert result["spell_logs"] and player.current_hp == 52 and player.current_mana == 16
    assert player.get_status_value("庇护") == 4
    again = combat.resolve_attack(enemy, player, spell_choices={
        "before": {"后发制人": {"use": False}}, "after": {}})
    assert again.get("shelter") and player.current_hp == 52, "下一次选中整笔免疫"


def test_r42_boundary_explicit_decline_takes_damage():
    _, player, enemy, combat = _spell_combat()
    result = combat.resolve_attack(enemy, player, spell_choices={
        "before": {"后发制人": {"use": False}}, "after": {},
    })
    assert result["damage_dealt"] == 8 and player.current_hp == 52


def test_r42_illegal_missing_spell_choice_has_no_side_effect():
    _, player, enemy, combat = _spell_combat()
    with pytest.raises(ValueError, match="逐一覆盖"):
        combat.resolve_attack(enemy, player, spell_choices={"before": {}, "after": {}})
    assert (player.current_hp, player.current_mana, enemy.current_hp) == (60, 20, 50)


def test_r42_target_daowen_trigger_is_explicit(tmp_path):
    engine = _engine(tmp_path); player, opponent = _combat(engine)
    opponent.entity_type = "轮回者"; opponent.mana_limit = opponent.current_mana = 20
    player.dao_wen["杀伐"] = DaoWenInstance(DaoWen("杀伐", "", "消耗", "X", ""))
    for name in ("必中", "杀伐", "连击"):   # 2026-10-03：【坠落】删除 → 改用【必中】
        opponent.dao_wen[name] = DaoWenInstance(DaoWen(name, "", "消耗", "X", ""))
    opponent.spells = [Spell("咎由自取", ["杀伐", "连击"], "目标发动道纹前", "")]
    result = engine.execute_action("use_daowen", {
        "daowen_name": "杀伐", "x": 1, "target_ref": "enemy:0",
        "dodge": False, "blood_shadow": False,
        # 2026-10-03：【坠落】删除后【咎由自取】只剩 杀伐→连击 两步
        "trigger_spell_choices": {"enemy:0": {"咎由自取": {"use": True, "steps": [
            {"x": 1, "target_ref": "player:0", "dodge": False},
            {"x": 1, "target_ref": "player:0", "dodge": False},
        ]}}},
    })
    assert result["success"] and result["trigger_spell_logs"]
    # 玩家受反应杀伐1（1）＋连击1（1×1）共 2；对手受玩家杀伐1（1）并另付连击生命 2，共 3。
    # 2026-11-09：连击压成最简比——生命2X 换 X 段各 1 点。
    assert player.current_hp == 98 and opponent.current_hp == 97


# R43：确定性事件

def _event_engine(tmp_path, name, region="扭曲都市"):
    engine = _engine(tmp_path)
    engine.state.player = Entity("P", "轮回者", blood_limit=100, current_hp=100,
                                 speed_limit=10, current_speed=10)
    engine.state.phase = "pre_battle"; engine.state.current_region = region
    engine.state.shards = 100; engine.event_pool.current = name
    return engine


def test_r43_normal_doctor_event_adds_employee(tmp_path):
    engine = _event_engine(tmp_path, "医生")
    result = engine.execute_action("resolve_event", {"event": "医生", "option_id": 3})
    assert result["success"] and engine.state.shards == 90
    assert [(e.name, e.attack_count, e.attack_power, e.blood_limit) for e in engine.state.employees] == [
        ("医生", 1, 1, 50)]
    if engine.state.pending_item_choices:
        assert engine.execute_action("choose_discovered_item", {
            "item_name": engine.state.pending_item_choices[0],
        })["success"]
    upgraded = engine.execute_action("upgrade_doctor", {"mode": "attack_power"})
    assert upgraded["success"] and engine.state.shards == 85
    assert engine.state.employees[0].attack_power == 3


def test_r43_boundary_arena_modifier_registered_once(tmp_path):
    engine = _event_engine(tmp_path, "地下角斗场", "罪孽都市")
    result = engine.execute_action("resolve_event", {"event": "地下角斗场", "option_id": 1})
    assert result["success"]
    assert engine.state.event_modifiers["arena_health_percent"] == 20
    assert engine.state.event_modifiers["arena_double_loot"] is True
    assert engine.event_pool.current is None


def test_r43_arena_blood_limit_gain_syncs_current_hp(tmp_path):
    engine = _event_engine(tmp_path, "地下角斗场", "罪孽都市")
    event = engine.execute_action("resolve_event", {"event": "地下角斗场", "option_id": 1})
    assert event["success"]
    monster = Entity("受增限怪", "怪物", blood_limit=100, current_hp=50,
                     attack_count=1, attack_power=1)

    result = engine.execute_action("battle_start", {"inject_enemies": [monster]})

    assert result["success"], result
    assert (monster.blood_limit, monster.current_hp) == (120, 70)
    assert monster.total_healed == 0


def test_r43_illegal_creative_event_waits_for_dm_without_cost(tmp_path):
    engine = _event_engine(tmp_path, "绝望来电")
    hp = engine.state.player.current_hp
    result = engine.execute_action("resolve_event", {"event": "绝望来电", "option_id": 1})
    assert result["success"] and result["completed"] is False
    assert engine.state.player.current_hp == hp and engine.event_pool.current == "绝望来电"
    assert result["interrupt"]["interrupt_type"] == "未见场景"


def test_r43_all_implemented_event_options_have_a_runtime_route(tmp_path):
    catalog_root = tmp_path / "catalog"; catalog_root.mkdir()
    catalog = _engine(catalog_root).event_pool.events
    checked = 0
    for event_index, (event_name, event) in enumerate(catalog.items()):
        if event["region"] not in ("通用", "扭曲都市", "罪孽都市", "龙心谷"):
            continue
        for option in event["options"]:
            root = tmp_path / f"event_{event_index}_{option['id']}"; root.mkdir()
            engine = _engine(root, seed=event_index * 10 + option["id"])
            player = Entity("P", "轮回者", blood_limit=100, current_hp=100,
                            mana_limit=100, current_mana=100, speed_limit=100, current_speed=100)
            for name in set(engine.SPELL_REGISTRY) | {"杀伐", "切割", "庇护", "再生", "连击"}:
                player.dao_wen[name] = DaoWenInstance(DaoWen(name, "", "消耗", "X", ""))
            # 本用例只验证所有事件选项均有运行路由；提供充足页数，避免十页承载门禁
            # 对这些故意注入的大量资源作出与路由无关的合法回滚。
            player.death_page_count = 100
            engine.state.player = player; engine.state.phase = "pre_battle"
            engine.state.current_region = event["region"] if event["region"] != "通用" else "罪孽都市"
            engine.state.shards = 1000
            engine.state.friends = [Entity("F", "朋友", blood_limit=50, current_hp=50,
                                           attack_count=2, attack_power=2)]
            engine.state.relics = [Relic("测试遗物", "")]
            engine.event_pool.current = event_name
            text = option["text"]
            params = {"event": event_name, "option_id": option["id"], "x": 1, "wager": 1,
                      "target_ref": "friend:0", "friend_ref": "friend:0", "friend": "F",
                      "relic_name": "测试遗物", "spell_names": list(engine.SPELL_REGISTRY)[:2],
                      "resonance_type": "转换", "daowen_names": ["杀伐"]}
            if "自选一件遗物" in text:
                engine._init_relic_pool(); params["relic_name"] = engine.state.relics_pool[0].name
            if event_name == "过路商人" and text.startswith("遗物交易"):
                merchant = engine._initialize_merchant_inventory()
                params.update({
                    "trade_direction": "buy",
                    "relic_name": merchant.relics[0].name,
                    "price": 0,
                    "confirmed": True,
                })
            if "48点恢复量" in text:
                params["heal_allocations"] = [{"target_ref": "player:0", "amount": 48}]
            if "失忆" in text:
                import re
                match = re.search(r"失忆(\d+)", text)
                params["daowen_names"] = list(player.dao_wen)[:int(match.group(1)) if match else 1]
            result = engine.execute_action("resolve_event", params)
            assert result["success"], (event_name, option["id"], result)
            assert not result.get("result", {}).get("instructions"), (event_name, option["id"], result)
            checked += 1
    # 当前已接入的事件选项数；删除/迁移事件后同步更新此契约。
    assert checked == 86


# R44：统一向上取整

def test_r44_normal_guard_lamp_ceil(tmp_path):
    """守夜灯在[回增]获得当前世界回合数的法力，实际获得量受法限截断。"""
    engine = _engine(tmp_path); player, _ = _combat(engine)
    player.mana_limit = 5; player.current_mana = 0
    engine.state.relics = [Relic("守夜灯", "")]
    engine.combat.round_start({})
    assert player.current_mana == min(5, engine.state.current_round)
    player.current_mana = 0
    engine.state.current_round = 4
    engine.combat._dispatch_phase(Phase.ROUND_INCREASE, target=player)
    assert player.current_mana == 4
    # 金额随世界回合数涨，但一律不得超过[法限]：法限 5 时第 9 回合只进 5 点。
    player.current_mana = 0
    engine.state.current_round = 9
    engine.combat._dispatch_phase(Phase.ROUND_INCREASE, target=player)
    assert player.current_mana == 5


def test_r44_boundary_slow_one_stays_one(tmp_path):
    engine = _engine(tmp_path); player, enemy = _combat(engine)
    player.current_speed = 1
    engine.combat.apply_daowen_effect("减速", {"x": 1, "speed_halved": True, "duration": 1}, enemy, player)
    assert player.current_speed == 1


def test_r44_illegal_no_negative_from_zero(tmp_path):
    engine = _engine(tmp_path); player, enemy = _combat(engine)
    player.current_speed = 0
    engine.combat.apply_daowen_effect("减速", {"x": 1, "speed_halved": True, "duration": 1}, enemy, player)
    assert player.current_speed == 0


# R45：具名消耗品

def test_r45_normal_fake_note_applies_before_durability(tmp_path):
    engine = _engine(tmp_path); player, _ = _combat(engine)
    engine.state.consumables = [Consumable("假钞贴", "使用后获得20[假碎片]", 2, 2)]
    result = engine.execute_action("use_relic", {"name": "假钞贴"})
    assert result["success"] and engine.state.fake_shards == 20
    assert engine.state.consumables[0].current_uses == 1


def test_r45_boundary_red_spring_requires_exact_eight(tmp_path):
    engine = _event_engine(tmp_path, "医生")
    engine.event_pool.current = None  # 本测试只覆盖物品；待结算事件会按全局门禁阻止其它行动。
    engine.state.consumables = [Consumable("赤泉囊", "", 6, 6)]
    engine.state.player.current_hp = 50
    result = engine.execute_action("use_relic", {
        "name": "赤泉囊", "heal_allocations": [{"target_ref": "player:0", "amount": 8}],
    })
    assert result["success"] and engine.state.player.current_hp == 58
    assert engine.state.event_modifiers["red_spring_battle_losses"] == 2


def test_r45_illegal_unknown_effect_does_not_consume(tmp_path):
    engine = _engine(tmp_path); _combat(engine)
    engine.state.consumables = [Consumable("未知物", "无法解析", 2, 2)]
    result = engine.execute_action("use_relic", {"name": "未知物"})
    assert not result["success"] and engine.state.consumables[0].current_uses == 2


def test_r45_all_current_named_consumable_handlers(tmp_path):
    engine = _engine(tmp_path); player, enemy = _combat(engine)
    player.current_hp = 80; enemy.shield = 20
    items = [
        Consumable("破障晶", "", 2, 2),
        Consumable("龙血瓶", "", 10, 10), Consumable("绝息淤泥", "", 1, 1),
        Consumable("活性土壤", "", 1, 1),
    ]
    engine.state.consumables = items
    buff = engine.execute_action("use_relic", {"name": "破障晶"})
    assert buff["success"] and player.has_status("贯穿") and enemy.current_hp == 100
    bottle = engine.execute_action("use_relic", {
        "name": "龙血瓶", "amount": 3, "target_ref": "player:0",
    })
    assert bottle["success"] and player.current_hp == 83 and items[1].current_uses == 7
    mud = engine.execute_action("use_relic", {"name": "绝息淤泥"})
    assert mud["success"] and engine.state.event_modifiers["escape_at_battle_end"] is True
    engine.state.combat_subphase = "await_round_start"
    engine.state.current_round = 0
    player.current_mana = 5
    soil = engine.execute_action("use_relic", {
        "name": "活性土壤", "x": 5, "dm_approved": True,
        "friend": {"name": "芽", "attack_count": 0, "attack_power": 0, "blood_limit": 6},
    })
    assert soil["success"] and engine.state.friends[-1].name == "芽" and player.current_mana == 0


# R46：事件遗物与统一触发

def test_r46_normal_event_relic_battle_start_matrix(tmp_path):
    # 攻次=当前速度。2026-12-12 批次二：避风铃已改判为「成功抵消伤害+3格挡 /
    # 当前法力归零+15格挡」，闪避本身不再给格挡；批次一又让回锋刀改听法力，
    # 故闪避（失速）不再触发回锋刀。
    engine = _engine(tmp_path); player, enemy = _combat(engine, attack_count=6)
    friend = Entity("F", "朋友", blood_limit=30, current_hp=30)
    engine.state.friends = [friend]
    friend.relics = [Relic("防弹插板", "")]
    heart = Consumable("衰老龙心", "", 3, 3, kind="dragon_heart", dragon_heart_type="衰老")
    engine.state.consumables = [heart]
    # 【苍白之花】改为纯被动（当前法力可超出[法限]），
    # 不再是战始可选遗物——它从这张矩阵里退场，速度也不再被它的疲惫5 压低。
    # 【猩红果实】同样重做为被动（当前生命可超出[血限]），
    # 旧战始流血10 已移交道纹【增殖】——它也退场，生命不再被压到 90。
    names = ["缄默面具", "帮派令", "负岳索", "炉心坠", "烙痕钉"]
    engine.state.relics = [Relic(name, "", tags=["事件"]) for name in names]
    engine.state.event_modifiers["silent_mask_x"] = 2
    choices = {
        "负岳索": {"target_ref": "friend:0"}, "炉心坠": {"heart_name": "衰老龙心"},
        "烙痕钉": {"target_ref": "enemy:0"},
    }
    engine.combat.validate_battle_start_relic_choices(choices)
    logs = engine.combat.process_relics("battle_start", {"relic_choices": choices})
    # 2026-09-13 全局上限：缄默面具 +40 被[法限]截断，法力停在上限而非 60。
    assert logs and (player.current_hp, player.current_speed) == (100, 6)
    assert player.current_mana == player.mana_limit
    assert player.has_status("洗劫") and friend.has_status("负岳索") and friend.shield == 15
    assert heart.current_uses == 13 and engine.state.event_modifiers["brand_nail_target_ref"] == "enemy:0"
    enemy_hp = enemy.current_hp
    engine.combat._pay_bleed_cost(player, 1)
    assert enemy.current_hp == enemy_hp - 10  # 烙痕钉
    friend.current_hp = 20; friend.shield = 0
    engine.combat._apply_hostile_damage(friend, 5, source=enemy)
    # DM裁定（2026-08-19）：100 −1(上一步的流血代价，同时触发了烙痕钉) +5(负岳索等量回复)，
    # 按[血限]封顶回 100（2026-10-14：猩红退场后起点从 90 回到 100）。
    assert friend.current_hp == 15 and player.current_hp == 100 and not friend.has_status("负岳索")
    player.dao_wen["连击"] = DaoWenInstance(DaoWen("连击", "", "流血", "X", ""))
    blocked = engine.execute_action("use_daowen", {
        "daowen_name": "连击", "x": 1, "target_ref": "enemy:0",
        "dodge": False, "blood_shadow": False, "trigger_spell_choices": {},
    })
    assert not blocked["success"] and "缄默面具" in blocked["error"]


def test_r46_event_relic_round_and_battle_end_effects(tmp_path):
    # 2026-10-14：【余火印】整段删除（extra 方案废弃），回始段只剩【皮衣】；
    # 【猩红果实】重做为被动；增殖已改为临时无限血限，不再有战终增益。
    engine = _engine(tmp_path); player, _ = _combat(engine)
    engine.state.relics = [Relic("皮衣", "")]
    player.hp_lost_this_round = 7
    engine.state.combat_subphase = "await_round_end"
    assert engine.execute_action("round_end", {})["success"]
    started = engine.execute_action("round_start", {"relic_choices": {}})
    assert started["success"] and player.shield == 7

    engine.state.enemies = []
    engine.state.event_modifiers["zengzhi_pending"] = [{"target_ref": "player:0", "amount": 4}]
    before = (player.blood_limit,)
    ended = engine.execute_action("battle_end", {})
    assert ended["success"]
    assert ended["result"]["zengzhi_settled"] == []
    assert "zengzhi_pending" not in engine.state.event_modifiers
    assert (player.blood_limit,) == before


def test_r46_boundary_death_dodge_dragon_and_might_triggers(tmp_path):
    # 攻次=当前速度。2026-12-12 批次二：避风铃已改判为「成功抵消伤害+3格挡 /
    # 当前法力归零+15格挡」，闪避本身不再给格挡；批次一又让回锋刀改听法力，
    # 故闪避（失速）不再触发回锋刀。
    engine = _engine(tmp_path); player, enemy = _combat(engine, attack_count=6)
    friend = Entity("F", "朋友", blood_limit=30, current_hp=30)
    engine.state.friends = [friend]
    engine.state.relics = [Relic("避风铃", ""), Relic("回锋刀", ""),
                           Relic("焦黑发丝", ""), Relic("龙威", "", tags=["龙族"])]
    engine.combat._spend_dodge_speed(player, "enemy:0")
    assert player.shield == 0 and enemy.current_hp == 100, "闪避不再触发回锋刀/避风铃"
    # 批次一：回锋刀改听「当前法力实际变化」，每次固定 5 点伤害。
    player.current_mana -= 1
    player.notify_mana_changed(player.current_mana + 1, player.current_mana)
    assert enemy.current_hp == 95
    engine.state.relics.append(Relic("龙族血脉", "", tags=["龙族"]))
    # 2026-12-12 批次二：焦黑发丝改为获得法力2，法限留出空间。
    player.mana_limit = max(player.mana_limit, player.current_mana + 2)
    before_mana = player.current_mana
    engine.combat._apply_hostile_damage(enemy, 1, source=player)
    assert not enemy.is_alive and player.current_mana == before_mana + 2
    enemy2 = Entity("M2", "怪物", blood_limit=20, current_hp=20, attack_count=1, attack_power=1)
    enemy2.dao_wen["杀伐"] = DaoWenInstance(DaoWen("杀伐", "", "", "", ""), 1)
    engine.state.enemies = [enemy2]
    engine.state.current_round = 2
    prepared = engine.combat.prepare_monster_phase()["actors"][0]
    hostile_targets = prepared["daowen_options"][0]["target_options"]
    assert not any(target["ref"] == "friend:0" for target in hostile_targets)
    assert [target["ref"] for target in prepared["attack_target_options"]] == ["player:0"]


def test_r46_illegal_missing_event_relic_choices_is_atomic(tmp_path):
    engine = _engine(tmp_path); player, _ = _combat(engine)
    # 2026-10-11：苍白之花退场后改用【负岳索】（仍必须显式提交 target_ref）驱动原子性
    engine.state.relics = [Relic("猩红果实", ""), Relic("负岳索", "")]
    engine.state.friends = [Entity("F", "朋友", blood_limit=30, current_hp=30)]
    before = (player.current_hp, player.current_speed)
    with pytest.raises(ValueError):
        engine.combat.validate_battle_start_relic_choices({"猩红果实": {"use": False}})
    assert (player.current_hp, player.current_speed) == before


# R47：完整版本化存档

def test_r47_normal_full_round_trip(tmp_path):
    engine = _engine(tmp_path); player, enemy = _combat(engine)
    player.current_hp = 73; player.dao_wen["杀伐"] = DaoWenInstance(DaoWen("杀伐", "", "消耗", "X", ""))
    engine.state.relics = [Relic("皮衣", "")]
    engine.state.event_modifiers["leather_shield_next"] = 9
    assert engine.save_game("full")["success"]
    player.current_hp = 1; engine.state.relics.clear(); engine.state.event_modifiers.clear()
    loaded = engine.load_game("full")
    assert loaded["success"] and engine.state.player.current_hp == 73
    assert [relic.name for relic in engine.state.relics] == ["皮衣"]
    assert engine.state.event_modifiers["leather_shield_next"] == 9
    assert engine.combat.state is engine.state and engine.combat.dice is engine.dice


def test_r47_boundary_pending_and_rng_round_trip(tmp_path):
    """待提交协议往返：pending_attack 已随攻击删除，由 pending_monster_phase 承接。"""
    engine = _engine(tmp_path, seed=9); _combat(engine)
    roll = engine.dice.auto_roll("before_save", ["a", "b"], context="test")
    if engine.state.duel_turn != "opponent_side":
        skipped = engine.execute_action("skip", {"actor_ref": "player:0"})
        assert skipped["success"], skipped
    prepared = engine.execute_action("prepare_monster_phase", {})
    assert prepared["success"], prepared
    token = prepared["result"]["token"]
    assert token
    engine.save_game("pending")
    engine.state.pending_monster_phase = {}
    engine.dice.auto_roll("mutated", [1, 2], context="test")
    assert engine.load_game("pending")["success"]
    assert engine.state.pending_monster_phase["token"] == token
    assert engine.dice.get_history()[-1]["pool_name"] == "before_save"
    assert roll["selected"] in ("a", "b")


def test_r47_illegal_corrupt_save_is_atomic(tmp_path):
    engine = _engine(tmp_path); player, _ = _combat(engine)
    path = Path(engine.save_dir) / "save_bad.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"format": "linji-save", "version": engine.SAVE_FORMAT_VERSION,
                                "payload": "%%%"}), encoding="utf-8")
    before = (id(engine.state), player.current_hp)
    result = engine.load_game("bad")
    assert not result["success"] and (id(engine.state), engine.state.player.current_hp) == before


def test_d01_d07_obsolete_paths_removed_or_reused():
    root = Path(__file__).resolve().parents[1]
    assert not (root / "engine" / "battle_flow.py").exists()
    dice_source = (root / "engine" / "dice.py").read_text(encoding="utf-8")
    api_source = (root / "engine" / "api.py").read_text(encoding="utf-8")
    gamedata = (root / "engine" / "gamedata.py").read_text(encoding="utf-8")
    assert "class EventPool" not in dice_source and "class RandomRequest" not in dice_source
    assert "random_number" not in api_source and "request_random" not in api_source
    assert "CombatSubphase" in api_source and "ActionPhase" in (root / "engine" / "combat.py").read_text(encoding="utf-8")
    assert "MONSTER_POOLS" not in gamedata and "RELIC_POOL" not in gamedata and "SPELL_LIBRARY" not in gamedata
