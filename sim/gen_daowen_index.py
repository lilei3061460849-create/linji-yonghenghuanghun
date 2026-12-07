#!/usr/bin/env python3
"""生成 全道纹索引.md（一次性工具：道纹数据源变更后重跑即可）。

数据源（全部取当前版本引擎/文档事实，不抄旧数据）：
- 效果正文/支付方式：运行时道纹取 engine/rule_engine.py 或 DaoWenEngine.calculate_*；DRAFT_DAOWEN 仅预留给未来的纯草案节点
- 归属分类：engine/gamedata.py（通用核心 / REGION_EXCLUSIVE / RACE_EXCLUSIVE / BLOODLINE_EXCLUSIVE / UNIMPLEMENTED）；原始/转化怪物分类已取消
- 残韵闭环：engine/daowen.py DaoWenEngine.CLOSED_LOOPS
- 承载怪物：已实现副本文档及沉沦海专属网络草案的全部面板行（怪物池 + 事件/雇佣面板）
"""
import inspect
import difflib
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.daowen import DaoWenEngine, ResonanceEngine, display_resonance_node  # noqa: E402
from engine import derivatives as derivative_rules  # noqa: E402
from engine.rule_engine import DAOWEN_RULES, UNMIGRATED_REASON  # noqa: E402
from engine.gamedata import (  # noqa: E402
    REGION_EXCLUSIVE_DAOWEN,
    REGION_TIERS,
    SHAFA_LOOP_DAOWEN,
    UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN,
    UNIMPLEMENTED_DAOWEN,
    FIRST_EMBRACE_DAOWEN,
    RACE_EXCLUSIVE_DAOWEN,
    BLOODLINE_EXCLUSIVE_DAOWEN,
    INNATE_DAOWEN,
    MARTIAL_DAOWEN,
    daowen_classification,
    daowen_origin,
)
from engine.dungeons import load_dungeon_documents  # noqa: E402

DaoWenEngine.register_all()

# 纯草案节点只收录定义，不进入DaoWenEngine运行时注册表。
# 流动与遗忘已于2026-10-29接入运行时，改从DaoWenEngine docstring取正本。
# 龙心谷【炽热】【熔化】【锻造】已实装，草案字典清空。
# 这里只预留给未来的纯草案节点（未注册进 DaoWenEngine 的候选），实装后必须移出。
DRAFT_DAOWEN = {}

# 面板行两种历史格式都要认：旧 `名字（血限×法限/速限，道纹…）`、新 `名字（血限/法限/速限，道纹…）`。
# （2026-10-03 修：旧正则只认旧的 × 格式，导致「承载怪物」整列被清空。）
PANEL = re.compile(r'^([\u4e00-\u9fff\w·]+)[（(](\d+)(?:[×x](\d+)|/(\d+))/(\d+)(?:[，,]([^)）\n]*))?[）)]')

# ---------- 采集 ----------
effects, costs, params_of = {}, {}, {}
for name, fn in DaoWenEngine._registry.items():
    rule_definition = DAOWEN_RULES.get(name)
    if rule_definition is not None:
        raw_cost = rule_definition.cost_text("X")
        if rule_definition.cost_type == "消耗":
            costs[name] = f"支付：法力{raw_cost.removeprefix('消耗')}"
        elif rule_definition.cost_type == "冷却":
            costs[name] = f"支付：冷却{raw_cost.removeprefix('冷却').removesuffix('场')}"
        else:
            costs[name] = f"支付：{raw_cost}"
        effects[name] = rule_definition.effect_text(
            x="X", target_name=None if rule_definition.default_subject == "自身" else "[目标]"
        ) + "。"
    else:
        doc = (fn.__doc__ or "").strip().splitlines()
        first = doc[0].strip()
        # 2026-10-03：容忍道纹名后的括注（如「全速X（原名【迟滞】）」「必中X（2026-09-28 二次更正）」），
        # 括注不参与解析；效果正文仍取紧随其后的第一段。
        m = re.match(r'^\S+?X(?:/[A-Za-z]+)?(?:（[^）]*）)?[：:](.+?)。(.*)$', first)
        assert m, f"{name}: docstring 格式无法解析: {first!r}"
        costs[name] = m.group(1)
        eff = m.group(2)
        effects[name] = (eff + "。") if eff and not eff.endswith("。") else eff
    params_of[name] = list(inspect.signature(fn).parameters)

for name, draft in DRAFT_DAOWEN.items():
    costs[name] = draft["cost"]
    effects[name] = draft["effect"]
    params_of[name] = draft["params"]

# 承载怪物：扫描已实现副本 + 本阶段纳入道纹索引的沉沦海草案面板。
# 其它未实现草案仍不计入当前可用道纹的承载怪物列。
carriers = defaultdict(list)
dungeon_documents = load_dungeon_documents()
sunken_sea_path = ROOT / "副本" / "沉沦海.md"
if sunken_sea_path.is_file():
    dungeon_documents["沉沦海"] = sunken_sea_path.read_text(encoding="utf-8")
for region, text in sorted(dungeon_documents.items()):
    for line in text.splitlines():
        m = PANEL.match(line.strip())
        if m and m.group(6):
            # 新面板格式的道纹列不带次数（如「畸变，坏死，狂暴」），旧格式带次数（如「执念2」）。
            # 两种都解析：有次数就带次数，没有就只记怪物名。
            for token in re.split(r'[，,、]', m.group(6)):
                token = token.strip()
                mm = re.match(r'^([\u4e00-\u9fff·]+?)(\d+)?$', token)
                if not mm or mm.group(1) not in (set(DaoWenEngine._registry) | set(DRAFT_DAOWEN)):
                    continue
                entry = f"{m.group(1)}{mm.group(2) or ''}"
                if entry not in carriers[mm.group(1)]:
                    carriers[mm.group(1)].append(entry)

# 残韵边（双向：——同一条边正反两向都走，同一种残韵、同样消耗一次）
out_edges = defaultdict(list)
for _name in (list(DaoWenEngine._registry) + list(DRAFT_DAOWEN)):
    for _p in ResonanceEngine.get_available_resonance(_name):
        out_edges[_name].append(
            f"（{_p['resonance_type']}）→{_p['target_daowen']}"
            f"（{'正向' if _p['direction'] == '正向' else '反向'}）")
in_edges = defaultdict(list)

# 目标需求
def target_label(name):
    p = params_of[name]
    if name == "波及":
        return "X个（显式提交）"
    if name == "共罪":
        return "X个非自身（显式提交）"
    if name == "超频":
        return "需显式选定"
    if name == "招魂":
        return "X个已死亡角色（显式选择）"
    if name == "唤潮":
        return "自身周围X个可用地图格"
    if name == "蜃景":
        return "自身所在格"
    if "target" in p:
        return "需显式选定"
    # 【必中】的结算函数签名是 calculate_bizhong(x)，没有 target 形参，会被下面的
    # 兜底判成「自身」——那是 2026-09-28 的 self-buff 旧口径。增强后
    # 它是「你选中的[目标]无法进行回合外行动」，按规则文必须显式选定目标。
    if name == "必中":
        return "需显式选定"
    if name == "封印":
        return "需显式选定（任意角色）"
    doc = effects[name]
    if "所有敌方" in doc:
        return "敌方全体"
    if re.search(r"所有|全场|场上所有", doc):
        return "全局"
    return "自身"

# 确定性顺序（2026-10-03 修）：REGION_EXCLUSIVE_DAOWEN 的值是 **set**，直接迭代会得到
# 随进程变化的哈希序——每次重新生成索引，副本专属段与总览表里的行序都会漂移。
# 这里改为确定口径：先按该副本闭环链的出场顺序，其余按名字排序补齐。
def region_daowen_order(region: str) -> list:
    # 纯草案节点（未注册进运行时的候选）也归入其副本小节，与可学习/可发动的专属池分开标记。
    ns = set(REGION_EXCLUSIVE_DAOWEN[region]) | {
        name for name, owner in UNIMPLEMENTED_DAOWEN.items()
        if owner == region and name in DRAFT_DAOWEN
    }
    # 2026-11-02 四面体大改：顺序取该副本四面体里的节点出场序（已去重）。
    chain: list = [n for n in ResonanceEngine.nodes_of_region(region) if n in ns]
    return chain + sorted(ns - set(chain))


# 分类
CATEGORY = {}
for n in SHAFA_LOOP_DAOWEN:
    CATEGORY[n] = "shaifa"
CATEGORY["共罪"] = "unimpl"
CATEGORY["怜悯"] = "unimpl"      # 2026-11-02：怜悯随永夜庭四面体移入永夜庭
# 2026-11-02：【操纵】【迟滞】随通用四面体二进通用核心；【聚能】（原【透支】）出生自带、【篡改】
# 由荒疫古城移入通用，二者不属于杀伐发现池，列「其他通用」。
# 2026-11-07 曾互换【封印】/【篡改】的四面体位置；再次调换：
# 【封印】回四面体二（随 SHAFA_LOOP_DAOWEN 标 shaifa），【篡改】回四面体四，列「其他通用」。
CATEGORY["篡改"] = "other"
# 2026-12-01 用户裁定：道纹按获取方式只分先天／后天两类。
#   先天（出生自带）：聚能（原【透支】已并入）／召唤（原"来源：育兽术"已删除）／阴阳，
#   不属任何四面体，不进发现/学习/残韵/衍生池，不占死者之页。
#   2026-12-06：阴阳取代日灼／月蚀；太极迁入阴阳的衍生关系（走攻击行动，见 derivatives）。
for _n in INNATE_DAOWEN:
    CATEGORY[_n] = "innate"
for _n in MARTIAL_DAOWEN:
    CATEGORY[_n] = "martial"
# 2026-11-09：衍生道纹不属任何四面体，单列一节；事实源是 engine/derivatives.py。
for _n in derivative_rules.DERIVED_DAOWEN:
    CATEGORY[_n] = "derivative"
for n in ("全力", "必中", "飞行", "全速", "强化", "弱化", "压迫"):
    CATEGORY[n] = "common"
for region in REGION_EXCLUSIVE_DAOWEN:
    for n in region_daowen_order(region):
        CATEGORY[n] = region
for race, pool in RACE_EXCLUSIVE_DAOWEN.items():
    for n in pool:
        CATEGORY[n] = race
for n in BLOODLINE_EXCLUSIVE_DAOWEN:
    CATEGORY[n] = "bloodline"
for n in FIRST_EMBRACE_DAOWEN:
    CATEGORY[n] = "first_embrace"
for n, region in UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN.items():
    CATEGORY[n] = "unimpl"

# 「其他通用」按显式顺序渲染（不属于通用四面体、也不属于任何副本四面体的通用道纹）。
OTHER_DAOWEN = ["篡改"]  # 由荒疫古城移入通用；不属杀伐发现池，不属任何四面体
INNATE_NAMES = list(INNATE_DAOWEN)
MARTIAL_NAMES = list(MARTIAL_DAOWEN)

assert set(CATEGORY) == (set(DaoWenEngine._registry) | set(DRAFT_DAOWEN)), (
    set(CATEGORY) ^ (set(DaoWenEngine._registry) | set(DRAFT_DAOWEN)))

# 特殊注记（引擎机制，非数值）
NOTES = {
    "血契": "按你的名义支付量让目标额外支付X倍同种资源，不是代付；目标资源不足扣至0，生命不足正常命零。血契不能局外生效。",
    "萎缩": "只禁止获得速度，不削减速限，也不阻止失去或支付速度；与超频是同域反转，既有增殖边保留为显式分叉。",
    "唯一": "任何方式成功使用过的道纹都进入历史；持续X内不能再次使用。",
    "封印": "支付异变X，使一个显式选定的[目标]（任意角色，不限怪物）延后X回合再入场；暂离仍阻塞战终，回场当回合沿用增援白板，最终命零正常进入死亡与碎片结算。",
    "分裂": "每次发动创造X个独立造物；三项依次为1血限/当前生命、1速限/当前速度、1法限/当前法力，按通用规则得到1击数与1攻击力；与所有角色共用基础1次出手及通用修正，不另设专用上限，无道纹、不继承施法者构筑，[战终]消散。",
    "凋零": "一次性瞬发效果，只在施放当次按场上快照判定；不挂持续状态，后续生命变化及新单位入场不会再次触发。只判定除[目标]外其他在场角色的当前生命，施法者并非目标时同样参与判定；直接判死而非伤害。",
    "压迫": "纯目标限制：除本次显式[目标]外，所有角色仅能显式选择自身为[目标]，持续X回合；状态挂在该目标身上，不检查生命、不判死。与飞行互为反转。",
    "沉溺": "目标即将进入普通回合或大梦产生的额外回合时消耗1次阻断并跳过该次完整回合；降至0的本次仍跳过。被跳过者不执行回始/回终、主动出手、凡庸计数或状态递减，其他角色与世界回合照常。",
    "招魂": "唤回者为[造物]，[战终]消失。",
    "真理": "初拥之夜选项5授予的血族专属道纹。X=陈述句数，由DM逐句裁定真伪；任一句被判定为说谎，目标立即命零。拒绝回答或无法回答不等于说谎，不附带禁言。冷却2场战斗。",
    "原初": "支付异变5X，借用目标身上自身未拥有的随机X种道纹。",
    # 2026-11-30（Issue #150）：【透支】已并入【聚能】，注册表里只有【聚能】；
    # 旧名只保留读入兼容别名（engine/daowen.py::LEGACY_DAOWEN_ALIASES），
    # 注记必须跟着注册名走，否则每次重生成都会把已删条目印回索引。
    "聚能": "先天道纹：任意角色（含[造物]）出生自带；支付2X次出手，获得等同你20X%属性点的法力和速度（当前法力／速度各加⌈20X%×属性点⌉，按上限封顶；属性点＝你身上的三维属性点总和，按兑换口径由血限÷6＋速限×2＋法限×2反推，不是局外未兑换的点数池）；不在任何闭环内，不进任何获取池，不占死者之页。",
    "召唤": "先天道纹：任意角色（含[造物]）出生自带；支付法力2X（不占出手），召唤1只X属性点的[造物]为你而战、持续∞（血限6X／速限X／法限X）。与【分裂】【招魂】共用同一套造物口径（同阵营、除先天外无道纹、不继承构筑、[战终]消散、不产[碎片]），不另开召唤系统。",
    "阴阳": "先天道纹：支付X法力，对[目标]造成X次伤害，每次伤害等同支付后的当前法力；X是次数不是倍率。每一击独立走统一伤害入口（格挡／庇护免疫／招架都按击结算），目标中途命零即停。原【日灼】【月蚀】只保留读入别名。",
    "招架": "【庇护】的衍生道纹：适用于任意伤害；发动时支付1点当前法力，成功招架后返还本次支付的法力；受【束缚】限制。预挂招架状态在敌方回合生效不构成回合外行动；敌方回合临时主动发动属回合外行动，受【必中】限制。",
    "太极": "【阴阳】的衍生道纹：支付2X次出手、每次攻击总伤害上限＝当前速度×当前法力、逐击分配≥0；以攻击行动（prepare_attack／resolve_attack）发动。没有\"普攻\"：不持有【太极】不能攻击；基础出手1，一次攻击（X=1）须2次出手，怪物同口径（引擎过渡口径：非玩家角色构造即带【太极】，获取途径待裁定）。",
    "操纵": "控制者亲自替目标选择并提交行动：【太极】（攻击行动）、发动其他道纹、施展自定义法术、使用消耗品与跳过。每次行动被接受才消耗1次名额，名额用完状态消失；非法提交不扣名额、零副作用。控制者离场后控制权回到目标本人。",
    "饥饿": "施加时立即把[血限]压到当前生命（不产生失血）；持续X，到期还原施加前的[血限]。",
    "扭曲": "累积治疗量即[癌变]用的累计回复量：×2^X 后立即按癌变阈值复核一次。",
    "淬火": "当前耐久+X，不超过各自的耐久上限（满耐久条目无收益）。",
    "涌潮": "法限变为∞期间当前法力可突破法限；到期把当前法力压回原法限。与遗物【苍白之花】同域，但可作用于任意目标。",
    "迟滞": "每一次行动所需出手+1，含闪避、招架这类零出手的回合外行动。",
    # 2026-12-06：【招架】改为【庇护】的衍生道纹（任意伤害、支付并返还当前法力、受束缚限制），进本索引。
    "庇护": "免疫的是「被敌方选为[目标]」这一事件本身：攻击按击（一击一次选中）、道纹按一次发动各消耗1次；"
            "被免疫的那次效果整体不结算，不是减免也不是格挡。必中不拦庇护（庇护不是回合外行动）。",
}

def tetra_chain(region):
    """把一个副本的四面体关系渲染成「反转/转换/曲解 各一组 ⇄」的文本。"""
    blocks = []
    for name, edges in ResonanceEngine.tetrahedra_of_region(region).items():
        groups = {}
        for src, rtype, dst in edges:
            groups.setdefault(rtype, []).append(
                f"{display_resonance_node(src)}⇄{display_resonance_node(dst)}")
        rendered = "；".join(f"{rtype}：{'、'.join(pairs)}"
                             for rtype, pairs in groups.items())
        blocks.append(f"{name}（{rendered}）")
    return "　｜　".join(blocks)

# ---------- 渲染 ----------
L = []
A = L.append
A("# 全道纹索引")
A("")
A("查道纹用这份。每条写清：怎么支付、效果是什么、作用在谁身上、和哪些道纹互为残韵、哪些怪物会带。")
A("规则的完整叙述以[规则正文](规则正文.md)为准，这里只做速查。")
A("")
A(f"本索引收录 {len(DaoWenEngine._registry) + len(DRAFT_DAOWEN)} 条道纹："
  f"先天 {len(INNATE_NAMES)}、武学修习 {len(MARTIAL_NAMES)}、"
  f"通用核心（四面体一·二）{len(SHAFA_LOOP_DAOWEN)}、衍生道纹 {len(derivative_rules.DERIVATIVE_SPECS)}、"
  f"副本专属 {sum(len(region_daowen_order(r)) for r in REGION_EXCLUSIVE_DAOWEN)}、"
  f"鲛族 {sum(len(pool) for pool in RACE_EXCLUSIVE_DAOWEN.values())}、"
  f"初拥 {len(FIRST_EMBRACE_DAOWEN)}、"
  f"其他通用 {len(OTHER_DAOWEN)}、副本未开放 {len(UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN)}。")
A("")
A("> 通用规则（自由控X、[目标]与闪避、代价结算、平分、声明、怪物冷却道纹X≤1 等）见[规则正文](规则正文.md)，本文件不重复。")
A("")
A("## 目录")
A("")
A("- [总览表](#总览表)")
A(f"- [先天道纹（{len(INNATE_NAMES)}）](#先天道纹{len(INNATE_NAMES)})")
A(f"- [武学修习道纹（{len(MARTIAL_NAMES)}）](#武学修习道纹{len(MARTIAL_NAMES)})")
A(f"- [通用核心（四面体一·二，{len(SHAFA_LOOP_DAOWEN)}）](#通用核心四面体一二{len(SHAFA_LOOP_DAOWEN)})")
A(f"- [其他通用道纹（{len(OTHER_DAOWEN)}）](#其他通用道纹{len(OTHER_DAOWEN)})")
A(f"- [衍生道纹（{len(derivative_rules.DERIVATIVE_SPECS)}）](#衍生道纹{len(derivative_rules.DERIVATIVE_SPECS)})")
for _r in REGION_EXCLUSIVE_DAOWEN:
    A(f"- [{_r}专属（{len(region_daowen_order(_r))}）](#{_r}专属{len(region_daowen_order(_r))})")
for _race, _pool in RACE_EXCLUSIVE_DAOWEN.items():
    A(f"- [{_race}专属（{len(_pool)}）](#{_race}专属{len(_pool)})")
if BLOODLINE_EXCLUSIVE_DAOWEN:
    A(f"- [血族专属（{len(BLOODLINE_EXCLUSIVE_DAOWEN)}）](#血族专属{len(BLOODLINE_EXCLUSIVE_DAOWEN)})")
A(f"- [初拥专属（{len(FIRST_EMBRACE_DAOWEN)}）](#初拥专属{len(FIRST_EMBRACE_DAOWEN)})")
A("- [道纹归属与学习规则](#道纹归属与学习规则)")
A("")
A("---")
A("")

# 总览表
A("## 总览表")
A("")
A("| 道纹 | 分类 | 来源／修习途径 | 支付方式 | [目标] | 残韵路径（双向） | 承载怪物 |")
A("| --- | --- | --- | --- | --- | --- | --- |")
CAT_LABEL = {
    "shaifa": "通用核心", "common": "通用",
    "扭曲都市": "扭曲专属", "罪孽都市": "罪孽专属", "龙心谷": "龙心专属",
    "乱葬岗": "乱葬专属", "沉沦海": "沉沦海专属", "荒疫古城": "荒疫专属", "鲛族": "鲛族专属",
    "bloodline": "血族专属", "other": "其他通用", "first_embrace": "初拥专属", "unimpl": "副本未开放",
    "derivative": "衍生", "innate": "先天", "martial": "武学修习",
}
for name in sorted(DaoWenEngine._registry, key=lambda n: (list(CATEGORY).index(n), n)):
    pass
order = (INNATE_NAMES + MARTIAL_NAMES
         + list(SHAFA_LOOP_DAOWEN) + ["全力", "必中", "飞行", "全速", "压迫", "弱化", "强化"] + ["共罪", "怜悯"]
         + [n for r in REGION_EXCLUSIVE_DAOWEN for n in region_daowen_order(r)]
         + [n for pool in RACE_EXCLUSIVE_DAOWEN.values() for n in sorted(pool)]
         + sorted(BLOODLINE_EXCLUSIVE_DAOWEN)
         + sorted(FIRST_EMBRACE_DAOWEN)
         + list(UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN)
         + [s.name for s in derivative_rules.DERIVATIVE_SPECS])
for name in order:
    out = "、".join(out_edges[name]) if out_edges[name] else "—"
    if name == "共罪":
        out = "—（不属于残韵闭环）"
    c = carriers.get(name, [])
    cstr = "、".join(c[:6]) + (f"…+{len(c)-6}" if len(c) > 6 else "") or "—"
    origin = daowen_origin(name)
    A(f"| {name} | {daowen_classification(name)} | {origin['source']}／{origin['path']} | {costs[name]} | {target_label(name)} | {out} | {cstr} |")
A("")
A("> 「…」表示承载怪物超过 6 种，逐条见下方分类小节。")
A("")
A("---")
A("")

def section(title, names, note_lines=(), loop=None, loop_title=None):
    A(f"## {title}")
    A("")
    for n in note_lines:
        A(n)
        A("")
    if loop:
        A(f"残韵关系（四面体，双向）：{tetra_chain(loop)}")
        A("")
    for name in names:
        A(f"### {name}")
        # 条目正文必须以道纹名开头：旧模板漏了名字，只渲染成「X：支付：…」。
        A(f"{name}X：{costs[name]}。{effects[name]}" if effects[name]
          else f"{name}X：{costs[name]}。")
        origin = daowen_origin(name)
        meta = [f"分类：{daowen_classification(name)}（按获取方式）",
                f"来源：{origin['source']}", f"修习途径：{origin['path']}",
                f"获取条件：{origin['acquire']}", f"[目标]：{target_label(name)}"]
        if name in DRAFT_DAOWEN:
            meta.append("执行状态：当前定义尚未实现")
        if name == "共罪":
            meta.append("残韵路径：—（不属于残韵闭环）")
        elif out_edges[name]:
            meta.append("残韵路径（双向）：" + "、".join(out_edges[name]))
        c = carriers.get(name, [])
        meta.append("承载：" + ("、".join(c) if c else "—"))
        A(f"> {' ｜ '.join(meta)}")
        if name in NOTES:
            A(f"> 注：{NOTES[name]}")
        A("")

section(f"先天道纹（{len(INNATE_NAMES)}）", INNATE_NAMES,
        note_lines=["**道纹分类（按获取方式，只有两类）**：先天＝出生自带，后天＝通过叙事中的修习／发现／学习／残韵／衍生获得。来源／修习途径／残韵关联／获取条件另行记录（见总览表与各条目注记），不构成第三类。",
                    "先天道纹：任意角色（含[造物]——先天＝任何角色天生就有）出生即持有；不属任何四面体，不进开局【发现】、局外【学习】、残韵、衍生任何获取池；不占死者之页，也不计入命零碎片的\"道纹数×5\"。",
                    "所有道纹不分先天后天，一律走同一套登记／持有／发动／结算；不按来源、身份或阵营另开入口。"])

section(f"武学修习道纹（{len(MARTIAL_NAMES)}）", MARTIAL_NAMES,
        note_lines=["后天道纹：经武学／武术修习获得；不在学习／典当／残韵／衍生池。",
                    "【太极】即原【攻击】行动条目（道纹化改名）：支付2X次出手，以攻击行动的两阶段逐击流程发动，不经单步施法；没有\"普攻\"，不持有【太极】不能攻击。"])

section(f"通用核心（四面体一·二，{len(SHAFA_LOOP_DAOWEN)}）", list(SHAFA_LOOP_DAOWEN),
        note_lines=["开局【发现】初始道纹只从本闭环抽（随机列出3种未持有候选，显式选1；杀伐不是默认起手）。",
                    "通用核心道纹为人类侧基础概念，局外可经学习/残韵获得。"],
        loop="通用")

section(f"其他通用道纹（{len(OTHER_DAOWEN)}）", OTHER_DAOWEN,
        note_lines=["后天道纹：不属于通用四面体一·二（发现池），也不属于任何副本专属池。",
                    "【封印】属通用，关系见通用四面体四。"])

DERIVATIVE_NAMES = [s.name for s in derivative_rules.DERIVATIVE_SPECS]
for spec in derivative_rules.DERIVATIVE_SPECS:
    if spec.name not in NOTES:
        NOTES[spec.name] = f"【{spec.parent}】衍生：{spec.note}"
section(f"衍生道纹（{len(DERIVATIVE_NAMES)}）", DERIVATIVE_NAMES,
        note_lines=[
            "公式：母本道纹→支付【转换】×1＋血限2＋灵魂碎片3→从该母本的衍生道纹池中【发现】一种衍生道纹获取。",
            "衍生是局内独立行动，占 0 次主动出手、不结束回合、不消耗精力；领取／刷新／放弃同样占 0 出手。完整口径见[规则正文](规则正文.md#衍生道纹)。",
            "每个衍生道纹独立占用 1 张死者之页；对本次结果不满意可重新支付血限2刷新选项。",
            "衍生道纹严格受限于母本道纹的法则领域，不可跨界产生其他道纹的法则效果；其本质是法则内部的收益置换——改变支付途径，或牺牲灵活性、安全性、适用性来换更高数值汇率或特殊机制。",
            "只能通过衍生发现获取：不进学习／典当／开局发现池，不占残韵四面体节点；衍生道纹自身不能再作母本。完整口径见[规则正文](规则正文.md#衍生道纹)。",
            "多途径道纹一律只留一条途径：母本【杀伐】法力X→生命-X²、【聚能】出手X→获得法力、【再生】法力X→回复4X生命；其余同效果途径全部列为衍生道纹。",
        ])

section("通用道纹（四面体三·四，7）",
        ["全力", "必中", "飞行", "全速", "压迫", "弱化", "强化"],
        note_lines=["七种道纹均属于通用道纹，可通过局外【学习】直接习得，也可经残韵获得。",
                    "残韵关系（双向）：四面体三：反转 强化⇄弱化、全力⇄全速；转换 强化⇄全力、弱化⇄全速；曲解 强化⇄全速、弱化⇄全力。",
                    "四面体四：反转 必中⇄飞行、压迫⇄篡改；转换 必中⇄压迫、飞行⇄篡改；曲解 必中⇄篡改、飞行⇄压迫。",
                    "怪物重复发动同一道纹按同一X计费；怪物使用冷却代价类道纹时X≤1。"])
A("> 旧道纹【愤怒】已转换为消耗品【怒火针】，固定使指定目标法力消耗减半，持续2回合；详见[物品索引](物品索引.md#怒火针)。")
A("")

for region in REGION_EXCLUSIVE_DAOWEN:
    ns = region_daowen_order(region)
    tier = REGION_TIERS[region]
    notes = [f"副本阶级：{'一二三四'[tier-1]}阶。学习门禁：先经残韵从本副本怪物处转化获得至少一种本副本道纹，此后才可学习本副本其它专属道纹；其它副本专属道纹不可学习。"]
    if region == "沉沦海":
        notes.append("【唤潮】【蜃景】不属于闭环，由鲛渊陵墓的两个独立选项获得；怪物面板既有配置保留。")
        notes.append("【流动】【遗忘】须按X选择持续状态，流动还要另选接收目标；可选状态数量不足时拒绝发动。")
        notes.append("【涌潮】与【冰冻】互为反转，效果与遗物【苍白之花】同域。")
    if region == "龙心谷":
        notes.append("龙心谷满 8 纹、两组四面体（2026-11-08 最终结构）：四面体一=淬火/炽热/百炼/锈蚀，四面体二=锻造/熔化/回炉/重铸。")
        notes.append("【锻造】只发现既有固定规格消耗品，不接受自定义物品名称或效果；领取时耐久按本次 X 覆盖。")
    section(f"{region}专属（{len(ns)}）", list(ns), note_lines=notes,
            loop=region, loop_title=region)
    if region == "龙心谷":
        A("> 原龙心谷专属道纹【加害】已正式转换为消耗品【灼罪钉】，固定使指定目标每次受到伤害+1，持续2回合；详见[物品索引](物品索引.md#灼罪钉)。")
        A("")

for race, pool in RACE_EXCLUSIVE_DAOWEN.items():
    section(f"{race}专属（{len(pool)}）", sorted(pool),
            note_lines=[f"仅通过{race}专属机制获得；不计入任何副本专属学习池。"])

if BLOODLINE_EXCLUSIVE_DAOWEN:
    section(f"血族专属（{len(BLOODLINE_EXCLUSIVE_DAOWEN)}）", sorted(BLOODLINE_EXCLUSIVE_DAOWEN),
            note_lines=["仅通过血族专属机制获得；不计入任何副本专属学习池。",
                        "血族专属获取机制尚未接入；当前不可通过局外学习、【典当】发现或残韵获得。"])
else:
    A("> 原血族专属道纹【消灾】已改为消耗品【逆命筹】，详见[物品索引](物品索引.md#逆命筹)。")

section(f"初拥专属（{len(FIRST_EMBRACE_DAOWEN)}）", sorted(FIRST_EMBRACE_DAOWEN),
        note_lines=["初拥之夜专属道纹：仅由对应初拥选项授予，不可通过局外学习、【典当】发现或残韵获得。"])

for owner in sorted(set(UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN.values())):
    names = [name for name, region in UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN.items() if region == owner]
    section(f"{owner}专属道纹（{len(names)}）", names,
            note_lines=["所属副本尚未开放：这些道纹的条文已定，但暂时无法学习或获得。"])

A("---")
A("")
A("## 道纹归属与学习规则")
A("")
A("0. **道纹分类（按获取方式，只有两类）**：先天＝出生自带（【聚能】【召唤】【阴阳】；不进任何获取池，不占死者之页）；后天＝通过叙事中的修习／发现／学习／残韵／衍生获得（【太极】是【阴阳】的衍生道纹，【招架】是【庇护】的衍生道纹）。以下 1–8 条是**来源与获取条件**，不构成第三种分类。")
A("1. **通用核心（四面体一·二）**：开局发现初始道纹的来源；人类侧基础概念。")
A("2. **副本专属**：学习门槛=先经残韵从本副本怪物转化获得至少一种；其它副本专属不可学。")
A("3. **通用道纹**：全力、必中、飞行、全速、压迫、弱化、强化均属于通用道纹，开放局外【学习】。")
A("4. **血族专属转换消耗品**：【逆命筹】当前尚无专属获取机制。")
A("5. **初拥专属**：【真理】仅由初拥之夜选项5授予，不可通过局外学习、【典当】发现或残韵获得。")
A("6. **角色道纹唯一**：同名道纹不重复存在；通过残韵获得的道纹X按自由规则（自由控X）自定义。")
A("7. **道纹默认局内发动**；局外发动须条文明示，当前明示项为【真理】【唤潮】【蜃景】；【唤潮】【蜃景】仅作用于开放地图。")
A("8. **自由控X（自由规则的下属条文，不单独成规）**：发动时可自由指定 1 ≤ X ≤ 当前可用法力/代价上限；【波及】的X还受合法目标数封顶；【共罪】的目标数随X（X个非自身目标），持续∞。")
A("")

out = ROOT / "全道纹索引.md"
wanted = "\n".join(L) + "\n"

if "--check" in sys.argv:
    # 与 gen_rules.py / gen_ai_context.py 同口径：只校验不落盘，供 CI 与收尾自检调用。
    if not out.exists():
        print(f"MISSING: 缺少 {out.name}，请跑 python3 sim/gen_daowen_index.py")
        raise SystemExit(1)
    if out.read_text(encoding="utf-8") != wanted:
        print("DRIFT: 全道纹索引.md 与引擎/事实源不一致，请跑 python3 sim/gen_daowen_index.py")
        diff = difflib.unified_diff(
            out.read_text(encoding="utf-8").splitlines(),
            wanted.splitlines(),
            fromfile="全道纹索引.md",
            tofile="sim/gen_daowen_index.py",
            lineterm="",
        )
        print("\n".join(diff))
        raise SystemExit(1)
    print(f"OK: 全道纹索引.md 与引擎一致（{len(L)} lines, {len(DaoWenEngine._registry) + len(DRAFT_DAOWEN)} indexed daowen; {len(DaoWenEngine._registry)} runtime）")
    raise SystemExit(0)

out.write_text(wanted, encoding="utf-8")
print(f"written {out}: {len(L)} lines, {len(DaoWenEngine._registry) + len(DRAFT_DAOWEN)} indexed daowen; {len(DaoWenEngine._registry)} runtime")
