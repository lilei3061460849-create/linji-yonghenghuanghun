"""批8 IV：走两代实际发动与战终，只观察余额行为。"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from engine.api import GameEngine
from engine.models import Entity
from engine_v2.game import Game
from engine_v2.model import Character
from tests.setup_support import begin_round, finish_initial_daowen


def require(reply: dict) -> None:
    assert reply.get("success"), reply


def old_engine(start: int, x: int, loss: int) -> tuple[int, int, int, int, int, bool, str]:
    with TemporaryDirectory() as folder:
        game = GameEngine(db_path=str(Path(folder) / "regen.db"), rng_seed=11, autosave=False)
        require(game.execute_action("setup_attributes", {"name": "甲", "blood_points": 11, "mana_points": 6}))
        require(finish_initial_daowen(game, prefer="再生"))
        require(game.execute_action("setup_choose_region", {"region": "罪孽都市"}))
        foe = Entity("乙", "怪物", blood_limit=36, current_hp=36, mana_limit=1, current_mana=1)
        require(game.execute_action("battle_start", {"inject_enemies": [foe]}))
        require(begin_round(game))
        player = game.state.player
        player.current_hp = start
        require(game.execute_action("use_daowen", {"daowen_name": "再生", "x": x, "target_ref": "player:0"}))
        grown = player.current_hp
        if loss:
            game.combat._raw_hp_loss(player, loss)
        remaining = player.current_hp
        tracked = player._regen_borrowed_total
        foe.depart_battle("探针：唯一对手离场")
        require(game.execute_action("battle_end", {}))
        return player.blood_limit, grown, remaining, tracked, player.current_hp, player.is_alive, game.state.phase


def new_engine(start: int, x: int, loss: int, *, explicit_expiry: bool) -> tuple[int, int, int, int, bool, bool]:
    player = Character("a", "甲", race_key="race_microlight", faction_key="A",
                       blood_limit=66, hp=start, mana_limit=6, mana=6)
    foe = Character("b", "乙", race_key="race_npc", faction_key="B",
                    blood_limit=36, hp=36, mana_limit=1, mana=1)
    game = Game([player, foe], seed=11)
    game.basic.grant_ability(player, "heal_square", "acquired", who="探针", what="挂载实装道纹")
    game.begin_round()
    assert game.use_ability(player, "heal_square", x, [player]).valid
    grown = player.hp
    boost, = player.statuses
    assert boost.remains is None
    if loss:
        game.basic.change_hp(player, -loss, who="探针", what="实际失血")
    remaining = player.hp
    balance = boost.values["clawback"]
    game.close_turn(player)
    assert boost in player.statuses and boost.remains is None
    if explicit_expiry:
        game.end_status(boost)
    else:
        assert game.leave_battle(foe) and game.battle_over
    assert boost not in player.statuses
    return grown, remaining, balance, player.hp, player.alive, game.battle_over


def main() -> None:
    for start, x, loss in ((1, 1, 1), (64, 2, 1), (1, 1, 0)):
        limit, grown, hurt, tracked, result, alive, phase = old_engine(start, x, loss)
        print(f"血限{limit}，起始{start}，X={x}，失血={loss}")
        print(f"v1 真实战终：{start}→{grown}→{hurt}→{result}；全额记账={tracked}，存活={alive}，阶段={phase}")
        for explicit in (True, False):
            grown, hurt, balance, result, alive, over = new_engine(start, x, loss, explicit_expiry=explicit)
            how = "显式到期" if explicit else "真实战终"
            print(f"v2 {how}：{start}→{grown}→{hurt}→{result}；临时余额={balance}，存活={alive}，战终={over}")
        print(f"正文余额口径的结果：{min(start, hurt)}")


if __name__ == "__main__":
    main()
