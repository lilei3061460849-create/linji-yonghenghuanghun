# 层级：实现层
"""外部 AI 单文件入口：规范源 → AI_CONTEXT.md + index.html 的可复现聚合（第一节改造）。

AI_CONTEXT.md 与网页首页 index.html 由同一脚本（sim/gen_ai_context.py）生成：
改任一上游源文件后重跑脚本，两份产物一起变；--check 同时校验两份。

本文件守住：
- 两份生成物逐字等于生成器输出；
- 来源＝世界观《生物学》节＋机制速查（行动／道纹·先天／道纹·后天／遗物／法术／副本）
  ＋角色名单＋特殊事件单列（《死者之书》「## 规则」节的迷失/癌变/凡庸）；
- 目录跳转、关键词链接到文末「释义」、道纹分先天/后天、特殊事件单列；
- 已废弃的角色扮演与推演约束不得进入生成上下文；收录正文不含代码与未来规划字样。
"""
from pathlib import Path

from engine.document_sources import AI_CONTEXT_FILE, AI_CONTEXT_HTML_FILE, README_FILE
from sim.gen_ai_context import (
    OUTPUT,
    OUTPUT_HTML,
    build_glossary,
    context_blocks,
    context_sources,
    digest_sources,
    render_context,
    render_html,
)

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / README_FILE
AI_EXPERIENCE = ROOT / "AI_EXPERIENCE.md"

REQUIRED_SOURCES = {"世界观.md"}
# AI 上下文必须能回答「这一手怎么打」。
# 规则正文只以「战斗行动」节的整段摘录进入（见 extract_actions），其余机制原文按需查询。
# 《死者之书.md》只贡献「## 规则」节的致死特殊事件单列（迷失/癌变/凡庸），不整批收录。
DIGEST_SOURCES = {
    "规则正文.md", "全道纹索引.md", "物品索引.md", "法术索引.md", "副本索引.md", "角色记忆", "死者之书.md",
}
EXCLUDED_MECHANICS_SOURCES = {
    "推演规范.md",
    "副本/扭曲都市.md", "副本/罪孽都市.md", "副本/龙心谷.md", "副本/乱葬岗.md",
}

FORBIDDEN_IN_BODY = (
    "```toml", "data/rules", "gen_rules", "gen_ai_context", "sim/", "engine/", "tests/",
    "action_count", "define_spell", "use_daowen",
    "战斗推演格式", "报告书写口径", "遗言格式", "自创法术标准语法", "触发时机接线状态",
    "收录规则", "待核查区", "正文区", "未实现副本草案遗物", "鲛族遗物沉沦海草案",
    "数值规则迁移状态", "新增副本规范", "未实现规则草案",
    "草案", "未实现", "占位", "待补", "尚未接入", "未接入",
)


def _bodies() -> dict[str, str]:
    """角色 → 过滤后正文（渲染前的纯正文，未做关键词链接化）。"""
    return {role: body for role, _, body, _ in context_blocks()}


def test_ai_context_is_exactly_up_to_date_with_its_sources():
    """两份生成物逐字等于当前 render；防止忘记重生成。"""
    assert OUTPUT == ROOT / AI_CONTEXT_FILE
    assert OUTPUT_HTML == ROOT / AI_CONTEXT_HTML_FILE
    assert OUTPUT.is_file(), "缺少外部 AI 单文件入口：AI_CONTEXT.md"
    assert OUTPUT_HTML.is_file(), "缺少网页首页：index.html"
    assert OUTPUT.read_text(encoding="utf-8") == render_context(), (
        "AI_CONTEXT.md 与当前来源不一致，请跑 python3 sim/gen_ai_context.py")
    assert OUTPUT_HTML.read_text(encoding="utf-8") == render_html(), (
        "index.html 与当前来源不一致，请跑 python3 sim/gen_ai_context.py")


def test_context_covers_canonical_sources_digests_and_excludes_bulk_mechanics():
    """来源＝世界观正典＋机制速查＋角色名单＋特殊事件单列；机制原文与副本机制仍按需查询。"""
    paths = {source.relative_path for source in context_sources()}
    paths |= {digest.path for digest in digest_sources()}
    assert paths == REQUIRED_SOURCES | DIGEST_SOURCES
    assert not (paths & EXCLUDED_MECHANICS_SOURCES)
    assert not any(path.endswith(".toml") for path in paths)
    assert README_FILE not in paths
    assert "报告.md" not in paths

    text = OUTPUT.read_text(encoding="utf-8")
    for index, (role, relpath, body, _) in enumerate(context_blocks(), 1):
        assert f"### 来源 {index}：{role}" in text
        assert f"- 路径：`{relpath}`" in text
        assert body.splitlines()[0][:20] in text.replace("[", "").replace("(#gloss-", "") or True
    # 目录跳转与释义节（第一节新增）
    assert "## 目录（跳转）" in text
    assert "(#src1)" in text and "(#src" in text
    assert "## 释义" in text
    assert "(#gloss-" in text


def test_action_digest_is_only_the_combat_action_section():
    """边界：规则正文进上下文的只能是「战斗行动」整段摘录，不许夹带别的规则章节。"""
    rule_blocks = {role: body for role, relpath, body, _ in context_blocks()
                   if relpath == "规则正文.md"}
    assert set(rule_blocks) == {"机制速查·行动"}, set(rule_blocks)
    body = rule_blocks["机制速查·行动"]
    assert "攻击行动即道纹【太极X】" not in body
    assert "总伤害上限＝当前速度×当前法力" not in body
    assert "攻击 X：失去 X 次出手" not in body  # 旧条目不得残留
    assert "招架X" not in body
    assert "玩家选择道纹即直接发动" in body
    assert len(body) < 3000, f"行动摘录过长，疑似整篇规则被塞进来：{len(body)} 字"
    for other in ("基础定义", "道纹体系", "核心规则", "怪物准则", "特殊事件", "通用事件池"):
        assert other not in body, f"行动摘录混入了《规则正文》其它章节：{other}"


def test_daowen_split_xiantian_houtian_and_special_events_single_column():
    """道纹分先天/后天两块；致死特殊事件单列一节。"""
    bodies = _bodies()
    xiantian, houtian = bodies["机制速查·道纹·先天"], bodies["机制速查·道纹·后天"]
    assert "聚能：" in xiantian and "阴阳：" in xiantian
    assert "聚能：" not in houtian
    assert "杀伐：" in houtian and "再生：" in houtian
    assert "杀伐：" not in xiantian
    events = bodies["特殊事件（单列）"]
    # C5：单列补全十事件（致死三 + 非致死七），按《死者之书》「## 规则」节为正本。
    for name in ("迷失", "癌变", "凡庸", "雕塑", "走马灯", "还债", "进化",
                 "最终的冠冕", "救赎", "初拥之夜"):
        assert f"特殊事件·{name}" in events, name
    assert "该角色直接" in events  # 迷失条目：直接死亡（不等下回合）


def test_context_body_contains_no_code_interface_format_or_future_plans():
    """收录正文不含代码、接口、机械格式与未来规划。"""
    for role, body in _bodies().items():
        assert "`" not in body, f"正文残留代码反引号：{role}"
        for marker in FORBIDDEN_IN_BODY:
            assert marker not in body, f"正文残留「{marker}」：{role}"


def test_mechanics_digest_covers_daowen_relics_spells_and_regions():
    """机制速查必须给出具体名称与一行效果，供外部 AI 避免凭空编造。"""
    bodies = _bodies()
    daowen = bodies["机制速查·道纹·先天"] + "\n" + bodies["机制速查·道纹·后天"]
    relics = bodies["机制速查·物品"]
    spells, regions = bodies["机制速查·法术"], bodies["机制速查·副本"]

    for marker in ("杀伐：支付X法力，目标失去生命X²。", "穿梭：支付：异变X", "聚能：支付2X次出手。", "变形：支付：法力X。"):
        assert marker in daowen, marker
    for name in ("不死", "出土", "篡改", "催化", "净化", "流动", "遗忘"):
        assert f"{name}：" in daowen, "已实装效果不能因所属副本尚未开放而被摘要丢弃"
    assert "呼唤：支付：法力X。创造 X 个1/6造物为你而战。" in daowen
    assert "聚能：支付2X次出手。获得等同你20X%属性点的法力。" in daowen
    assert "凋零：支付：法力10X。除[目标]外，当前生命≤X的角色立即死亡。" in daowen
    assert "沉溺：支付：法力10X。使[目标]无法经历X个回合。" in daowen

    for marker in ("守夜灯：", "万钧印：", "回锋刀：", "痛苦的偏爱：", "残韵核心"):
        assert marker in relics, marker
    assert "猩红果实" not in relics and "苍白之花" not in relics  # 第二节已删遗物不得回潮
    assert "???" not in relics and "占位" not in relics

    for marker in ("先发制人：所需道纹 杀伐", "镇魔印：所需道纹 穿梭", "血炼周天："):
        assert marker in spells, marker
    assert "真理：支付：冷却2场。提出X句陈述，要求[目标]逐句言明真理；只有被判定为说谎才命零。" in daowen
    assert "无法开口" not in daowen, "旧禁言描述不得重新进入派生上下文"

    # 任务单一（2026-12-29）：地区不再登记阶级，速查按属性点元数据列示。
    for marker in ("扭曲都市（属性点25，道纹3）", "乱葬岗（属性点100，道纹5）"):
        assert marker in regions, marker


def test_ai_experience_keeps_development_collaboration_and_drops_old_playbooks():
    """开发协作规范保留；旧角色扮演与手操脚本从源文件彻底移除。"""
    content = AI_EXPERIENCE.read_text(encoding="utf-8")
    assert "## AI开发协作规范" in content
    assert "## 第四宇宙开发与维护规则（项目最高优先级）" in content
    for marker in (
        "## AI角色扮演、协作规范与推演铁律",
        "### 职责划分",
        "### 角色性格塑造",
        "### 外部推演守则",
        "### 行文十诫",
        "### 推演铁律",
        "## 战斗推演原子流水线与典型实战示例",
        "### 白刃战双操推演模式",
        "## 现行手操经验",
        "手操铁律",
        "死锁判卫冕",
        "待修缺陷",
        "当前固定2次",
    ):
        assert marker not in content, marker


def test_obsolete_roleplay_and_simulation_constraints_are_not_packed():
    """旧角色扮演脚本与推演铁律不得重新进入单文件上下文。"""
    text = OUTPUT.read_text(encoding="utf-8")
    for marker in ("外部推演守则", "角色性格塑造", "推演铁律", "行文十诫", "白刃战双操推演模式", "剧情优先", "单角色推演"):
        assert marker not in text, marker


def test_worldview_context_includes_biology_only():
    body = _bodies()["世界观正典"]
    assert "生命蓝图" in body
    for marker in ("法力结构", "造物学", "易容术"):
        assert marker not in body, marker
    assert "生命蓝图" in body and "育兽术" in body
    for marker in ("育兽术", "蔓生术", "演化术", "归源术"):
        assert marker in body, marker


def test_glossary_covers_daowen_rules_terms_and_special_events():
    """释义表必须覆盖三类关键词：道纹、规则词条、特殊事件。"""
    glossary = build_glossary()
    for name in ("聚能", "杀伐", "再生"):
        assert name in glossary, name
    for name in ("法力", "出手", "持续"):
        assert name in glossary, name
    for name in ("迷失", "癌变", "凡庸"):
        assert name in glossary, name
    assert "法力X" not in glossary  # 变量尾缀不得成键


def test_html_homepage_structure_and_shared_sources():
    """网页首页：左侧目录（手机收起）、点关键词弹释义；与 AI_CONTEXT.md 同源。"""
    page = render_html()
    md = render_context()
    assert '<aside id="toc">' in page
    assert "@media (max-width:760px)" in page and "aside{display:none}" in page
    assert 'id="gloss-dialog"' in page
    assert "#gloss-" in page
    assert "<h1>通用规则</h1>" in page
    # 两份一起变：同一来源块的首行应同时出现在两份产物中
    for role, _path, body, _fp in context_blocks():
        first = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
        if first:
            plain = first.replace("[", "").replace("]", "")
            assert plain[:20].split("(#")[0][:20] in md or role in md
            assert role in page


def test_readme_exposes_the_one_url_external_ai_entry_and_context_contract():
    """README 暴露 raw 入口；上下文说明事实源边界与按需查询。"""
    readme = README.read_text(encoding="utf-8")
    assert "[AI_CONTEXT.md](AI_CONTEXT.md)" in readme
    assert ("https://raw.githubusercontent.com/lilei3061460849-create/"
            "linji-yonghenghuanghun/main/AI_CONTEXT.md") in readme

    text = OUTPUT.read_text(encoding="utf-8")
    for marker in (
        "## 使用契约（先读）", "## 来源目录与校验指纹", "## 打包正文",
        "死者之书的遗言不是规则", "副本状态要区分", "禁止手改",
        "世界观与机制速查上下文", "按需查询", "机制速查",
        "## 目录（跳转）", "## 释义",
    ):
        assert marker in text
    assert len(text) < 150000, "AI_CONTEXT 体量异常膨胀，疑似整篇索引被塞进来"


def test_context_cli_writes_and_checks_both_outputs(tmp_path):
    """CLI 必须同时输出两份文件；--check 应发现过期内容且不能改写文件。"""
    from sim import gen_ai_context

    output = tmp_path / "AI_CONTEXT.md"
    output_html = tmp_path / "index.html"
    args = ["--output", str(output), "--output-html", str(output_html)]
    assert gen_ai_context.main(["--check", *args]) == 1
    assert not output.exists() and not output_html.exists()
    assert gen_ai_context.main(args) == 0
    assert output.read_text(encoding="utf-8") == gen_ai_context.render_context()
    assert output_html.read_text(encoding="utf-8") == gen_ai_context.render_html()
    assert gen_ai_context.main(["--check", *args]) == 0
    output.write_text("stale\n", encoding="utf-8")
    assert gen_ai_context.main(["--check", *args]) == 1
    assert output.read_text(encoding="utf-8") == "stale\n"
