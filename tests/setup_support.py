"""测试共用：走完开局属性分配后的初始道纹发现，并安全进入战始。"""
from typing import Optional

from engine.models import DaoWen, DaoWenInstance

# 2026-10-11：【苍白之花】重做为被动（当前法力可超出[法限]），战始不再需要决策。
# 2026-10-13：【三相残韵盘】遗物删除。
# 2026-10-14：【猩红果实】重做为被动（当前生命可超出[血限]）；【余火印】删除
# （效果并入道纹【聚能】）。两者都不再需要战始/回始决策。
OPTIONAL_BATTLE_START = ()
OPTIONAL_ROUND_START = ()


def resolve_opening_relic(engine, prefer: Optional[str] = None) -> Optional[str]:
    """新开局流程：属性分配后先发现遗物。若有待选遗物则显式选择1件并返回其名。

    prefer 在候选中才选它；否则优先选不需要额外战始/回始显式提交的遗物。
    """
    choices = list(engine.state.pending_relic_choices)
    if not choices:
        return None
    optional = set(OPTIONAL_BATTLE_START) | set(OPTIONAL_ROUND_START) | {"回锋刀", "无所求"}
    if prefer in choices:
        pick = prefer
    else:
        pick = next((n for n in choices if n not in optional),
                    next((n for n in choices if n != "无所求"), choices[0]))
    result = engine.execute_action("choose_discovered_relic", {"relic_name": pick})
    if not result.get("success"):
        return None
    return pick


def choose_discovered_initial_daowen(engine, prefer: Optional[str] = None) -> dict:
    """平衡模拟/测试夹具：选开局遗物并确保玩家具备期望的起手道纹（默认【阴阳】）。

    2026-12-21 用户裁定：正式开局已取消后天初始道纹 3 选 1，出生只自带【阴阳】，
    选完开局遗物照常发放 3/3【残韵核心】。本辅助函数仅为保留原测试/模拟脚本签名：
    只有显式传入非阴阳的 ``prefer`` 时，才作为测试/模拟旁路给玩家附加该牌。
    """
    resolve_opening_relic(engine)
    if engine.state.resonance_core <= 0:
        engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    player = engine.state.player
    pick = prefer or "阴阳"
    if pick and pick not in player.dao_wen:
        player.dao_wen[pick] = DaoWenInstance(DaoWen(
            name=pick, formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    offered = list(player.dao_wen) if player is not None else []
    return {"success": True, "picked": pick, "offered": offered}


def finish_initial_daowen(engine, prefer: str = "杀伐", only_prefer: bool = True):
    """测试夹具：确保玩家具备 ``prefer`` 道纹（供机制回归测试聚焦单牌）。

    2026-12-21 起正式开局出生只自带【阴阳】，本函数仍是**测试夹具旁路**（不是开局规则）：
    默认 only_prefer=True 时只保留 ``prefer`` 和出生牌（阴阳等非页牌），不保留其余 5 个先天，
    以免给只测单张后天牌的用例平白增加 5 张占页先天与 AI 候选。
    """
    player = engine.state.player
    if player is None:
        return {"success": False, "error": "没有玩家"}
    resolve_opening_relic(engine)
    if engine.state.resonance_core <= 0:
        engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    if prefer and prefer not in player.dao_wen:
        player.dao_wen[prefer] = DaoWenInstance(DaoWen(
            name=prefer, formula=f"{prefer}X", cost_type="消耗", cost_formula="X", effect_formula=""))
    if only_prefer and prefer:
        from engine.gamedata import non_page_daowen
        keep = {prefer} | set(non_page_daowen())
        for name in list(player.dao_wen):
            if name not in keep:
                del player.dao_wen[name]
    return {"success": True, "daowen": list(player.dao_wen)}


def begin_battle(engine, relic_choices=None):
    """提交可选战始遗物后进入战斗。未列出的可选遗物默认 use=False。"""
    engine.state.energy = 0
    active = {relic.name for relic in engine.state.relics}
    choices = dict(relic_choices or {})
    for name in OPTIONAL_BATTLE_START:
        if name in active and name not in choices:
            choices[name] = {"use": False}
    return engine.execute_action("battle_start", {"relic_choices": choices})


def begin_round(engine, relic_choices=None, *, priority="player_side", action_executor=None):
    """提交可选回始遗物；通用测试夹具固定玩家侧先手。

    需验证真实属性先手/随机平局的用例显式传 ``priority=None``；需要敌方先手的
    阶段测试传 ``priority="opponent_side"``。``action_executor`` 可由 Webapp 等
    边界测试传入适配器，同时保留其公开提交入口。这样普通机制测试不依赖随机属性分配，
    也不需要逐个测试手改 ``turn_side``。
    """
    if priority not in (None, "player_side", "opponent_side"):
        raise ValueError("priority须为None/player_side/opponent_side")
    active = {relic.name for relic in engine.state.relics}
    choices = dict(relic_choices or {})
    for name in OPTIONAL_ROUND_START:
        if name in active and name not in choices:
            choices[name] = {"use": False}
    executor = action_executor or engine.execute_action
    result = executor("round_start", {"relic_choices": choices})
    if result.get("success") and priority == "player_side":
        hand_priority_to_player(engine)
    elif result.get("success") and priority == "opponent_side":
        hand_priority_to_enemy(engine)
    return result


def strip_monster_relics(engine) -> None:
    """清掉场上怪物自带的随机遗物。

    2026-10-25 起 X 阶怪物出厂自带 X 种随机遗物（活血衣、回锋刀等会改变
    伤害/回血数值）。凡断言精确数值的用例先调用本函数隔离掉这层，避免
    随机遗物把断言改写成另一套机制。
    """
    for foe in getattr(engine.state, "enemies", []) or []:
        foe.relics.clear()


def grant_extra_actions(entity, extra: int) -> None:
    """给实体临时增加出手预算（等价于【蓄锐】攒下的出手）。

    2026-10-25 起法术阶数＝重数：带触发时机的 2 步法术就是 3 阶、要 3 次出手，
    而全体基础出手只有 1 次。凡测试要连续定义/施展高阶法术，用本函数把预算补足，
    不要去改 `Entity.action_count`——它是只读 property，由基础值与状态层共同决定。
    """
    from engine.models import StatusEffect

    if extra <= 0:
        return
    entity.add_status(StatusEffect(name="蓄锐·增", value=int(extra), remaining_rounds=1,
                                   source="测试夹具"))


def opponent_passes(engine) -> dict:
    """让当前获得出手权的敌方以【跳过】结束其本回合，把出手权交回轮回者。

    「交替出手」下，连续两次主动行动之间必须经过敌方的行动或【跳过】。
    本夹具只执行规则内的【跳过】：不消耗敌方出手，也不改动其状态与资源；
    它不是绕过优先权的旁路，也不改变世界回合数。
    """
    if engine.state.turn_side != "opponent_side":
        return {"success": True, "skipped": False, "note": "当前本就不在敌方出手权"}
    refs = engine.combat._combat_entity_refs()
    ref = next((ref for ref, entity in refs.items()
                if entity.is_alive and engine.state.on_enemy_side(entity)), None)
    if ref is None:
        return engine.execute_action("prepare_monster_phase", {})
    return engine.execute_action("rest", {"actor_ref": ref})


def hand_priority_to_player(engine) -> dict:
    """把本回合优先权直接标记给轮回者（夹具的状态声明，不改任何资源）。

    先手已是通用规则（规则正文·战斗行动：[法限]→[血限]→当前生命，
    大者先手）。只验玩家侧机制的夹具用本函数把状态声明成「轮到轮回者」，
    与 `hand_priority_to_enemy` 完全对称——它不执行行动、不改资源，也不触发
    「对方跳过」类遗物。
    """
    # G1 单人排队：把我方整体排到队首（轮回者最前），否则下一次行动会按队列改回敌方。
    player_side = [e.runtime_id for e in engine.state.get_all_player_side()]
    order = engine.state.turn_order
    new_order = player_side + [i for i in order if i not in player_side]
    changed = engine.state.turn_side != "player_side" or new_order != order
    engine.state.turn_order = new_order
    engine.state.turn_side = "player_side"
    engine.combat._ended_turn_sides.difference_update({"player_side", "opponent_side"})
    engine.combat._ended_actors.difference_update(
        entity.runtime_id for entity in
        engine.state.get_all_enemy_side() + engine.state.get_all_player_side())
    return {"success": True, "changed": changed}


def hand_priority_to_enemy(engine) -> dict:
    """把「本回合优先权」直接标记给敌方，使 `prepare_monster_phase` 可用。

    「交替出手」下 `prepare_monster_phase` 只在敌方持有优先权时可用。夹具若只关心
    怪物阶段本身，就用本函数把状态声明成「轮回者这一手已经交出去了」——它不执行
    任何行动，也不改任何资源，因此不会像真实【跳过】那样触发【沉重枷锁】之类
    「对方跳过时」的遗物，把被测数值改写成另一套机制。

    这是夹具的状态声明，不是绕过闸门：生产代码里的优先权检查一行未改，
    真正越过优先权的提交仍会被拒（见 `tests/test_priority_gate.py`）。
    """
    changed = engine.state.turn_side != "opponent_side"
    engine.state.turn_side = "opponent_side"
    # 与真实【跳过】一致：轮回者这一侧本回合不再有出手（否则怪物行动后子阶段会
    # 停在 player_actions 等一个夹具里根本不存在的玩家行动）。先手改为通用规则后，
    # 回始的优先权本来就可能已在敌方，此时同样要声明玩家侧已交出——否则本函数的
    # 承诺会随「谁先手」时有时无。
    engine.combat._ended_turn_sides.add("player_side")
    engine.combat._ended_actors.update(
        entity.runtime_id for entity in engine.state.get_all_player_side())
    return {"success": True, "changed": changed}


def give_turn(engine, entity) -> None:
    """夹具状态声明：把指定角色排到单人队首（要求 G1）。"""
    order = [i for i in engine.state.turn_order if i != entity.runtime_id]
    engine.state.turn_order = [entity.runtime_id] + order
    side = "player_side" if engine.state.on_player_side(entity) else "opponent_side"
    engine.state.turn_side = side
    engine.combat._ended_turn_sides.discard(side)
    engine.combat._ended_actors.discard(entity.runtime_id)


def player_passes(engine) -> dict:
    """让轮回者以规则内的【跳过】交出出手权（会触发「对方跳过」类遗物）。"""
    if engine.state.turn_side == "opponent_side":
        return {"success": True, "skipped": False, "note": "优先权已在敌方"}
    result = engine.execute_action("skip", {})
    assert result.get("success"), result
    return result


def advance_to_player_turn(engine) -> dict:
    """把战斗推进到「轮回者可以再次主动行动」的位置（跨过敌方一手）。

    「交替出手」下同一侧不能连续主动行动：一次玩家行动之后出手权归敌方，
    玩家要把下一次行动落到规则允许的位置，必须经过敌方的行动/【跳过】，
    若双方本回合余手都已用尽还要走一次回终。本夹具只做这三步规则内动作
    （【休整】→ 回终 → 回始），不直接改写 `turn_side`，也不是优先权旁路。
    """
    from engine.enums import CombatSubphase

    steps = []
    # 先手按三项属性判定（通用规则），新的一回合也可能仍由怪物先手，因此这里
    # 必须循环：敌方【跳过】→ 必要时回终/回始 → 再看优先权落到哪一侧。
    for _ in range(4):
        subphase = engine.state.combat_subphase
        if subphase == CombatSubphase.AWAIT_ROUND_END.value:
            steps.append(("round_end", engine.execute_action("round_end", {})))
            subphase = engine.state.combat_subphase
        if subphase == CombatSubphase.AWAIT_ROUND_START.value:
            # 此 helper 依规则推进；不同于普通机制测试用的 begin_round 默认玩家先手。
            steps.append(("round_start", begin_round(engine, priority=None)))
            subphase = engine.state.combat_subphase
        if (subphase == CombatSubphase.PLAYER_ACTIONS.value
                and engine.state.turn_side == "opponent_side"):
            steps.append(("enemy_pass", opponent_passes(engine)))
        failed = [(name, res) for name, res in steps if not res.get("success")]
        if failed:
            return {"success": False, "steps": steps, "failed": failed}
        # 优先权归到玩家侧仍不够：刚经过敌方跳过时双方可能都已耗尽，
        # 必须继续回终/回始，直到下一次玩家确实处于可行动子阶段。
        if (engine.state.combat_subphase == CombatSubphase.PLAYER_ACTIONS.value
                and engine.state.turn_side == "player_side"
                and engine._turn_side_can_act("player_side")):
            break
    ready = (engine.state.combat_subphase == CombatSubphase.PLAYER_ACTIONS.value
             and engine.state.turn_side == "player_side"
             and engine._turn_side_can_act("player_side"))
    return {"success": ready, "steps": steps, "turn_side": engine.state.turn_side,
            **({} if ready else {"error": "未能推进到轮回者可行动阶段"})}


def end_enemy_turn(engine) -> None:
    """夹具状态声明：敌方本回合已跳过，出手权在我方（G1 单人排队）。"""
    hand_priority_to_player(engine)
    engine.combat._ended_turn_sides.add("opponent_side")
    engine.combat._ended_actors.update(
        entity.runtime_id for entity in engine.state.get_all_enemy_side())
    return {"success": True}
