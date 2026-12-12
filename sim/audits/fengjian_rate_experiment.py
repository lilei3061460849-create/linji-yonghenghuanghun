#!/usr/bin/env python3
"""保留旧 CI 命令行，改为再生衍生池退役回归，不再伪造献锋或输出倍率比较。"""
from __future__ import annotations

import argparse
import json
import os as _os
from pathlib import Path
import sys
import tempfile

_ROOT = _os.path.dirname(_os.path.abspath(__file__))
while _ROOT != _os.path.dirname(_ROOT) and not _os.path.isdir(_os.path.join(_ROOT, "engine")):
    _ROOT = _os.path.dirname(_ROOT)
sys.path.insert(0, _ROOT)

from engine import derivatives
from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.models import DaoWen, DaoWenInstance, Entity


RETIRED = ("献锋", "舍力")


def check_discovery(seed: int, retired: str) -> dict:
    """同种子分别尝试旧名和原名；非法领取不得破坏随后合法领取。"""
    with tempfile.TemporaryDirectory() as tmp:
        game = GameEngine(db_path=str(Path(tmp) / "audit.db"), save_dir=tmp,
                          rng_seed=seed, autosave=False)
        state = game.state
        player = Entity("衍生测试", "轮回者", blood_limit=100, current_hp=80,
                        mana_limit=10, current_mana=10)
        state.player = player
        state.enemies = [Entity("靶怪", "怪物", blood_limit=100, current_hp=100)]
        state.phase = "in_combat"
        state.combat_subphase = "player_actions"
        state.shards = 3
        state.resonance = {"转换": 1}
        player.dao_wen["再生"] = DaoWenInstance(
            DaoWen("再生", "再生X", "消耗", "X", ""), x_free=True)
        if retired in DaoWenEngine.list_all() or derivatives.is_derivative(retired):
            raise RuntimeError(f"已删除的【{retired}】重新进入注册表")
        result = game.execute_action("derive_daowen", {"source_daowen": "再生"})
        if not result.get("success"):
            raise RuntimeError(f"再生衍生发现失败：{result}")
        choices = result["result"]["choices"]
        if not choices or not set(choices) <= {"疯长", "自愈"}:
            raise RuntimeError(f"再生衍生池错误：{choices}")
        rejected = game.execute_action("choose_derivative_daowen", {"daowen_name": retired})
        if rejected.get("success") or retired in player.dao_wen:
            raise RuntimeError(f"错误领取了【{retired}】")
        chosen = choices[0]
        accepted = game.execute_action("choose_derivative_daowen", {"daowen_name": chosen})
        if not accepted.get("success") or chosen not in state.player.dao_wen:
            raise RuntimeError(f"合法领取失败：{accepted}")
        if (state.shards, state.player.blood_limit, state.player.actions_used_this_round) != (0, 98, 0):
            raise RuntimeError("衍生支付或出手次数异常")
        return {"seed": seed, "rejected": retired, "choices": choices, "acquired": chosen}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=8)
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/fengjian-rate"))
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs 必须是正整数")
    print("献锋已删除，倍率实验已退役。本次只验证再生衍生发现与领取。")
    rows = [check_discovery(seed, name) for seed in range(10, 10 + args.runs) for name in RETIRED]
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "derivative-retirement.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"通过 {len(rows)} 次真实引擎领取检查")


if __name__ == "__main__":
    main()
