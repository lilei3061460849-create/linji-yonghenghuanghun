"""把 prepare_monster_phase 的道纹选项转成合法提交对象。

本模块只负责客户端侧的提交参数拼装，不参与战斗结算。怪物阶段每次行动
只能提交一个合法道纹；独立普攻字段不属于现行提交契约。

生产侧等价助手是 ``engine/ai_rules.py``；本模块供网页、测试和模拟器复用。
"""
from __future__ import annotations

from typing import Any, Optional


def _decline_trigger_choices(option: dict) -> dict:
    return {
        holder_ref: {spell["spell_name"]: {"use": False} for spell in spells}
        for holder_ref, spells in (option.get("trigger_spell_options") or {}).items()
    }


def choose_daowen_extras(option: dict, out: dict) -> None:
    """自动行动者按 prepare 快照填入道纹要求的显式附加选择。"""
    schema = option.get("extra_choice_schema", {})
    target_ref = out.get("target_ref")
    if "identity" in schema:
        out["identity"] = "造物"
    if "relic_names" in schema:
        names = schema["relic_names"]["options"].get(target_ref, [])
        x = min(int(out.get("x") or option.get("x") or 1), len(names))
        if option.get("x_free"):
            out["x"] = x
        out["relic_names"] = names[:x]
    if "item_name" in schema:
        items = schema["item_name"]["options"].get(target_ref, [])
        if items:
            out["item_name"] = items[0]
    if "freeze_daowen" in schema:
        # 冰冻须显式选择 min(X,目标道纹种数) 种（prepare_bingdong 校验）；
        # 怪物不再有「冷却代价类 X≤1」特例（用户裁定2026-12-25），故与 relic_names
        # 同口径按实际 X 截取并在 x_free 时回写提交 X，不能写死 [:1]。
        names = schema["freeze_daowen"]["options"].get(target_ref, [])
        x = min(int(out.get("x") or option.get("x") or 1), len(names))
        if option.get("x_free"):
            out["x"] = x
        out["freeze_daowen"] = names[:x]
    forget_count = max(0, int(option.get("forget_daowen", 0) or 0))
    if forget_count:
        out["forget_daowen"] = list(option.get("forget_daowen_options", []))[:forget_count]


def daowen_submission(option: dict, *, target_ref: Optional[str] = None,
                      trigger_decisions: Optional[dict] = None) -> dict:
    """把 prepare 列出的一个道纹选项转成合法提交。"""
    out: dict[str, Any] = {
        "name": option["name"],
        "trigger_spell_choices": _decline_trigger_choices(option),
    }
    for holder_ref, spells in (trigger_decisions or {}).items():
        if holder_ref not in out["trigger_spell_choices"]:
            continue
        for spell_name, decision in spells.items():
            if spell_name in out["trigger_spell_choices"][holder_ref]:
                out["trigger_spell_choices"][holder_ref][spell_name] = decision
    if option.get("requires_target"):
        if target_ref is None:
            target_ref = option["target_options"][0]["ref"]
        out["target_ref"] = target_ref
    choose_daowen_extras(option, out)
    if option.get("target_submission") == "per_target":
        from .ai_rules import pick_wave_targets
        out["targets"] = pick_wave_targets(option)
    return out


def daowen_choice_from(actor: dict, *, first: bool = True,
                       target_ref: Optional[str] = None,
                       trigger_decisions: Optional[dict] = None) -> Optional[dict]:
    """从 prepare 的 actor 条目取一个合法道纹；没有候选时返回 None。"""
    options = actor.get("daowen_options") or []
    if not options:
        return None
    option = options[0] if first else options[-1]
    return daowen_submission(option, target_ref=target_ref,
                             trigger_decisions=trigger_decisions)


def single_actor_choices(actor: dict, *, trigger_decisions: Optional[dict] = None) -> list[dict]:
    """构造单个 actor 的道纹提交，供测试夹具／探针使用。"""
    option = (actor.get("daowen_options") or [None])[0]
    dao = (daowen_submission(option, trigger_decisions=trigger_decisions or {})
           if option else None)
    return [{"actor_ref": actor["actor_ref"], "daowen": dao}]


def monster_phase_choices(actors: list[dict], *,
                          daowen_overrides: Optional[dict] = None,
                          trigger_decisions: Optional[dict] = None) -> list[dict]:
    """为每个 actor 构造单个道纹行动；无合法道纹时不合成其他行动。"""
    out = []
    for actor in actors:
        ref = actor["actor_ref"]
        override = (daowen_overrides or {}).get(ref)
        option = override if isinstance(override, dict) else None
        if option is None and actor.get("daowen_options"):
            option = actor["daowen_options"][0]
        dao = (daowen_submission(
            option, trigger_decisions=(trigger_decisions or {}).get(ref))
            if option else None)
        out.append({"actor_ref": ref, "daowen": dao})
    return out
