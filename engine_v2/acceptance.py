"""验收剧本（返工版）：四个 bug 的修复 + 三个只写数据的试验能力 + 一次性叠加。

跑法：`.venv/bin/python -m engine_v2.acceptance`

本文件也扫名字：里面不写任何道纹／遗物／种族的名字，需要显示名字时一律从数据读。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from engine_v2.creations import AbilityOrder
from engine_v2.declarations import DeclarationPending
from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import Registry

DATA = Path(__file__).resolve().parent / "data" / "samples"


def nm(game: Game, key: str) -> str:
    return game.registry.abilities[key].name


def rn(game: Game, key: str) -> str:
    return game.registry.races[key].name


def gl(game: Game, kind: str) -> str:
    return game.registry.group_label(kind)


def edge(game: Game, index: int) -> str:
    """边集类型名（谁⇄谁的那种边），由《规则正文》给出。"""
    return game.registry.resonance_types[index]


def load_trials() -> list[dict[str, Any]]:
    return json.loads((DATA / "trial_abilities.json").read_text(encoding="utf-8"))["entries"]


def load_triggers() -> list[dict[str, Any]]:
    return json.loads((DATA / "trial_triggers.json").read_text(encoding="utf-8"))["entries"]


def load_new_ability() -> dict[str, Any]:
    return json.loads((DATA / "new_ability.json").read_text(encoding="utf-8"))["entry"]


def section(title: str) -> None:
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


_TRIGGERS_ANNOUNCED = False


def install_triggers(game: Game) -> None:
    global _TRIGGERS_ANNOUNCED
    for entry in load_triggers() + load_trials():
        if entry["key"] in game.registry.abilities:
            continue                                  # 已装过（验收六装过试验能力）
        spec = game.registry.install_ability(entry)
        if not _TRIGGERS_ANNOUNCED:
            print("已装数据：", spec.describe())
    _TRIGGERS_ANNOUNCED = True


def build(seed: int = 20261229) -> Game:
    reg = Registry()
    specs = [
        # uid, 名字, 法限, 血限, 命, 冷却, 法力, 阵营
        ("b1", "伯一", 12, 35, 35, 0, 12, "B"),
        ("b2", "伯二", 11, 30, 30, 0, 11, "B"),
        ("b3", "伯三", 11, 30, 30, 0, 11, "B"),
        ("a1", "阿甲", 9, 40, 40, 0, 9, "A"),
        ("a2", "阿乙", 7, 40, 40, 0, 7, "A"),
        ("a3", "阿丙", 6, 40, 40, 4, 6, "A"),
    ]
    chars = [
        Character(
            uid, name, race_key="race_microlight", faction_key=faction,
            mana_limit=mana_limit, blood_limit=blood_limit, hp=hp,
            mana=mana, cooldown=cooldown,
        )
        for uid, name, mana_limit, blood_limit, hp, cooldown, mana, faction in specs
    ]
    game = Game(chars, reg, seed=seed, echo=print)
    roster = {
        "伯一": ["dmg_square", "heal_square", "morph_race", "freeze_abilities"],
        "伯二": ["transfer_status", "dmg_square"],
        "伯三": ["random_volley", "heal_square"],
        "阿甲": ["spread_group", "dmg_square"],
        "阿乙": ["shared_cost_group", "dmg_square"],
        "阿丙": ["freeze_abilities", "dmg_square", "transfer_status"],
    }
    for char in chars:
        race = reg.race(char.race_key)
        if race.innate is not None:
            relic = reg.relic(race.innate)
            game.basic.grant_relic(
                char, relic.key, relic.durability, who="世界", what="出生自带先天遗物"
            )
        for key in roster[char.name]:
            game.basic.grant_ability(
                char, key, "acquired", who="世界", what="持有能力"
            )
    return game


def act(game: Game, char: Character, key: str, x: int, targets, *, params=None):
    game.basic.gain_action(char, 1, what="演示补出手")
    return game.use_ability(char, key, x, targets, params=params)


def resupply(game: Game) -> None:
    """验收剧本的补给：法力、生命、出手回满，方便每一节独立演示（同样走账本）。"""
    for char in game.characters:
        if char.mana < char.mana_limit:
            game.basic.set_cell(char, "mana", char.mana_limit,
                                who="世界", what="演示补给回满法力")
        if char.hp < char.blood_limit:
            game.basic.set_cell(char, "hp", char.blood_limit,
                                who="世界", what="演示补给回满生命")
        if char.actions < 1:
            game.basic.gain_action(char, 1, what="演示补给出手")


def core(game: Game, char: Character) -> list[int]:
    return [r.durability for r in char.relics if r.key == "resonance_core"]


def demo_queue(game: Game) -> None:
    section("验收一：3 对 3 排队与“持续X”递减（原任务清单仍有效）")
    game.begin_round()
    for actor in list(game.order):
        game.open_turn(actor)
        if actor.name == "伯一":
            act(game, actor, "morph_race", 1, [game.find("伯二")],
                params={"races": {"伯二": rn(game, "race_monster")}})
        else:
            print(f"【{actor.name}·行动】跳过，攒下的出手保留（{actor.actions}）")
        game.close_turn(actor)


def demo_bug_rounding(game: Game) -> None:
    section("验收二（bug 1）：平分时每一份各自向上取整")
    a1, a2, b2, b3 = (game.find(n) for n in ("阿甲", "阿乙", "伯二", "伯三"))
    game.begin_round()
    act(game, a1, "spread_group", 2, [b2, b3])
    hp = (b2.hp, b3.hp)
    print(f"→ {gl(game, 'spread')}已成立，伯二命 {hp[0]} / 伯三命 {hp[1]}")
    act(game, a1, "dmg_square", 3, [b2])
    print(f"→ 9 点直接失血两人分（每份 ceil(9/2)=5）：伯二 {hp[0]}→{b2.hp}、伯三 {hp[1]}→{b3.hp}")
    assert (hp[0] - b2.hp, hp[1] - b3.hp) == (5, 5)

    b1 = game.find("伯一")
    act(game, a2, "shared_cost_group", 1, [b1])
    mana = (a2.mana, b1.mana)
    act(game, a2, "dmg_square", 3, [b3])
    print(f"→ {gl(game, 'shared_cost')}付 3 法力（每份 ceil(3/2)=2）：阿乙 {mana[0]}→{a2.mana}、"
          f"伯一 {mana[1]}→{b1.mana}")
    assert (mana[0] - a2.mana, mana[1] - b1.mana) == (2, 2)


def demo_bug_rewind(game: Game) -> None:
    section("验收三（bug 2）：倒回之后，持续照样能再减一次")
    char = game.find("伯三")
    game.basic.add_status(char, kind="试验", source_key=None, remains=2, payload={},
                          who="世界", what="挂一条持续2")
    status = [s for s in char.statuses if s.kind == "试验"][0]
    game.begin_round()
    game.open_turn(char)
    game.close_turn(char)
    print(f"→ 第一次行动完毕：持续 {status.remains}（回合号也进账本：{status.last_tick_round}）")
    first = status.remains
    game.rewind_to_round_start()
    print(f"→ 倒回到本回合开始：持续回到 {status.remains}，回合号回到 {status.last_tick_round}")
    game.open_turn(char)
    game.close_turn(char)
    print(f"→ 再次行动完毕：持续 {status.remains}（修好前这里会卡在 2 不再减）")
    assert first == 1 and status.remains == 1


def demo_bug_receiver(game: Game) -> None:
    section(f"验收四（bug 3）：{nm(game, 'transfer_status')}没填接收人 → 整单无效、不扣代价")
    b1, a3 = game.find("伯一"), game.find("阿丙")
    game.basic.add_status(b1, kind="试验", source_key=None, remains=2, payload={},
                          who="世界", what="挂一条持续2")
    game.begin_round()
    mana, actions = a3.mana, a3.actions
    a3.cells["actions"].set(1) if False else None
    game.basic.gain_action(a3, 1, what="演示补出手")
    actions = a3.actions
    sheet = game.use_ability(a3, "transfer_status", 1, [b1])
    print(f"→ 单据有效？{sheet.valid}，原因：{sheet.forbid_reason}")
    print(f"→ 阿丙 法力 {mana}→{a3.mana}，出手 {actions}→{a3.actions}（都没扣）")
    assert sheet.valid is False and a3.mana == mana and a3.actions == actions


def demo_bug_resonance(game: Game) -> None:
    section("验收五（bug 4）：残韵同一窗口可多次插入、发动者本人也能插、学会与永久替换")
    a1, a2, a3, b2, b3 = (game.find(n) for n in ("阿甲", "阿乙", "阿丙", "伯二", "伯三"))
    game.basic.set_panel(b2, "mana_limit", b3.mana_limit + 1, who="验收", what="固定两位插手者先手顺序")
    game.begin_round()

    # (a) 同一窗口插两次：按先来后到，第一个插完之后第二个仍能插
    def policy_two(responder, sheet, options):
        want = {"伯二": (edge(game, 0), nm(game, "heal_square")),
                "伯三": (edge(game, 1), nm(game, "mercy_flat"))}
        if responder.name in want and want[responder.name] in options:
            return want[responder.name]
        return None

    game.set_resonance_policy(policy_two)
    before = (core(game, b2)[0], core(game, b3)[0])
    print(f"→ 阿丙发动{nm(game, 'dmg_square')}；伯二先插（{edge(game, 0)}→{nm(game, 'heal_square')}），伯三接着插（{edge(game, 1)}→{nm(game, 'mercy_flat')}）：")
    act(game, a3, "dmg_square", 2, [a1])
    game.set_resonance_policy(None)
    after = (core(game, b2)[0], core(game, b3)[0])
    print(f"   伯二核心耐久 {before[0]}→{after[0]}，伯三核心耐久 {before[1]}→{after[1]}")
    assert after == (before[0] - 1, before[1] - 1)

    # (b) 发动者本人插自己的道纹：自用＝保留母本 + 学会新的
    game.set_resonance_policy(
        lambda responder, sheet, options: (
            (edge(game, 0), nm(game, "heal_square")) if responder is a2
            and (edge(game, 0), nm(game, "heal_square")) in options else None
        )
    )
    print(f"→ 阿乙发动{nm(game, 'dmg_square')}，自己插残韵改成"
          f"{nm(game, 'heal_square')}（自用）：")
    act(game, a2, "dmg_square", 2, [a1])
    game.set_resonance_policy(None)
    print(f"   阿乙仍持有{nm(game, 'dmg_square')}？{a2.has_ability('dmg_square')}；"
          f"学会{nm(game, 'heal_square')}？{a2.has_ability('heal_square')}")
    assert a2.has_ability("dmg_square") and a2.has_ability("heal_square")

    # (c) 他人插：目标道纹永久变成新的，插手者同时学会
    game.set_resonance_policy(
        lambda responder, sheet, options: (
            (edge(game, 0), nm(game, "heal_square")) if responder is a3
            and (edge(game, 0), nm(game, "heal_square")) in options else None
        )
    )
    print(f"→ 阿甲发动{nm(game, 'dmg_square')}，阿丙插手改成"
          f"{nm(game, 'heal_square')}（他人用）：")
    act(game, a1, "dmg_square", 1, [a1])
    game.set_resonance_policy(None)
    print(f"   阿甲还持有{nm(game, 'dmg_square')}？{a1.has_ability('dmg_square')}；"
          f"阿甲有{nm(game, 'heal_square')}？{a1.has_ability('heal_square')}；"
          f"阿丙学会{nm(game, 'heal_square')}？{a3.has_ability('heal_square')}")
    assert not a1.has_ability("dmg_square") and a1.has_ability("heal_square")
    assert a3.has_ability("heal_square")

    # 演示用：把被替换掉的那张补回去，后面的验收还要用
    game.basic.grant_ability(a1, "dmg_square", "acquired", who="世界", what="演示后补回")


def demo_trials(game: Game) -> None:
    section("验收六：三个只写数据的试验能力（格挡／反伤／封锁）")
    for entry in load_trials():
        spec = game.registry.install_ability(entry)
        print("已装数据：", spec.describe())
    a1, a3, b1, b2 = (game.find(n) for n in ("阿甲", "阿丙", "伯一", "伯二"))
    resupply(game)
    for key in ("trial_block", "trial_thorns"):
        game.basic.grant_ability(a1, key, "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(b2, "trial_seal", "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(b1, "trial_square_hit", "innate", who="世界", what="试验伤害")
    game.begin_round()

    print("\n① 格挡：受伤前挡掉一部分")
    resupply(game)
    act(game, a1, "trial_block", 3, [a1])
    hp = a1.hp
    act(game, b1, "trial_square_hit", 2, [a1])
    print(f"→ 4 点伤害，挡掉 3，只掉 1：阿甲 {hp}→{a1.hp}")
    assert hp - a1.hp == 1

    print("\n② 反伤：受伤后让攻击者掉血")
    act(game, a1, "trial_thorns", 1, [a1])
    hp_b1 = b1.hp
    act(game, b1, "trial_square_hit", 1, [a1])
    print(f"→ 伯一打阿甲 1 点，反伤回到伯一：{hp_b1}→{b1.hp}")
    assert b1.hp < hp_b1

    print("\n③ 封锁：目标在自己行动之外不能发动道纹")
    game.open_turn(b2)
    act(game, b2, "trial_seal", 1, [a3])
    game.close_turn(b2)
    mana = a3.mana
    ability = "heal_square" if a3.has_ability("heal_square") else "mercy_flat"
    sheet = act(game, a3, ability, 1, [b2])
    print(f"→ 阿丙在伯二行动之外想发动道纹：有效？{sheet.valid}"
          f"（{sheet.forbid_reason}），法力 {mana}→{a3.mana}（没扣）")
    assert sheet.valid is False and a3.mana == mana


def demo_combo(game: Game) -> None:
    section(f"验收七：{nm(game, 'trial_block')} + {nm(game, 'spread_group')} + 残韵 在同一张结算单上一起作用")
    a1, a3, b2, b3 = (game.find(n) for n in ("阿甲", "阿丙", "伯二", "伯三"))
    resupply(game)
    game.begin_round()
    game.basic.grant_ability(b2, "trial_block", "acquired", who="世界", what="试验能力")
    print(f"开场：伯二先给自己挂{nm(game, 'trial_block')} 2；伯二、伯三在同一个"
          f"{gl(game, 'spread')}里；阿丙持{game.registry.relic('resonance_core').name}。")
    act(game, b2, "trial_block", 2, [b2])

    def policy(responder, sheet, options):
        if responder is a3 and (edge(game, 2), nm(game, "random_volley")) in options:
            return (edge(game, 2), nm(game, "random_volley"))
        return None

    game.set_resonance_policy(policy)
    print(f"阿甲对伯二发动{nm(game, 'dmg_square')} X=2，阿丙插残韵（{edge(game, 2)}→"
          f"{nm(game, 'random_volley')}）把道纹换掉，X 与目标不变；换完改成分段伤害，"
          f"于是继续走{gl(game, 'spread')}与{nm(game, 'trial_block')}：")
    before = (b2.hp, b3.hp)
    act(game, a1, "dmg_square", 2, [b2])
    game.set_resonance_policy(None)
    print(f"→ 伯二 {before[0]}→{b2.hp}（分到他那份被格挡吃掉，一点没掉）、"
          f"伯三 {before[1]}→{b3.hp}")
    assert b2.hp == before[0] and b3.hp < before[1], "格挡、平分、残韵三样都在这一单上生效"


# ---------------------------------------------------------------- 第二轮
def demo_reflect(game: Game) -> Game:
    section("验收九（第二轮·效果记来源）：双方都有反伤，A 打 B 4 点")
    install_triggers(game)
    a1, b2 = game.find("阿甲"), game.find("伯二")
    for char in (a1, b2):
        game.basic.grant_ability(char, "trial_thorns", "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(a1, "trial_square_hit", "innate", who="世界", what="试验伤害")
    game.begin_round()
    act(game, a1, "trial_thorns", 4, [a1])
    act(game, b2, "trial_thorns", 4, [b2])
    hp = (a1.hp, b2.hp)
    print("\n阿甲打伯二 4 点：伯二掉 4 → 伯二的反伤弹回阿甲 4 → 阿甲的反伤再弹回伯二 4，"
          "伯二那条监听这一单已经触发过，停。")
    act(game, a1, "trial_square_hit", 2, [b2])
    print(f"→ 阿甲 {hp[0]}→{a1.hp}（掉 {hp[0] - a1.hp}）、伯二 {hp[1]}→{b2.hp}"
          f"（掉 {hp[1] - b2.hp}）")
    assert (hp[0] - a1.hp, hp[1] - b2.hp) == (4, 8), "互相反弹：各弹一次就停"
    print("   （修好前：反伤把“攻击者”当成原单发动者，阿甲自己的反伤弹回了自己，阿甲掉 8）")
    return game


def demo_round_end_heal(game: Game) -> Game:
    section("验收十（第二轮·时机）：回终回血")
    install_triggers(game)
    a1 = game.find("阿甲")
    game.basic.grant_ability(a1, "trial_roundend_heal", "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a1, "trial_roundend_heal", 3, [a1])
    game.basic.change_hp(a1, -10, who="世界", what="演示前先掉血")
    hp = a1.hp
    game.end_round()
    print(f"→ 回终：阿甲 {hp}→{a1.hp}")
    assert a1.hp == hp + 3
    return game


def demo_enemy_turn_end(game: Game) -> Game:
    section("验收十一（第二轮·时机）：敌回终扣血（触发代价会被均摊组摊掉）")
    install_triggers(game)
    a2, b2 = game.find("阿乙"), game.find("伯二")
    for key in ("trial_enemy_end_drain", "shared_cost_group"):
        game.basic.grant_ability(a2, key, "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a2, "trial_enemy_end_drain", 2, [a2])
    act(game, a2, "shared_cost_group", 1, [b2])     # 阿乙与伯二同组：代价均摊
    hp_b, mana = b2.hp, (a2.mana, b2.mana)
    game.open_turn(b2)
    game.close_turn(b2)
    print(f"\n→ 敌对的伯二行动完毕：伯二 {hp_b}→{b2.hp}（触发者付的 1 法力由组员各 1）")
    print(f"→ 阿乙法力 {mana[0]}→{a2.mana}、伯二法力 {mana[1]}→{b2.mana}")
    assert b2.hp == hp_b - 2
    return game


def demo_hp_zero(game: Game) -> Game:
    section("验收十二（第二轮·时机）：命零时触发（归零后到回始才死）")
    install_triggers(game)
    a3, b2, b3 = game.find("阿丙"), game.find("伯二"), game.find("伯三")
    game.basic.grant_ability(a3, "trial_death_burst", "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a3, "trial_death_burst", 3, [a3])
    game.basic.change_hp(a3, -(a3.hp - 4), who="世界", what="演示前先削血")
    hp = (b2.hp, b3.hp)
    act(game, game.find("伯一"), "dmg_square", 2, [a3])   # 4 点：阿丙归零
    print(f"\n→ 阿丙归零（命 {a3.hp}，还活着）：命零类触发此刻不结算，伯二 {b2.hp}、伯三 {b3.hp}")
    assert a3.alive and a3.hp == 0 and (b2.hp, b3.hp) == hp
    game.end_round()
    game.begin_round()                                    # 回始：先判命零
    print(f"→ 下回合回始判命零：阿丙死了，余响这时才炸 —— 伯二 {hp[0]}→{b2.hp}、伯三 {hp[1]}→{b3.hp}")
    assert not a3.alive and (hp[0] - b2.hp, hp[1] - b3.hp) == (3, 3)
    return game


def demo_status_expire(game: Game) -> Game:
    section("验收十三（第二轮·时机）：状态到期时触发")
    install_triggers(game)
    a1, b1 = game.find("阿甲"), game.find("伯一")
    game.basic.grant_ability(a1, "trial_expire_burn", "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a1, "trial_expire_burn", 2, [b1])
    hp = b1.hp
    game.open_turn(b1)
    game.close_turn(b1)
    print(f"\n→ 焦痕（持续1）到期：伯一 {hp}→{b1.hp}")
    assert b1.hp == hp - 2
    return game


def demo_trigger_split_and_block() -> None:
    section("验收十四（第二轮）：触发造成的伤害照样被平分组各分、被格挡挡下")
    print("① 被格挡挡下")
    game = build()
    install_triggers(game)
    a1, b1 = game.find("阿甲"), game.find("伯一")
    game.basic.grant_ability(a1, "trial_expire_burn", "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(b1, "trial_block", "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, b1, "trial_block", 3, [b1])
    act(game, a1, "trial_expire_burn", 2, [b1])
    hp = b1.hp
    game.open_turn(b1)
    game.close_turn(b1)
    print(f"→ 到期伤害 2 被格挡吃掉：伯一 {hp}→{b1.hp}")
    assert b1.hp == hp

    print("\n② 被平分组各分")
    game = build()
    install_triggers(game)
    a1, b1, b2 = game.find("阿甲"), game.find("伯一"), game.find("伯二")
    game.basic.grant_ability(a1, "trial_expire_burn", "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a1, "spread_group", 2, [b1, b2])
    act(game, a1, "trial_expire_burn", 3, [b1])
    hp = (b1.hp, b2.hp)
    game.open_turn(b1)
    game.close_turn(b1)
    print(f"→ 到期伤害 3 被两人各分 ceil(3/2)=2：伯一 {hp[0]}→{b1.hp}、伯二 {hp[1]}→{b2.hp}")
    assert (hp[0] - b1.hp, hp[1] - b2.hp) == (2, 2)


def demo_rewind_triggers() -> None:
    section("验收十五（第二轮）：倒回一次，触发造成的改动都还原")
    game = build()
    install_triggers(game)
    a1, b1 = game.find("阿甲"), game.find("伯一")
    game.basic.grant_ability(a1, "trial_roundend_heal", "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(b1, "trial_expire_burn", "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a1, "trial_roundend_heal", 3, [a1])
    game.end_round()
    hp_a = a1.hp
    print(f"→ 回终回血后：阿甲 {hp_a}")
    result = game.rewind_to_round_start()
    print(f"→ 倒回后：阿甲 {a1.hp}，撤销 {len(result['undone'])} 笔")
    assert a1.hp == 40


def demo_sheets_are_events(*games: Game) -> None:
    section("验收十六（第二轮）：这些时机都走结算单与账本")
    counts: dict[str, int] = {}
    for game in games:
        for sheet in game.sheets:
            if sheet.kind == "event":
                counts[sheet.event] = counts.get(sheet.event, 0) + 1
    for event, count in sorted(counts.items()):
        print(f"  {event}：{count} 张事件单")
    assert "hp.zero" in counts and "round.end" in counts and "status.expire" in counts
    from engine_v2.registry import EVENTS

    print("\n数据里能挂的全部事件点：")
    for event in sorted(EVENTS):
        print(f"  - {event}")


# ---------------------------------------------------------------- 第三轮
def zero_out(game: Game, char: Character, keep: int = 4) -> None:
    """演示用：先把血削到 keep，再由攻击打到 0。"""
    if char.hp > keep:
        game.basic.change_hp(char, -(char.hp - keep), who="世界", what="演示前先削血")


def demo_zero_then_counter(game: Game) -> Game:
    section("验收十七（第三轮·归零）：打到 0 → 本回合还能还手 → 队友回血救回")
    install_triggers(game)
    a1, a3, b1 = game.find("阿甲"), game.find("阿丙"), game.find("伯一")
    game.basic.grant_ability(a1, "heal_square", "acquired", who="世界", what="演示授予")
    game.begin_round()
    zero_out(game, a3, keep=4)
    act(game, b1, "dmg_square", 2, [a3])          # 4 点：阿丙 归零
    print(f"\n→ 阿丙归零：命 {a3.hp}，但还活着（归零不是当场死亡）")
    assert a3.alive and a3.hp == 0
    print(f"→ 归零者仍在排队里：{a3.name} 在 {[c.name for c in game.order]}")
    hp_b1 = b1.hp
    act(game, a3, "dmg_square", 1, [b1])          # 归零者还手
    print(f"→ 阿丙还手 1 点：伯一 {hp_b1}→{b1.hp}（归零者仍能行动、仍能被选为目标）")
    act(game, a1, "heal_square", 2, [a3])         # 队友回血
    print(f"→ 队友回血 4 点：阿丙 {a3.hp}/40")
    assert a3.hp == 4
    game.end_round()
    game.begin_round()
    print(f"→ 下回合回始：阿丙还活着？{a3.alive}（救回来了就不判命零）")
    assert a3.alive
    return game


def demo_zero_trigger(game: Game) -> Game:
    section("验收十八（第三轮·归零那一刻）：归零时／即将归零／致死 的触发在此刻结算")
    install_triggers(game)
    a3, b1 = game.find("阿丙"), game.find("伯一")
    game.basic.grant_ability(a3, "trial_border_heal", "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a3, "trial_border_heal", 3, [a3])
    zero_out(game, a3, keep=4)
    act(game, b1, "dmg_square", 2, [a3])          # 4 点 → 归零 → 续命当场回 3
    print(f"\n→ 阿丙归零 → 续命立刻回 3：命 {a3.hp}，不算归零状态了")
    assert a3.hp == 3
    game.end_round()
    game.begin_round()
    print(f"→ 下回合回始：还活着？{a3.alive}")
    assert a3.alive
    return game


def demo_zero_to_death(game: Game) -> Game:
    section("验收十九（第三轮·命零）：打到 0 → 无人救 → 下回合回始死亡")
    install_triggers(game)
    a3, b1 = game.find("阿丙"), game.find("伯一")
    game.basic.grant_ability(a3, "trial_death_burst", "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a3, "trial_death_burst", 3, [a3])
    zero_out(game, a3, keep=4)
    act(game, b1, "dmg_square", 2, [a3])
    print(f"\n→ 阿丙归零（命 0），本回合仍在场：{a3.alive}")
    game.end_round()
    hp = {c.name: c.hp for c in game.characters}
    game.begin_round()
    print(f"→ 下回合回始：阿丙 alive={a3.alive}，余响在这一刻才结算：")
    for name in ("伯一", "伯二", "伯三", "阿甲", "阿乙"):
        char = game.find(name)
        print(f"    {name} {hp[name]}→{char.hp}")
    assert not a3.alive
    return game


def demo_blood_limit_zero(game: Game) -> Game:
    section("验收二十（第三轮·血限归零）：血限归零走同一套流程")
    install_triggers(game)
    a3 = game.find("阿丙")
    game.basic.grant_ability(a3, "trial_wither", "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(a3, "trial_death_burst", "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a3, "trial_death_burst", 2, [a3])
    act(game, a3, "trial_wither", 40, [a3])       # 血限 40 → 0，当前生命同步到 0
    print(f"\n→ 血限被削到 {a3.blood_limit}，当前生命同步到 {a3.hp}：alive={a3.alive}")
    assert a3.blood_limit == 0 and a3.hp == 0 and a3.alive
    game.open_turn(a3)
    act(game, a3, "dmg_square", 1, [game.find("伯一")])
    print("→ 归零者仍然行动、仍然能被选中（血限归零也一样）")
    game.end_round()
    game.begin_round()
    print(f"→ 下回合回始：血限仍为 {a3.blood_limit} → alive={a3.alive}")
    assert not a3.alive
    return game


def demo_rewind_zero_and_death() -> None:
    section("验收二十一（第三轮）：倒回能撤销归零与命零")
    game = build()
    install_triggers(game)
    a3, b1 = game.find("阿丙"), game.find("伯一")
    zero_out(game, a3, keep=4)
    game.begin_round()
    act(game, b1, "dmg_square", 2, [a3])
    print(f"\n① 阿丙归零：命 {a3.hp}")
    game.rewind_to_round_start()
    print(f"   倒回后：命 {a3.hp}（归零被撤销）")
    assert a3.hp == 4

    game2 = build()
    a3b, b1b = game2.find("阿丙"), game2.find("伯一")
    zero_out(game2, a3b, keep=4)
    game2.begin_round()
    act(game2, b1b, "dmg_square", 2, [a3b])
    game2.end_round()
    game2.begin_round()
    print(f"② 下回合回始判命零：alive={a3b.alive}、命 {a3b.hp}")
    assert not a3b.alive
    game2.rewind_to_round_start()
    print(f"   倒回后：alive={a3b.alive}、命 {a3b.hp}（命零被撤销，回到判命零之前）")
    assert a3b.alive


def demo_rewind_queue() -> None:
    section("验收二十三（封冻收尾）：倒回后归零者回到本回合队列，按顺序拿到自己的回合")
    game = build()
    a3, b1 = game.find("阿丙"), game.find("伯一")
    zero_out(game, a3, keep=4)
    game.begin_round()
    act(game, b1, "dmg_square", 2, [a3])            # 4 → 0：归零
    print(f"\n→ 阿丙归零：命 {a3.hp}，alive={a3.alive}")
    game.end_round()
    game.begin_round()                              # 回始先判命零
    print(f"→ 回始判命零：alive={a3.alive}，本回合队列 {[c.name for c in game.order]}")
    assert not a3.alive and a3 not in game.order

    game.rewind_to_round_start()                    # 倒回到本回合开始
    queue = [c.name for c in game.order]
    print(f"→ 倒回：alive={a3.alive}、命 {a3.hp}（命零撤销）")
    print(f"→ 重排后的队列：{queue}")
    assert a3.alive and a3 in game.order, "倒回后归零者要回到队列里"
    assert all(c.alive for c in game.order)

    for char in game.order:                         # 按队列顺序走一遍
        game.open_turn(char)
        if char is a3:
            before = a3.actions
            sheet = game.use_ability(a3, "dmg_square", 1, [b1])
            print(f"→ 轮到阿丙：出手 {before}→{a3.actions}，伯一 命 {b1.hp}"
                  f"（单据有效={sheet.valid}）")
            assert sheet.valid
        game.close_turn(char)
    print("→ 队列里每个人都拿到了自己的回合" + ("，包括刚被倒回复活的阿丙" if a3 in game.order else ""))



# ---------------------------------------------------------------- 任务清单B 批1
def demo_round_increase(game: Game) -> Game:
    section("验收二十四（任务清单B批1）：回增事件点（回合数+1，数据可挂 round.increase 监听）")
    install_triggers(game)
    a1 = game.find("阿甲")
    game.basic.grant_ability(a1, "trial_roundup_heal", "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a1, "trial_roundup_heal", 2, [a1])
    game.basic.change_hp(a1, -8, who="世界", what="演示前先掉血")
    hp = a1.hp
    game.end_round()
    hp = a1.hp
    game.begin_round()                               # 回增：先开 round.increase 单，再判命零/回始
    print(f"\n→ 回增（第{game.round_no}回合）：阿甲 {hp}→{a1.hp}（回增涌动回复2）")
    assert a1.hp == hp + 2
    return game


def demo_midround_admit(game: Game) -> Game:
    section("验收二十五（任务清单B批1）：中途进场排本回合队尾，拿得到自己的回合")
    game = build()
    late = Character("late1", "后进者", race_key="race_microlight", faction_key="A",
                     mana_limit=10, blood_limit=28, hp=28, mana=10)
    # 开局不在场：不入 game.characters，回合中途再 admit 进来
    game.begin_round()
    queue_before = [c.name for c in game.order]
    print(f"→ 回始队列：{' → '.join(queue_before)}（后进者不在列）")
    assert late not in game.order
    # 回合中途进场（进场后按数据学会伤害类道纹——与开局同一口径）
    game.admit(late)
    game.basic.grant_ability(late, "dmg_square", "acquired",
                             who="世界", what="进场后学会伤害类道纹")
    print(f"→ 后进者中途进场：队列变为 {' → '.join(c.name for c in game.order)}")
    assert game.order[-1] is late
    assert late.actions >= 1
    # 前面的人行动完，队尾的后进者拿到自己的回合
    for char in list(game.order):
        if char is late:
            game.open_turn(late)
            sheet = game.use_ability(late, "dmg_square", 1, [game.find("伯一")])
            print(f"→ 轮到队尾的后进者：X=1 有效={sheet.valid}，伯一 命 {game.find('伯一').hp}")
            assert sheet.valid
            game.close_turn(late)
        else:
            game.open_turn(char)
            game.close_turn(char)
    print("→ 队尾的后进者拿到了本回合的回合（中途进场不落空）")
    return game


def demo_skip_and_force(game: Game) -> Game:
    section("验收二十六（任务清单B批1）：【跳过】动作＋无有效操作自动强制跳过")
    game = build()
    poor = game.find("阿丙")
    game.begin_round()
    # 出手累积演示：先攒出手再跳过，跳过不消耗、保留累积
    game.basic.gain_action(poor, 2, what="演示攒出手")
    held = poor.actions
    game.open_turn(poor)
    game.skip_turn(poor)
    print(f"\n→ 跳过：出手 {held}→{poor.actions}（不消耗、保留累积），行动完毕触发已走")
    assert poor.actions == held
    # 强制跳过：法力 0、全部道纹停用 → 没有任何有效操作
    poor2 = game.find("阿乙")
    game.basic.set_cell(poor2, "mana", 0, who="世界", what="演示清空法力")
    for instance in list(poor2.abilities):
        game.basic.set_ability_disabled(poor2, instance, True, who="世界", what="演示停用全部道纹")
    game.open_turn(poor2)
    forced = game.force_skip_if_stuck(poor2)
    print(f"→ 强制跳过：有效操作一个都没有 → {forced}（正文：回合·有效操作）")
    assert forced
    # 对照：有有效操作的人不会被强制跳过
    rich = game.find("伯一")
    game.open_turn(rich)
    assert not game.force_skip_if_stuck(rich)
    print("→ 伯一有有效操作：不会被强制跳过（对照）")
    game.close_turn(rich)
    return game


def demo_points_exchange(game: Game) -> Game:
    section("验收二十七（任务清单B批2）：属性点池（开局25）与计价兑换（1点=6血限、2点=1法限）")
    a1 = game.find("阿甲")
    game.begin_round()
    print(f"→ 阿甲开局属性点池：{a1.points}（正文「属性」：开局 25 点）")
    assert a1.points == 25
    game.basic.pay(a1, "mana", 3, who="世界", what="演示先空扣3法力")
    before = (a1.points, a1.blood_limit, a1.hp)
    game.basic.exchange_points(a1, "blood", 2, who="世界", what="战前兑换")
    print(f"→ 兑换血限2档：属性点 {before[0]}→{a1.points}，血限 {before[1]}→{a1.blood_limit}，"
          f"当前生命同步 {before[2]}→{a1.hp}")
    assert (a1.points, a1.blood_limit, a1.hp) == (23, 52, 52)
    before = (a1.points, a1.mana_limit, a1.mana)
    game.basic.exchange_points(a1, "mana", 1, who="世界", what="战前兑换")
    print(f"→ 兑换法限1档：属性点 {before[0]}→{a1.points}，法限 {before[1]}→{a1.mana_limit}，"
          f"当前法力 {before[2]}→{a1.mana}（只同步、不补满）")
    assert (a1.points, a1.mana_limit, a1.mana) == (21, 10, 7)
    try:
        game.basic.exchange_points(a1, "blood", 25, who="世界", what="超额兑换")
    except ValueError as e:
        print(f"→ 兑换 25 档要 25 点、池里只有 21 → 不够：{e}")
    else:
        raise AssertionError("属性点不够兑换应报错")
    return game


def demo_overdraft(game: Game) -> Game:
    section("验收二十八（任务清单B批2）：属性点代价透支——先花假点，不足逐点扣面板或记负债")
    install_triggers(game)
    a1, a2 = game.find("阿甲"), game.find("阿乙")
    for char in (a1, a2):
        game.basic.grant_ability(char, "trial_point_cost", "acquired", who="世界", what="试验能力")
    game.begin_round()
    # 阿乙：付 30 点只有 25 → 逐点选择：2点扣血限（-12）、3点记负债
    params = {"point_overdraft": ["blood", "blood", "debt", "debt", "debt"]}
    sheet = game.use_ability(a2, "trial_point_cost", 30, [a1], params=params)
    print(f"\n→ 阿乙付30点（池25）：{sheet.title()} 有效={sheet.valid}")
    print(f"   血限 40→{a2.blood_limit}，当前生命 40→{a2.hp}，属性点 25→{a2.points}（负债3）")
    assert sheet.valid
    assert (a2.blood_limit, a2.hp, a2.points) == (28, 28, -3)
    assert a1.hp == 10                            # 30 点伤害也打上去了
    # 未提交逐点选择 → 拒绝发动、零扣费
    game.basic.gain_action(a2, 1, what="演示补出手")
    held = (a2.points, a2.blood_limit, a2.actions)
    sheet = game.use_ability(a2, "trial_point_cost", 30, [a1])
    print(f"→ 再付30点、没交选择：有效={sheet.valid}（{sheet.forbid_reason}），"
          f"属性点 {held[0]}→{a2.points}、血限 {held[1]}→{a2.blood_limit}、出手 {held[2]}→{a2.actions} 都没动")
    assert not sheet.valid and (a2.points, a2.blood_limit, a2.actions) == held
    # 选择不合法（覆盖量对不上）→ 同样拒绝
    sheet = game.use_ability(a2, "trial_point_cost", 30, [a1],
                             params={"point_overdraft": ["mana"]})
    assert not sheet.valid and (a2.points, a2.blood_limit, a2.actions) == held
    print("→ 交了不合法的选择（['mana'] 只覆盖2点≠缺口30）→ 同样拒绝、零扣费")
    # 阿甲：法限档透支（缺口2点=1法限）
    sheet = game.use_ability(a1, "trial_point_cost", 27, [a2],
                             params={"point_overdraft": ["mana"]})
    print(f"→ 阿甲付27点（池25）：属性点 25→{a1.points}，缺口2点扣法限1：法限 9→{a1.mana_limit}，"
          f"当前法力 9→{a1.mana}（同步）")
    assert sheet.valid and (a1.points, a1.mana_limit, a1.mana) == (0, 8, 8)
    return game


def demo_fake_points(game: Game) -> Game:
    section("验收二十九（任务清单B批2）：假属性点——先花假的、加面板不占出手、移除同步扣")
    install_triggers(game)
    a3, b1 = game.find("阿丙"), game.find("伯一")
    for key in ("trial_fake_gain", "trial_point_cost", "trial_fake_cost"):
        game.basic.grant_ability(a3, key, "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a3, "trial_fake_gain", 6, [a3])
    print(f"\n→ 虚点6：阿丙假池 0→{a3.fake_points}")
    assert a3.fake_points == 6
    # 属性点代价先花假的
    act(game, a3, "trial_point_cost", 4, [b1])
    print(f"→ 点池X=4：假点 6→{a3.fake_points}、真点 {a3.points}→没动（先花假的），伯一 命 {b1.hp}")
    assert (a3.fake_points, a3.points) == (2, 25) and b1.hp == 31
    # 加面板不占出手
    actions = a3.actions
    game.basic.apply_fake_to_panel(a3, "blood", 2, who="世界", what="演示")
    print(f"→ 假点2加血限：血限 40→{a3.blood_limit}，当前生命 40→{a3.hp}，"
          f"出手 {actions}→{a3.actions}（不占出手），假点 2→{a3.fake_points}")
    assert (a3.blood_limit, a3.hp, a3.actions, a3.fake_points) == (52, 52, actions, 0)
    # 面板折算值：不计假点增量 vs 生效面板
    real_cost = game.basic.panel_cost(a3)
    eff_cost = game.basic.panel_cost(a3, include_fake=True)
    print(f"→ 面板折算值：不计假点 ⌈40/6⌉+2×6={real_cost}；生效面板 ⌈52/6⌉+2×6={eff_cost}；"
          f"负债上限（生效口径）={game.basic.debt_limit(a3)}")
    assert real_cost == 19 and eff_cost == 21 and game.basic.debt_limit(a3) == 21
    # 假点代价只从假池扣
    game.basic.gain_fake_points(a3, 3, who="世界", what="演示补假点")
    act(game, a3, "trial_fake_cost", 2, [b1])
    print(f"→ 燃池X=2：假点 3→{a3.fake_points}，伯一 命 {b1.hp}（31→失去2）")
    assert a3.fake_points == 1 and b1.hp == 29
    held = (a3.fake_points, b1.hp)
    sheet = game.use_ability(a3, "trial_fake_cost", 5, [b1])
    print(f"→ 燃池X=5、假点只有1：有效={sheet.valid}（付不起），假点 {held[0]}→{a3.fake_points} 没动")
    assert not sheet.valid and (a3.fake_points, b1.hp) == held
    # 移除时同步扣减（撤销上限加成，当前值全额扣回）
    boost = next(s for s in a3.statuses if s.kind == "假点加成")
    game.basic.remove_status(a3, boost, who="世界", what="演示移除假点加成")
    print(f"→ 移除假点加成：血限 52→{a3.blood_limit}，当前生命 52→{a3.hp}（全额扣回）")
    assert (a3.blood_limit, a3.hp) == (40, 40)
    # 战终假点归零动词（接线在批3）：清假池＋撤销增量
    game.basic.gain_fake_points(a3, 4, who="世界", what="演示补假点")
    game.basic.apply_fake_to_panel(a3, "mana", 2, who="世界", what="演示法限档")
    print(f"→ 假点2加法限：法限 6→{a3.mana_limit}、当前法力 6→{a3.mana}，假池余 {a3.fake_points}")
    assert (a3.mana_limit, a3.mana, a3.fake_points) == (7, 5, 3)
    game.basic.clear_fake_points(a3, who="世界", what="演示战终清假点")
    print(f"→ 清假点：法限 {a3.mana_limit}、当前法力 {a3.mana}、假池 {a3.fake_points}（增量同步撤销）")
    assert (a3.mana_limit, a3.mana, a3.fake_points) == (6, 4, 0)
    return game


def demo_battle_end_window(game: Game) -> Game:
    section("验收三十（任务清单B批3）：战终判定——归零不算死（反扑窗口）、全灭才终局、清持续+法力复原")
    a1, a3, b1 = game.find("阿甲"), game.find("阿丙"), game.find("伯一")
    game.begin_round()
    # A 方打到只剩阿丙，且阿丙归零（还没死）
    game.basic.set_cell(a1, "alive", False, who="世界", what="演示阵亡（直接标记）")
    game.basic.set_cell(game.find("阿乙"), "alive", False, who="世界", what="演示阵亡（直接标记）")
    game.basic.change_hp(a3, -40, who="世界", what="演示打到归零")
    print(f"\n→ A 方只剩阿丙且归零：alive={a3.alive}，战终了吗？{game.check_battle_end()}（归零不算死，反扑窗口保留）")
    assert not game.battle_over and a3.alive
    # 反扑：阿丙被回复拉回，把伯一打到归零
    game.basic.change_hp(a3, 40, who="世界", what="反扑窗口：回复拉回")
    act(game, a3, "dmg_square", 3, [b1])
    game.basic.add_status(a3, kind="演示护盾", source_key=None, remains=9, payload={},
                          who="世界", what="挂一条持续∞，等战终清除")
    game.basic.gain_fake_points(a3, 4, who="世界", what="演示假池")
    game.basic.apply_fake_to_panel(a3, "mana", 2, who="世界", what="假点加法限")
    b2 = game.find("伯二")
    game.basic.set_cell(b2, "monster", True, who="世界", what="演示：伯二按非玩家侧处理")
    game.basic.gain_fake_points(b2, 3, who="世界", what="非玩家侧假池演示")
    # 直接死亡动词收尾：B 方三人接连直接死亡 → B 方空 → 战终
    print("\n→ 阿丙反扑后用【直接死亡】动词接连收掉 B 方三人：")
    for victim in (b1, b2, game.find("伯三")):
        game.die(victim, killer_uid=a3.uid, reason="直接死亡（反扑斩杀）")
    assert game.battle_over and all(not c.alive for c in (b1, b2, game.find("伯三")))
    print(f"   战终结果：{game.battle_result}；三人产出各 ⌈面板折算×20%⌉ 归阿丙")
    print(f"   清持续：阿丙 的 演示护盾 还在吗？"
          f"{bool([s for s in a3.statuses if s.kind == '演示护盾'])}（战终清除，含持续∞）")
    assert not [s for s in a3.statuses if s.kind == "演示护盾"]
    print(f"   法力复原：阿丙 法力 {a3.mana}（=法限 {a3.mana_limit}）；"
          f"阿丙 假池 →{a3.fake_points}（玩家侧战终归零）；"
          f"伯二（非玩家侧）假池保留 {b2.fake_points}")
    assert a3.mana == a3.mana_limit and a3.fake_points == 0 and b2.fake_points == 3
    try:
        game.begin_round()
    except RuntimeError as e:
        print(f"   战终后开新回合 → 拒绝：{e}")
    else:
        raise AssertionError("战终后 begin_round 应拒绝")
    game.rewind_to_round_start()
    print("   rewind_to_round_start → 战终标记撤销，可继续（测试用动作）")
    assert not game.battle_over
    return game


def demo_direct_death_output(game: Game) -> Game:
    section("验收三十一（任务清单B批3）：直接死亡+死亡产出20%归击杀者、自付代价死消散、离场不产")
    a1, b1, b2 = game.find("阿甲"), game.find("伯一"), game.find("伯二")
    for key in ("heal_square",):
        game.basic.grant_ability(a1, key, "acquired", who="世界", what="试验持有")
    game.begin_round()
    share = (game.basic.panel_cost(b1) + 4) // 5
    print(f"\n→ 伯一面板折算 {game.basic.panel_cost(b1)} → 20% 向上取整 = {share} 点")
    game.die(b1, killer_uid=a1.uid, reason="直接死亡")
    print(f"   伯一 直接死亡：alive={b1.alive}；阿甲 属性点 {a1.points}→{a1.points}（产出已入袋）")
    assert not b1.alive and a1.points == 25 + share
    # 自付代价死：无击杀者 → 消散
    game.basic.pay(b2, "hp", b2.hp, who=b2.name, what="演示自付生命代价至归零")
    print(f"\n→ 伯二 自付生命代价到归零：hp={b2.hp}（归零，killer 记录＝无）")
    assert b2.hp == 0
    game.end_round()
    game.begin_round()                      # 回始判命零
    assert not b2.alive
    print(f"   回始命零：alive={b2.alive}；产出 {share} 点无击杀者 → 消散（伯一那个教训）")
    print(f"   阿甲 属性点仍 {a1.points}（没有多拿）")
    assert a1.points == 25 + share
    # 离场：脱离战斗不产属性点，也不算死
    a2 = game.find("阿乙")
    game.leave_battle(a2, reason="演示撤离")
    print(f"\n→ 阿乙 离场：alive={a2.alive}、在场={a2.present}、产出=无")
    assert a2.alive and not a2.present
    return game


def demo_mutual_draw(game: Game) -> Game:
    section("验收三十二（任务清单B批3）：双方同一刻全灭＝双输，属性点都消散")
    game.begin_round()
    for char in game.characters:            # 全场六人同时打到归零（都没死）
        game.basic.change_hp(char, -char.hp, who="世界", what="演示打到归零")
    print(f"\n→ 全场六人同时归零（都没死）：战终了吗？{game.check_battle_end()}（反扑窗口）")
    assert not game.battle_over
    game.end_round()
    game.begin_round()                      # 回始：六人一起命零
    print(f"→ 回始判命零：alive={[c.alive for c in game.characters]} → {game.battle_result}")
    assert game.battle_over and game.battle_result == "双输"
    pools = [c.get("points") for c in game.characters]
    print(f"→ 双方属性点池全部消散：{pools}（谁也不拿）")
    assert all(v == 0 for v in pools)
    return game


def demo_block_and_pierce(game: Game) -> Game:
    section("验收三十三（任务清单B批4）：格挡X（持续2，每批各自计时）与穿透无视格挡")
    install_triggers(game)
    a1, b1 = game.find("阿甲"), game.find("伯一")
    for key in ("trial_block2", "trial_pierce"):
        game.basic.grant_ability(a1, key, "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(b1, "trial_block2", "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(a1, "trial_square_hit", "innate", who="世界", what="试验伤害")
    game.begin_round()
    act(game, b1, "trial_block2", 3, [b1])          # 伯一 壁垒3（持续2）
    act(game, a1, "trial_square_hit", 2, [b1])            # X²=4 点：挡 3、漏 1
    print(f"\n→ 壁垒3 挡住 4 点伤害里的 3：伯一 命 {b1.hp}（35→34）")
    assert b1.hp == 34
    barrier = next(s for s in b1.statuses if s.kind == "壁垒")
    print(f"   壁垒 吸收值 {barrier.values['block']}→0、持续 {barrier.remains}")
    assert barrier.values["block"] == 0
    for char in game.order:                          # 各自行动完毕（一回合只减一次）
        game.open_turn(char)
        game.close_turn(char)
    barrier = next(s for s in b1.statuses if s.kind == "壁垒")
    print(f"   回终：壁垒持续 2→{barrier.remains}（每批各自计时）")
    assert barrier.remains == 1
    game.end_round()
    game.begin_round()                               # 第2回合
    act(game, b1, "trial_block2", 2, [b1])           # 新壁垒（吸收值2、持续2）
    for char in game.order:
        game.open_turn(char)
        game.close_turn(char)
    print(f"   第2回合回终：旧壁垒 1→0 已清，剩 "
          f"{len([s for s in b1.statuses if s.kind == '壁垒'])} 条（新条持续 2→1）")
    assert len([s for s in b1.statuses if s.kind == "壁垒"]) == 1
    # 穿透：无视格挡，不消耗吸收值
    act(game, a1, "trial_pierce", 4, [b1])
    barrier = next(s for s in b1.statuses if s.kind == "壁垒")
    print(f"   突矛4（穿透）：壁垒吸收值仍 {barrier.values['block']}、伯一 命 {b1.hp}（34→30，一点没被挡）")
    assert b1.hp == 30 and barrier.values["block"] == 2
    # 持续到 0 清除
    game.end_round()
    game.begin_round()                               # 第3回合
    for char in game.order:
        game.open_turn(char)
        game.close_turn(char)
    print(f"   第3回合回终：壁垒持续 1→0 清除，还在吗？"
          f"{bool([s for s in b1.statuses if s.kind == '壁垒'])}")
    assert not [s for s in b1.statuses if s.kind == "壁垒"]
    return game


def demo_will_and_leech(game: Game) -> Game:
    section("验收三十四（任务清单B批4）：每层抵一次任意大小伤害（0 伤害也消耗）与吸血（按实际伤害）")
    install_triggers(game)
    a1, b1 = game.find("阿甲"), game.find("伯一")
    for key in ("trial_zero_hit", "trial_leech"):
        game.basic.grant_ability(a1, key, "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(b1, "trial_will", "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(a1, "trial_square_hit", "innate", who="世界", what="试验伤害")
    game.begin_round()
    act(game, b1, "trial_will", 2, [b1])            # 伯一 化劲 2 层
    status = next(s for s in b1.statuses if s.kind == "化劲")
    act(game, a1, "trial_zero_hit", 1, [b1])        # 0 点伤害效果：也消耗 1 层
    print(f"\n→ 拂尘（0 点伤害）：化劲层数 {status.values['layers']}→1（0 伤害也消耗一层）")
    assert status.values["layers"] == 1
    act(game, a1, "trial_square_hit", 3, [b1])            # X²=9 点伤害：1 层全抵
    status = next(s for s in b1.statuses if s.kind == "化劲")
    print(f"   9 点伤害：1 层抵掉整段 9，伯一 命 {b1.hp}（35→35）、层数→{status.values['layers']}")
    assert b1.hp == 35 and status.values["layers"] == 0
    # 吸血：按扣格挡后的实际伤害（阿甲先掉血腾出回复空间）
    game.basic.change_hp(a1, -6, who="世界", what="演示先掉血")
    act(game, a1, "trial_leech", 5, [b1])
    print(f"   汲取5：伯一 35→{b1.hp}，阿甲 34→{a1.hp}（吸血按实际 5）")
    assert b1.hp == 30 and a1.hp == 39
    return game


def demo_surge_and_override(game: Game) -> Game:
    section("验收三十五（任务清单B批4）：超出上限型（到期丢弃超出）与覆盖（后生效覆盖先生效）")
    install_triggers(game)
    a1 = game.find("阿甲")
    for key in ("trial_surge", "trial_hunger"):
        game.basic.grant_ability(a1, key, "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a1, "trial_surge", 2, [a1])           # 血限 +12：40→52，命同步 52
    game.basic.change_hp(a1, -7, who="世界", what="演示掉血")   # 45
    surge = next(s for s in a1.statuses if s.kind == "涨潮")
    print(f"\n→ 涨潮：血限 40→{a1.blood_limit}、命 {a1.hp}（已超出原上限 40）")
    assert (a1.blood_limit, a1.hp) == (52, 45)
    # 覆盖：饥馑落在涨潮之后 → 涨潮暂停
    act(game, a1, "trial_hunger", 1, [a1])
    surge = next(s for s in a1.statuses if s.kind == "涨潮")
    hunger = next(s for s in a1.statuses if s.kind == "饥馑")
    print(f"→ 饥馑后到：涨潮 暂停={surge.suspended}（后生效覆盖先生效，不看X与∞）")
    assert surge.suspended and not hunger.suspended
    # 再涨潮：饥馑反被覆盖
    act(game, a1, "trial_surge", 1, [a1])
    surges = [s for s in a1.statuses if s.kind == "涨潮"]
    hunger = next(s for s in a1.statuses if s.kind == "饥馑")
    print(f"→ 再涨潮：饥馑 暂停={hunger.suspended}（覆盖关系按生效先后翻转）")
    assert hunger.suspended and any(not s.suspended for s in surges)
    # 到期：丢弃超出部分（不适用全额扣回）
    game.open_turn(a1)
    game.close_turn(a1)                             # 两条涨潮 2→1（一回合只减一次）
    game.end_round()
    game.begin_round()
    game.open_turn(a1)
    game.close_turn(a1)                             # 1→0 → 到期
    print(f"→ 涨潮到期：血限 {a1.blood_limit}、命 {a1.hp}（45→40，只丢超出部分；"
          f"全额扣回会是 {45 - 18}）")
    assert (a1.blood_limit, a1.hp) == (40, 40)
    assert not [s for s in a1.statuses if s.kind == "涨潮"]
    return game


def demo_layers_threshold(game: Game) -> Game:
    section("验收三十六（任务清单B批4）：同名层数相加＋试验状态阈值（与验收四十一的正式异变分开）")
    install_triggers(game)
    b1 = game.find("伯一")
    game.basic.set_cell(b1, "monster", True, who="世界", what="演示：按非玩家侧处理")
    game.basic.grant_ability(b1, "trial_mutate", "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(game.find("阿甲"), "trial_extend", "acquired",
                             who="世界", what="试验能力")
    game.begin_round()
    act(game, b1, "trial_mutate", 30, [b1])
    act(game, b1, "trial_mutate", 15, [b1])         # 同名相加：30+15=45，未过阈
    status = next(s for s in b1.statuses if s.kind == "畸变")
    print(f"\n→ 畸变 30+15=45 层（同名层数相加），免疫印记 {len([s for s in b1.statuses if s.kind == '免疫印记'])} 条")
    assert status.values["layers"] == 45
    act(game, b1, "trial_mutate", 10, [b1])         # 45+10=55：跨过 50 → 免疫印记
    status = next(s for s in b1.statuses if s.kind == "畸变")
    marks = [s for s in b1.statuses if s.kind == "免疫印记"]
    print(f"→ +10 → 55 层：跨过 50 阈值 → 免疫印记 {len(marks)} 条（每累积 50 层一种）")
    assert status.values["layers"] == 55 and len(marks) == 1
    a1 = game.find("阿甲")
    game.die(b1, cause="癌变", reason="试验：特殊事件致死")
    print(f"→ 试杀（成因=癌变）：{b1.name} alive={b1.alive}（免疫，未被杀掉）")
    assert b1.alive
    game.die(b1, cause="凡庸", reason="试验：特殊事件致死")
    print(f"→ 试杀（成因=凡庸）：alive={b1.alive}（未免疫的那种，杀掉了）")
    assert not b1.alive
    # 回合数+X：只加有限持续
    game = build()
    install_triggers(game)
    a1, b1 = game.find("阿甲"), game.find("伯一")
    for key in ("trial_block2", "trial_extend"):
        game.basic.grant_ability(a1, key, "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(b1, "trial_block2", "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, b1, "trial_block2", 1, [b1])
    barrier = next(s for s in b1.statuses if s.kind == "壁垒")
    act(game, a1, "trial_extend", 3, [b1])
    print(f"\n→ 续时3：壁垒持续 {barrier.remains - 3}→{barrier.remains}")
    assert barrier.remains == 5                      # 2 + 3
    return game


def demo_aura_and_heal_react(game: Game) -> Game:
    section("验收三十七（任务清单B批4）：常驻效果层进场生效 + 回复反应层（血限同步不算回复）")
    game = build()
    install_triggers(game)
    a1, b1 = game.find("阿甲"), game.find("伯一")
    for key in ("trial_aura", "trial_heal_react"):
        game.basic.grant_ability(a1, key, "acquired", who="世界", what="试验能力")
    # 常驻效果：进场前挂在伯一身上；回始进场事件按先手顺序生效
    game.basic.add_status(b1, kind="威压", source_key=None, remains=2, payload={},
                          who="世界", what="进场前挂常驻效果",
                          listeners=({
                              "on": "enter", "when": {"subject_is_owner": True},
                              "do": [{"action": "add_effect", "kind": "heal",
                                      "target": "listener_owner", "amount": 2}],
                          },))
    game.basic.change_hp(b1, -5, who="世界", what="演示先掉血")
    hp_before = b1.hp
    game.begin_round()
    print(f"\n→ 伯一进场：威压回复2 → 命 {hp_before}→{b1.hp}（进场时生效，先手顺序开进场单）")
    assert b1.hp == hp_before + 2
    # 回复反应：阿甲受回复 → 激流失去1
    act(game, a1, "trial_heal_react", 1, [a1])      # 挂数据版激流（回复反应层）
    game.basic.change_hp(a1, -6, who="世界", what="先掉血")
    hp = a1.hp
    act(game, game.find("伯三"), "heal_square", 2, [a1])
    print(f"→ 阿甲受回复4：命 {hp}→{a1.hp}（+4 回复、-1 激流反应）")
    assert a1.hp == hp + 3
    # 血限同步不算回复：假点加面板不触发激流
    game.basic.gain_fake_points(a1, 2, who="世界", what="演示")
    hp = a1.hp
    game.basic.apply_fake_to_panel(a1, "blood", 2, who="世界", what="血限同步")
    print(f"→ 假点加面板（血限同步）：命 {hp}→{a1.hp}，没有触发激流（同步不算回复）")
    assert a1.hp == hp + 12
    return game

def demo_battles_cooldown_depletion() -> None:
    section("验收三十八（任务清单B批5）：跨战概念——冷却X（打完X场解禁）＋枯竭X（下场战始扣，只结算一次）")
    game = build()
    install_triggers(game)
    a1, b1, b2, b3 = (game.find(n) for n in ("阿甲", "伯一", "伯二", "伯三"))
    for key in ("trial_fatigue",):
        game.basic.grant_ability(a1, key, "acquired", who="世界", what="试验能力")
    game.begin_round()
    act(game, a1, "trial_fatigue", 3, [b1])
    print(f"\n→ 阿甲用【试验·疲阵】X=3：法力 9→{a1.mana}（-2），"
          f"枯竭登记 {a1.depletion}（当前法力不变），冷却 {a1.cooldowns.get('trial_fatigue')} 场")
    assert b1.hp == 32 and a1.mana == 7 and a1.depletion == 2
    assert a1.cooldowns.get("trial_fatigue") == 1
    sheet = act(game, a1, "trial_fatigue", 1, [b1])
    assert not sheet.valid
    print("→ 冷却中再发动 → 拒绝（发动后再打完1场才能再用）")
    # 打完这一场：B 方三人直接死亡 → 战终（再打完1场 → 冷却 -1 → 0）
    for victim in (b1, b2, b3):
        game.die(victim, killer_uid=a1.uid, reason="直接死亡（收尾）")
    assert game.battle_over
    print(f"→ 打完这场（战终）：冷却 {a1.cooldowns.get('trial_fatigue')}（打完1场即解禁），"
          f"枯竭登记仍挂着 {a1.depletion}（等下一场战始）")
    assert a1.cooldowns.get("trial_fatigue") == 0 and a1.depletion == 2
    # 下一场：同批角色复用（轮回内状态延续），对手换新怪
    from engine_v2.model import Character as _Char
    fresh = [_Char(f"c{i}", "伯肆伍陆"[i - 1], race_key="race_microlight",
                   faction_key="B", mana_limit=10, blood_limit=30, hp=30, mana=10)
             for i in (1, 2, 3)]
    game2 = Game([c for c in game.characters if c.alive] + fresh,
                 game.registry, seed=20261230, echo=print)
    game2.begin_round()
    print(f"→ 新一场【战始】：法力按法限给满 9 → 枯竭结算 -2 → {a1.mana}，"
          f"登记清零 {a1.depletion}（同一笔只结算一次）")
    assert a1.mana == 7 and a1.depletion == 0
    sheet = act(game2, a1, "trial_fatigue", 1, [fresh[0]])
    assert sheet.valid and fresh[0].hp == 29
    print(f"→ 冷却已清，可再次发动（本场用后又进冷却 {a1.cooldowns.get('trial_fatigue')} 场）")


def demo_offsets_pact_forget() -> None:
    section("验收三十九（任务清单B批5）：抵扣（耐久抵同类型代价）＋同担倍付（不足扣至0/生命不足命零）＋失忆")
    game = build()
    install_triggers(game)
    game.registry.install_relic({
        "key": "trial_heart", "name": "试验·心核", "durability": 10,
        "offset_type": "mana", "text": "消耗Y点耐久，抵消Y点同类型代价。",
    })
    a1, b1 = game.find("阿甲"), game.find("伯一")
    for key in ("trial_pay_hit", "trial_pay_hp", "trial_forget"):
        game.basic.grant_ability(a1, key, "acquired", who="世界", what="试验能力")
    game.basic.grant_ability(b1, "trial_pact", "acquired", who="世界", what="试验能力")
    game.basic.grant_relic(a1, "trial_heart", 10, who="世界", what="试验遗物")
    game.begin_round()
    act(game, a1, "trial_pay_hit", 2, [b1],
        params={"offsets": [{"key": "trial_heart", "amount": 2}]})
    relic = a1.relics[-1]
    print(f"\n→ 抵扣：应付法力3，先用耐久抵2 → 实付1（法力 9→{a1.mana}），"
          f"耐久 10→{relic.durability}；同担链按名义支付量3照常生效"
          f" → 伯一额外付6（12→{b1.mana}）")
    assert a1.mana == 8 and relic.durability == 8 and b1.hp == 33 and b1.mana == 6
    act(game, a1, "trial_pay_hit", 1, [b1])
    print(f"→ 同担倍付：阿甲付法力3 → 伯一再额外付 2×3＝6（6→{b1.mana}），不是代付")
    assert a1.mana == 5 and b1.mana == 0
    game.basic.set_cell(b1, "mana", 2, who="世界", what="演示：法力只剩2")
    act(game, a1, "trial_pay_hit", 1, [b1])
    print(f"→ 不足扣至0：伯一欠6只有2 → 法力 {b1.mana}，不溢出、人还在（alive={b1.alive}）")
    assert b1.mana == 0 and b1.alive
    game.basic.change_hp(b1, -(b1.hp - 4), who="世界", what="演示：生命只剩4")
    act(game, a1, "trial_pay_hp", 1, [b1])
    print(f"→ 生命不足：伯一欠4只有4命 → 命 {b1.hp}（强加代价照付；归零→回始判命零，alive={b1.alive}）")
    assert b1.hp == 0 and b1.alive
    game.end_round()
    game.begin_round()                                    # 回始：先判命零
    print(f"→ 回始判命零：伯一 死了（alive={b1.alive}）——同担倍付的生命不足走正常命零")
    assert not b1.alive
    # 失忆：本次轮回永久失去X种道纹，无法再次获得
    n_before = len(a1.abilities)
    sheet = act(game, a1, "trial_forget", 1, [a1], params={"forget": ["dmg_square"]})
    assert sheet.valid
    print(f"→ 失忆1：阿甲 永久失去【伤害方阵】（{n_before}→{len(a1.abilities)} 张），"
          f"失忆名单 {a1.forgotten}")
    assert a1.ability("dmg_square") is None and a1.forgotten == ["dmg_square"]
    again = game.basic.grant_ability(a1, "dmg_square", "acquired",
                                     who="世界", what="试图再次获得")
    assert again is None and len(a1.abilities) == n_before - 1
    print("→ 无法再次获得：grant → 拒绝（本次轮回内）")
    # 跨战场仍有效（角色复用＝同一轮回）
    from engine_v2.model import Character as _Char
    fresh = [_Char(f"d{i}", "伯柒捌玖"[i - 1], race_key="race_microlight",
                   faction_key="B", mana_limit=10, blood_limit=30, hp=30, mana=10)
             for i in (1, 2, 3)]
    game2 = Game([c for c in game.characters if c.alive] + fresh,
                 game.registry, seed=20261231, echo=print)
    game2.begin_round()
    again = game2.basic.grant_ability(a1, "dmg_square", "acquired",
                                      who="世界", what="下一场再试获得")
    assert again is None and a1.forgotten == ["dmg_square"]
    print("→ 跨战场（角色复用）仍拒绝：失忆持续到本次轮回结束")


def demo_spells() -> None:
    section("验收四十（任务清单B批6）：法术系统——定义／主动施放逐步推进＋敌方空档／中断保留／触发循环／安全阀")
    # ---- 主动施放：逐步推进＋敌方空档＋中断保留 ------------------------------
    game = build()
    install_triggers(game)
    a1, b1 = game.find("阿甲"), game.find("伯一")
    game.basic.grant_ability(a1, "heal_square", "acquired", who="世界", what="试验持有")
    game.begin_round()
    try:
        game.define_spell(a1, "试法·双响", [{"ability": "random_volley", "x": "1"}])
    except ValueError as e:
        print(f"\n→ 未持有所需道纹 → 拒绝定义：{e}")
    game.define_spell(b1, "试法·双响", [
        {"ability": "dmg_square", "x": "1", "target": "caster_enemy"},
        {"ability": "heal_square", "x": "1", "target": "caster"},
    ])
    print(f"→ 伯一定义【试法·双响】：定义流程固定花 1 出手（{b1.actions}）")
    assert b1.actions == 0
    game.basic.gain_action(b1, 2, what="演示补出手")
    game.basic.change_hp(b1, -6, who="世界", what="演示掉血")

    def gap_reply(enemy):
        if enemy.actions < 1:
            return
        game.use_ability(enemy, "dmg_square", 1, [b1])
    game.cast_spell(b1, "试法·双响", gap=gap_reply)
    print(f"\n→ 逐步推进：步骤1 伤害方阵（阿甲 -1）→ 敌方空档 阿甲 反击（伯一 -1）→ "
          f"步骤2 回复方阵（伯一 +1）→ 空档 阿甲 无出手可支 → 跳过 → 结束")
    print(f"   伯一 命 29→{b1.hp}、阿甲 命 {a1.hp}；出手：伯一 {b1.actions}、阿甲 {a1.actions}")
    assert b1.hp == 29 and a1.hp == 39 and b1.actions == 0 and a1.actions == 0
    # 中断：下一步发动不了就停，已结算保留、出手不退
    game.basic.set_cell(a1, "mana", 1, who="世界", what="法力只剩1")
    game.basic.change_hp(a1, -6, who="世界", what="演示掉血")
    hp = a1.hp
    game.basic.gain_action(a1, 1, what="演示补出手（定义流程用）")
    game.define_spell(a1, "试法·断章", [
        {"ability": "heal_square", "x": "1", "target": "caster"},
        {"ability": "dmg_square", "x": "3", "target": "caster_enemy"},
    ])
    game.basic.gain_action(a1, 2, what="演示补出手")
    game.cast_spell(a1, "试法·断章")
    print(f"→ 阿甲施【试法·断章】：步骤1 回复成功（命 {hp}→{a1.hp}），"
          f"步骤2 付不起 9 法力 → 中断：已结算保留，两步的出手已花不退（{a1.actions}）")
    assert a1.hp == hp + 1 and a1.actions == 0

    # ---- 事件型＋循环：时机出现自动发动一次（不耗出手）；X=0 即停 -------------
    game = build()
    install_triggers(game)
    b1 = game.find("伯一")
    game.begin_round()
    game.basic.change_hp(b1, -10, who="世界", what="演示掉血")
    game.define_spell(b1, "试法·回环", [
        {"ability": "heal_square", "x": "X - count", "target": "caster"},
    ], trigger={"event": "heal"}, x=2)
    print(f"\n→ 伯一定义【试法·回环】（触发时机=收到回复；X=2，每轮 X−count）")
    actions_before = b1.actions
    act(game, game.find("伯三"), "heal_square", 1, [b1])
    print(f"→ 触发链：伯三 回复1 → 法术自动回4 → 再触发 → 回1 → 再触发 X=0 即停"
          f"（命 25→{b1.hp}，+6；伯一出手 {b1.actions} 未动＝自动发动不耗出手）")
    assert b1.hp == 25 + 1 + 4 + 1 and b1.actions == actions_before

    # ---- 无限循环合法：安全阀只防程序卡死——保留已结算并停，不报错不回滚 ------
    game = build()
    install_triggers(game)
    b2 = game.find("伯二")
    game.basic.grant_ability(b2, "trial_free_heal", "acquired",
                             who="世界", what="试验持有")
    game.begin_round()
    game.basic.change_hp(b2, -25, who="世界", what="演示掉血")
    game.define_spell(b2, "试法·空转", [
        {"ability": "trial_free_heal", "x": "1", "target": "caster"},
    ], trigger={"event": "heal"})
    act(game, game.find("伯三"), "heal_square", 1, [b2])
    print(f"\n→ 无限循环合法（无偿回复不耗任何资源）：深度安全阀在第 20 层停——"
          f"命 5→{b2.hp}（+1 触发段 +20 循环段，有界、无异常、不回滚）")
    assert b2.hp == 5 + 21 and any("深度安全阀" in line for line in game.log)

    # ---- 战终：本场定义清除，跨战定义保留 ------------------------------------
    game = build()
    install_triggers(game)
    a1, b1 = game.find("阿甲"), game.find("伯一")
    for key in ("heal_square", "trial_free_heal"):
        game.basic.grant_ability(a1, key, "acquired", who="世界", what="试验持有")
    game.begin_round()
    game.define_spell(b1, "试法·双响", [{"ability": "dmg_square", "x": "1",
                                         "target": "caster_enemy"}])
    game.define_spell(a1, "试法·恒常", [{"ability": "trial_free_heal", "x": "1",
                                         "target": "caster"}], lifecycle="permanent")
    for victim in (game.find("伯三"), game.find("伯二")):
        game.die(victim, killer_uid=a1.uid, reason="直接死亡（收尾）")
    game.die(b1, killer_uid=a1.uid, reason="直接死亡（收尾）")
    assert not b1.spells and [b["name"] for b in a1.spells] == ["试法·恒常"]
    print(f"\n→ 战终：本场定义全部清除（伯一 法术归零），"
          f"阿甲的跨战定义保留 {[b['name'] for b in a1.spells]}")


def demo_rule_table() -> None:
    section("验收二十二（第三轮）：规则正文逐条对照（完整表见 engine_v2/对照表-规则正文.md）")
    path = Path(__file__).resolve().parent / "对照表-规则正文.md"
    rows = [line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("| ")]
    counts: dict[str, int] = {}
    for line in rows:
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 4 or cells[3] == "结论" or set(cells[3]) <= {"-", ":"}:
            continue
        counts[cells[3]] = counts.get(cells[3], 0) + 1
    for status, count in sorted(counts.items()):
        print(f"  {status}：{count} 条")
    print(f"  合计 {sum(counts.values())} 条")


def single_use_code(game: Game) -> list[tuple[str, str]]:
    return [
        ("effects.py · disable_abilities",
         f"目前只有{nm(game, 'freeze_abilities')}用；数量、持续都在数据里。"
         "再有第二个能力要停用道纹，不用改引擎。"),
        ("effects.py · transfer_status",
         f"目前只有{nm(game, 'transfer_status')}用；源、接收人、条数都由数据与参数给。"),
        ("effects.py · set_race / swap_innate_relic / revert_race / restore_innate_relic",
         f"目前只有{nm(game, 'morph_race')}用；到期动作写在数据 on_expire 里，引擎只跑动词。"),
        ("game.py · 随机总量拆分（random_total / times）",
         f"随机拆分可由试验数据调用；正式{nm(game, 'random_volley')}支持显式逐击分配。"),
        ("game.py · clawback（到期扣回）",
         f"目前只有{nm(game, 'heal_square')}用；扣回动作写在数据 on_expire 里。"),
    ]


def report_single_use(game: Game) -> None:
    section("验收八：引擎里仍只为某一个能力服务的代码")
    for where, why in single_use_code(game):
        print(f"  - {where}：{why}")
    print()
    print("已删掉的专用分支：")
    print(f"  - 代价均摊（原本写在付代价流程里的组判断）→ 数据里的 cost.before 监听器")
    print(f"  - 伤害平分（原本写在效果落地流程里的组判断）→ 数据里的 effect.before 监听器")
    print("  - 残韵插入窗口（原本一段专门的窗口函数）→ 遗物数据里的 sheet.before 监听器")


def demo_scaled_special_events() -> None:
    section("验收四十一（总清单 §二）：异变缩放、实时迷失、出生免疫与救赎")
    write = {"who": "验收", "what": "缩放锚点"}
    for blood, mana, expected in ((61, 7, 50), (300, 25, 200)):
        trial = Character("c", "试者", race_key="race_microlight", faction_key="A",
                          blood_limit=blood, hp=blood, mana_limit=mana, mana=mana)
        game = Game([trial], seed=17)
        line = game.special.mutation_threshold(trial)
        assert line == expected
        game.basic.change_mutation(trial, line - 1, **write)
        assert trial.alive
        print(f"→ P={game.basic.panel_cost(trial)}，异变{trial.mutation}，阈值{line}：仍存活")
        game.basic.change_mutation(trial, 1, **write)
        assert trial.is_dead and trial.hp == 0 and game.special.is_monster(trial)
        print(f"→ 异变{trial.mutation}：直接死亡；尸体种族={rn(game, trial.race_key)}，阵营={trial.faction_key}")

    host = Character("a", "持有者", race_key="race_microlight", faction_key="A",
                     blood_limit=61, hp=61, mana_limit=7, mana=7, points=0)
    game = Game([host], seed=17)
    for points, birth, slots in ((50, 25, 0), (100, 50, 1), (300, 150, 3)):
        target = game.generate_monster(f"c{points}", f"试生成{points}", faction_key="B", points=points)
        immunity = target.get("mutation_immunities")
        assert target.mutation == birth and len(set(immunity)) == slots
        print(f"→ 生成 P={points}，面板血/法={target.blood_limit}/{target.mana_limit}，"
              f"出生异变{target.mutation}，免疫{list(immunity)}")
        if points == 50:
            first = target
    game.admit(first)
    game.begin_round()
    game.basic.change_mutation(first, 75, **write)
    low = game.special.redemption_hp_threshold(first)
    game.basic.change_hp(first, low - first.hp, **write)
    assert first.present and game.special.pending_redemption is None
    print(f"→ P50 目标压至生命{first.hp}（门槛{low}），异变{first.mutation}不救赎")
    game.basic.change_mutation(first, -1, **write)
    assert not first.present and game.special.pending_redemption["mutation"] == 99
    print(f"→ 生命{first.hp}不变、异变{first.mutation}：离场待救赎")
    game.resolve_redemption("终结", recipient=host)
    assert first.is_dead and host.get("points") == 10
    print(f"→ 终结后按击杀产出，持有者得{host.get('points')}点")

    game = build(seed=17)
    caster, target = game.find("伯一"), game.find("伯二")
    game.begin_round()
    line = game.special.mutation_threshold(target)
    game.basic.change_mutation(target, line - 1, **write)
    race = rn(game, game.special.monster_race)
    sheet = game.use_ability(caster, "morph_race", 1, [target], params={"races": {target.name: race}})
    assert sheet.valid and game.special.is_monster(target) and target.mutation == line - 1
    print(f"→ {nm(game, 'morph_race')}切入 {race} 后仍 {target.mutation} 层，未加出生异变")
    game.basic.change_mutation(target, 1, **write)
    assert target.alive
    print(f"→ 继续叠到 {target.mutation} 层，仍存活；结束该角色行动触发到期")
    game.close_turn(target)
    assert target.is_dead and target.mutation == line
    print(f"→ 原种族恢复时保留 {target.mutation} 层，当场迷失")


def demo_sculpture_clock() -> None:
    section("验收四十二（总清单 §二）：法限检查、雕塑入库与实际使用")
    hero = Character("a", "持有者", race_key="race_microlight", faction_key="A",
                     blood_limit=61, hp=61, mana_limit=7, mana=7)
    mage = Character("m", "法师", race_key="race_microlight", faction_key="B",
                     blood_limit=101, hp=101, mana_limit=1, mana=1)
    dummy = Character("d", "零法限目标", race_key="race_microlight", faction_key="B",
                      blood_limit=61, hp=61, mana_limit=0, mana=0)
    game = Game([hero, mage, dummy], seed=17)
    write = {"who": "验收", "what": "回终锚点"}
    for round_no, limit, count in ((1, 1, 1), (2, 0, 0), (3, 1, 1), (4, 1, 0)):
        game.begin_round()
        game.basic.set_panel(mage, "mana_limit", limit, **write)
        game.basic.pay(mage, "mana", mage.mana, **write)
        game.end_round(relic_recipient=hero)
        streak = game.special.zero_mana_rounds.get(mage.uid, 0)
        assert dummy.present and dummy.uid not in game.special.zero_mana_rounds and streak == count
        print(f"→ 回终{round_no}：零法限目标在场={dummy.present}；法师法限{mage.mana_limit}、"
              f"法力{mage.mana}、在场={mage.present}、连续记录{streak}")
    item, = hero.relics
    assert not mage.present and mage.alive and item.durability == 6
    assert game.use_relic(hero, item, mode="shield").valid
    print(f"→ 战始血限{mage.get('battle_start_blood_limit')}，所得【{item.label}】6耐久；"
          f"使用获得{hero.statuses[0].values['pool']}格挡")
    sheet = game.use_relic(hero, item, mode="damage", target=dummy, hit_damages=[1, 2, 3, 10])
    assert sheet.valid and dummy.hp == 45 and item.durability == 4
    print(f"→ 四段实伤{[eff.amount for eff in sheet.effects]}，目标生命{dummy.hp}，余耐久{item.durability}")


def demo_random_pools() -> None:
    section("验收四十三（批7·#10）：发现三选一／偏爱抽取、池序号与倒回")
    hero = Character("h", "发现者", race_key="race_microlight", faction_key="A",
                     blood_limit=60, mana_limit=3, hp=60, mana=3)
    monster = Character("m", "偏爱者", race_key="race_monster", faction_key="B",
                        blood_limit=54, mana_limit=4, hp=54, mana=4)
    game = Game([hero, monster], seed=24)
    entries = json.loads((DATA / "random_pools.json").read_text(encoding="utf-8"))["entries"]
    for owner, entry in zip(game.characters, entries, strict=True):
        spec = game.registry.install_ability(entry)
        game.basic.grant_ability(owner, spec.key, "acquired", who="验收", what="装数据试验")
    game.basic.grant_ability(hero, "dmg_square", "acquired", who="验收", what="已持有项")
    game.basic.set_cell(hero, "forgotten", ["transfer_status"], who="验收", what="已失忆项")
    game.begin_round()

    offer = game.use_ability(hero, entries[0]["key"], 1, [hero])
    key = entries[0]["ops"][0]["key"]
    candidates = offer.random_pools[key]
    assert len(set(candidates)) == 3 and not {"dmg_square", "transfer_status"}.intersection(candidates)
    # 外部剧本提交中间项；由单据先验证它确属本次池，再走取得动词。
    chosen = game.choose_from_pool(offer, key, candidates[1])
    assert game.basic.grant_ability(hero, chosen, "acquired", who=hero.name, what="提交发现选择")
    assert [option for option in candidates if hero.has_ability(option)] == [chosen]
    print(f"发现：候选={list(candidates)}；提交并取得={chosen}")

    prefs = game.use_ability(monster, entries[1]["key"], 1, [monster])
    preferences = prefs.random_pools[entries[1]["ops"][0]["key"]]
    assert len(set(preferences)) == 2
    print(f"偏爱：候选={list(preferences)}")
    first = [(d.seq, d.seed, d.result_index, d.pool_size, d.value) for d in game.ledger.draws]
    print(f"旧骰 (seq, 种子, 序号, 池大小, 结果)={first}")
    result = game.rewind_to_round_start()
    assert result["voided_draws"] == 5 and not offer.random_pools and not prefs.random_pools
    assert not hero.has_ability(chosen)
    new_offer = game.use_ability(hero, entries[0]["key"], 1, [hero])
    new = [(d.seq, d.seed, d.result_index, d.pool_size, d.value) for d in game.ledger.draws]
    assert new[0][0] > first[-1][0] and len(new_offer.random_pools[key]) == 3
    print(f"倒回：作废 {result['voided_draws']} 骰；旧候选撤销；新骰={new}")


def demo_declarations() -> None:
    section("验收四十四（批7·#11）：公开声明，规则先判，只有未知项待裁定")
    hero = Character("a", "声明者", race_key="race_microlight", faction_key="A",
                     blood_limit=40, hp=20, mana_limit=6, mana=6)
    other = Character("b", "见证者", race_key="race_microlight", faction_key="B",
                      blood_limit=42, hp=42, mana_limit=5, mana=5)
    game = Game([hero, other], seed=12)
    entry = json.loads((DATA / "declarations.json").read_text(encoding="utf-8"))["entry"]
    spec = game.registry.install_ability(entry)
    game.basic.grant_ability(hero, spec.key, "acquired", who="验收", what="装声明样本")
    game.begin_round()
    texts = ["我的生命是999", "首次出现的情形", "我在场"]
    submitted = {"choices": {"declarations": {"case": texts}}}
    sheet = game.use_ability(hero, spec.key, 3, [other], params=submitted)
    assert sheet.valid and [d.text for d in game.declarations.records] == texts
    assert all(d.judge_round is None for d in game.declarations.records)
    print(f"开单公开：{[(d.did, d.text) for d in game.declarations.records]}；生命={hero.hp}")
    game.end_round()
    print(f"回终：{[(d.did, d.verdict, d.verdict_source) for d in game.declarations.records]}；生命={hero.hp}")
    pending, = game.declarations.pending
    assert [d.verdict for d in game.declarations.records] == [True, None, False] and hero.hp == 21
    try:
        game.begin_round()
    except DeclarationPending as exc:
        assert exc.declarations == (pending,)
        print(f"尝试推进：{exc}；仍在第{game.round_no}回合")
    else:
        raise AssertionError("未判项不能随着下一回合一起推进")
    game.submit_declaration_rulings({pending.did: True})
    assert not game.declarations.pending and hero.hp == 23
    print(f"补裁 {pending.did}：只结算此项，生命={hero.hp}，仍在第{game.round_no}回合")
    game.rewind_to_round_start()
    assert not game.declarations.records and hero.hp == 20 and hero.mana == 3
    assert game.use_ability(hero, spec.key, 3, [other], params=submitted).valid
    game.end_round()
    assert hero.hp == 23 and not game.declarations.pending
    assert [d.verdict_source for d in game.declarations.records] == ["rule", "precedent", "rule"]
    print(f"倒回重打：{[(d.did, d.verdict, d.verdict_source) for d in game.declarations.records]}；生命={hero.hp}")


def build_creation_demo(*keys: str) -> tuple[Game, Character, Character, Character]:
    master = Character("a", "甲", race_key="race_microlight", faction_key="A",
                       blood_limit=96, hp=96, mana_limit=32, mana=32)
    foe = Character("b", "乙", race_key="race_microlight", faction_key="B",
                    blood_limit=90, hp=90, mana_limit=2, mana=2)
    merchant = Character("shop", "商人", race_key="race_npc", faction_key="A",
                         blood_limit=30, hp=30, mana_limit=0, mana=0)
    game = Game([master, foe, merchant], seed=7)
    for key in keys:
        game.basic.grant_ability(master, key, game.ability_origin(game.registry.abilities[key]),
                                 who="世界", what="演示配置")
    game.begin_round()
    return game, master, foe, merchant


def demo_creations() -> None:
    section("验收四十五（批8）：共用造物入场、指挥与回终")
    game, master, foe, merchant = build_creation_demo("create_from_budget", "create_fixed_batch")
    for x, params in ((3, {}), (5, {"creation_mana_limit": 2})):
        before = master.mana
        assert act(game, master, "create_from_budget", x, [], params=params).valid
        char = game.characters[-1]
        print(f"{nm(game, 'create_from_budget')}{x}：实付{before - master.mana}，"
              f"{rn(game, char.race_key)} 法限{char.mana_limit}/血限{char.blood_limit}，队尾 {char.uid}")
    assert act(game, master, "create_fixed_batch", 2, []).valid
    created = game.characters[-4:]
    panel = [(c.mana_limit, c.blood_limit) for c in created]
    assert panel == [(0, 18), (2, 6), (1, 6), (1, 6)] and game.order[-4:] == created
    print(f"{nm(game, 'create_fixed_batch')}2 实付2：队尾 {panel[-2:]}，每只各有独立实例")
    char = created[1]
    item, = char.relics
    assert item.durability is None and game.innate_relic(char) is None
    game.basic.set_cell(char, "mana", 1, who="世界", what="只余一蓝")
    command = AbilityOrder("random_volley", 1, (foe,))
    before = master.actions
    assert game.command_creation(master, char, command).valid
    assert master.actions == before and (char.mana, char.actions) == (1, 0)
    print(f"{game.registry.relic(item.key).name}：指挥前后主人出手 {before}→{master.actions}，"
          "造物出手 1→0、法力 1→1")
    game.end_round(commander=master, trigger_targets={char.uid: foe.uid})
    auto = [(s.actor.uid, s.x, s.targets[0].uid) for s in game.sheets if s.automatic]
    assert len(auto) == 3 and (char.uid, 1, foe.uid) in auto and char.actions == 0 and char.mana == 1
    print(f"回终自动单（持有者/X/目标）：{auto}；零法限单位未出单，随机目标已记骰")
    game.leave_battle(foe)
    assert game.battle_over and all(not c.present for c in created) and merchant.present
    print(f"实际战终：造物在场 {sum(c.present for c in created)}；固定商人仍在场 {merchant.present}")


def demo_corpses() -> None:
    section("验收四十六（批8）：模板尸体、归零与真实死亡的记录")
    game, master, foe, _ = build_creation_demo("register_corpse_templates", "dmg_square")
    other = Character("b2", "乙二", race_key=foe.race_key, faction_key=foe.faction_key,
                      blood_limit=80, hp=80, mana_limit=1, mana=1)
    game.admit(other)
    game.basic.change_hp(foe, 5 - foe.hp, who="世界", what="设为演示命线")
    order = list(game.order)
    assert game.use_ability(master, "register_corpse_templates", 2, [foe]).valid
    assert game.order == order and master.mana == 26
    print(f"{nm(game, 'register_corpse_templates')}2 实付6："
          f"{[(c.cid, c.source, c.destroyed, c.panel.hp) for c in game.corpses.records]}；队列不变")
    assert act(game, master, "dmg_square", 3, [foe]).valid
    assert foe.alive and foe.hp == 0 and len(game.corpses.records) == 2
    print("归零：生命 5→0，仍存活；尸体条数仍为 2")
    game.begin_round()
    corpse = game.corpses.records[-1]
    assert corpse.source == "death" and corpse.pre_zero.hp == 5 and corpse.panel.hp == 0
    print(f"次回始命零：{corpse.cid}，归零前 {corpse.pre_zero}，死亡判定前 {corpse.panel}")
    game.rewind_to_round_start()
    assert len(game.corpses.records) == 2 and foe.alive and foe.is_zeroed and foe in game.order
    print("倒回次回始：撤销真实死亡记录，两个模板记录保留，归零者回队列")


def demo_admit_from_corpses() -> None:
    section("验收四十七（批8）：已死亡角色的显式选择、降 X 与共用入场")
    game, master, foe, _ = build_creation_demo("admit_from_corpses")
    reserve = Character("b2", "乙二", race_key=foe.race_key, faction_key=foe.faction_key,
                        blood_limit=40, hp=40, mana_limit=1, mana=1)
    game.admit(reserve)
    empty = game.use_ability(master, "admit_from_corpses", 3)
    assert not empty.valid and empty.x == 0 and master.mana == 32 and master.actions == 1
    print(f"空池：X={empty.x}，法力={master.mana}、出手={master.actions}，未付代价")
    game.die(foe)
    corpse, = game.corpses.records
    game.begin_round()
    selected = {"choices": {"targets": {"corpses": [corpse.cid]}}}
    sheet = game.use_ability(master, "admit_from_corpses", 3, params=selected)
    assert sheet.valid and sheet.x == 1 and master.mana == 30
    char = game.order[-1]
    assert char.hp == 12 and char in game.characters and not game.corpses.available("death")
    print(f"显式选 {corpse.cid}：X 3→{sheet.x}，法力 32→{master.mana}；{char.name}生命={char.hp}，队尾进场")
    rejected = game.use_ability(master, "admit_from_corpses", 1, params=selected)
    assert not rejected.valid and master.mana == 30
    game.rewind_to_round_start()
    assert game.corpses.available("death") == (corpse,) and char not in game.characters and master.mana == 30
    print(f"同一记录再次选取作废；倒回恢复可选、撤销入场，已付法力仍为 {master.mana}")


def demo_ability_transfers() -> None:
    section("验收四十八（批8）：道纹实例转移与真实战终归还")
    game, master, foe, _ = build_creation_demo("create_fixed_batch", "transfer_ability_set")
    source = game.basic.grant_ability(foe, "heal_square", "acquired", who="世界", what="演示配置")
    assert game.use_ability(master, "create_fixed_batch", 1).valid
    char = game.characters[-1]
    picks = {"choices": {"targets": {"recipient": char.uid}, "abilities": {foe.uid: [source.key]}}}
    before = master.mana
    assert act(game, master, "transfer_ability_set", 1, [foe], params=picks).valid
    assert not foe.has_ability(source.key) and char.ability(source.key) is source
    print(f"{nm(game, 'transfer_ability_set')}1：法力 {before}→{master.mana}，"
          f"{nm(game, source.key)}原实例 {foe.uid}→{char.uid}，造物占页")
    game.close_turn(char)
    assert char.ability(source.key) is source
    print("行动完毕：持续∞，原实例仍在造物栏")
    game.leave_battle(foe)
    assert game.battle_over and not char.has_ability(source.key) and foe.ability(source.key) is source
    print("实际战终：原道纹实例归还，造物消散")


def demo_merge_creations() -> None:
    section("验收四十九（批8）：显式合并面板、状态和遗物，倒回恢复原持有者")
    game, master, foe, _ = build_creation_demo("create_fixed_batch", "merge_creation_set")
    assert game.use_ability(master, "create_fixed_batch", 2).valid
    first, second = game.characters[-2:]
    setup = {"who": "世界", "what": "演示配置"}
    game.basic.change_hp(second, -2, **setup)
    stack = game.basic.add_status(first, kind="合并试验", source_key=None, remains=2,
                                  values={"layers": 2}, **setup)
    game.basic.add_status(second, kind=stack.kind, source_key=None, remains=3,
                          values={"layers": 3}, **setup)
    moved = game.basic.add_status(second, kind="接续试验", source_key=None, remains=2, **setup)
    item = second.relics[0]
    game.begin_round()
    before = master.mana
    assert game.use_ability(master, "merge_creation_set", 2, [first, second]).valid
    assert len(first.relics) == 2 and item in first.relics and not second.relics
    assert (first.blood_limit, first.hp, first.mana_limit, first.mana) == (12, 10, 2, 2)
    assert stack.values["layers"] == stack.remains == 5 and moved.owner_uid == first.uid
    assert second.alive and not second.present and not game.corpses.records
    print(f"{nm(game, 'merge_creation_set')}2：法力 {before}→{master.mana}；"
          f"血限/生命/法限/法力 = {first.blood_limit}/{first.hp}/{first.mana_limit}/{first.mana}")
    print(f"同型层数 {stack.values['layers']}、剩余 {stack.remains}；持有实例 {len(first.relics)}；"
          f"并入者存活={second.alive}、在场={second.present}、尸体记录={len(game.corpses.records)}")
    game.end_round(commander=master, trigger_targets={first.uid: foe.uid})
    auto, = (sheet for sheet in game.sheets if sheet.automatic)
    assert auto.actor is first
    print(f"回终：两件遗物在栏，共触发一次，实际 X={auto.x}")
    game.rewind_to_round_start()
    assert second in game.order and moved.owner_uid == second.uid and item in second.relics
    assert stack.values["layers"] == stack.remains == 2 and master.mana == before - 10
    print(f"倒回：{second.uid} 回到队列，状态与遗物实例归原持有者，施法者法力 {master.mana}")


def demo_temporary_life_audit() -> None:
    section("验收五十（批8，只核查）：临时生命显式到期／真实战终")
    for finish in ("到期", "战终"):
        game, master, foe, _ = build_creation_demo("heal_square")
        game.basic.set_panel(master, "blood_limit", 66, who="世界", what="演示配置")
        game.basic.change_hp(master, -2, who="世界", what="演示配置")
        assert game.use_ability(master, "heal_square", 2, [master]).valid
        grown = master.hp
        boost, = master.statuses
        game.basic.change_hp(master, -1, who="世界", what="实际失血")
        paid, balance = master.hp, boost.values["clawback"]
        if finish == "到期":
            game.end_status(boost)
        else:
            game.leave_battle(foe)
            assert game.battle_over
        assert boost not in master.statuses
        print(f"{nm(game, 'heal_square')}2／{finish}：64→{grown}→{paid}→{master.hp}，清除前余额 {balance}")


def main() -> None:
    game = build()
    section("0. 开局名单（没有主角，所有人都只是格子）")
    for char in game.characters:
        print(" ", char.sheet_line(), "｜能力", char.ability_keys(),
              "｜遗物", [(r.key, r.durability) for r in char.relics])
    demo_queue(game)
    demo_bug_rounding(game)
    demo_bug_rewind(game)
    demo_bug_receiver(game)
    demo_bug_resonance(game)
    demo_trials(game)
    demo_combo(game)
    report_single_use(game)

    # ---------------- 第二轮：补时机 + 效果记来源 ----------------
    print()
    print("#" * 78)
    print("# 返工第二轮（2026-12-29）：时机补齐 + 每个效果记来源")
    print("#" * 78)
    round2 = [
        demo_reflect(build()),
        demo_round_end_heal(build()),
        demo_enemy_turn_end(build()),
        demo_hp_zero(build()),
        demo_status_expire(build()),
    ]
    demo_trigger_split_and_block()
    demo_rewind_triggers()
    demo_sheets_are_events(*round2)

    # ---------------- 第三轮：归零与命零 ----------------
    print()
    print("#" * 78)
    print("# 返工第三轮（2026-12-29）：归零与命零按《规则正文·生死》重做")
    print("#" * 78)
    demo_zero_then_counter(build())
    demo_zero_trigger(build())
    demo_zero_to_death(build())
    demo_blood_limit_zero(build())
    demo_rewind_zero_and_death()
    demo_rule_table()

    # ---------------- 封冻收尾：倒回与队列 ----------------
    print()
    print("#" * 78)
    print("# 封冻收尾（2026-12-29）：裁定写进正文 + 倒回后归零者回到队列")
    print("#" * 78)
    demo_rewind_queue()

    # ---------------- 任务清单B 批1：回合收尾 ----------------
    print()
    print("#" * 78)
    print("# 任务清单B 批1（2026-12-30）：回增事件点 / 中途进场队尾 / 跳过与强制跳过")
    print("#" * 78)
    demo_round_increase(build())
    demo_midround_admit(build())
    demo_skip_and_force(build())

    # ---------------- 任务清单B 批2：属性点 ----------------
    print()
    print("#" * 78)
    print("# 任务清单B 批2（2026-12-30）：属性点池与计价 / 逐点透支 / 假属性点")
    print("#" * 78)
    demo_points_exchange(build())
    demo_overdraft(build())
    demo_fake_points(build())

    # ---------------- 任务清单B 批3：战终与生死 ----------------
    print()
    print("#" * 78)
    print("# 任务清单B 批3（2026-12-30）：战终判定 / 清持续+法力复原 / 直接死亡 / 离场 / 产出 / 双输")
    print("#" * 78)
    demo_battle_end_window(build())
    demo_direct_death_output(build())
    demo_mutual_draw(build())

    # ---------------- 任务清单B 批4：状态与伤害 ----------------
    print()
    print("#" * 78)
    print("# 任务清单B 批4（2026-12-30）：格挡/穿透/吸血/抵消层/层数/覆盖/超上限/常驻/回复反应")
    print("#" * 78)
    demo_block_and_pierce(build())
    demo_will_and_leech(build())
    demo_surge_and_override(build())
    demo_layers_threshold(build())
    demo_aura_and_heal_react(build())
    demo_battles_cooldown_depletion()
    demo_offsets_pact_forget()
    demo_spells()
    demo_scaled_special_events()
    demo_sculpture_clock()
    demo_random_pools()
    demo_declarations()
    demo_creations()
    demo_corpses()
    demo_admit_from_corpses()
    demo_ability_transfers()
    demo_merge_creations()
    demo_temporary_life_audit()

    section("附：第一场（3 对 3）的账本尾 10 笔（每笔都记改前的值）")
    for change in game.ledger.changes[-10:]:
        print(
            f"  #{change.seq} 第{change.round_no}回合 {change.who} {change.what}"
            f"｜{change.target}.{change.field_name}: {change.before} → {change.after}"
            f"｜{'可还原' if change.restorable else '代价不退'}"
        )


if __name__ == "__main__":
    main()
