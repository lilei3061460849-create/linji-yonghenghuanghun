"""测试专用：为两阶段怪物 API 构造单个合法道纹行动。"""
from __future__ import annotations


def _requested_name(actor, daowen_choices):
    return daowen_choices.get(actor["actor_ref"], daowen_choices.get(actor["monster"], "__first__"))


def _pick_option(actor, requested):
    """按测试指定的道纹取选项；默认优先选合法的【阴阳】，否则取首项。"""
    options = actor.get("daowen_options") or []
    if requested == "__first__":
        return next((option for option in options
                     if option.get("resolves_as", option["name"]) == "阴阳"),
                    options[0] if options else None)
    if requested is None:
        return None
    return next(option for option in options if option["name"] == requested)


def _finish_extra_choices(option, dao):
    """仅为测试夹具补齐流动/遗忘所需的显式选择，不结算也不代替规则。"""
    resolved = option.get("resolves_as", option["name"])
    if resolved not in {"流动", "遗忘"}:
        return
    schema = option.get("extra_choice_schema", {})
    status_options = schema.get("status_indices", {}).get("options", {})
    count = int(option.get("x", 1) or 1)
    dao["status_indices"] = {
        ref: [entry["index"] for entry in entries[:count]]
        for ref, entries in status_options.items()
    }
    if resolved == "流动":
        destinations = schema.get("flow_target_ref", {}).get("options", {}).get(
            dao.get("target_ref"), [])
        if not destinations:
            raise ValueError("流动 prepare 没有可用接收目标")
        dao["flow_target_ref"] = destinations[0]


def resolve_monster_phase(combat, daowen_choices=None, *, target_refs=None):
    """调用 prepare/resolve，按 prepare schema 提交道纹与其目标。

    daowen_choices 接受 {actor_ref 或怪物名: 道纹名}；未提供时选【阴阳】
    （若合法），否则取第一个合法选项。`target_refs` 可显式指定单目标。
    """
    from engine.monster_phase_submit import daowen_submission

    daowen_choices = daowen_choices or {}
    target_refs = target_refs or {}
    prepared = combat.prepare_monster_phase()
    choices = []
    for actor in prepared["actors"]:
        actor_ref = actor["actor_ref"]
        option = _pick_option(actor, _requested_name(actor, daowen_choices))
        dao = None
        if option is not None:
            target_ref = target_refs.get(actor_ref, target_refs.get(actor["monster"]))
            dao = daowen_submission(option, target_ref=target_ref)
            _finish_extra_choices(option, dao)
        choices.append({"actor_ref": actor_ref, "daowen": dao})
    return combat.resolve_monster_phase(choices, prepared=prepared)
