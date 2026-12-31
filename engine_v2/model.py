"""可改的格子：角色只是一堆能被基本动作改写的字段，没有“主角”。

这一层只提供：
- `Cell`：一个可改的数值／字符串格子。只有在基本动作的写作用域里才能写。
- `Character`：uid、名字、种族、阵营、面板格子、状态、持有能力、持有遗物。
- `GuardedList`：状态／能力／遗物列表，同样只能在写作用域里改。

任何绕开基本动作的直接赋值都会抛 `OutsideBasicAction`。
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterator

if TYPE_CHECKING:
    from engine_v2.numeric import ValueLink


class OutsideBasicAction(RuntimeError):
    """有人想绕开基本动作直接改格子。"""


_WRITER_STACK: list[Any] = []


@contextlib.contextmanager
def write_scope(token: Any) -> Iterator[None]:
    """基本动作专用：进入写作用域。"""
    _WRITER_STACK.append(token)
    try:
        yield
    finally:
        _WRITER_STACK.pop()


def current_token() -> Any:
    return _WRITER_STACK[-1] if _WRITER_STACK else None


def require_scope() -> None:
    if current_token() is None:
        raise OutsideBasicAction("格子只能经基本动作改写；当前没有写作用域。")


class Cell:
    """一个格子。所有改动记改前的值。"""

    __slots__ = ("name", "_value")

    def __init__(self, name: str, value: Any) -> None:
        self.name = name
        self._value = value

    def get(self) -> Any:
        return self._value

    def set(self, value: Any) -> None:
        require_scope()
        self._value = value

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"Cell({self.name}={self._value!r})"


class GuardedList(list):
    """受守卫的列表：增删改都要在写作用域里。"""

    def __init__(self, label: str, items: Any = ()) -> None:
        super().__init__(items)
        self.label = label

    def append(self, item: Any) -> None:  # noqa: D102
        require_scope()
        super().append(item)

    def extend(self, items: Any) -> None:  # noqa: D102
        require_scope()
        super().extend(items)

    def insert(self, index: int, item: Any) -> None:  # noqa: D102
        require_scope()
        super().insert(index, item)

    def remove(self, item: Any) -> None:  # noqa: D102
        require_scope()
        super().remove(item)

    def pop(self, index: int = -1) -> Any:  # noqa: D102
        require_scope()
        return super().pop(index)

    def clear(self) -> None:  # noqa: D102
        require_scope()
        super().clear()


@dataclass
class AbilityInstance:
    """角色手里的一张能力卡（道纹）。名字与条文来自数据，不在引擎里。"""

    key: str
    origin: str = "acquired"          # innate / acquired
    disabled: bool = False            # 被停用类效果关掉
    note: str = ""
    page_exempt: bool = False

    @property
    def uses_page(self) -> bool:
        return self.origin != "innate" and not self.page_exempt

    @property
    def usable(self) -> bool:
        return not self.disabled


@dataclass
class Status:
    """一段“持续Y”状态。remains=None 表示持续∞（不递减）。"""

    sid: int
    kind: str
    source_key: str | None
    owner_uid: str
    remains: int | None
    payload: dict[str, Any] = field(default_factory=dict)
    suspended: bool = False
    # 数值格子（如吸收量）。改动一样要走基本动作。
    values: dict[str, int] = field(default_factory=dict)
    # 这条状态挂的监听器（数据里写的 listen），以及到期时要跑的动作。
    listeners: tuple[dict[str, Any], ...] = ()
    on_expire: tuple[dict[str, Any], ...] = ()
    # 通用状态跨过 payload.threshold 的倍数时要跑的动作。
    on_threshold: tuple[dict[str, Any], ...] = ()
    # 最近一次因“行动完毕”递减的回合号；进账本，倒回会一起还原。
    last_tick_round: int | None = None

    def label(self) -> str:
        span = "∞" if self.remains is None else str(self.remains)
        tag = "（已暂停）" if self.suspended else ""
        return f"状态#{self.sid}·{self.kind}·持续{span}{tag}"


@dataclass(eq=False, init=False)
class RelicInstance:
    key: str
    remaining_uses: int | None
    max_durability: int | None
    displaced: bool
    label: str
    enabled: bool = True
    sealed: bool = False
    personality: str = "suspicion"
    battles: int = 0
    bound_uid: str | None = None
    pickup_seq: int = 0
    borrowed_from: str | None = None
    battle_only: bool = False
    profiles: dict[str, tuple[str, int]] = field(default_factory=dict)

    def __init__(self, key: str, durability: int | None = None,
                 displaced: bool = False, label: str = "", *, max_durability: int | None = None,
                 battle_only: bool = False) -> None:
        self.key, self.remaining_uses, self.displaced, self.label = key, durability, displaced, label
        self.battle_only = battle_only
        self.max_durability = durability if max_durability is None else max_durability
        self.profiles = {}

    @property
    def durability(self) -> int | None:
        # 无限耐久是性格覆盖层，底账保留实际消耗过的有限耐久。
        return None if self.personality == "obsessed" else self.remaining_uses

    @property
    def usable(self) -> bool:
        return (not self.displaced and not self.sealed and self.enabled
                and self.personality != "denial" and (self.durability is None or self.durability > 0))

    @property
    def passive_usable(self) -> bool:
        return self.usable and self.personality != "mad"

    @property
    def active_usable(self) -> bool:
        return self.usable and self.personality != "fearful"

    def durability_for(self, *, passive: bool) -> int | None:
        return None if passive and self.personality == "fearful" else self.durability


@dataclass
class GroupRef:
    """平分组／均摊组这类“组”。"""

    gid: int
    kind: str


_LOCKED_ATTRS = {"uid", "name", "cells", "abilities", "statuses", "relics", "groups"}


class Character:
    """一个角色＝可改的格子集合。"""

    def __init__(
        self,
        uid: str,
        name: str,
        *,
        race_key: str,
        faction_key: str,
        mana_limit: int,
        blood_limit: int,
        hp: int,
        mana: int,
        cooldown: int = 0,
        points: int = 25,
        fake_points: int = 0,
        present: bool = True,
        monster: bool = False,
        depletion: int = 0,
        creation_controller: str | None = None,
        role_count: int = 1,
        reincarnator: bool = False,
    ) -> None:
        if type(role_count) is not int or role_count < 1:
            raise ValueError("角色份数须为正整数")
        object.__setattr__(self, "uid", uid)
        object.__setattr__(self, "name", name)
        object.__setattr__(
            self,
            "cells",
            {
                "race_key": Cell("race_key", race_key),
                "creation_controller": Cell("creation_controller", creation_controller),
                "role_count": Cell("role_count", role_count),
                "value_links": Cell("value_links", {}),
                "faction_key": Cell("faction_key", faction_key),
                "mana_limit": Cell("mana_limit", mana_limit),
                "blood_limit": Cell("blood_limit", blood_limit),
                "battle_start_blood_limit": Cell("battle_start_blood_limit", blood_limit),
                "mutation": Cell("mutation", 0),
                "mutation_immunities": Cell("mutation_immunities", ()),
                "hp": Cell("hp", hp),
                "mana": Cell("mana", mana),
                "cooldown": Cell("cooldown", cooldown),
                "points": Cell("points", points),
                "fake_points": Cell("fake_points", fake_points),
                "present": Cell("present", present),
                "return_round": Cell("return_round", 0),
                "returned_round": Cell("returned_round", 0),
                "withdrawal_layers": Cell("withdrawal_layers", 0),
                "blocked_cycle_round": Cell("blocked_cycle_round", 0),
                "changed_this_round": Cell("changed_this_round", False),
                "no_net_change_rounds": Cell("no_net_change_rounds", 0),
                "monster": Cell("monster", monster),
                "reincarnator": Cell("reincarnator", reincarnator),
                "depletion": Cell("depletion", depletion),
                "panel_cost_layers": Cell("panel_cost_layers", {}),
                "cooldowns": Cell("cooldowns", {}),
                "forgotten": Cell("forgotten", []),
                "discovery_sequence": Cell("discovery_sequence", 0),
                "pending_discoveries": Cell("pending_discoveries", ()),
                "relic_discovery_stock": Cell("relic_discovery_stock", {}),
                "reroll_credits": Cell("reroll_credits", 0),
                "ability_archive": Cell("ability_archive", {}),
                "spells": Cell("spells", []),
                "used_abilities": Cell("used_abilities", {}),
                "actions": Cell("actions", 0),
                "alive": Cell("alive", True),
                "pre_zero_panel": Cell("pre_zero_panel", None),
            },
        )
        object.__setattr__(self, "abilities", GuardedList("abilities"))
        object.__setattr__(self, "statuses", GuardedList("statuses"))
        object.__setattr__(self, "relics", GuardedList("relics"))
        object.__setattr__(self, "groups", GuardedList("groups"))

    # ---- 守卫 ---------------------------------------------------------
    def __setattr__(self, key: str, value: Any) -> None:
        if key in _LOCKED_ATTRS and key in self.__dict__:
            raise OutsideBasicAction(f"不许直接换掉角色字段：{key}")
        object.__setattr__(self, key, value)

    # ---- 读 -----------------------------------------------------------
    def get(self, name: str) -> Any:
        return self.cells[name].get()

    @property
    def race_key(self) -> str:
        return self.cells["race_key"].get()

    @property
    def creation_controller(self) -> str | None:
        return self.get("creation_controller")

    @property
    def value_links(self) -> dict[str, ValueLink]:
        return self.get("value_links")

    @property
    def role_count(self) -> int:
        return self.get("role_count")

    @property
    def faction_key(self) -> str:
        return self.cells["faction_key"].get()

    @property
    def mana_limit(self) -> int:
        return self.cells["mana_limit"].get()

    @property
    def blood_limit(self) -> int:
        return self.cells["blood_limit"].get()

    @property
    def hp(self) -> int:
        return self.cells["hp"].get()

    @property
    def mana(self) -> int:
        return self.cells["mana"].get()

    @property
    def cooldown(self) -> int:
        return self.cells["cooldown"].get()

    @property
    def points(self) -> int:
        return self.cells["points"].get()

    @property
    def fake_points(self) -> int:
        return self.cells["fake_points"].get()

    @property
    def present(self) -> bool:
        """在场：死亡或离场后为 False（离场＝脱离战斗但没死）。"""
        return bool(self.cells["present"].get())

    @property
    def depletion(self) -> int:
        """待结算枯竭：下一场战始法力补满后 -X（最低 0），随后清除（一场一扣）。"""
        return int(self.cells["depletion"].get())

    @property
    def cooldowns(self) -> dict:
        """跨战冷却：能力键 → 还需打完的场数（战终统一 -1）。"""
        return self.cells["cooldowns"].get()

    @property
    def forgotten(self) -> list:
        """本轮回已失忆的能力键：无法再次获得。"""
        return self.cells["forgotten"].get()

    @property
    def spells(self) -> list:
        """已定义的法术：触发时机＋一串道纹发动（本场有效，显式跨战保留）。"""
        return self.cells["spells"].get()

    @property
    def mutation(self) -> int:
        return self.get("mutation")

    @property
    def monster(self) -> bool:
        """战终假池归零只对非本标记角色（正文「属性·假属性点」：玩家侧归零、另一侧不归零）。"""
        return bool(self.cells["monster"].get())

    @property
    def actions(self) -> int:
        return self.cells["actions"].get()

    @property
    def alive(self) -> bool:
        return bool(self.cells["alive"].get())

    @property
    def is_dead(self) -> bool:
        """死了才算死：归零（生命或血限为 0）只是归零，到回始仍为 0 才死。"""
        return not self.alive

    @property
    def is_zeroed(self) -> bool:
        """归零：当前生命或血限变为 0（《规则正文·生死》）。"""
        return self.hp <= 0 or self.blood_limit <= 0

    def ability_keys(self) -> list[str]:
        return [a.key for a in self.abilities]

    def has_ability(self, key: str) -> bool:
        return any(a.key == key for a in self.abilities)

    def ability(self, key: str) -> AbilityInstance | None:
        for a in self.abilities:
            if a.key == key:
                return a
        return None

    def active_statuses(self, kind: str | None = None) -> list[Status]:
        out = [s for s in self.statuses if not s.suspended]
        if kind is not None:
            out = [s for s in out if s.kind == kind]
        return out

    def status_flag(self, name: str) -> bool:
        return any(status.payload.get(name) for status in self.active_statuses())

    def in_group(self, kind: str) -> list[GroupRef]:
        return [g for g in self.groups if g.kind == kind]

    def sheet_line(self) -> str:
        return (
            f"{self.name}〔种族={self.race_key}·阵营={self.faction_key}"
            f"·法限{self.mana_limit}·血限{self.blood_limit}·命{self.hp}"
            f"·法力{self.mana}·出手{self.actions}〕"
        )
