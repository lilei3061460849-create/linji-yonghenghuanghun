"""能力＝数据：时机、条件、代价、目标、动作。

本模块只做三件事：
1. 把 `data/abilities.json`、`data/relics.json`、`data/races.json` 读成规格；
2. 拿规格去仓库文档核对原文，名字对不上就报错（文档是事实源）；
3. 提供 phrasing 解释器（X 表达式）与残韵边查询（边集来自《规则正文》）。
"""
from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from engine_v2 import docs
from engine_v2.cost_layers import TRANSFERABLE_RESOURCES
from engine_v2.expressions import SpecError, eval_expr, expression_names, validate_expr
from engine_v2.numeric import CHARACTER_VALUES, EVENT_VALUES, FOLLOW_FIELDS, FOLLOW_SOURCES, RELIC_VALUES, own_relic_op
from engine_v2.targeting import (EVENT_TARGETS, OP_TARGETS, TargetCondition, declared_status_kinds,
                                 target_conditions, target_selector, warn_undeclared_statuses)

DATA_DIR = Path(__file__).resolve().parent / "data"

# 引擎能执行的动作词表。数据只能点名这里的动作，不能自带代码。
PRIMITIVE_OPS = frozenset(
    {
        "lose_hp",
        "lose_hp_direct",
        "gain_hp",
        "execute_at_hp_threshold",
        "align_vitals",
        "shift_hp_to",
        "add_status",
        "make_group",
        "disable_abilities",
        "move_status",
        "set_race",
        "swap_innate_relic",
        "revert_race",
        "restore_innate_relic",
        "toggle_relics",
        "take_relic",
        "seal_relic",
        "release_relic",
        "add_panel",
        "add_mutation",
        "random_cost",
        "queue_rerolls",
        "reshape_cost_layers",
        "transfer_payment",
        "suspend_presence",
        "advance_character_cycle",
        "delegate_selection",
        "invoke_ability",
        "offer_discovery",
        "advance_withdrawal",
        "random_pool",
        "add_resource",
        "lose_resource",
        "extend_status",
        "remove_statuses",
        "clear_statuses",
        "surge_panel",
        "admit_creations",
        "record_corpses",
        "transfer_abilities",
        "edit_held_abilities",
        "return_ability",
        "merge_creations",
        "set_role_count",
        "add_durability",
        "destroy_relics",
        "reset_relic_durability",
        "follow_value",
        "unfollow_value",
    }
)
# 以一名来源或持有者为参数的动词。
SINGLE_TARGET_OPS = frozenset({"move_status", "transfer_abilities", "edit_held_abilities", "toggle_relics", "take_relic", "seal_relic",
                               "reset_relic_durability", "remove_statuses", "invoke_ability"})
# 这些动词处理单据／到期凭据，而非另一批角色，不能宣称把凭据发给场上所有人。
_CONTEXT_OPS = frozenset({"admit_creations", "merge_creations", "random_pool", "queue_rerolls", "return_ability", "release_relic",
                          "revert_race", "restore_innate_relic"})
_SUBJECT_EVENTS = frozenset({"turn.begin", "turn.end", "enemy.turn.end", "enter", "leave", "zero", "hp.zero",
                            "hp.loss", "damage.applied", "damage.after", "shield.absorbed", "mana.payment_zero",
                            "heal", "status.gain", "status.expire", "status.threshold"})
ORDERED_EVENTS = frozenset({"damage.adjust", "damage.applied", "heal"})

# 监听器能听的事件：数据里写字符串，引擎不认识就报错。
# 结算单上的事件 ＋ 回合／行动／命零／进出场／状态这些“不是道纹引起”的时机。
EVENTS = frozenset(
    {
        # 结算单
        "sheet.open", "cost.before", "cost.after", "sheet.before", "effect.before", "damage.adjust", "effect.after", "sheet.after",
        # 回合与行动
        "round.increase", "round.begin", "round.end", "turn.begin", "turn.end", "enemy.turn.end",
        # 在场与生死
        "enter", "leave", "zero", "hp.zero", "hp.loss", "damage.applied", "damage.after",
        "shield.absorbed", "mana.payment_zero",
        # 持续层
        "status.gain", "status.expire", "status.threshold",
        # 回复（血限同步不算回复，不会触发这个事件）
        "heal", "declaration.judged",
    }
)
DECLARATION_PHASES = frozenset({"sheet.open", "sheet.before", "sheet.after"})
SHEET_PHASES = ("sheet.open", "cost.before", "cost.after", "sheet.before", "effect.before", "damage.adjust",
                "effect.after", "sheet.after")
# 监听器能对结算单做的动作。
LISTENER_ACTIONS = frozenset(
    {
        "absorb",
        "absorb_hit",
        "adjust_damage",
        "blood_pact",
        "split_effect",
        "split_cost",
        "add_effect",
        "run_ops",
        "forbid",
        "replace_sheet_ability",
        "grant_ability",
        "replace_daowen",
        "invoke_ability",
    }
)
CONDITIONS = frozenset(
    {
        "effect_kind",
        "effect_target_is_owner",
        "effect_amount_positive",
        "actor_is_owner",
        "damage_source_is_owner",
        "owner_without_flag",
        "owner_not_turn_owner",
        "owner_is_reincarnator",
        "listener_owner_is_not_sheet_actor",
        "holder_lacks_choice",
        "payer_is_owner",
        "nominal_payer_is_owner",
        "effect_target_shares_group_with_owner",
        "payer_shares_group_with_owner",
        # 事件单上的条件（不是道纹引起的那些时机）
        "subject_is_owner",
        "subject_representative_is_owner",
        "local_cycle",
        "actor_is_enemy",
        "actor_is_not_owner",
        "status_is_own",
        "declaration_key",
        "declaration_verdict",
    }
)
RESOURCES = frozenset({
    "mana", "hp", "cooldown", "points", "fake_points", "action", "relic",
    # 跨战与代价类：枯竭（登记，下一场战始扣）、面板代价（血限/法限）、异变层数、失忆
    "depletion", "mana_limit", "blood_limit", "mutation", "forget",
})
NUMERIC_FORCED_COSTS = frozenset({"hp", "blood_limit", "mana_limit", "depletion", "forget", "mutation", "cooldown"})
SETTLEMENT_CATEGORIES = frozenset({"伤害", "直接失血", "代价", "回血", "无"})
TIMINGS = frozenset({"active"})
TARGET_MODES = frozenset({"explicit", "mapped"})
DURATIONS = frozenset({"inf", "X"})
# 边集类型名由《规则正文》逐行给出；数据里也可以追加。
DEFAULT_RESONANCE_TYPES: tuple[str, ...] = ()


# Only slots the runtime actually evaluates as numbers. Counts for pools/thresholds are literal.
_OP_AMOUNTS = {
    "lose_hp": ("amount", "fixed_total", "part_total", "random_total", "times"),
    "lose_hp_direct": ("amount",), "gain_hp": ("amount",), "execute_at_hp_threshold": ("at_most",),
    "align_vitals": ("hp", "blood_limit"), "shift_hp_to": ("to",),
    "add_panel": ("amount",), "surge_panel": ("amount",), "add_mutation": ("amount",),
    "add_resource": ("amount",), "lose_resource": ("amount",),
    "extend_status": ("amount",), "set_role_count": ("amount",),
    "add_durability": ("amount",), "destroy_relics": ("at_most",), "reset_relic_durability": ("min", "max"),
    "random_cost": ("amount",), "queue_rerolls": ("amount",), "transfer_payment": ("amount",), "delegate_selection": ("amount",),
    "offer_discovery": ("count",),
    "suspend_presence": ("amount",), "advance_withdrawal": ("amount",), "advance_character_cycle": ("amount",), "disable_abilities": ("count",), "move_status": ("count",),
    "record_corpses": ("count",), "admit_creations": ("count", "budget", "blood_limit", "mana_limit"),
}


@dataclass(frozen=True)
class CostSpec:
    resource: str
    expr: str
    trait: str | None = None
    waived_by: str | None = None
    waiver_requires_positive: str | None = None

    def amount(self, x: int) -> int:
        return eval_expr(self.expr, x)


@dataclass(frozen=True)
class TargetSpec:
    mode: str
    count: str
    exclude_self: bool = False
    payload: str | None = None
    domain: str = "character"
    corpse_source: str | None = None
    allied: bool = False
    unit: str = "role"          # role / character
    conditions: tuple[TargetCondition, ...] = ()

    def count_for(self, x: int) -> int:
        return eval_expr(self.count, x)

    def exactly_one(self) -> bool:
        return not expression_names(self.count) and self.count_for(1) == 1


@dataclass(frozen=True)
class DeclarationSpec:
    key: str
    count: str
    on: str
    judge: str
    judge_owner: bool
    confirmed: tuple[tuple[str, bool], ...]
    reuse: bool
    on_false: str | None = None


@dataclass(frozen=True)
class MapActionSpec:
    operation: str
    max_x: int
    terrain: str | None = None


@dataclass(frozen=True)
class AbilitySpec:
    key: str
    name: str
    text: str
    notes: tuple[str, ...]
    timing: str
    costs: tuple[CostSpec, ...]
    target: TargetSpec
    duration: str | None
    ops: tuple[dict[str, Any], ...]
    tags: tuple[str, ...]
    listen: tuple[dict[str, Any], ...] = ()
    requires: tuple[str, ...] = ()
    cooldown: str | None = None      # 冷却X：发动后再打完 X 场才能再用（X 表达式）
    declarations: tuple[DeclarationSpec, ...] = ()
    settlement_category: str | None = None
    channel: str = "action"
    map_action: MapActionSpec | None = None

    def describe(self) -> str:
        return f"{self.name}（{self.key}）：{self.text}"


@dataclass(frozen=True)
class RelicMode:
    target: str
    ops: tuple[dict[str, Any], ...]
    declarations: tuple[DeclarationSpec, ...] = ()
    combat_only: bool = False
    allow_airborne_target: bool = False
    free_outside_battle: bool = False
    durability_cost: int = 1
    conditions: tuple[TargetCondition, ...] = ()


@dataclass(frozen=True)
class RelicSpec:
    key: str
    name: str
    durability: int | str | None
    traits: tuple[str, ...]
    text: str
    listen: tuple[dict[str, Any], ...] = ()
    # 抵扣类遗物：可抵扣的代价资源类型（hp/mana/points/fake_points/
    # mana_limit/blood_limit/depletion/mutation…），None＝普通遗物
    offset_type: str | None = None
    active: dict[str, RelicMode] = field(default_factory=dict)
    fixed_personality: str | None = None
    on_equip: tuple[dict[str, Any], ...] = ()
    battle_end_repair_percent: int = 0
    terrain_permissions: tuple[str, ...] = ()
    settlement_category: str | None = None
    mana_gain_factor: int = 1

    @property
    def innate(self) -> bool:
        return "innate_race_relic" in self.traits or "innate_relic" in self.traits


@dataclass(frozen=True)
class RelicPoolSpec:
    entries: tuple[str, ...]
    stock_key: str | None  # 多个来源可共用一份库存而不共用领取条款。
    battle_only: bool
    allow_claim_overflow: bool

    @property
    def finite_stock(self) -> bool:
        return self.stock_key is not None


@dataclass(frozen=True)
class RaceSpec:
    key: str
    name: str
    innate: str | None


@dataclass(frozen=True)
class CreationProfile:
    race: str
    birth_abilities: tuple[str, ...]
    birth_relics: tuple[str, ...]


class Registry:
    """全部规则数据。引擎只认键，不认名字。"""

    def __init__(self, data_dir: Path | None = None, root: Path | None = None) -> None:
        self.data_dir = data_dir or DATA_DIR
        self.root = root or docs.REPO_ROOT
        self.lethal_events = self._read_events("lethal_events.toml")
        self.special_events = self._read_events("special_events.toml")
        personality = self._read("relic_personalities.json")
        self.relic_personalities = personality["labels"]
        self.relic_forms = tuple(key for key in self.relic_personalities if key != "suspicion")
        self.suspicion_battles = personality["battles_to_settle"]
        if (set(self.relic_forms) != {"paranoid", "mad", "fearful", "denial", "obsessed"}
                or type(self.suspicion_battles) is not int or self.suspicion_battles < 1):
            raise SpecError("遗物性格数据须给出五个定型类别与正整数场次")
        self.relic_discovery_pools: dict[str, RelicPoolSpec] = {}
        self.status_kinds: set[str] = set()
        self._load_relics()
        self._load_abilities()
        # 双向引用（遗物→道纹状态、反向亦然）须等两类数据都装完再诊断。
        for spec in self.abilities.values():
            warn_undeclared_statuses(spec.target.conditions, self.status_kinds, spec.name)
        for spec in self.relics.values():
            self._warn_relic_status_conditions(spec, self.status_kinds)
        self._load_ability_discovery()
        self._load_races()
        self._load_creation_profile()
        self.edges = docs.load_resonance_edges(self.root / "规则正文.md")
        extra_types = tuple(self._extra_types)
        self.resonance_types = tuple(self.edges) + tuple(
            kind for kind in extra_types if kind not in self.edges
        )
        self._validate_edges()

    # ---- 读数据 --------------------------------------------------------
    def _read(self, name: str) -> dict[str, Any]:
        return json.loads((self.data_dir / name).read_text(encoding="utf-8"))

    def _read_events(self, name: str) -> dict[str, dict]:
        with (self.root / "data" / "rules" / name).open("rb") as source:
            return {row["id"]: row for row in tomllib.load(source)["event"]}

    def _load_abilities(self) -> None:
        payload = self._read("abilities.json")
        self._doc_entries = docs.load_daowen_entries(self.root / "全道纹索引.md")
        abilities: dict[str, AbilitySpec] = {}
        by_name: dict[str, AbilitySpec] = {}
        moved_file = self.data_dir / "migrated_abilities.json"
        migrated = self._read(moved_file.name)["entries"] if moved_file.is_file() else ()
        for raw in migrated:
            if raw.get("settlement_category") not in SETTLEMENT_CATEGORIES:
                raise SpecError(f"迁移道纹须声明单一主结算类别：{raw.get('heading')}")
        for raw in (*payload["entries"], *migrated):
            spec = self._build_spec(raw)
            if spec.key in abilities:
                raise SpecError(f"能力键重复：{spec.key}")
            if spec.name in by_name:
                raise SpecError(f"能力名称重复：{spec.name}")
            abilities[spec.key] = spec
            by_name[spec.name] = spec
            self.status_kinds.update(declared_status_kinds(raw))
        self.abilities = abilities
        self.abilities_by_name = by_name
        self._extra_edges = list(payload.get("extra_edges", ()))
        self._extra_types = list(payload.get("resonance_types", ()))
        self.group_labels = dict(payload.get("group_labels", {}))

    @staticmethod
    def _validate_expr(expr: Any, where: str, names: frozenset[str] = frozenset(), *, allow_x: bool = True) -> None:
        try:
            validate_expr(expr, names, allow_x=allow_x)
        except SpecError as exc:
            raise SpecError(f"{where}：{exc}") from exc

    def _validate_amount(self, spec: Any, where: str, names: frozenset[str]) -> None:
        if not isinstance(spec, dict):
            self._validate_expr(spec, where, names)
        elif "event" in spec:
            event, field = spec["event"], spec.get("field")
            if (spec.keys() != {"event", "field"} or not isinstance(event, str) or not isinstance(field, str)
                    or type(self.special_events.get(event, {}).get(field)) is not int):
                raise SpecError(f"{where} 的事件数值引用无效：{spec}")
        elif "ref" in spec:
            ref = spec["ref"]
            if (not spec.keys() <= {"ref", "expr"} or not isinstance(ref, str) or not (
                    ref == "effect.amount"
                    or (ref.startswith("event.") and ref.removeprefix("event.") in EVENT_VALUES)
                    or (ref.startswith("status.values.") and ref.removeprefix("status.values.").isidentifier()))):
                raise SpecError(f"{where} 的数值引用没有登记：{ref}")
            self._validate_expr(spec.get("expr", "A"), where, names | {"A"})
        elif spec.keys() == {"expr"}:
            self._validate_expr(spec["expr"], where, names)
        else:
            raise SpecError(f"{where} 的数值格式不明：{spec}")

    def _validate_listen(self, listen: Any, where: str, *, relic_context: bool = False) -> tuple[dict[str, Any], ...]:
        names = CHARACTER_VALUES | RELIC_VALUES if relic_context else CHARACTER_VALUES
        out: list[dict[str, Any]] = []
        for item in list(listen or ()):
            if item.get("on") not in EVENTS:
                raise SpecError(f"{where} 听了没有登记的事件：{item.get('on')}")
            if "once_per_owner" in item and (not relic_context or type(item["once_per_owner"]) is not bool
                                             or item.get("every") is not None):
                raise SpecError(f"{where} 的同名遗物单次触发须为布尔值，且不能和累计档数同用")
            if "priority" in item and (item["on"] not in ORDERED_EVENTS or type(item["priority"]) is not int):
                raise SpecError(f"{where} 须在支持顺序的窗口登记整数优先级")
            if "every" in item and (item["on"] != "hp.loss" or type(item["every"]) is not int or item["every"] < 1):
                raise SpecError(f"{where} 的 every 只用于 hp.loss，须给出正整数失血阈值")
            if "batch_crossings" in item and ("every" not in item or type(item["batch_crossings"]) is not bool):
                raise SpecError(f"{where} 的整笔阈值结算须与 every 一起登记为布尔值")
            if "auto_wear" in item and (not relic_context or type(item["auto_wear"]) is not bool):
                raise SpecError(f"{where} 的 auto_wear 仅在遗物监听中接受布尔值")
            when = item.get("when", {})
            for condition in when:
                if condition not in CONDITIONS:
                    raise SpecError(f"{where} 用了没有登记的条件：{condition}")
            flag = when.get("owner_without_flag")
            if "owner_without_flag" in when and (not isinstance(flag, str) or not flag.isidentifier()):
                raise SpecError(f"{where} 的持有者状态条件须给出状态标记")
            if "damage_source_is_owner" in when and (item["on"] != "damage.applied"
                                                      or type(when["damage_source_is_owner"]) is not bool):
                raise SpecError(f"{where} 只可在伤害落地窗口检查施害来源")
            if "declaration_verdict" in when and type(when["declaration_verdict"]) is not bool:
                raise SpecError(f"{where} 的声明裁定条件须用布尔值")
            if "subject_representative_is_owner" in when and (item["on"] != "heal"
                    or type(when["subject_representative_is_owner"]) is not bool):
                raise SpecError(f"{where} 只可在回复窗口以布尔值检验受益方归属")
            for action in item.get("do", []):
                if "consume_overheal" in action and (item["on"] != "heal" or action.get("action") != "run_ops"
                        or type(action["consume_overheal"]) is not bool):
                    raise SpecError(f"{where} 只可在回复窗口的动作中消费溢出回复")
                if action.get("action") not in LISTENER_ACTIONS:
                    raise SpecError(f"{where} 用了没有登记的插手动作：{action.get('action')}")
                if action["action"] == "add_effect":
                    self._validate_amount(action.get("amount", 0), f"{where}·追加 amount", names)
                    scope = action.get("target", "selected")
                    if not isinstance(scope, str) or scope not in OP_TARGETS | EVENT_TARGETS:
                        raise SpecError(f"{where} 的追加效果对象没有登记：{scope}")
                if action["action"] == "adjust_damage":
                    if item["on"] != "damage.adjust" or "amount" not in action:
                        raise SpecError(f"{where} 的伤害修正须登记在格挡后的伤害调整窗口，并给出增减量")
                    self._validate_amount(action["amount"], f"{where}·伤害修正量", names)
                if action["action"] == "blood_pact":
                    self._validate_amount(action.get("multiple", 1), f"{where}·同担 multiple", names)
                if action["action"] == "run_ops":
                    self._validate_ops(action.get("ops"), f"{where}·监听动作",
                                       single_selection=item["on"] in _SUBJECT_EVENTS, relic_context=relic_context)
                if action["action"] == "invoke_ability":
                    cap = action.get("up_to")
                    if (not isinstance(action.get("key"), str) or not isinstance(cap, list) or not cap
                            or any(field not in {"mana", "mana_limit", "hp", "blood_limit"} for field in cap)):
                        raise SpecError(f"{where} 的自动发动需要能力键及有效数值门槛")
            for cost in item.get("cost", []):
                if cost.get("resource") not in RESOURCES:
                    raise SpecError(f"{where} 的插手代价没有登记：{cost.get('resource')}")
                self._validate_amount(cost.get("amount", 1), f"{where}·插手代价", names)
            out.append(dict(item))
        return tuple(out)

    def _validate_ops(self, ops: Any, where: str, *, single_selection: bool = False,
                      relic_context: bool = False) -> tuple[dict[str, Any], ...]:
        names = CHARACTER_VALUES | {"round_no"} | (RELIC_VALUES if relic_context else frozenset())
        out: list[dict[str, Any]] = []
        custom_parts = False
        for op in list(ops or ()):
            if op.get("op") not in PRIMITIVE_OPS:
                raise SpecError(f"{where} 用了没登记的动作：{op.get('op')}")
            own_relic = own_relic_op(op)
            scope = op.get("target", "self" if own_relic else "selected")
            if own_relic and (not relic_context or scope != "self"):
                raise SpecError(f"{where} 的 {op['op']} 需要使用当前遗物实例（对象 self）")
            if not isinstance(scope, str) or scope not in OP_TARGETS:
                raise SpecError(f"{where} 的动作对象没有登记：{scope}")
            if (op["op"] in SINGLE_TARGET_OPS and scope != "self"
                    and not (scope == "selected" and single_selection)):
                raise SpecError(f"{where} 的 {op['op']} 需要固定 1 名角色目标")
            if op["op"] in _CONTEXT_OPS and scope != "selected":
                raise SpecError(f"{where} 的 {op['op']} 操作单据或凭据，不接受额外对象：{scope}")
            kind = op["op"]
            if "when" in op:
                check = op["when"]
                if (kind not in {"add_status", "gain_hp", "lose_hp"} or not isinstance(check, dict)
                        or check.keys() != {"at_most"} or not isinstance(check["at_most"], list)
                        or len(check["at_most"]) != 2):
                    raise SpecError(f"{where} 的动作条件须提交两个可比较的数值")
                for amount in check["at_most"]:
                    self._validate_amount(amount, f"{where}·动作条件", names)
            if "replace_same_kind" in op and (kind != "add_status" or type(op["replace_same_kind"]) is not bool):
                raise SpecError(f"{where} 只能在施加状态时声明是否替换同名状态")
            if "include_source_group" in op and (scope != "all_except_selected"
                    or not isinstance(op["include_source_group"], str) or not op["include_source_group"]):
                raise SpecError(f"{where} 的来源组扩展仅用于排除目标集合，须指定组类别")
            if kind in {"add_resource", "lose_resource"} and op.get("resource") not in {"points", "fake_points", "mana"}:
                raise SpecError(f"{where} 的 {kind} 需要有效的资源池")
            relic_fields = {"add_durability": {"amount"}, "destroy_relics": {"at_most"},
                            "reset_relic_durability": {"min", "max"}}
            if kind in relic_fields and not relic_fields[kind] <= op.keys():
                raise SpecError(f"{where} 的 {kind} 缺少耐久数值")
            if kind == "add_durability" and op.get("relics", "source") not in {"source", "held"}:
                raise SpecError(f"{where} 的耐久增减需要有效的遗物范围")
            if kind == "reshape_cost_layers" and (op.get("mode") not in ("reduce", "convert")
                    or not (scope == "self" or (scope == "selected" and single_selection))):
                raise SpecError(f"{where} 须声明可逆代价处理方式及固定1名对象")
            if kind == "transfer_payment" and ("amount" not in op or not isinstance(op.get("default_payment"), str)
                                                or op["default_payment"] not in TRANSFERABLE_RESOURCES):
                raise SpecError(f"{where} 须声明转移额度与资源选择的合法缺省值")
            if kind == "offer_discovery":
                self._validate_discovery(op, where, single_selection=single_selection)
            if kind == "invoke_ability" and (op.get("mode") not in ("cooling", "history")
                    or ("share_group" in op and (op["mode"] != "cooling" or not isinstance(op["share_group"], str)
                                                 or not op["share_group"]))):
                raise SpecError(f"{where} 的派生发动须声明调用方式与合法的分配组")
            if kind == "disable_abilities" and op.get("exact_count") and (
                    op.get("count") != "X" or not (scope == "self" or (scope == "selected" and single_selection))):
                raise SpecError(f"{where} 的定数停用须声明单个持有者、按 X 选道纹")
            if kind == "delegate_selection" and (op.get("scope") not in ("activation", "selection") or "amount" not in op):
                raise SpecError(f"{where} 的选择权须声明生效范围与次数")
            if kind == "edit_held_abilities" and op.get("mode") not in ("archive_replace", "borrow"):
                raise SpecError(f"{where} 须声明道纹变更方式")
            if kind in {"suspend_presence", "advance_withdrawal", "advance_character_cycle"} and "amount" not in op:
                raise SpecError(f"{where} 的战场移动需要回合数或进度量")
            if kind == "execute_at_hp_threshold" and "at_most" not in op:
                raise SpecError(f"{where} 须指定直接死亡的生命阈值")
            if kind == "queue_rerolls" and (type(op.get("amount")) is not int or op["amount"] < 1):
                raise SpecError(f"{where} 登记重投须指定正整数次数")
            if kind == "align_vitals":
                source = op.get("from")
                if (source not in (None, "owner", "status_source")
                        or bool(source) == bool({"hp", "blood_limit"} & op.keys())):
                    raise SpecError(f"{where} 的面板对齐须指定来源或明确数值（二选一）")
            if kind == "shift_hp_to" and ("to" not in op or type(op.get("minimum", 0)) is not int
                                           or op.get("minimum", 0) < 0):
                raise SpecError(f"{where} 的生命调整须指定目的值，地板须为非负整数")
            if kind == "gain_hp":
                effect = op.get("effect_payload", {})
                if not isinstance(effect, dict):
                    raise SpecError(f"{where} 的回复效果参数须为映射")
                factor = effect.get("threshold_factor", 1)
                if type(factor) is not int or factor < 1 or type(effect.get("exclude_heal_threshold", False)) is not bool:
                    raise SpecError(f"{where} 的回复判定倍率与豁免需为正整数与布尔值")
            part_fields = {"default_parts", "opening_target_flag"} & op.keys()
            if part_fields and ("part_total" not in op or not relic_context):
                raise SpecError(f"{where} 的默认分段或开单状态条件只用于遗物逐次选中的伤害")
            if "part_total" in op:
                if (kind != "lose_hp" or scope != "selected" or not single_selection
                        or "times" not in op or {"amount", "random_total", "fixed_total"} & op.keys()):
                    raise SpecError(f"{where} 的自选分段需要一个显选目标、段数及总量上限")
                self._validate_amount(op["times"], f"{where}·自选段数", frozenset())
                flag = op.get("opening_target_flag")
                if (type(op.get("default_parts", False)) is not bool
                        or (flag is not None and (not isinstance(flag, str) or not flag.isidentifier()))):
                    raise SpecError(f"{where} 的默认分段或开单状态条件不合法")
                if not op.get("default_parts"):
                    if custom_parts:
                        raise SpecError(f"{where} 每张单只接受一组逐段分配")
                    custom_parts = True
            for key in _OP_AMOUNTS.get(kind, ()):
                if key in op:
                    # 固定分段从开单时提交；不允许依赖支付或插手后才能确定的面板。
                    self._validate_amount(op[key], f"{where}·{kind}.{key}",
                                          frozenset() if key in {"fixed_total", "part_total"} else names)
            if "remains" in op and op["remains"] not in (None, "inf"):
                self._validate_amount(op["remains"], f"{where}·{kind}.remains", names)
            if kind == "add_status":
                options = op.get("payment_options")
                if options is not None and (not isinstance(options, list) or not options
                        or any(not isinstance(choice, str) or choice not in RESOURCES or choice in {"action", "relic"}
                               for choice in options) or len(set(options)) != len(options)
                        or op.get("default_payment") not in options):
                    raise SpecError(f"{where} 的支付方式选择需要已登记的资源及合法默认值")
                for key, spec in op.get("values", {}).items():
                    self._validate_amount(spec, f"{where}·状态数值 {key}", names)
                payload = op.get("payload", {})
                if (payload.get("duration_merge") not in (None, "first", "latest", "sum")
                        or payload.get("enforce_cap") not in (None, "hp", "mana")
                        or type(op.get("exclude_source", False)) is not bool):
                    raise SpecError(f"{where} 的持续合并、上限覆盖或来源标记无效")
                threshold = payload.get("threshold")
                if threshold is not None and (type(threshold) is not int or threshold < 1):
                    raise SpecError(f"{where} 的状态阈值需要正整数")
            if kind in {"follow_value", "unfollow_value"}:
                field = op.get("field")
                if not isinstance(field, str) or field not in FOLLOW_FIELDS:
                    raise SpecError(f"{where} 的跟随目标须使用已登记数值字段：{field}")
                if op["op"] == "follow_value":
                    source, expr = op.get("source"), op.get("expr", "A")
                    if not isinstance(source, str) or source not in FOLLOW_SOURCES | RELIC_VALUES or source == field:
                        raise SpecError(f"{where} 的跟随来源须使用另一数值字段：{source}")
                    self._validate_expr(expr, f"{where} 的跟随表达式", frozenset({"A"}))
            if op.get("op") == "random_cost":
                pool = op.get("pool")
                if not pool or len(set(pool)) != len(pool) or not set(pool) <= NUMERIC_FORCED_COSTS:
                    raise SpecError(f"{where} 用了无效的随机代价池：{pool}")
            if op.get("op") == "random_pool":
                pool = op.get("pool")
                count = op.get("count", 1)
                if (not isinstance(op.get("key"), str) or not op["key"]
                        or not isinstance(pool, list)
                        or any(not isinstance(value, str) or not value for value in pool)
                        or len(set(pool)) != len(pool)
                        or type(count) is not int or count < 0
                        or op.get("exclude_held") not in (None, "abilities", "relics")):
                    raise SpecError(f"{where} 的随机池需要名称、去重的选项键、抽取数与有效的持有过滤")
            self._validate_listen(op.get("listen"), where)
            self._validate_ops(op.get("on_expire"), f"{where}·到期", single_selection=True)
            self._validate_ops(op.get("on_threshold"), f"{where}·阈值", single_selection=True)
            if isinstance(op.get("clawback"), dict):
                self._validate_ops(op["clawback"].get("on_expire"), f"{where}·到期", single_selection=True)
            out.append(dict(op))
        return tuple(out)

    @staticmethod
    def declaration_specs(entries: Any, where: str, *, event: str | None = None) -> tuple[DeclarationSpec, ...]:
        """声明的时点、数量、已确认裁定由机制数据给出。"""
        if entries is None:
            return ()
        if not isinstance(entries, (list, tuple)) or (event is not None and (event not in EVENTS or event in SHEET_PHASES)):
            raise SpecError(f"{where} 的声明规格须为列表，事件登记须使用事件单时机")
        allowed = {event} if event is not None else DECLARATION_PHASES
        result: dict[str, DeclarationSpec] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise SpecError(f"{where} 的声明规格须为对象")
            key, on, judge = entry.get("key"), entry.get("on"), entry.get("judge")
            confirmed = entry.get("confirmed", {})
            count = entry.get("count", "X" if event is None else "1")
            judge_owner, reuse = entry.get("judge_owner", False), entry.get("reuse", False)
            on_false = entry.get("on_false")
            if (not isinstance(key, str) or not key.strip() or key in result
                    or not isinstance(on, str) or on not in allowed
                    or not isinstance(judge, str) or judge not in EVENTS
                    or not isinstance(confirmed, dict)
                    or any(not isinstance(text, str) or not text.strip() or type(verdict) is not bool
                           for text, verdict in confirmed.items())
                    or type(judge_owner) is not bool or type(reuse) is not bool
                    or type(count) not in (str, int) or on_false not in (None, "kill_targets")):
                raise SpecError(f"{where} 的声明须给出不重复的键、登记时点、判定时点与有效裁定规格")
            if judge in SHEET_PHASES and (
                    (event is None and SHEET_PHASES.index(on) > SHEET_PHASES.index(judge))
                    or (event is not None and judge in {"sheet.open", "sheet.before"})):
                raise SpecError(f"{where} 的声明必须先公开，再在本单能到达的时点判定")
            Registry._validate_expr(count, f"{where}·声明数量")
            result[key] = DeclarationSpec(key, str(count), on, judge, judge_owner,
                                          tuple(sorted(confirmed.items())), reuse, on_false)
        return tuple(result.values())

    def _load_ability_discovery(self) -> None:
        self.discovery_common = tuple(entry.name for entry in self._doc_entries.values()
                                      if entry.origin.startswith("通用（") and "发现" in entry.acquisition)
        regional: dict[str, list[str]] = {}
        for entry in self._doc_entries.values():
            if entry.origin and entry.acquisition.startswith("残韵（本副本"):
                regional.setdefault(entry.origin, []).append(entry.name)
        self.discovery_regions = {key: tuple(names) for key, names in regional.items()}
        self.discovery_ability_keys = {name: spec.key for name, spec in self.abilities_by_name.items()}

    def _build_spec(self, raw: dict[str, Any]) -> AbilitySpec:
        heading = raw.get("heading")
        if heading is not None:
            if heading not in self._doc_entries:
                raise SpecError(f"《全道纹索引》里没有这个条目：{heading}")
            entry = self._doc_entries[heading]
            name, text, notes = heading, entry.text, entry.notes
        else:
            name = raw["name"]
            text = raw["text"]
            notes = tuple(raw.get("notes", ()))
        costs = tuple(
            CostSpec(c["resource"], str(c.get("expr", 1)), c.get("trait"),
                     c.get("waived_by"), c.get("waiver_requires_positive"))
            for c in raw.get("cost", [])
        )
        for source, cost in zip(raw.get("cost", []), costs):
            self._validate_expr(source.get("expr", 1), f"{name}·代价 {cost.resource}")
            if cost.resource not in RESOURCES:
                raise SpecError(f"{name} 的代价资源没有登记：{cost.resource}")
            if cost.waived_by and (cost.resource not in {"hp", "mana"}
                                   or cost.waiver_requires_positive not in (None, "hp", "mana", "blood_limit", "mana_limit")):
                raise SpecError(f"{name} 的遗物代价豁免须声明有效当前值与正值门槛")
        target_raw = raw["target"]
        if not isinstance(target_raw, dict) or set(target_raw) - {
                "mode", "count", "exclude_self", "payload", "domain", "corpse_source", "allied", "unit", "conditions"}:
            raise SpecError(f"{name} 的目标规格含未登记的字段")
        self._validate_expr(target_raw["count"], f"{name}·目标数")
        if raw.get("cooldown") is not None:
            self._validate_expr(raw["cooldown"], f"{name}·冷却")
        target = TargetSpec(
            mode=target_raw["mode"],
            count=str(target_raw["count"]),
            exclude_self=bool(target_raw.get("exclude_self", False)),
            payload=target_raw.get("payload"),
            domain=target_raw.get("domain", "character"),
            corpse_source=target_raw.get("corpse_source"),
            allied=bool(target_raw.get("allied", False)),
            unit=target_raw.get("unit", "role" if target_raw.get("domain", "character") == "character"
                                and target_raw["mode"] == "explicit" else "character"),
            conditions=target_conditions(target_raw.get("conditions", []), name),
        )
        if target.unit not in ("role", "character") or (target.unit == "role" and (
                target.mode == "mapped" or target.domain == "corpse")):
            raise SpecError(f"{name} 的目标单位须与目标域及提交方式相容")
        if (target.domain not in {"character", "corpse", "creation"}
                or target.corpse_source not in {None, "death", "template"}
                or (target.domain == "corpse" and target.mode != "explicit")):
            raise SpecError(f"{name} 的目标须使用已登记的候选域")
        if target.mode not in TARGET_MODES:
            raise SpecError(f"{name} 的目标模式没有登记：{target.mode}")
        if raw["timing"] not in TIMINGS:
            raise SpecError(f"{name} 的时机没有登记：{raw['timing']}")
        ops = self._validate_ops(raw.get("ops"), name,
                                 single_selection=target.domain != "corpse" and target.exactly_one())
        if any(op["op"] == "merge_creations" for op in ops) and target.unit != "character":
            raise SpecError(f"{name} 的合并动作以角色实体为目标单位")
        listen = self._validate_listen(raw.get("listen"), name)
        requires = tuple(raw.get("requires", ()))
        duration = raw.get("duration")
        if duration is not None and duration not in DURATIONS:
            raise SpecError(f"{name} 的持续时间写法没有登记：{duration}")
        category = raw.get("settlement_category")
        if category is not None and category not in SETTLEMENT_CATEGORIES:
            raise SpecError(f"{name} 的结算类别未登记：{category}")
        declarations = self.declaration_specs(raw.get("declarations"), name)
        channel = raw.get("channel", "action")
        if channel not in ("action", "ruling", "map"):
            raise SpecError(f"{name} 的发动通道未登记：{channel}")
        if target.conditions and (channel != "action" or target.domain == "corpse"
                                  or (not expression_names(target.count) and target.count_for(1) < 1)):
            raise SpecError(f"{name} 的目标条件只适用于普通发动所选的角色或造物")
        map_action = None
        if channel == "map":
            config = raw.get("map_action")
            if not isinstance(config, dict):
                raise SpecError(f"{name} 缺少地图动作规格")
            operation, max_x, terrain = (config.get(field) for field in ("operation", "max_x", "terrain"))
            if (operation not in ("convert_adjacent_terrain", "spawn_lookalikes")
                    or type(max_x) is not int or not 1 <= max_x <= 8
                    or (operation == "convert_adjacent_terrain" and (not isinstance(terrain, str) or not terrain))
                    or (operation == "spawn_lookalikes" and terrain is not None)
                    or ops or listen or requires or duration is not None or raw.get("cooldown") is not None
                    or declarations or target.mode != "explicit" or target.domain != "character"
                    or expression_names(target.count) or target.count_for(1) != 0
                    or len(costs) != 1 or costs[0].resource != "depletion"
                    or costs[0].trait or costs[0].waived_by
                    or any(costs[0].amount(x) < 0 for x in range(1, max_x + 1))):
                raise SpecError(f"{name} 的地图发动须声明地图动作、X 上限及枯竭代价，不进入战斗流程")
            map_action = MapActionSpec(operation, max_x, terrain)
        elif "map_action" in raw:
            raise SpecError(f"{name} 只能在地图通道登记地图动作")
        if channel == "ruling":
            if (not declarations or any(d.on != "sheet.open" or d.judge != d.on for d in declarations)
                    or costs or ops or listen or requires or type(raw.get("cooldown")) is not int
                    or raw["cooldown"] < 1 or target.mode != "explicit" or target.domain != "character"
                    or not target.exactly_one()):
                raise SpecError(f"{name} 的独立裁定只登记即刻声明、单个对象和固定跨场冷却")
        return AbilitySpec(
            key=raw["key"],
            name=name,
            text=text,
            notes=notes,
            timing=raw["timing"],
            costs=costs,
            target=target,
            duration=duration,
            ops=ops,
            tags=tuple(raw.get("tags", [])),
            listen=listen,
            requires=requires,
            cooldown=raw.get("cooldown"),
            declarations=declarations,
            settlement_category=category, channel=channel, map_action=map_action,
        )

    def install_ability(self, raw: dict[str, Any]) -> AbilitySpec:
        """现场只写数据、不改引擎：装一张新能力。"""
        spec = self._build_spec(raw)
        if spec.key in self.abilities:
            raise SpecError(f"能力键重复：{spec.key}")
        kinds = declared_status_kinds(raw)
        warn_undeclared_statuses(spec.target.conditions, self.status_kinds | kinds, spec.name)
        self.status_kinds.update(kinds)
        self.abilities[spec.key] = spec
        self.abilities_by_name[spec.name] = spec
        for edge in raw.get("extra_edges", ()):
            self.add_edge(edge["type"], edge["from"], edge["to"])
        return spec

    def add_edge(self, resonance: str, left: str, right: str) -> None:
        known = set(self.resonance_types) | set(self.edges) | set(getattr(self, "_extra_types", ()))
        if resonance not in known:
            self._extra_types = list(getattr(self, "_extra_types", ())) + [resonance]
            self.resonance_types = self.resonance_types + (resonance,)
        for a, b in ((left, right), (right, left)):
            self._edge_index.setdefault(a, {}).setdefault(resonance, set()).add(b)
            pairs = self.edges.setdefault(resonance, [])
            if (a, b) not in pairs:
                self.edges[resonance] = tuple(list(pairs) + [(a, b)])

    def _relic_modes(self, raw: dict, name: str) -> dict[str, RelicMode]:
        modes = {}
        for key, mode in raw.get("active", {}).items():
            target, conditions = target_selector(mode["target"], name)
            if target not in {"explicit", "enemy", "enemies", "self", "reincarnator"}:
                raise SpecError(f"{name} 的遗物目标没有登记：{target}")
            combat_only = mode.get("combat_only", False)
            allow_airborne = mode.get("allow_airborne_target", False)
            free_outside = mode.get("free_outside_battle", False)
            if any(type(flag) is not bool for flag in (combat_only, allow_airborne, free_outside)):
                raise SpecError(f"{name} 的战斗范围、局外免出手和空中选择权限须为布尔值")
            if combat_only and free_outside:
                raise SpecError(f"{name} 的局内专用与局外免出手不可同时登记")
            wear = mode.get("durability_cost", 1)
            if type(wear) is not int or wear < 1:
                raise SpecError(f"{name} 的主动耐久代价须为正整数")
            ops = self._validate_ops(mode["ops"], name, single_selection=target != "enemies", relic_context=True)
            modes[key] = RelicMode(target, ops, self.declaration_specs(mode.get("declarations"), name),
                                   combat_only=combat_only, allow_airborne_target=allow_airborne,
                                   free_outside_battle=free_outside, durability_cost=wear, conditions=conditions)
        return modes

    @staticmethod
    def _warn_relic_status_conditions(spec: RelicSpec, known: set[str]) -> None:
        for key, mode in spec.active.items():
            warn_undeclared_statuses(mode.conditions, known, f"{spec.name}·{key}")

    def _fixed_personality(self, raw: dict) -> str | None:
        if set(raw.get("traits", ())) & {"innate_race_relic", "innate_relic"}:
            return "paranoid"
        form = raw.get("fixed_personality")
        if form is not None and form not in self.relic_forms:
            raise SpecError(f"遗物 {raw['key']} 的固定性格未登记：{form}")
        return form

    def _build_relic(self, raw: dict[str, Any], name: str, text: str) -> RelicSpec:
        durability = raw.get("durability")
        if durability is not None:
            self._validate_expr(durability, f"{name}·初始耐久", CHARACTER_VALUES, allow_x=False)
            if type(durability) is int and durability < 0:
                raise SpecError(f"{name} 的初始耐久不能小于 0")
        on_equip = self._validate_ops(raw.get("on_equip"), f"{name}·持有", relic_context=True)
        if any(op["op"] != "follow_value" or op.get("target", "self") != "self" for op in on_equip):
            raise SpecError(f"{name} 的 on_equip 只登记持有者自身的数值跟随")
        repair = raw.get("battle_end_repair_percent", 0)
        if type(repair) is not int or not 0 <= repair <= 100 or (repair and durability is None):
            raise SpecError(f"{name} 的战终修复须为有限耐久遗物的 0～100 整数百分比")
        permissions = raw.get("terrain_permissions", [])
        if (not isinstance(permissions, list) or any(not isinstance(key, str) or not key for key in permissions)
                or len(set(permissions)) != len(permissions)):
            raise SpecError(f"{name} 的地图通行权限须为不重复的地形键")
        mana_gain_factor = raw.get("mana_gain_factor", 1)
        if type(mana_gain_factor) is not int or mana_gain_factor < 1:
            raise SpecError(f"{name} 的法力获得倍率须为正整数")
        category = raw.get("settlement_category")
        if category is not None and category not in SETTLEMENT_CATEGORIES:
            raise SpecError(f"{name} 的结算类别未登记：{category}")
        return RelicSpec(
            key=raw["key"], name=name, text=text, durability=durability,
            traits=tuple(raw.get("traits", ())), offset_type=raw.get("offset_type"),
            listen=self._validate_listen(raw.get("listen"), name, relic_context=True),
            active=self._relic_modes(raw, name), fixed_personality=self._fixed_personality(raw), on_equip=on_equip,
            battle_end_repair_percent=repair, terrain_permissions=tuple(permissions), settlement_category=category,
            mana_gain_factor=mana_gain_factor,
        )

    def _validate_discovery(self, op: dict, where: str, *, single_selection: bool) -> None:
        scope = op.get("target", "selected")
        if "count" not in op or not (scope == "self" or (scope == "selected" and single_selection)):
            raise SpecError(f"{where} 的发现须指定数量与单个接收者")
        destroy = op.get("destroy_selected_relic", False)
        if type(destroy) is not bool:
            raise SpecError(f"{where} 的先销毁选项须为布尔值")
        if op.get("domain") == "ability" and not ({"pool", "durability", "destroy_selected_relic"} & op.keys()):
            return
        key = op.get("pool")
        if op.get("domain") != "relic" or not isinstance(key, str) or key not in self.relic_discovery_pools:
            raise SpecError(f"{where} 的发现须使用已登记的候选域与遗物池")
        pool = self.relic_discovery_pools[key]
        self._validate_expr(op["count"], f"{where}·发现组数")
        pair = op.get("durability")
        if destroy and (scope != "selected" or type(op["count"]) is not int or op["count"] != 1
                        or pool.finite_stock or pair is None):
            raise SpecError(f"{where} 先销毁须显选接收者、发现一个固定规格条目并指定耐久")
        if pair is not None:
            if (pool.finite_stock or not isinstance(pair, dict)
                    or pair.keys() != {"current", "maximum"}):
                raise SpecError(f"{where} 须在可重复取用的池中同时指定当前耐久和上限")
            for name, expr in pair.items():
                self._validate_expr(expr, f"{where}·发现 {name}")

    def install_relic_pool(self, key: str, raw: dict) -> RelicPoolSpec:
        finite, battle_only = raw.get("finite_stock", False), raw.get("battle_only", False)
        overflow = raw.get("allow_claim_overflow", False)
        if (not isinstance(key, str) or not key or key in self.relic_discovery_pools
                or any(type(value) is not bool for value in (finite, battle_only, overflow))):
            raise SpecError("遗物发现池需要不重复的键及有效的库存和生命周期")
        if "stock_from" in raw:
            source = raw["stock_from"]
            shared = self.relic_discovery_pools.get(source) if isinstance(source, str) else None
            if shared is None or not shared.finite_stock or {"entries", "finite_stock"} & raw.keys():
                raise SpecError("共用库存须引用已登记的有限池，不得另行声明条目或库存")
            spec = RelicPoolSpec(shared.entries, shared.stock_key, battle_only, overflow)
        else:
            entries = raw.get("entries")
            if (not isinstance(entries, list) or not entries
                    or any(not isinstance(name, str) or name not in self.relics for name in entries)
                    or len(set(entries)) != len(entries)):
                raise SpecError("遗物发现池需要已登记的不重复条目")
            for name in entries:
                item = self.relics[name]
                if (item.innate or not item.text or item.settlement_category is None or not (
                        any(mode.ops for mode in item.active.values()) or item.on_equip or item.mana_gain_factor > 1
                        or any(listener.get("do") for listener in item.listen))):
                    raise SpecError(f"发现池候选缺少可结算规格：{name}")
            spec = RelicPoolSpec(tuple(entries), key if finite else None, battle_only, overflow)
        self.relic_discovery_pools[key] = spec
        return spec

    def _load_relics(self) -> None:
        payload = self._read("relics.json")
        relic_docs = docs.load_relic_entries(self.root / "物品索引.md")
        rules_text = (self.root / "规则正文.md").read_text(encoding="utf-8")
        relics: dict[str, RelicSpec] = {}
        for raw in payload["relics"]:
            heading = raw["heading"]
            text = raw.get("text", "")
            if "event" in raw:
                event = self.special_events.get(raw["event"], {})
                if event.get("name") != heading or event.get("relic_key") != raw["key"]:
                    raise SpecError(f"事件遗物与规则源不匹配：{heading}")
                text = "\n".join(event["rule_lines"])
            elif heading in relic_docs:
                text = relic_docs[heading].text
            elif heading not in rules_text:
                raise SpecError(f"《物品索引》与《规则正文》里都没有这件遗物：{heading}")
            relics[raw["key"]] = self._build_relic(raw, heading, text)
            self.status_kinds.update(declared_status_kinds(raw))
        self.relics = relics
        for key, pool in payload.get("discovery_pools", {}).items():
            self.install_relic_pool(key, pool)

    def _load_races(self) -> None:
        payload = self._read("races.json")
        names = [raw["name"] for raw in payload["races"]]
        docs.load_races(self.root / "规则正文.md", names)
        races: dict[str, RaceSpec] = {}
        by_name: dict[str, RaceSpec] = {}
        for raw in payload["races"]:
            spec = RaceSpec(key=raw["key"], name=raw["name"], innate=raw.get("innate"))
            races[raw["key"]] = spec
            by_name[raw["name"]] = spec
        self.races = races
        self.races_by_name = by_name

    def _load_creation_profile(self) -> None:
        data = self._read("creations.json")
        profile = CreationProfile(data["race"], tuple(data["birth_abilities"]), tuple(data["birth_relics"]))
        if (profile.race not in self.races or self.races[profile.race].innate is not None
                or not set(profile.birth_abilities) <= self.abilities.keys()
                or not set(profile.birth_relics) <= self.relics.keys()):
            raise SpecError("造物出生配置须引用已登记的种族、能力及遗物")
        self.creation_profile = profile

    # ---- 残韵边 --------------------------------------------------------
    def _validate_edges(self) -> None:
        known = set(self.abilities_by_name)
        for resonance, pairs in self.edges.items():
            for left, right in pairs:
                # 边集里还包含尚未登记在数据里的道纹（很多）；只要求已登记的一侧能对上。
                for side in (left, right):
                    if side not in known:
                        continue
        self._edge_index: dict[str, dict[str, set[str]]] = {}
        for resonance, pairs in self.edges.items():
            for left, right in pairs:
                for a, b in ((left, right), (right, left)):
                    self._edge_index.setdefault(a, {}).setdefault(resonance, set()).add(b)
        for edge in self._extra_edges:
            resonance = edge["type"]
            if resonance not in set(self.resonance_types) | set(self.edges):
                self.resonance_types = self.resonance_types + (resonance,)
            for a, b in ((edge["from"], edge["to"]), (edge["to"], edge["from"])):
                self._edge_index.setdefault(a, {}).setdefault(resonance, set()).add(b)

    def edges_of(self, name: str) -> dict[str, set[str]]:
        """某个名字在各类边上能到达的名字。"""
        return self._edge_index.get(name, {})

    def resonance_targets(self, resonance: str, name: str) -> list[str]:
        """沿固定边从 name 出发能到的名字（同一条边双向）。"""
        return sorted(self._edge_index.get(name, {}).get(resonance, set()))

    def spec_for_name(self, name: str) -> AbilitySpec:
        if name not in self.abilities_by_name:
            raise SpecError(f"数据里没有这个能力：{name}")
        return self.abilities_by_name[name]

    def group_label(self, key: str) -> str:
        return self.group_labels.get(key, key)

    def install_relic(self, raw: dict[str, Any]) -> RelicSpec:
        """现场装一条试验遗物（验收剧本用；正式遗物仍走数据文件）。"""
        spec = self._build_relic(raw, raw["name"], raw.get("text", ""))
        if spec.key in self.relics:
            raise SpecError(f"遗物键重复：{spec.key}")
        kinds = declared_status_kinds(raw)
        self._warn_relic_status_conditions(spec, self.status_kinds | kinds)
        self.status_kinds.update(kinds)
        self.relics[spec.key] = spec
        return spec

    def relic(self, key: str) -> RelicSpec:
        return self.relics[key]

    def race(self, key: str) -> RaceSpec:
        return self.races[key]

    def race_by_name(self, name: str) -> RaceSpec:
        if name not in self.races_by_name:
            raise SpecError(f"不是六族之一：{name}")
        return self.races_by_name[name]

    def all_names(self) -> set[str]:
        return set(self.abilities_by_name) | {r.name for r in self.relics.values()} | {
            r.name for r in self.races.values()
        }
