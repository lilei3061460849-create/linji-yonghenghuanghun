# 层级：规则层
"""穿梭延迟回场（原【封印】道纹机制）；雕塑按连续两个回终的法力判定。

穿梭X：支付异变X，使一个目标延后X回合再入场；暂离不是死亡或永久离场。

封印的目标由"只限怪物"放开为**任意目标**（含[朋友]/[员工]/
造物/敌对轮回者，以及施法者自己）。回场一律回原阵营原下标。
暂离不是死亡或永久离场。
雕塑：适用于所有角色，包括双方轮回者。
"""
import os
import sys

from tests.setup_support import begin_round, finish_initial_daowen
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.combat import CombatEngine
from engine.dice import DiceEngine
from engine.models import DaoWen, DaoWenInstance, Entity, GameState, StatusEffect
from tests.monster_phase_support import resolve_monster_phase
from engine.gamedata import BIRTH_DAOWEN


def _engine(suffix):
    os.makedirs("/tmp/linji_tests", exist_ok=True)
    engine = GameEngine(db_path=f"/tmp/linji_tests/test_seal_sculp_{suffix}.db", rng_seed=1)
    engine.execute_action("setup_attributes", {
        "name": "贾凡", "blood_points": 11,  "mana_points": 6,
    })
    finish_initial_daowen(engine)
    engine.state.current_region = "龙心谷"
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "await_round_start"
    p = engine.state.player
    p.dao_wen["穿梭"] = DaoWenInstance(
        DaoWen(name="穿梭", formula="", cost_type="异变", cost_formula="X", effect_formula=""),
        x_value=1)
    p.current_mana = 40
    p.mana_limit = 40
    return engine


def _monster(name, hp=80, atk=4, power=6):
    return Entity(name=name, entity_type="怪物", blood_limit=hp, current_hp=hp,
                  )


# ========================================================================
# 封印
# ========================================================================

def test_seal_delays_one_monster_and_reenters_on_scheduled_round():
    """封印X=2支付异变2，只让一个目标暂离，并在R+X回始回场。"""
    engine = _engine("seal_happy")
    a = _monster("怪甲")
    b = _monster("怪乙")
    engine.state.enemies.extend([a, b])
    begin_round(engine)  # R1
    mana = engine.state.player.current_mana
    r = engine.execute_action("use_daowen", {"daowen_name": "穿梭", "x": 2, "target": "怪甲"})
    assert r["success"], r
    assert engine.state.player.current_mana == mana  # 封印是异变代价，不消耗法力
    assert engine.state.player.mutation_count == 2
    seal = next(e for e in r["execution"]["effects"] if e["type"] == "seal")
    assert seal["target"] == "怪甲"
    assert seal["delay_rounds"] == 2
    assert seal["return_round"] == 3
    assert a.is_alive and not a.is_departed and not a.removed_without_kill
    assert a not in engine.state.enemies
    assert engine.state.delayed_monster_reentries[0]["monster"] is a
    assert b in engine.state.enemies and b.is_alive
    assert not engine.state.battle_won(), "暂离怪物仍阻塞战斗胜利"

    # 结束R1、进入R2：尚未回场。
    engine.state.combat_subphase = "await_round_end"
    engine.execute_action("round_end", {})
    r2 = begin_round(engine)
    assert engine.state.current_round == 2
    assert a not in engine.state.enemies
    assert not any(e.get("type") == "seal_reentry" for e in r2["result"]["effects"])

    # 进入R3回始：原怪物回场，当回合白板标记由 spawned_round 提供。
    engine.state.combat_subphase = "await_round_end"
    engine.execute_action("round_end", {})
    r3 = begin_round(engine)
    assert engine.state.current_round == 3
    assert a in engine.state.enemies and a.is_alive
    assert engine.state.delayed_monster_reentries == []
    assert any(e.get("type") == "seal_reentry" and e["entity"] == "怪甲"
               for e in r3["result"]["effects"])


def test_seal_accepts_any_living_on_field_target():
    """封印放开到任意目标，敌对轮回者同样可被暂离。

    旧行为是「目标必须是当前在场的怪物」，敌对轮回者被拒；现在只要活着、在场上、
    没在暂离中即可，且回场必须回到原阵营（enemies 的原下标）。
    """
    engine = _engine("seal_target_type")
    foe = Entity(name="敌对轮回者", entity_type="轮回者", blood_limit=70, current_hp=70,
                 )
    other = _monster("占位怪")
    engine.state.enemies.extend([foe, other])
    begin_round(engine)
    r = engine.execute_action("use_daowen", {"daowen_name": "穿梭", "x": 1, "target": foe.name})
    assert r["success"], r
    seal = next(e for e in r["execution"]["effects"] if e["type"] == "seal")
    assert seal["target"] == "敌对轮回者"
    assert seal["home"] == "enemies"
    assert engine.state.player.mutation_count == 1
    assert foe.is_alive and foe not in engine.state.enemies
    assert engine.state.delayed_monster_reentries[0]["monster"] is foe


def test_seal_on_a_friend_returns_them_to_the_friend_slot_not_enemies():
    """封印自己的[朋友]：脱场后必须回到 friends 原下标，绝不能被塞进 enemies。

    这是"放开到任意目标"最危险的回归——旧实现一律 `enemies.append(...)` 回场，
    封印队友会直接把队友变成敌人。
    """
    engine = _engine("seal_friend")
    f0 = Entity(name="甲友", entity_type="微光者", blood_limit=30, current_hp=30,
                )
    f1 = Entity(name="乙友", entity_type="微光者", blood_limit=30, current_hp=30,
                )
    engine.state.friends.extend([f0, f1])
    begin_round(engine)  # R1
    r = engine.execute_action("use_daowen", {"daowen_name": "穿梭", "x": 1, "target": "甲友"})
    assert r["success"], r
    seal = next(e for e in r["execution"]["effects"] if e["type"] == "seal")
    assert seal["home"] == "friends" and seal["index"] == 0
    assert f0 not in engine.state.friends and f1 in engine.state.friends
    assert f0 not in engine.state.enemies, "暂离的朋友不能落进敌方列表"
    assert engine.state.is_sealed_away(f0)

    # 回场：回到 friends 的 0 号位（乙友之前），不是追加到末尾、更不是 enemies。
    engine.state.combat_subphase = "await_round_end"
    engine.execute_action("round_end", {})
    begin_round(engine)  # R2
    assert engine.state.friends == [f0, f1], engine.state.friends
    assert f0 not in engine.state.enemies
    assert not engine.state.is_sealed_away(f0)
    assert "friend:0" in engine.combat._combat_entity_refs()


def test_seal_on_self_removes_the_player_from_play_without_counting_as_a_loss():
    """封印施法者自己：暂离期间不在场上，但不是命零、不判负，X回合后原样回场。

    玩家是 state.player 单字段，摘不走，只能靠 `_delayed_by_seal` 标记表达
    "不在场上"——因此所有枚举入口（_combat_entity_refs / get_all_player_side）
    都必须尊重这个标记，否则封印自己会变成"无敌但还能行动"。
    """
    engine = _engine("seal_self")
    begin_round(engine)  # R1
    player = engine.state.player
    foe = _monster("对手怪")
    engine.state.enemies.append(foe)

    r = engine.execute_action("use_daowen", {"daowen_name": "穿梭", "x": 2,
                                             "target": player.name})
    assert r["success"], r
    assert engine.state.is_sealed_away(player)
    assert player.is_alive, "暂离不是命零"
    assert not engine.state.battle_lost(), "暂离不是判负"
    assert not engine.state.battle_won(), "暂离队列非空，仍阻塞战终"

    # 不在场上：既不能当目标，也不能当行动者。
    refs = engine.combat._combat_entity_refs()
    assert "player:0" not in refs, "暂离的玩家不能被选为目标"
    assert player not in engine.state.get_all_player_side(), "暂离的玩家不在场上"
    assert not engine.combat.can_act(player), "暂离的玩家不能出手"
    assert engine.execute_action("use_daowen", {"daowen_name": "穿梭", "x": 1,
                                                "target": "对手怪"})["success"] is False, \
        "被自己封印后不能再靠默认 actor=player 绕开校验发动道纹"

    # R2 尚未回场；R3 回始回到玩家位。
    engine.state.combat_subphase = "await_round_end"
    engine.execute_action("round_end", {})
    r2 = begin_round(engine)
    assert engine.state.current_round == 2
    assert engine.state.is_sealed_away(player)
    assert not any(e.get("type") == "seal_reentry" for e in r2["result"]["effects"])
    engine.state.combat_subphase = "await_round_end"
    engine.execute_action("round_end", {})
    r3 = begin_round(engine)
    assert engine.state.current_round == 3
    assert not engine.state.is_sealed_away(player)
    assert engine.state.player is player
    assert "player:0" in engine.combat._combat_entity_refs()
    assert engine.combat.can_act(player)
    assert any(e.get("type") == "seal_reentry" and e["entity"] == player.name
               for e in r3["result"]["effects"])
    assert engine.state.delayed_monster_reentries == []


def test_seal_still_refuses_units_that_are_not_on_the_field():
    """放开到任意目标不等于放开到任意对象：已离场/已撤退/已在暂离中的不能封印。"""
    engine = _engine("seal_refuse")
    begin_round(engine)
    gone = _monster("已离场怪")
    gone.depart_battle("逃跑")
    engine.state.enemies.append(gone)
    r = engine.execute_action("use_daowen", {"daowen_name": "穿梭", "x": 1, "target": gone.name})
    assert not r["success"], r
    assert "离场" in r["error"], r["error"]
    assert engine.state.player.mutation_count == 0, "被拒不能付代价"


def test_seal_delayed_monster_is_not_an_alt_victory_or_shardless_removal():
    """延迟中的怪物不写旧版封印离场字段；回场后命零走正常属性点路径。"""
    engine = _engine("seal_death")
    monster = _monster("回场怪", hp=80)
    engine.state.enemies.append(monster)
    begin_round(engine)
    r = engine.execute_action("use_daowen", {"daowen_name": "穿梭", "x": 1, "target": monster.name})
    assert r["success"], r
    assert engine.state.player.mutation_count == 1
    assert not engine.state.battle_won()
    assert engine.execute_action("battle_end", {})["success"] is False

    engine.state.combat_subphase = "await_round_end"
    engine.execute_action("round_end", {})
    begin_round(engine)
    monster = next(e for e in engine.state.enemies if e.name == "回场怪")
    monster.current_hp = 0
    monster.is_alive = False
    engine.combat._grant_kill_reward(monster, engine.state.player)
    end = engine.execute_action("battle_end", {})
    assert end["success"], end
    assert end["result"]["removed_via_alt_path"] == []
    assert end["result"]["death_attribute_point_rewards"]


def test_sealing_a_target_removes_it_from_later_monster_choices():
    """怪物封印玩家后，玩家从后续 prepare 的可选目标中消失；旧 token 也不会照打。

    2026-10-31：单行动契约下「同一只怪先封印、再顺势打同一目标」已不可能
    （一手只能是道纹或一次攻击），原用例的「同一笔提交里预选攻击被跳过」失去前提。
    现行可发生的路径是：封手先封印玩家 → 其他怪物这一阶段已无合法目标可打。
    """
    engine = _engine("seal_phase_target_drift")
    sealer = _monster("封手", hp=42, atk=1, power=1)
    attacker = _monster("石背熊", hp=42, atk=1, power=7)
    # 封手只持【穿梭】（异变代价）；另一只怪持【杀伐】（付法力代价），封前两者都有可选行动。
    for _m in (sealer, attacker):
        _m.dao_wen.clear()
        _m.mana_limit = _m.current_mana = 10
    attacker.dao_wen["杀伐"] = DaoWenInstance(
        DaoWen(name="杀伐", formula="杀伐X", cost_type="消耗", cost_formula="X", effect_formula=""),
        x_value=1)
    sealer.dao_wen["穿梭"] = DaoWenInstance(
        DaoWen(name="穿梭", formula="", cost_type="异变", cost_formula="X",
               effect_formula=""), x_value=1, x_free=False)
    engine.state.enemies.extend([sealer, attacker])
    assert begin_round(engine)["success"]
    hp_before = engine.state.player.current_hp

    # 交出玩家侧优先权，进入怪物阶段：prepare 快照里两只怪都把玩家列为可选目标。
    assert engine.execute_action("skip", {"actor_ref": "player:0"})["success"]
    prepared = engine.execute_action("prepare_monster_phase", {})
    assert prepared["success"], prepared
    for actor in prepared["result"]["actors"]:
        refs = {t["ref"] for o in actor["daowen_options"]
                for t in o.get("target_options", [])}
        assert "player:0" in refs, actor["daowen_options"]
    token = prepared["result"]["token"]

    sealed = engine.execute_action("resolve_monster_phase", {
        "token": token,
        "choices": [{"actor_ref": "enemy:0",
                     "daowen": {"name": "穿梭", "target_ref": "player:0",
                                 }}],
    })
    assert sealed["success"], sealed.get("error")
    assert engine.state.is_sealed_away(engine.state.player)

    # 同一 token 再提交另一只怪打玩家：明确被拒，不产生任何伤害。
    blocked = engine.execute_action("resolve_monster_phase", {
        "token": token,
        "choices": [{"actor_ref": "enemy:1", "daowen": None, "attack_actions": [{"hits": [
            {"target_ref": "player:0",
             "spell_choices": {"before": {}, "after": {}}},
        ]}]}],
    })
    assert not blocked["success"], blocked
    assert engine.state.player.current_hp == hp_before

    # 重新 prepare：暂离中的玩家不再出现在任何怪物道纹的可选目标里。
    again = engine.execute_action("prepare_monster_phase", {})
    assert again["success"], again.get("error")
    for a in again["result"]["actors"]:
        for o in a["daowen_options"]:
            assert "player:0" not in {t["ref"] for t in o.get("target_options", [])}, o


# ========================================================================
# 雕塑
# ========================================================================

def _two_zero_checks(combat):
    combat.state.current_round = 1
    assert not combat.settle_victory_paths()
    assert not combat.settle_victory_paths()  # 同一回合重复检查不得累计
    combat.state.current_round = 2
    return combat.settle_victory_paths()


def test_sculpture_monster_and_weiguang_on_both_sides():
    """正常路径：怪物与己方微光者连续两个回终法力为0都化为雕塑。"""
    state = GameState()
    state.player = Entity(name="贾凡", entity_type="轮回者", blood_limit=60, current_hp=60,
                            mana_limit=1, current_mana=1)
    m = _monster("石像鬼", hp=100, atk=0, power=0)
    m.mana_limit = 5
    m.current_mana = 0
    friend = Entity(name="岩行者", entity_type="朋友", blood_limit=40, current_hp=40,
                      mana_limit=5, is_deployed=True)
    friend.current_mana = 0
    state.enemies.append(m)
    state.friends.append(friend)
    combat = CombatEngine(state, DiceEngine())
    paths = _two_zero_checks(combat)
    kinds = [p["type"] for p in paths]
    assert kinds.count("sculpture") == 2
    assert m.is_sculptured and not m.is_alive
    assert friend.is_sculptured and not friend.is_alive
    names = {c.name for c in state.consumables if c.kind == "sculpture"}
    assert names == {"石像鬼雕塑", "岩行者雕塑"}


def test_sculpture_employee_and_temp_friend_zero_count():
    """边界：两回终零法力触发；仍有法力的微光者不触发。"""
    state = GameState()
    state.player = Entity(name="贾凡", entity_type="轮回者", blood_limit=60, current_hp=60,
                            mana_limit=1, current_mana=1)
    emp = Entity(name="打手", entity_type="员工", blood_limit=48, current_hp=48,
                   mana_limit=5, is_deployed=True)
    emp.current_mana = 0
    temp = Entity(name="路人", entity_type="造物", blood_limit=20, current_hp=20, mana_limit=5)
    temp.current_mana = 0
    ok = Entity(name="力士", entity_type="朋友", blood_limit=30, current_hp=30,
                  mana_limit=1, current_mana=1, is_deployed=True)
    state.employees.append(emp)
    state.temp_friends.append(temp)
    state.friends.append(ok)
    combat = CombatEngine(state, DiceEngine())
    paths = _two_zero_checks(combat)
    assert sum(1 for p in paths if p["type"] == "sculpture") == 2
    assert emp.is_sculptured and temp.is_sculptured
    assert ok.is_alive and not ok.is_sculptured


def test_sculpture_includes_chizu_and_reincarnator():
    """赤族与双方轮回者均适用连续两个回终零法力规则。"""
    state = GameState()
    player = Entity(name="贾凡", entity_type="轮回者", blood_limit=60, current_hp=60, mana_limit=5)
    state.player = player
    foe = Entity(name="敌对轮回者", entity_type="轮回者", blood_limit=70, current_hp=70, mana_limit=5)
    chizu = Entity(name="赤仆", entity_type="赤族", blood_limit=30, current_hp=30, mana_limit=5)
    chizu.current_mana = 0
    foe.current_mana = 0
    state.enemies.append(foe)
    state.friends.append(chizu)
    combat = CombatEngine(state, DiceEngine())
    paths = _two_zero_checks(combat)
    assert sum(1 for p in paths if p["type"] == "sculpture") == 3
    assert chizu.is_sculptured and not chizu.is_alive
    assert player.is_sculptured and not player.is_alive
    assert foe.is_sculptured and not foe.is_alive
    names = {c.name for c in state.consumables if c.kind == "sculpture"}
    assert names == {"赤仆雕塑", "贾凡雕塑", "敌对轮回者雕塑"}


def test_sculpture_on_infinite_blood_limit_monster_uses_initial_blood_limit():
    """增殖（无限血限）中的怪物连续两回终法力为0，照常触发雕塑，耐久按初始血限算。

    2026-11-07 用户确认：雕塑耐久 = 初始[血限]×5%，初始取[战始]快照
    （battle_start_blood_limit）。∞ 只是状态「无限血限」，账本仍是有限原值；
    中途把 blood_limit 压低也不追溯改耐久，不会出现无限耐久雕塑。
    雕塑先于癌变检查，且增殖期间癌变阈值视为无限，不抢先。
    """
    import math

    state = GameState()
    state.player = Entity(name="贾凡", entity_type="轮回者", blood_limit=60, current_hp=60,
                            mana_limit=1, current_mana=1)
    monster = Entity(name="血肉巨囊", entity_type="怪物", blood_limit=200, current_hp=200, mana_limit=5)
    monster.current_mana = 0
    monster.add_status(StatusEffect("无限血限", -1, 1, "增殖"))
    state.enemies.append(monster)
    assert monster.effective_blood_limit() == math.inf
    assert monster.battle_start_blood_limit == 200
    monster.blood_limit = 100  # 中途压低当前血限：耐久仍按初始快照，不追溯

    paths = _two_zero_checks(CombatEngine(state, DiceEngine()))
    sculptures = [p for p in paths if p["type"] == "sculpture"]
    assert len(sculptures) == 1, paths
    assert monster.is_sculptured and not monster.is_alive
    # 离场不是击杀：depart_battle 只打标记，从 enemies 摘除由战终统一收口。
    assert monster.is_departed and monster.departure_reason == "雕塑"
    assert monster.removed_without_kill
    # 这里只钉耐久数值。
    assert sculptures[0]["durability"] == 10  # ceil(200×5%)
    consumable = next(c for c in state.consumables if c.kind == "sculpture")
    assert consumable.name == "血肉巨囊雕塑"
    assert consumable.current_uses == consumable.max_uses == 10


def test_zero_mana_limit_monsters_and_reincarnators_are_never_counted():
    """法限为 0 的怪物、轮回者连续空蓝也不登记雕塑计数。"""
    player = Entity("贾凡", "轮回者", blood_limit=60, current_hp=60)
    foe = _monster("零法怪")
    state = GameState(player=player, enemies=[foe])
    combat = CombatEngine(state, DiceEngine())
    for round_no in range(1, 5):
        state.current_round = round_no
        assert not combat.settle_victory_paths()
        assert not state.zero_mana_rounds
    assert player.is_alive and foe.is_alive
    assert not state.consumables
    print("旧引擎：法限0的玩家与怪物连续4个回终0蓝，记录始终为空、仍在场")


def test_sculpture_clock_uses_mana_limit_at_each_round_end():
    target = _monster("可削法怪")
    target.mana_limit = 2
    assert target.spend_mana(2)
    state = GameState(enemies=[target], current_round=1)
    combat = CombatEngine(state, DiceEngine())
    assert not combat.settle_victory_paths()
    assert state.zero_mana_rounds[target.runtime_id] == 1
    combat.pay_numeric_cost(target, "法限", 2)
    state.current_round = 2
    assert not combat.settle_victory_paths()
    assert target.is_alive and not state.zero_mana_rounds
    target.mana_limit = 2
    assert target.spend_mana(2)
    state.current_round = 3
    assert not combat.settle_victory_paths()
    state.current_round = 4
    assert [p["type"] for p in combat.settle_victory_paths()] == ["sculpture"]
    assert target.is_sculptured
    print("旧引擎：空蓝第1回终记1；第2回终法限削至0清记录；恢复2法限再耗尽，第3/4回终重新累计后石化")


def test_sculpture_zero_mana_streak_resets_on_recovery_or_absence():
    state = GameState(current_round=1)
    state.player = Entity("轮回者", "轮回者", blood_limit=100, current_hp=100, mana_limit=5, current_mana=5)
    a, b = (_monster("同名") for _ in range(2))
    a.mana_limit = b.mana_limit = 5
    a.current_mana = b.current_mana = 0
    state.enemies = [a, b]
    combat = CombatEngine(state, DiceEngine())
    combat.round_end()
    assert state.zero_mana_rounds == {a.runtime_id: 1, b.runtime_id: 1}
    a.gain_mana(1)
    state.enemies.remove(b)
    state.current_round += 1
    combat.round_end()
    assert not state.zero_mana_rounds
    a.current_mana = 0
    state.enemies.append(b)
    state.current_round += 1
    combat.round_end()
    assert a.is_alive and b.is_alive
    state.current_round += 1
    combat.round_end()
    assert a.is_sculptured and b.is_sculptured


def test_sculpture_after_load_not_on_payment_or_spawn(tmp_path):
    engine = _engine("sculpture_save")
    engine.save_dir = str(tmp_path)
    state = engine.state
    state.phase = "in_combat"
    state.current_round = 1
    player = state.player
    player.current_mana = 1
    assert player.spend_mana(1)
    assert not player.is_sculptured
    state.temp_friends = [Entity("零法造物", "造物", blood_limit=6, current_hp=6,
                                 mana_limit=0, current_mana=0)]
    engine.combat.round_end()
    assert state.zero_mana_rounds[player.runtime_id] == 1
    assert not state.temp_friends[0].is_sculptured
    assert engine.save_game("sculpture")["success"]
    assert engine.load_game("sculpture")["success"]
    state = engine.state
    state.current_round = 2
    engine.combat.round_end()
    assert state.player.is_sculptured and not state.temp_friends[0].is_sculptured


def test_sculpture_suppression_blocks_trigger_and_disengagement_clears_streak():
    engine = _engine("sculpture_suppress")
    state = engine.state
    state.phase = "in_combat"
    state.current_round = 1
    player = state.player
    player.current_mana = 0
    engine.combat.round_end()
    player.add_status(StatusEffect("熄事", 1, 1, "烬翼"))
    state.current_round = 2
    engine.combat.round_end()
    assert player.is_alive and not player.has_status("熄事")
    assert state.zero_mana_rounds[player.runtime_id] == 2
    engine._force_disengage(reason="逃离")
    assert not state.zero_mana_rounds
    assert state.sculpture_check_round == -1


def test_sculpture_requires_adjacent_rounds():
    state = GameState(current_round=1)
    target = _monster("空蓝")
    target.mana_limit = 5
    state.enemies = [target]
    target.current_mana = 0
    combat = CombatEngine(state, DiceEngine())
    assert not combat.settle_victory_paths()
    state.current_round = 3
    assert not combat.settle_victory_paths()
    state.current_round = 4
    assert combat.settle_victory_paths()[0]["type"] == "sculpture"
