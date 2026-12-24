"""自定义资源行动：声明 / 激活 / 清单（`engine/custom_resources.py` 的 action 层）。

2026-11-03 从 `engine/api.py` 原样搬出（只搬位置，不改逻辑），作为
`GameEngine` 的 mixin 挂回，并用 `@ACTION_REGISTRY.action(...)` 声明归属。
"""
from __future__ import annotations

from ..action_registry import ACTION_REGISTRY
from .. import custom_resources
from ..events import TWISTED_TOOL_LIBRARY
from ..consumables import WING_BLOOD, WING_EMBER
from ..daowen import DaoWenEngine
from ..models import DaoWen, DaoWenInstance, Entity, Relic


class ResourceHandlersMixin:
    """自定义资源行动处理器。宿主类：`GameEngine`。"""

    def _builtin_resource_names(self) -> set[str]:
        """内建资源名全集：自定义资源不得与其重名（命名唯一性）。"""
        DaoWenEngine.register_all()
        names = set(DaoWenEngine._registry) | {n for n, _ in self.RELIC_DEFS}
        names |= set(TWISTED_TOOL_LIBRARY)
        for items in self.TERMINAL_ARTIFACTS.values():
            names |= {n for n, _ in items}
        names |= set(self.DRAFT_ARTIFACTS)
        names |= set(self.DRAGON_TRAITS) | set(self.DRAGON_CONSUMABLE_TRAITS)
        names |= {WING_BLOOD, WING_EMBER}
        names |= {name for _, (name, _) in self.FIRST_EMBRACE_OPTIONS.items()}
        return names

    def _resolve_custom_resource_recipient(self, ref: str = ""):
        """解析自定义资源接收者；默认玩家，也允许显式指定当前场上的实体。"""
        player = self.state.player
        if not ref or (player is not None and ref in {"player", player.name, player.runtime_id}):
            return player
        combat_refs = self.combat._combat_entity_refs()
        if ref in combat_refs:
            return combat_refs[ref]
        entities = []
        for group in (self.state.get_all_player_side(), self.state.get_all_enemy_side()):
            entities.extend(group)
        unique = {entity.runtime_id: entity for entity in entities if entity is not None}
        if ref in unique:
            return unique[ref]
        matches = [entity for entity in unique.values() if entity.name == ref]
        return matches[0] if len(matches) == 1 else None

    @ACTION_REGISTRY.action("define_resource", group="resources",
                            allowed_phases=("pre_battle", "in_combat"))
    def _action_define_resource(self, params: dict) -> dict:
        """声明一条自定义资源（就地注册，可选就地授予）。

        这是「当场设计」的唯一入口：声明即用，不需要改代码。
        params.spec 或 params.specs 为声明对象；grant=False 时只注册不发放。
        """
        specs = params.get("specs", params.get("spec"))
        if specs is None:
            return {"success": False, "error": "缺少 spec 或 specs"}
        payload = specs if isinstance(specs, list) else [specs]
        recipient = self._resolve_custom_resource_recipient(
            str(params.get("recipient_ref") or "")) if params.get("grant", True) else None
        if params.get("grant", True) and recipient is None:
            return {"success": False,
                    "error": "自定义资源接收者不存在或名称不唯一；请提交 recipient_ref/runtime_id"}
        # 先校验整批声明，再开始注册/授予。不能让后续非法项把前面的
        # 成功项留在注册表或实体持有栏里，造成“动作失败但状态已改变”。
        validated: list[dict] = []
        seen_names: set[str] = set()
        existing_names = self._builtin_resource_names()
        existing_names.update(r.name for r in custom_resources.all_resources())
        for spec in payload:
            try:
                normalized = custom_resources.validate_spec(spec)
                name = normalized["name"]
                if name in existing_names or name in seen_names:
                    return {"success": False,
                            "error": f"【{name}】与现有资源或本批声明重名：命名在全宇宙内唯一"}
                seen_names.add(name)
                validated.append(normalized)
            except custom_resources.CustomResourceError as exc:
                return {"success": False, "error": f"声明被拒绝：{exc}"}

        created: list[str] = []
        for spec in validated:
            resource = custom_resources.register(spec)
            if params.get("grant", True):
                self._grant_custom_resource(resource, recipient=recipient)
            created.append(f"{resource.category}【{resource.name}】")
        return {"success": True, "action": "声明自定义资源",
                "result": {"created": created,
                           "resources": [r.name for r in custom_resources.all_resources()]}}

    def _grant_custom_resource(self, resource, recipient=None) -> dict:
        """把自定义资源授予指定实体；默认玩家，怪物等实体使用自身持有栏。"""
        spec, category, name = resource.spec, resource.category, resource.name
        recipient = recipient or self.state.player
        if recipient is None:
            return {"granted": False, "reason": "没有合法接收者"}
        if category == "道纹":
            if name in recipient.dao_wen:
                return {"granted": False, "reason": "已持有"}
            recipient.dao_wen[name] = DaoWenInstance(DaoWen(
                name=name, formula=f"{name}X",
                cost_type=spec["cost"]["type"],
                cost_formula=str(spec["cost"].get("amount", "X")),
                effect_formula=spec.get("summary", "")))
            return {"granted": True, "slot": "dao_wen", "recipient": recipient.name}
        if any(item.name == name for item in self.state.held_relics(recipient)):
            return {"granted": False, "reason": "已持有"}
        # C6：受让方持有【痴迷】遗物期间遗物栏锁定，拦截一切获取。
        if self.state.relic_acquisition_locked(recipient):
            return {"granted": False, "reason": "【痴迷】锁定遗物栏"}
        uses = spec.get("uses")
        item = Relic(name=name, effect=spec.get("summary", ""), tags=["自定义"],
                     current_uses=uses, max_uses=uses, kind="custom")
        self.state._relic_pool_for(recipient).append(item)
        self.state.note_relic_gained(item, holder=recipient)
        return {"granted": True, "slot": "relics", "recipient": recipient.name}

    def _restore_custom_relics(self):
        """旧档按名字保存的法器、旧耐久栏中的声明，恢复成同一持有对象。"""
        state = self.state
        for owner in state.get_all_player_side() + state.get_all_enemy_side():
            if owner is None:
                continue
            pool = state._relic_pool_for(owner)
            legacy = state.consumables if owner is state.player else owner.consumables
            for item in list(legacy):
                if custom_resources.get_relic(item.name):
                    legacy.remove(item)
                    if not any(r.name == item.name for r in pool):
                        pool.append(item)
            names = [owner.artifacts]
            if owner is state.player:
                names.append(state.artifacts_owned)
            elif pool is state.opponent_relics:
                names.append(state.opponent_artifacts_owned)
            for entries in names:
                for name in list(entries):
                    resource = custom_resources.get_relic(name)
                    if resource:
                        self._grant_custom_resource(resource, owner)
                        entries.remove(name)

    @ACTION_REGISTRY.action("activate_resource", group="resources",
                          allowed_phases=("pre_battle", "in_combat"))
    def _action_activate_resource(self, params: dict) -> dict:
        """旧激活入口只负责解析原持有者写法；实际使用统一走 use_relic。"""
        name = params.get("name", "")
        if not custom_resources.get_relic(name):
            return {"success": False, "error": f"没有自定义遗物【{name}】"}
        ref = params.get("owner_ref") or params.get("recipient_ref") or params.get("actor_ref") or ""
        owner = self._resolve_custom_resource_recipient(str(ref))
        if owner is None:
            return {"success": False, "error": "遗物持有者不存在或名称不唯一"}
        return self._use_held_relic(params, owner)

    @ACTION_REGISTRY.action("list_resources", group="resources",
                          allowed_phases=("pre_battle", "in_combat"))
    def _action_list_resources(self, params: dict) -> dict:
        """列出已注册的自定义资源及其声明摘要。"""
        return {"success": True, "action": "自定义资源清单",
                "result": {"resources": [
                    {"name": r.name, "category": r.category,
                     "trigger": r.spec.get("trigger"),
                     "effects": [e["verb"] for e in r.spec["effects"]]}
                    for r in custom_resources.all_resources()]}}

