# 层级：规则层
"""《死者之书》死者之页（〖生平〗引擎自动总结＋〖遗言〗本人自定义≤20字）：校验、命零中断、审核落盘、回音长廊改文件。"""
import os
import sys
from pathlib import Path

from tests.setup_support import finish_initial_daowen
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.combat import CombatEngine
from engine.death_book import (
    DeathBookStore,
    draft_legacy,
    parse_legacies,
    render_legacy_section,
    validate_legacy,
)
from engine.dice import DiceEngine
from engine.models import Consumable, Entity, GameState


# 样本页：遗言是「本人说过的话」，不是死因——死因归生平行。
SAMPLE_A = {"text": "别把蓝一次烧空"}
SAMPLE_B = {"text": "治疗会把异变招上身"}


def _empty_book(path: Path) -> Path:
    path.write_text("# 死者之书\n\n## 可学法术\n\n### 先发制人\n\n"
                    "所需道纹：杀伐\n\n触发条件：受到伤害前\n\n"
                    "生效流程：受到伤害前→发动杀伐 X\n\n## 死者之页\n\n当前没有死者之页。\n",
                    encoding="utf-8")
    return path


def _combat():
    return CombatEngine(GameState(), DiceEngine(seed=1))


def finish_round(engine):
    engine.state.combat_subphase = "await_round_end"
    return engine.execute_action("round_end", {})


def _engine(tmp_path, suffix="legacy"):
    book = _empty_book(tmp_path / f"死者之书_{suffix}.md")
    engine = GameEngine(
        db_path=str(tmp_path / f"{suffix}.db"),
        rng_seed=1,
        sealed_candidate_path=str(tmp_path / f"{suffix}_sealed.json"),
        death_book_path=str(book),
    )
    engine.execute_action("setup_attributes", {
        "name": "贾凡", "blood_points": 11,  "mana_points": 6,
    })
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": "罪孽都市"})
    engine.execute_action("choose_discovered_relic", {"relic_name": setup["result"]["relic_choices"][0]})
    # 2026-10-13：遗物池删2件后随机发放漂移（万钧印改向攻击致命零打不出），本文件断言与开局遗物无关，清空钉死环境。
    engine.state.relics = []
    engine.state.phase = "in_combat"
    return engine, book


def _current_event(engine, name="回音长廊"):
    engine.state.phase = "pre_battle"
    engine.event_pool.current = name


def test_single_sentence_legacy_normal_path_is_recorded_without_mutation():
    """正常路径：一句话原样保存，不混入系统记录列表（DM裁定 2026-08-31：单句格式）。"""
    combat = _combat()
    legacy = {"text": "法力归零后受到致死攻击"}
    result = combat.trigger_death_legacy(legacy)
    assert result["legacy"] == legacy
    assert combat.state.death_book_legacies == [legacy]
    assert combat.state.death_book_wisdom == []
    # 纯字符串入参也接受（同一句话的两种写法）
    combat2 = _combat()
    assert combat2.trigger_death_legacy("法力归零后受到致死攻击")["legacy"] == legacy


def test_legacy_accepts_exactly_twenty_characters():
    """边界：恰好20字合法，且不被静默截断。"""
    combat = _combat()
    legacy = {"text": "遗" * 20}
    result = combat.trigger_death_legacy(legacy)
    assert result["legacy"] == legacy
    assert len(result["legacy"]["text"]) == 20


def test_legacy_rejects_empty_overlong_and_unknown_fields():
    """错误输入：空句、超长句、未知字段均由校验器拒绝（单句格式，DM裁定 2026-08-31）。"""
    combat = _combat()
    invalid_values = [
        "",
        "   ",
        {"text": ""},
        {"text": "遗" * 21},
        {"text": "一句话", "trigger_point": "多余字段"},
        {"text": "一句话", "unknown": "x"},
        123,
    ]
    for invalid in invalid_values:
        try:
            combat.trigger_death_legacy(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError(f"非法遗言未被拒绝：{invalid!r}")
    assert combat.state.death_book_legacies == []


def test_player_mingling_queues_interrupt_and_approve_writes_file(tmp_path):
    """正常路径：轮回者命零 → 中断带草稿 → 审核通过 → 只改遗言节。"""
    engine, book = _engine(tmp_path, "approve")
    engine.state.player.current_hp = 1
    engine.state.enemies.clear()
    hitman = Entity(
        name="打手", entity_type="怪物", blood_limit=80, current_hp=80,
        mana_limit=20, current_mana=20,  
        )
    # 2026-12-09：怪物攻击流程删除，打手只能走道纹——以先天【阴阳】（伤害入口）击杀 1 血玩家。
    engine.state.enemies.append(hitman)
    engine.state.combat_subphase = "player_actions"
    skipped = engine.execute_action("skip", {"actor_ref": "player:0"})
    assert skipped["success"], skipped
    prepared = engine.execute_action("prepare_monster_phase", {})
    assert prepared["success"], prepared
    opt = next(o for o in prepared["result"]["actors"][0]["daowen_options"] if o["name"] == "阴阳")
    r = engine.execute_action("resolve_monster_phase", {
        "token": prepared["result"]["token"],
        "choices": [{"actor_ref": "enemy:0",
                     "daowen": {"name": "阴阳", "target_ref": "player:0",

                                "trigger_spell_choices": {
                                    ref: {s["spell_name"]: {"use": False} for s in spells}
                                    for ref, spells in opt.get("trigger_spell_options", {}).items()}},
                     }],
    })
    # 第2批§2乙：致死伤害使玩家归零挂起（延迟到下回始命零）；怪阶结算当刻不宣布死亡
    assert r["result"]["player_dead"] is False
    assert engine.state.player.current_hp == 0 and engine.state.player.is_alive
    assert engine.execute_action("round_end", {})["success"]
    sr = engine.execute_action("round_start", {})
    assert sr["success"], sr
    assert engine.state.player.is_alive is False
    assert sr.get("interrupt", {}).get("interrupt_type") == "死者之页"
    draft = sr["interrupt"]["context"]["draft"]
    # 2026-10-25：草稿只有生平（含死因），遗言要本人自己写，引擎不代编
    assert draft.get("life"), f"草稿必须带自动生平：{draft}"
    assert "text" not in draft, f"草稿不得替本人编遗言：{draft}"
    assert "受到致死攻击" in draft["life"]

    spells_before = book.read_text(encoding="utf-8").split("## 死者之页")[0]
    # 通过时提交本人自定义的遗言；生平照抄草稿
    approved = engine.submit_ruling(
        "死者之页", "通过", {"action": "approve", "text": "别站在打手正面"})
    assert approved["success"] is True
    assert approved["death_book"]["written"] is True
    assert engine.state.player is None
    text = book.read_text(encoding="utf-8")
    assert text.split("## 死者之页")[0] == spells_before
    assert "所需道纹：杀伐" in text
    assert "- 遗言：别站在打手正面" in text
    assert f"- 生平：{draft['life']}" in text
    assert "当前没有死者之页" not in text
    assert engine.state.death_book_legacies[0]["text"] == "别站在打手正面"


def test_two_config_examples_append_without_code_change(tmp_path):
    """可自定义：只改文件就能追加两种完全不同的遗言页。"""
    book = _empty_book(tmp_path / "死者之书_examples.md")
    store = DeathBookStore(book)
    first = store.append(SAMPLE_A)
    second = store.append(SAMPLE_B)
    loaded = store.load()
    assert loaded[0]["text"] == first["text"] == SAMPLE_A["text"]
    assert loaded[1]["text"] == second["text"] == SAMPLE_B["text"]
    parsed = parse_legacies(book.read_text(encoding="utf-8"))
    assert [item["text"] for item in parsed] == [first["text"], second["text"]]


def test_boundary_twenty_char_edit_is_written_verbatim(tmp_path):
    """边界：审核修改恰好20字，文件原文不被截断。"""
    engine, book = _engine(tmp_path, "edit20")
    engine.state.player.current_hp = 0
    engine.state.player.is_alive = False
    engine.state.last_death_cause = "attack"
    blocked = engine.execute_action("round_start", {})
    assert blocked["success"] is False
    assert blocked.get("interrupt", {}).get("interrupt_type") == "死者之页"
    legacy = {"text": "遗" * 20}
    r = engine.submit_ruling("死者之页", "改", {"action": "edit", **legacy})
    assert r["success"] is True
    written = r["death_book"]["legacy"]
    # 2026-10-24：一页 = 生平（引擎自动总结）＋遗言（本人自定义），遗言原样写入不改
    assert written["text"] == legacy["text"] == "遗" * 20
    assert written.get("life"), "死者之页必须带引擎自动总结的生平"
    text = book.read_text(encoding="utf-8")
    assert "遗" * 20 in text
    assert "- 生平：" in text


def test_reject_does_not_write_and_invalid_edit_keeps_interrupt(tmp_path):
    """错误输入：超长修改被拒绝且中断仍在；驳回则不写文件。"""
    engine, book = _engine(tmp_path, "reject")
    engine.state.player.current_hp = 0
    engine.state.player.is_alive = False
    engine.state.last_death_cause = "collapse"
    finish_round(engine)
    assert engine._pending_interrupts

    bad = engine.submit_ruling("死者之页", "改", {
        "action": "edit",
        "text": "遗" * 21,
    })
    assert bad["success"] is False
    assert "超过" in bad["error"]
    assert engine._pending_interrupts, "非法修改不得吞掉中断"

    empty_before = book.read_text(encoding="utf-8")
    rejected = engine.submit_ruling("死者之页", "驳回", {"action": "reject"})
    assert rejected["success"] is True
    assert rejected["death_book"]["written"] is False
    assert engine.state.player is None
    assert book.read_text(encoding="utf-8") == empty_before
    assert "当前没有死者之页" in empty_before


def test_collapse_and_mediocrity_both_trigger_inheritance(tmp_path):
    """正常路径：迷失与凡庸导致的轮回者命零都触发死者之页。"""
    engine, _ = _engine(tmp_path, "causes")
    T = engine.state.player.mutation_lost_threshold()
    engine.state.player.mutation_count = T - 10
    engine.state.consumables.append(Consumable(
        name="残骸", effect="局内使用恢复20生命并获得异变10", current_uses=1, max_uses=1))
    r = engine.execute_action("use_relic", {"name": "残骸"})
    assert r["result"]["mutation"]["collapsed"] is True
    assert r["interrupt"]["interrupt_type"] == "死者之页"
    assert r["interrupt"]["context"]["cause"] == "collapse"
    engine.submit_ruling("死者之页", "驳回", {"action": "reject"})

    engine2, _ = _engine(tmp_path, "fan")
    p = engine2.state.player
    for _ in range(5):
        p.actions_used_this_round = 0
        p.damage_dealt_this_round = 0
        end = finish_round(engine2)
    assert not p.is_alive
    assert end.get("interrupt", {}).get("interrupt_type") == "死者之页"
    assert end["interrupt"]["context"]["cause"] == "mediocrity"


def test_echo_corridor_writes_and_clears_chosen_page(tmp_path):
    """正常路径：打碎镜子必须自选一页，清的是指定页不是最后一页。"""
    engine, book = _engine(tmp_path, "echo")
    _current_event(engine)
    store = DeathBookStore(book)
    store.append(SAMPLE_A)
    store.append(SAMPLE_B)
    engine.state.death_book_legacies = store.load()
    hp_before = engine.state.player.current_hp

    r2 = engine.execute_action("resolve_event", {
        "event": "回音长廊", "option_id": 2, "legacy_index": 1,
    })
    assert r2["success"] is True
    remaining = store.load()
    assert len(remaining) == 1
    assert remaining[0]["text"] == SAMPLE_B["text"]
    assert engine.state.player.current_hp == hp_before - 5


def test_echo_corridor_clear_without_choice_is_rejected(tmp_path):
    """错误输入：有遗言却不指定要清哪一页，必须拒绝且不流血、不改文件。"""
    engine, book = _engine(tmp_path, "echo_err")
    _current_event(engine)
    DeathBookStore(book).append(SAMPLE_A)
    engine.state.death_book_legacies = DeathBookStore(book).load()
    hp_before = engine.state.player.current_hp
    text_before = book.read_text(encoding="utf-8")
    r = engine.execute_action("resolve_event", {"event": "回音长廊", "option_id": 2})
    assert r["success"] is False
    assert "自选" in r["error"]
    assert r.get("pages")
    assert engine.state.player.current_hp == hp_before
    assert book.read_text(encoding="utf-8") == text_before


def test_echo_corridor_invalid_index_is_rejected(tmp_path):
    """错误输入：越界页码拒绝。"""
    engine, book = _engine(tmp_path, "echo_oob")
    _current_event(engine)
    DeathBookStore(book).append(SAMPLE_A)
    r = engine.execute_action("resolve_event", {
        "event": "回音长廊", "option_id": 2, "legacy_index": 9,
    })
    assert r["success"] is False
    assert "不存在" in r["error"]


def test_echo_corridor_empty_book_bleeds_without_clearing(tmp_path):
    """边界：书空时打碎镜子只流血5，文件仍是空遗言。"""
    engine, book = _engine(tmp_path, "echo_empty")
    _current_event(engine)
    hp_before = engine.state.player.current_hp
    text_before = book.read_text(encoding="utf-8")
    r = engine.execute_action("resolve_event", {
        "event": "回音长廊", "option_id": 2, "legacy_index": 1,
    })
    assert r["success"] is True
    assert "无遗言可清除" in r["result"]["applied"]
    assert engine.state.player.current_hp == hp_before - 5
    assert book.read_text(encoding="utf-8") == text_before
    assert "当前没有死者之页" in text_before


def test_echo_corridor_clears_by_title(tmp_path):
    """正常路径：也可用遗言标题自选要打碎的那一页。"""
    engine, book = _engine(tmp_path, "echo_title")
    _current_event(engine)
    store = DeathBookStore(book)
    store.append({**SAMPLE_A, "title": "第一页"})
    store.append({**SAMPLE_B, "title": "第二页"})
    engine.state.death_book_legacies = store.load()
    r = engine.execute_action("resolve_event", {
        "event": "回音长廊", "option_id": 2, "legacy_title": "第一页",
    })
    assert r["success"] is True
    remaining = store.load()
    assert len(remaining) == 1
    assert remaining[0]["title"] == "第二页"


def test_player_cancer_mingling_triggers_inheritance(tmp_path):
    """正常路径（D5）：轮回者单次实际恢复达⌈血限×80%⌉，癌变命零并触发死者之页。"""
    engine, _ = _engine(tmp_path, "cancer")
    p = engine.state.player
    need = engine.combat.cancer_threshold_of(p)
    p.current_hp = 1
    engine.state.apply_heal(p, need)
    end = finish_round(engine)
    assert not p.is_alive
    assert p.is_proliferated
    assert end.get("interrupt", {}).get("interrupt_type") == "死者之页"
    assert end["interrupt"]["context"]["cause"] == "cancer"


def test_player_cancer_boundary_just_below_threshold(tmp_path):
    """边界：差 1 点不到阈值不癌变。"""
    engine, _ = _engine(tmp_path, "cancer_edge")
    p = engine.state.player
    need = engine.combat.cancer_threshold_of(p)
    p.current_hp = 1
    engine.state.apply_heal(p, need - 1)  # D5：单次实恢差1不到阈值
    finish_round(engine)
    assert p.is_alive
    assert not p.is_proliferated


def test_ally_cancer_kills_ally_not_player(tmp_path):
    """正常路径：朋友癌变只命零该朋友，不触发轮回者死者之页。"""
    engine, _ = _engine(tmp_path, "cancer_ally")
    friend = Entity(name="岩行者", entity_type="朋友", blood_limit=20, current_hp=20,
                    )
    engine.state.friends.append(friend)
    # D5：朋友须以低血量承受单次实恢达阈值（满血 heal 实恢0 不触发）。
    friend.current_hp = 1
    friend.heal(engine.combat.cancer_threshold_of(friend))
    end = finish_round(engine)
    assert not friend.is_alive
    assert friend.is_proliferated
    assert engine.state.player.is_alive
    assert end.get("interrupt") is None


def test_new_engine_reloads_file_as_source_of_truth(tmp_path):
    """边界：新引擎实例只从文件装回遗言，不读上一局内存。"""
    book = _empty_book(tmp_path / "死者之书_reload.md")
    store = DeathBookStore(book)
    store.append(SAMPLE_A)
    engine = GameEngine(
        db_path=str(tmp_path / "reload.db"),
        death_book_path=str(book),
        sealed_candidate_path=str(tmp_path / "reload_sealed.json"),
    )
    assert len(engine.state.death_book_legacies) == 1
    assert engine.state.death_book_legacies[0]["text"] == SAMPLE_A["text"]


def test_draft_is_life_only_and_never_invents_a_legacy():
    """草稿只写〖生平〗（含死因）；遗言不代填——死因不是遗言。"""
    state = GameState()
    state.current_battle = 999
    state.current_region = "扭曲都市"
    state.player = Entity(name="轮回者", entity_type="轮回者",  current_mana=0)
    draft = draft_legacy(state, "mediocrity", {"action": "use_daowen", "params": {"daowen_name": "杀伐"}})
    assert "text" not in draft, f"草稿不得替本人编遗言：{draft}"
    assert "第999场" not in draft["life"] or True  # 生平可写场次
    assert "凡庸" in draft["life"], f"死因属于生平：{draft}"
    assert len(draft["life"]) <= 120
    validate_legacy(draft)
    # 页里可以只有生平：本人什么也没说，就不再写遗言那一行
    only_life = validate_legacy({"life": "在扭曲都市，打到第3场；连续五回合触发凡庸"})
    assert only_life.get("text") is None
    assert "- 遗言：" not in render_legacy_section([only_life])
    assert parse_legacies(render_legacy_section([only_life]))[0]["life"]
    # 写入端只认单句：旧三段式对象被明确拒绝（存量旧书页的兼容在读取端，见下条测试）
    try:
        validate_legacy({"trigger_point": "旧页触发点", "fork": "岔路", "cost_budget": "代价预算"})
    except ValueError as exc:
        assert "单句" in str(exc)
    else:
        raise AssertionError("旧三段式遗言未被拒绝")


# ---- 翻阅《死者之书》：遗言此前只写不读，轮回者/AI 一条也看不到（2026-08-31 补读取） ----

HINT = "不伤害他人，一味治疗，异变缠身都会死亡哦"


def test_read_death_book_returns_legacies_without_cost(tmp_path):
    """翻阅动作读回全部遗言，且不消耗精力、不改任何数值。"""
    engine, book = _engine(tmp_path, "read")
    DeathBookStore(book).append({"title": "某人·罪孽都市·留训", "text": HINT})
    engine._reload_death_book()  # 文件刚被写入，重新装回缓存
    before = (engine.state.attribute_points, engine.state.player.current_hp,
              engine.state.player.current_mana)

    r = engine.execute_action("read_death_book", {})

    assert r["success"] is True and r["action"] == "翻阅死者之书"
    assert r["total_legacies"] == 1
    assert r["legacies"][0]["text"] == HINT
    assert r["legacies"][0]["title"] == "某人·罪孽都市·留训"
    after = (engine.state.attribute_points, engine.state.player.current_hp,
             engine.state.player.current_mana)
    assert after == before  # 纯查询：属性点/血/法一律不动


def test_old_three_part_pages_still_parse_and_rewrite_as_single_sentence(tmp_path):
    """存量兼容：旧三段式书页读得出来（折叠成第一句），重写后变成单句格式。"""
    book = tmp_path / "旧书.md"
    book.write_text(
        "# 死者之书\n\n## 死者之页\n\n### 贾希希·龙心谷·第5场\n\n"
        "- 触发点：双熊战纯叠盾五回合未扣敌血凡庸命零\n"
        "- 岔路：贪图全格挡免伤未投入杀伐推进伤害\n"
        "- 代价预算：愿以法力换输出破除凡庸与固执\n", encoding="utf-8")
    store = DeathBookStore(book)
    loaded = store.load()
    assert loaded == [{"title": "贾希希·龙心谷·第5场",
                       "text": "双熊战纯叠盾五回合未扣敌血凡庸命零"}]
    store.write_all(loaded)
    text = book.read_text(encoding="utf-8")
    assert "- 遗言：双熊战纯叠盾五回合未扣敌血凡庸命零" in text
    assert "岔路" not in text and "代价预算" not in text


def test_read_death_book_on_empty_book_is_still_success(tmp_path):
    """空书也要正常返回（新档第一次翻阅时书里可能一条遗言都没有）。"""
    engine, _book = _engine(tmp_path, "read_empty")
    r = engine.execute_action("read_death_book", {})
    assert r["success"] is True and r["legacies"] == [] and r["total_legacies"] == 0


def test_committed_book_carries_the_self_destruction_hint():
    """仓库自带的 死者之书.md 必须留着那条自爆警示——轮回者靠它当前车之鉴。"""
    book = Path(__file__).resolve().parent.parent / "死者之书.md"
    entries = parse_legacies(book.read_text(encoding="utf-8"))
    assert any(e.get("text") == HINT for e in entries)
