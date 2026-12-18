"""统一效果来源上下文（兼容层）。

本模块只提供轻量描述对象，不接管现有战斗结算。
核心目标：让已迁移的监听器不再仅凭字段变化/phase 猜来源。

迁移策略：核心入口继续接受 ctx=None；已迁移调用点显式传 EffectContext/dict。
上下文只保存 parent_event_id，不嵌套完整 parent，避免事件链无限膨胀。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import count
from typing import Any, Mapping, Optional


_event_counter = count(1)

# ctx 是战斗因果来源的固定契约，不是任意扩展字典。新增字段必须先修改这里，
# 并同步更新 to_dict/normalize_context；调用方不能靠新增临时键绕过归一层。
EFFECT_CONTEXT_FIELDS = (
    "timing", "source", "source_type", "actor", "target", "owner",
    "mechanic", "subtype", "amount", "tags", "event_id", "parent_event_id",
)
_EFFECT_CONTEXT_FIELD_SET = frozenset(EFFECT_CONTEXT_FIELDS)


@dataclass(frozen=True)
class EffectContext:
    timing: str = ""
    source: str = ""
    source_type: str = ""
    actor: Any = None
    target: Any = None
    owner: Any = None
    mechanic: str = ""
    subtype: Optional[str] = None
    amount: Optional[int] = None
    tags: frozenset[str] = field(default_factory=frozenset)
    event_id: str = ""
    parent_event_id: Optional[str] = None

    def to_dict(self) -> dict:
        """返回可序列化的浅层字典；实体只保留名字，避免日志/快照递归。"""
        def _entity_ref(entity: Any) -> Any:
            if entity is None:
                return None
            return getattr(entity, "name", str(entity))

        return {
            "timing": self.timing,
            "source": self.source,
            "source_type": self.source_type,
            "actor": _entity_ref(self.actor),
            "target": _entity_ref(self.target),
            "owner": _entity_ref(self.owner),
            "mechanic": self.mechanic,
            "subtype": self.subtype,
            "amount": self.amount,
            "tags": sorted(self.tags),
            "event_id": self.event_id,
            "parent_event_id": self.parent_event_id,
        }


def next_event_id(prefix: str = "evt") -> str:
    return f"{prefix}-{next(_event_counter)}"


def make_context(
    *,
    timing: str = "",
    source: str = "",
    source_type: str = "",
    actor: Any = None,
    target: Any = None,
    owner: Any = None,
    mechanic: str = "",
    subtype: Optional[str] = None,
    amount: Optional[int] = None,
    tags: Optional[set[str] | frozenset[str] | list[str] | tuple[str, ...]] = None,
    event_id: Optional[str] = None,
    parent_event_id: Optional[str] = None,
) -> EffectContext:
    return EffectContext(
        timing=timing,
        source=source,
        source_type=source_type,
        actor=actor,
        target=target,
        owner=owner,
        mechanic=mechanic,
        subtype=subtype,
        amount=amount,
        tags=frozenset(tags or ()),
        event_id=event_id or next_event_id(),
        parent_event_id=parent_event_id,
    )


def context_only(ctx: EffectContext | Mapping[str, Any] | None) -> EffectContext | dict | None:
    """从事件账本/死亡详情字典取出固定 ctx 字段，保留原事件详情不动。

    `_hp_loss_events` 和 `_death_ctx` 还携带 reaction/heal 等详情键；它们不是
    EffectContext 的扩展字段。需要继续当作父上下文时，必须先投影，不能靠未知键
    静默丢弃来混用两类数据。
    """
    if ctx is None or isinstance(ctx, EffectContext):
        return ctx
    if isinstance(ctx, Mapping):
        return {key: ctx[key] for key in EFFECT_CONTEXT_FIELDS if key in ctx}
    return ctx


def normalize_context(ctx: EffectContext | Mapping[str, Any] | None) -> Optional[EffectContext]:
    """把 dict / EffectContext / None 归一到固定字段契约。

    旧字典不得携带任意临时字段后静默丢失：未知键是调用方的契约错误，应直接
    指出字段名，而不是让来源矩阵在不同入口静默变形。
    """
    if ctx is None:
        return None
    if isinstance(ctx, EffectContext):
        return ctx
    if isinstance(ctx, Mapping):
        unknown = set(ctx) - _EFFECT_CONTEXT_FIELD_SET
        if unknown:
            raise ValueError(f"ctx 含有未登记字段: {sorted(unknown)!r}")
        tags = ctx.get("tags") or ()
        if isinstance(tags, str):
            tags = (tags,)
        return make_context(
            timing=str(ctx.get("timing") or ""),
            source=str(ctx.get("source") or ""),
            source_type=str(ctx.get("source_type") or ""),
            actor=ctx.get("actor"),
            target=ctx.get("target"),
            owner=ctx.get("owner"),
            mechanic=str(ctx.get("mechanic") or ""),
            subtype=ctx.get("subtype"),
            amount=ctx.get("amount"),
            tags=set(tags),
            event_id=ctx.get("event_id") or None,
            parent_event_id=ctx.get("parent_event_id"),
        )
    raise TypeError(f"ctx must be EffectContext, mapping, or None; got {type(ctx)!r}")

