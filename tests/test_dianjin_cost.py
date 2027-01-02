# 层级：规则层
from tests.test_exclusive_zui_twisted import _setup, _grant, _add_monster


def test_dianjin_pays_amnesia_not_mana_and_gains_attribute_points():
    e = _setup(mana=20)
    _grant(e, ["点金", "杀伐", "篡改"])
    _add_monster(e, attribute_points=0)
    p = e.state.player
    mana = p.current_mana
    attribute_points = e.state.attribute_points
    innate = set(getattr(p, "innate_daowen", []) or [])
    # 失忆X必须显式给出要永久销毁的X种道纹（严禁按顺序代选）。
    r = e.execute_action("use_daowen", {
        "daowen_name": "点金", "x": 2, "forget_daowen": ["杀伐", "篡改"]})
    assert r["success"], r
    assert p.current_mana == mana
    assert e.state.attribute_points == attribute_points + 160
    assert "杀伐" not in p.dao_wen
    assert "篡改" not in p.dao_wen
    assert "点金" in p.dao_wen
    # 先天道纹不应被点金的遗忘代价误伤。
    assert innate <= set(p.dao_wen)


def test_dianjin_requires_explicit_forget_selection():
    """未提交 forget_daowen / 数量不符 / 道纹不存在 → 拒绝，且一分代价都不扣。"""
    e = _setup(mana=20)
    _grant(e, ["点金", "杀伐", "篡改"])
    _add_monster(e, attribute_points=0)
    p = e.state.player
    before_attribute_points = e.state.attribute_points
    before_mana = p.current_mana
    before_daowen = list(p.dao_wen)

    missing = e.execute_action("use_daowen", {"daowen_name": "点金", "x": 2})
    assert not missing["success"] and "forget_daowen" in missing["error"], missing

    short = e.execute_action("use_daowen", {
        "daowen_name": "点金", "x": 2, "forget_daowen": ["杀伐"]})
    assert not short["success"] and "恰好" in short["error"], short

    unknown = e.execute_action("use_daowen", {
        "daowen_name": "点金", "x": 2, "forget_daowen": ["杀伐", "不存在"]})
    assert not unknown["success"] and "未持有" in unknown["error"], unknown

    for result in (missing, short, unknown):
        assert e.state.attribute_points == before_attribute_points and p.current_mana == before_mana
        assert list(p.dao_wen) == before_daowen
        assert p.actions_used_this_round == 0


def test_amnesia_named_cost_cannot_exceed_owned_daowen():
    e = _setup(mana=20)
    _grant(e, ["点金"])
    before = e.state.attribute_points
    x = len(e.state.player.dao_wen) + 1
    r = e.execute_action("use_daowen", {"daowen_name": "点金", "x": x})
    assert not r["success"] and f"失忆{x}无法支付" in r["error"]
    assert e.state.attribute_points == before and "点金" in e.state.player.dao_wen


def _amnesia_monster(engine):
    """给怪物装【点金】+两种可被遗忘的道纹（面板 X=1）。"""
    from engine.models import DaoWen as _D, DaoWenInstance as _I
    m = engine.state.enemies[0]
    m.dao_wen = {}
    for n in ("点金", "杀伐", "篡改"):
        m.dao_wen[n] = _I(_D(name=n, formula="", cost_type="消耗", cost_formula="X",
                             effect_formula=""), x_value=1)
    return m


def test_monster_amnesia_requires_explicit_selection():
    """怪物失忆代价与玩家同一契约：不提交忘纹名单 → 本次不发动，且不留半截状态。"""
    e = _setup(mana=20)
    _add_monster(e, attribute_points=0)
    m = _amnesia_monster(e)
    out = e.combat.resolve_monster_phase(
        [{"actor_ref": "enemy:0",
          "daowen": {"name": "点金",
                     "trigger_spell_choices": {}, "x": 1},
          }],
        prepared=e.combat.prepare_monster_phase())
    assert not any(entry.get("daowen_activated") == "点金" for entry in out), out
    assert set(m.dao_wen) == {"点金", "杀伐", "篡改"}, "未发动就不得销毁任何道纹"
    assert m.attribute_points == 0, "未发动就不得发放属性点"


def test_monster_amnesia_settles_after_controller_picks_names():
    """提交方显式给出忘纹名单后按同一结算通道生效：失去该种道纹、获得 80X 属性点。"""
    from tests.monster_phase_support import resolve_monster_phase
    e = _setup(mana=20)
    _add_monster(e, attribute_points=0)
    m = _amnesia_monster(e)
    option = next(o for o in e.combat.prepare_monster_phase()["actors"][0]["daowen_options"]
                  if o["name"] == "点金")
    assert option["forget_daowen"] == 1 and "杀伐" in option["forget_daowen_options"]
    out = resolve_monster_phase(e.combat, {"enemy:0": "点金"})
    assert any(entry.get("daowen_activated") == "点金" for entry in out), out
    assert len(m.dao_wen) == 2, f"失忆1应永久销毁1种道纹，实剩{m.dao_wen}"
    assert m.attribute_points == 80
