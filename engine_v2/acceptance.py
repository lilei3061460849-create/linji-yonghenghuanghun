"""验收剧本：3 对 3 一场，逐条演示本单第五节要求的东西。

跑法：`.venv/bin/python -m engine_v2.acceptance`

注意：本文件也扫名字——里面不写任何道纹／遗物／种族的名字，
需要显示名字时一律从 `registry` 读数据。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import Registry


def nm(game: Game, key: str) -> str:
    """能力的显示名（来自数据）。"""
    return game.registry.abilities[key].name


def rn(game: Game, key: str) -> str:
    """种族的显示名（来自数据）。"""
    return game.registry.races[key].name


def build(seed: int = 20261229) -> Game:
    reg = Registry()
    specs = [
        # uid, 名字, 法限, 血限, 命, 冷却, 法力, 阵营
        ("b1", "伯一", 12, 35, 35, 0, 12, "B"),
        ("b2", "伯二", 11, 18, 18, 0, 11, "B"),
        ("b3", "伯三", 11, 18, 18, 0, 11, "B"),
        ("a1", "阿甲", 9, 30, 30, 0, 9, "A"),
        ("a2", "阿乙", 5, 26, 26, 0, 5, "A"),
        ("a3", "阿丙", 4, 22, 22, 3, 4, "A"),
    ]
    chars = [
        Character(
            uid,
            name,
            race_key="race_microlight",
            faction_key=faction,
            mana_limit=mana_limit,
            blood_limit=blood_limit,
            hp=hp,
            mana=mana,
            cooldown=cooldown,
        )
        for uid, name, mana_limit, blood_limit, hp, cooldown, mana, faction in specs
    ]
    game = Game(chars, reg, seed=seed, echo=print)
    roster: dict[str, list[str]] = {
        "伯一": ["morph_race", "dmg_square", "heal_square"],
        "伯二": ["move_status", "dmg_square"],
        "伯三": ["random_volley", "heal_square"],
        "阿甲": ["spread_group", "dmg_square"],
        "阿乙": ["shared_cost_group", "dmg_square"],
        "阿丙": ["disable_abilities", "dmg_square"],
    }
    for char in chars:
        race = reg.race(char.race_key)
        if race.innate is not None:
            relic = reg.relic(race.innate)
            game.basic.grant_relic(
                char, relic.key, relic.durability, who="世界", what="出生自带先天遗物",
            )
        for key in roster[char.name]:
            game.basic.grant_ability(
                char, key, "innate" if key == "random_volley" else "acquired",
                who="世界", what="持有能力",
            )
    return game


def section(title: str) -> None:
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


def pass_turn(game: Game, actor: Character) -> None:
    if actor.actions > 0 and not game.has_valid_action(actor):
        print(f"【{actor.name}·行动】没有可做且占出手的行动 → 强制跳过（出手保留）")
    else:
        print(f"【{actor.name}·行动】跳过 → 结束本次行动，攒下的出手保留（{actor.actions}）")
    game.close_turn(actor)


def demo_order_and_durations(game: Game) -> None:
    section("验收一：3 对 3 排队顺序与“持续X”递减")
    game.begin_round()
    print("→ 三项全同的角色成组：首回合随机定序，之后每回合组内轮转一位。")
    for actor in list(game.order):
        game.open_turn(actor)
        if actor.name == "伯一":
            game.use_ability(
                actor, "morph_race", 1, [game.find("阿乙")],
                params={"races": {"阿乙": rn(game, "race_monster")}},
            )
        elif actor.name == "伯三":
            game.use_ability(actor, "random_volley", 2, [game.find("阿甲")])
        elif actor.name == "阿甲":
            game.use_ability(actor, "spread_group", 2, [game.find("伯二"), game.find("伯三")])
        elif actor.name == "阿乙":
            game.use_ability(
                actor, "shared_cost_group", 2, [game.find("伯一"), game.find("伯二")],
            )
        else:
            pass_turn(game, actor)
            continue
        if actor.name == "阿乙":
            print(f"  ↑ 阿乙本次行动完毕：身上“{nm(game, 'morph_race')}·持续1”递减到 0，"
                  "到期换回种族与先天遗物。")
        game.close_turn(actor)
    print()
    print("本回合结束后面板：", game.roster())


def demo_resonance(game: Game) -> None:
    section(
        f"验收二：对手发动【{nm(game, 'dmg_square')}】时插【残韵】"
        f"改成【{nm(game, 'heal_square')}】"
    )
    game.begin_round()

    def policy(responder: Character, sheet: Any, options: list[tuple[str, str]]):
        if responder.name != "阿丙":
            return None
        for resonance, name in options:
            if resonance == "反转" and name == nm(game, "heal_square"):
                return (resonance, name)
        return None

    game.set_resonance_policy(policy)
    b1, a3 = game.find("伯一"), game.find("阿丙")
    game.open_turn(b1)
    game.use_ability(b1, "dmg_square", 2, [a3])
    game.close_turn(b1)
    game.set_resonance_policy(None)
    core = [r.durability for r in a3.relics if r.key == "resonance_core"]
    print(f"→ 阿丙：命 {a3.hp}，持有出手 {a3.actions}，"
          f"{game.registry.relic('resonance_core').name}耐久 {core}")


def demo_spread_and_shared_cost(game: Game) -> None:
    section(
        f"验收三：{nm(game, 'spread_group')}均摊 + {nm(game, 'shared_cost_group')}均摊"
    )
    game.begin_round()
    a1, a2, b1, b2 = (game.find(n) for n in ("阿甲", "阿乙", "伯一", "伯二"))
    game.open_turn(a1)
    print(f"阿甲对伯二发动【{nm(game, 'dmg_square')}】：伯二、伯三在同一个"
          f"{game.registry.group_label('spread')} → 伤害平分。")
    game.use_ability(a1, "dmg_square", 2, [b2])
    print(f"  → 伯二 命 {b2.hp}，伯三 命 {game.find('伯三').hp}")
    game.close_turn(a1)

    game.open_turn(a2)
    print(f"阿乙对伯一发动【{nm(game, 'dmg_square')}】：阿乙、伯一、伯二在同一个"
          f"{game.registry.group_label('shared_cost')} → 法力代价按人数均摊（出手不摊）。")
    game.use_ability(a2, "dmg_square", 3, [b1])
    print(f"  → 阿乙 法力 {a2.mana}，伯一 法力 {b1.mana}，伯二 法力 {b2.mana}；伯一 命 {b1.hp}")
    game.close_turn(a2)


def demo_freeze_flow_morph(game: Game) -> None:
    section(
        f"验收四：{nm(game, 'disable_abilities')}（暂停/解除）、"
        f"{nm(game, 'move_status')}（搬状态）、{nm(game, 'morph_race')}（到期换回）"
    )
    b1, b2, a2, a3 = (game.find(n) for n in ("伯一", "伯二", "阿乙", "阿丙"))
    print(f"{nm(game, 'morph_race')}已在验收一演示（阿乙 {rn(game, 'race_microlight')}→"
          f"{rn(game, 'race_monster')}，阿乙自己行动完毕时到期换回，先天遗物换回不算丢弃）。")
    game.begin_round()
    game.open_turn(b1)
    print(f"伯一给自己挂一个【{nm(game, 'heal_square')}】→ 伯一身上出现“持续∞”的生命加成状态。")
    game.use_ability(b1, "heal_square", 1, [b1])
    game.close_turn(b1)

    game.open_turn(a3)
    print(f"阿丙对伯一发动【{nm(game, 'disable_abilities')}】，点名停用"
          f"【{nm(game, 'heal_square')}】：该道纹被停用，它带来的效果一起暂停。")
    game.use_ability(a3, "disable_abilities", 1, [b1], params={"abilities": ["heal_square"]})
    game.close_turn(a3)

    game.open_turn(b1)
    print(f"伯一再想发动【{nm(game, 'heal_square')}】→ 已被停用，单据无效，不扣法力、不消耗出手。")
    game.use_ability(b1, "heal_square", 1, [b1])
    game.close_turn(b1)

    game.open_turn(b2)
    print(f"伯二发动【{nm(game, 'move_status')}】，把伯一身上那条“持续∞”状态搬到阿乙："
          "移动原状态对象，不按状态名区分。")
    game.use_ability(b2, "move_status", 1, [b1], params={"receiver": a2})
    game.close_turn(b2)

    game.open_turn(a3)
    print("阿丙用测试用动作解除那条停用状态 → 被停用的道纹恢复可用，被暂停的效果恢复。")
    for status in [s for s in b1.statuses if s.payload.get("disabled")]:
        game.end_status(status, reason="解除停用")
    ability = b1.ability("heal_square")
    print(f"  → 伯一 {nm(game, 'heal_square')} disabled={ability.disabled if ability else None}，"
          f"身上状态：{[s.label() for s in b1.statuses]}")
    game.close_turn(a3)


def demo_rewind(game: Game) -> None:
    section("验收五：倒回到本回合开始（状态还原、代价不退、随机重掷）")
    game.begin_round()
    a1, b3 = game.find("阿甲"), game.find("伯三")
    hp_before, mana_before = a1.hp, b3.mana
    game.open_turn(b3)
    game.use_ability(b3, "random_volley", 3, [a1])
    game.close_turn(b3)
    hp_after, mana_after = a1.hp, b3.mana
    print(f"→ 倒回前：阿甲 命 {hp_before}→{hp_after}，伯三 法力 {mana_before}→{mana_after}")

    game.rewind_to_round_start()
    print(f"→ 倒回后：阿甲 命 {a1.hp}（照账本还原到 {hp_before}），"
          f"伯三 法力 {b3.mana}（付过的代价不退，仍是 {mana_after}）")
    game.open_turn(b3)
    print("→ 同样的动作再走一次：随机结果重掷。")
    game.use_ability(b3, "random_volley", 3, [a1])
    game.close_turn(b3)
    print(f"→ 重掷后：阿甲 命 {a1.hp}（与上一次 {hp_after} 对比即见重掷）")


NEW_ABILITY_FILE = Path(__file__).resolve().parent / "data" / "samples" / "new_ability.json"


def load_new_ability() -> dict[str, Any]:
    """现场新增道纹只写数据：从 JSON 读，不进引擎代码。"""
    return json.loads(NEW_ABILITY_FILE.read_text(encoding="utf-8"))["entry"]


def demo_new_ability_by_data(game: Game) -> None:
    section(
        f"验收六：现场只写数据、不改引擎，新增一个道纹，"
        f"并让它被{nm(game, 'spread_group')}和残韵正常作用"
    )
    reg = game.registry
    spec = reg.install_ability(load_new_ability())
    print("已装数据：", spec.describe())
    print("残韵边（转换）：", reg.resonance_targets("转换", spec.name))

    a1, a2, b1, b2 = (game.find(n) for n in ("阿甲", "阿乙", "伯一", "伯二"))
    game.basic.grant_ability(a1, spec.key, "acquired", who="世界", what="现场写入的新道纹")
    game.begin_round()
    game.open_turn(a1)
    print(f"① 被{nm(game, 'spread_group')}作用：阿甲对伯二发动【{spec.name}】，"
          f"伯二在{game.registry.group_label('spread')}里 → 回复量平分给伯二、伯三。")
    game.use_ability(a1, spec.key, 2, [b2])
    print(f"  → 伯二 命 {b2.hp}，伯三 命 {game.find('伯三').hp}")
    game.close_turn(a1)

    def policy(responder: Character, sheet: Any, options: list[tuple[str, str]]):
        if responder.name != "阿乙":
            return None
        for resonance, name in options:
            if resonance == "转换" and name == spec.name:
                return (resonance, name)
        return None

    game.set_resonance_policy(policy)
    game.open_turn(b1)
    print(f"② 被残韵作用：伯一发动【{nm(game, 'heal_square')}】打向阿乙，阿乙用残韵把它沿"
          f"“转换”边改成【{spec.name}】（X 与目标不变；新道纹是当场只写数据装上的）。")
    game.use_ability(b1, "heal_square", 2, [a2])
    game.close_turn(b1)
    game.set_resonance_policy(None)
    core = [r.durability for r in a2.relics if r.key == "resonance_core"]
    print(f"  → 阿乙 命 {a2.hp}，出手 {a2.actions}，"
          f"{reg.relic('resonance_core').name}耐久 {core}")


ADDED_ACTIONS = [
    "格子读写（set_cell / add_int）：一次改动一条账本，记 before。",
    "付代价（pay）：法力／生命／冷却／属性点，倒回不退。",
    "出手（spend_action / gain_action）：按单个角色记。",
    "生命与状态（change_hp / add_status / remove_status / move_status / set_status_field）。",
    "能力与遗物（grant_ability / remove_ability / set_ability_disabled / grant_relic / set_relic_field）。",
    "组（add_group）：平分效果组、均摊代价组。",
    "随机（draw）：抽数必须进账本，倒回时作废重掷。",
]

def gaps(game: Game) -> list[str]:
    return [
        "平分除不尽的余数归属：本单只说“平分”。我按排队顺序一位一位发余数；"
        "若要“余数给发动者”或“余数丢弃”，改数据口径即可。",
        f"{nm(game, 'morph_race')}写的“先天遗物固定【{game.registry.relic('obsession').name}】”"
        "与《规则正文·种族》的先天遗物表不一致"
        f"（每族各有一件，{rn(game, 'race_npc')} 族没有）。我按《规则正文》的种族表实现，"
        "并把被顶掉的先天遗物标成“保留、到期换回、不算丢弃”。",
        f"{nm(game, 'disable_abilities')}是“持续∞”，规则里没有自然到期。"
        "我用测试用动作 end_status 演示“解除”；正式解除渠道请裁定。",
    ]


def report_gaps(game: Game) -> None:
    section("验收七：只靠现有基本动作拼不出来、本次新加的动作")
    print("现有引擎没有这些，所以我在小样里补了动作（都是基本动作层的通用动词，不含任何名字）：")
    for line in ADDED_ACTIONS:
        print("  -", line)
    print()
    print("拼不出来、需要用户裁定的地方：")
    for line in gaps(game):
        print("  -", line)


def main() -> None:
    game = build()
    section("0. 开局名单（没有主角，所有人都只是格子）")
    for char in game.characters:
        print(" ", char.sheet_line(), "｜能力", char.ability_keys(),
              "｜遗物", [(r.key, r.durability) for r in char.relics])
    demo_order_and_durations(game)
    demo_resonance(game)
    demo_spread_and_shared_cost(game)
    demo_freeze_flow_morph(game)
    demo_rewind(game)
    demo_new_ability_by_data(game)
    report_gaps(game)
    section("附：账本尾 12 笔（每笔都记改前的值）")
    for change in game.ledger.changes[-12:]:
        print(
            f"  #{change.seq} 第{change.round_no}回合 {change.who} {change.what}"
            f"｜{change.target}.{change.field_name}: {change.before} → {change.after}"
            f"｜{'可还原' if change.restorable else '代价不退'}"
        )


if __name__ == "__main__":
    main()
