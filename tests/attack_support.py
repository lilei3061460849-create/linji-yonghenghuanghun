"""测试专用：为两阶段攻击接口构造完整显式提交。"""
from __future__ import annotations

# ---------------------------------------------------------------- 裁定 B（2026-12-02）
# 攻击＝【太极X】：必须持有后天道纹【太极】（武学／武术修习，获取途径待用户裁定），
# 每次攻击占 2X 次出手（X=1 → 2 出手），没有"普攻"。所有角色基础出手只有 1 次，所以
# 出厂状态的角色（玩家与怪物都一样）攻击不了——要靠【疯狂】/【癫狂之脑】/【蓄锐·增】
# 把本回合预算抬到 ≥2。下面的夹具把这两个前提补齐；测试"门禁本身"的用例传 arm=False。
ATTACK_ACTION_COST = 2

# 非玩家角色（怪物／朋友／员工／造物／造生妖怪）出厂持有：先天 4 种 ＋ 过渡口径的【太极】
# （玩家不自带【太极】，获取途径待用户裁定）。断言"出厂持有集合"的用例统一引用这里。
from engine.gamedata import INNATE_DAOWEN, MONSTER_DEFAULT_MARTIAL  # noqa: E402
NONPLAYER_DEFAULT_DAOWEN = [*INNATE_DAOWEN, *MONSTER_DEFAULT_MARTIAL]
NONPLAYER_DEFAULT_DAOWEN_SET = set(NONPLAYER_DEFAULT_DAOWEN)


def grant_taiji(entity, *, x_free=True):
    """给任意角色补上【太极】——玩家不自带（获取途径待裁定），怪物出厂已带。"""
    from engine.models import DaoWen, DaoWenInstance
    if "太极" not in entity.dao_wen:
        entity.dao_wen["太极"] = DaoWenInstance(
            DaoWen(name="太极", formula="太极X", cost_type="", cost_formula="", effect_formula=""),
            x_free=x_free)
    return entity


def grant_attack_budget(entity, attacks=1):
    """把本回合剩余出手抬到至少 2×attacks（用【疯狂】状态，与正式规则的修正口径一致）。"""
    from engine.models import StatusEffect
    need = ATTACK_ACTION_COST * attacks + entity.actions_used_this_round - entity.action_count
    if need > 0:
        entity.add_status(StatusEffect(name="疯狂", remaining_rounds=-1, value=need, source="测试夹具"))
    return entity


def arm_attacker(entity, *, attacks=1):
    """测试夹具：既能攻击（持有【太极】）又付得起（剩余出手 ≥ 2×attacks）。"""
    grant_taiji(entity)
    grant_attack_budget(entity, attacks)
    return entity


def arm_monster(entity, *, attacks=1):
    """测试夹具：怪物出厂已带【太极】（过渡口径；测试里若 dao_wen.clear() 过则补回），
    并把剩余出手抬到 2×attacks。

    旧测试都假设"怪物每回合能普攻一次"；裁定 B 下这等价于剩余预算 2（【疯狂】+1）。
    """
    grant_taiji(entity)
    grant_attack_budget(entity, attacks)
    return entity


def _arm_snapshot(entity, attacks=1):
    """夹具化并返回回滚快照（状态表深拷贝 + 原本是否持有【太极】）。"""
    import copy
    from engine.models import StatusEffect  # noqa: F401  确保状态对象可深拷贝
    snapshot = (copy.deepcopy(list(entity.status_effects)), "太极" in entity.dao_wen)
    arm_attacker(entity, attacks=attacks)
    return snapshot


def _arm_rollback(entity, snapshot):
    """prepare 失败时撤销夹具副作用：状态表还原、原本没有的【太极】摘掉。"""
    statuses, had_taiji = snapshot
    entity.status_effects[:] = statuses
    if not had_taiji:
        entity.dao_wen.pop("太极", None)


def arm_all_sides(engine, *, attacks=1):
    """夹具：场上所有参战者（玩家侧与敌方）都能攻击 attacks 次（裁定 B：【太极】＋出手 2×attacks）。"""
    for entity in engine.combat._combat_entity_refs().values():
        arm_attacker(entity, attacks=attacks)
    return engine


def ensure_innate(entity):
    """把先天道纹补齐（finish_initial_daowen 的 only_prefer 旁路会把它们一并剥掉，补回）。"""
    from engine.models import DaoWen, DaoWenInstance
    from engine.gamedata import BIRTH_DAOWEN
    for name in BIRTH_DAOWEN:
        if name not in entity.dao_wen:
            entity.dao_wen[name] = DaoWenInstance(
                DaoWen(name=name, formula=f"{name}X", cost_type="", cost_formula="",
                       effect_formula=""),
                x_free=True)
    return entity


def resolve_attack(engine, attacker_name=None, target_selections=None, *, dodge=False,
                   parry=False, blood_shadow=False, damages=None, arm=True, attacks=1):
    """测试夹具：直接伤害＝【阴阳】（2026-12-09 裁定：攻击流程与太极已删除）。

    X＝击数（damages 的长度，缺省 1）；每击伤害＝damages[i]（缺省 X）；总和须 ≤X²。
    支付 X 点法力。arm=True 时先把施法者法力补到够付 X。
    dodge／parry／blood_shadow 已无对应的独立防御入口，传入即报错，相关用例须改写。
    返回 use_daowen 的结果。
    """
    if dodge or parry or blood_shadow:
        raise ValueError("闪避／招架／血影已不是攻击的逐击选项，请改用庇护／招架道纹")
    if engine.state.in_final_duel and engine.state.combat_subphase == "await_round_start":
        started = engine.execute_action("round_start", {"relic_choices": {}})
        if not started.get("success"):
            return started
    refs = engine.combat._combat_entity_refs()
    if attacker_name is None:
        actor_ref = "player:0"
    else:
        matches = [ref for ref, entity in refs.items() if entity.name == attacker_name]
        if len(matches) != 1:
            return {"success": False, "error": f"找不到施法者{attacker_name}"}
        actor_ref = matches[0]
    actor = refs[actor_ref]
    hit_damages = list(damages) if damages is not None else [1]
    x = len(hit_damages)
    if arm:
        from engine.models import StatusEffect  # noqa: F401
        if actor.current_mana < x:
            actor.current_mana = x
    # 只按阵营判敌对（are_hostile）：同型对决（轮回者 vs 轮回者，如死斗）同样是
    # 合法目标——旧的 entity_type 过滤会把死斗对手滤成「没有可选的敌对目标」。
    alive = [ref for ref, ent in refs.items()
             if ent.is_alive and engine.state.are_hostile(actor, ent)]
    if not alive:
        return {"success": False, "error": "没有可选的敌对目标"}
    selected = (target_selections or [0])[0]
    target_ref = alive[min(selected, len(alive) - 1)]
    return engine.execute_action("use_daowen", {
        "actor_ref": actor_ref, "daowen_name": "阴阳", "x": x,
        "target_ref": target_ref, "hit_damages": hit_damages,
        "dodge": False, "blood_shadow": False, "trigger_spell_choices": {}})
