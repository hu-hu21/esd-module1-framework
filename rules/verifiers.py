# -*- coding: utf-8 -*-
"""核验规则引擎：7 条基础核验规则 + 判据卡可执行形式求值

设计原则：
1. 取不到数就返回 NODATA，绝不猜值、绝不用模型知识补数；
2. 每条输出必须带上容差来源（规范值 / 经验值），两者在意见里分开表述；
3. 规则能执行的前提是报告里给出了可比对的数，纯文字描述一律判“无法核验”。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from typing import List, Dict, Optional, Tuple

from rules.criteria_cards import CriteriaCard, NORM, EXP, fmt_value

PASS, FAIL, NODATA = "pass", "fail", "nodata"

RULE_SOURCE_NORM = "规范值"
RULE_SOURCE_EXP = "经验值"


@dataclass
class CheckResult:
    rule: str
    status: str                 # pass / fail / nodata
    detail: str
    tolerance: str = ""
    tolerance_source: str = ""  # 规范值 / 经验值
    values: Dict = field(default_factory=dict)
    card_id: str = ""

    @property
    def is_fail(self) -> bool:
        return self.status == FAIL

    def to_dict(self) -> dict:
        return asdict(self)

    def line(self) -> str:
        tag = {"pass": "通过", "fail": "超差", "nodata": "无法核验"}[self.status]
        tail = ""
        if self.tolerance:
            tail = "（%s %s；依据性质：%s）" % (
                "合格标准" if self.card_id else "容差", self.tolerance, self.tolerance_source)
        return "[%s] %s：%s%s" % (tag, self.rule, self.detail, tail)


# ============================================================
# 数值抽取：只认报告里明确写出的数，抽不到就是抽不到
# ============================================================
NUM = r"([0-9]+(?:\.[0-9]+)?)"


def _grab(text: str, patterns: List[str]) -> Optional[float]:
    for p in patterns:
        m = re.search(p, text)
        if m:
            try:
                return float(m.group(1))
            except (TypeError, ValueError):
                continue
    return None


def _rel_dev(a: float, b: float) -> float:
    base = abs(b) if b else 1.0
    return abs(a - b) / base


def extract_facts(text: str) -> Dict[str, Optional[float]]:
    """从报告文本里抽取核验所需的少数几个数，全部可为 None"""
    return {
        "block_tonnage_sum": _grab(text, [r"块段吨位(?:合计|之和)[^0-9]{0,12}" + NUM,
                                          r"块段(?:资源量)?合计[^0-9]{0,12}" + NUM]),
        "total_tonnage": _grab(text, [r"全矿资源量[^0-9]{0,12}" + NUM,
                                      r"资源量合计[^0-9]{0,12}" + NUM,
                                      r"总资源量[^0-9]{0,12}" + NUM]),
        "block_grade": _grab(text, [r"块段(?:平均)?品位[^0-9]{0,14}" + NUM,
                                    r"块段平均品位[^0-9]{0,14}" + NUM]),
        "sample_weighted_grade": _grab(text, [r"样品长度加权(?:平均)?(?:品位|计算)[^0-9]{0,14}" + NUM,
                                              r"加权平均品位[^0-9]{0,14}" + NUM,
                                              r"长度加权[^0-9]{0,14}" + NUM]),
        "block_density": _grab(text, [r"块段(?:平均)?体重[^0-9]{0,12}" + NUM,
                                      r"体重取(?:值)?[^0-9]{0,12}" + NUM]),
        "measured_density": _grab(text, [r"实测体重[^0-9]{0,12}" + NUM,
                                         r"体重样平均[^0-9]{0,12}" + NUM]),
        "inner_check_ratio": _grab(text, [r"内检(?:样品|样)?(?:比例|率)?[^0-9]{0,10}" + NUM + r"\s*%"]),
        "outer_check_ratio": _grab(text, [r"外检(?:样品|样)?(?:比例|率)?[^0-9]{0,10}" + NUM + r"\s*%"]),
        "sample_length": _grab(text, [r"采样长度[^0-9]{0,10}" + NUM]),
        "map_area": _grab(text, [r"图件(?:标注)?面积[^0-9]{0,10}" + NUM]),
        "table_area": _grab(text, [r"计算表(?:取用)?面积[^0-9]{0,10}" + NUM]),
        "map_thickness": _grab(text, [r"图件(?:标注)?厚度[^0-9]{0,10}" + NUM]),
        "table_thickness": _grab(text, [r"计算表(?:取用)?厚度[^0-9]{0,10}" + NUM]),
        "inferred_as_measured": 1.0 if re.search(
            r"推断资源量[^。；]{0,20}(按|作为|归为|表述为|计入)[^。；]{0,8}(控制资源量|探明资源量)", text) else None,
    }


# ============================================================
# 七条基础核验规则
# ============================================================
def rule_tonnage_closure(facts: dict) -> CheckResult:
    a, b = facts.get("block_tonnage_sum"), facts.get("total_tonnage")
    if a is None or b is None:
        return CheckResult("吨位闭合", NODATA,
                           "报告未同时给出块段吨位合计与全矿资源量，无法核验分项与合计是否闭合",
                           "±0.5%", RULE_SOURCE_NORM, {"块段合计": a, "全矿": b})
    dev = _rel_dev(a, b)
    ok = dev <= 0.005
    return CheckResult("吨位闭合", PASS if ok else FAIL,
                       "块段合计 %g 与全矿 %g 偏差 %.2f%%%s" % (
                           a, b, dev * 100, "" if ok else "，分项与合计不符"),
                       "±0.5%", RULE_SOURCE_NORM, {"块段合计": a, "全矿": b, "偏差": round(dev, 4)})


def rule_grade_weight(facts: dict) -> CheckResult:
    a, b = facts.get("block_grade"), facts.get("sample_weighted_grade")
    if a is None or b is None:
        return CheckResult("品位加权", NODATA,
                           "报告未同时给出块段品位与样品长度加权平均品位，无法反算复现",
                           "±5%（相对）", RULE_SOURCE_NORM, {})
    dev = _rel_dev(a, b)
    ok = dev <= 0.05
    return CheckResult("品位加权", PASS if ok else FAIL,
                       "块段品位 %g 与样品加权 %g 相对偏差 %.1f%%%s" % (
                           a, b, dev * 100, "" if ok else "，块段品位无法由样品反算"),
                       "±5%（相对）", RULE_SOURCE_NORM, {"块段品位": a, "样品加权": b, "偏差": round(dev, 4)})


def rule_bulk_density(facts: dict) -> CheckResult:
    a, b = facts.get("block_density"), facts.get("measured_density")
    if a is None:
        return CheckResult("体重取值", NODATA, "报告未给出块段体重取值，无法核验", "±3%", RULE_SOURCE_NORM, {})
    if b is None:
        return CheckResult("体重取值", FAIL,
                           "块段体重取 %g 但未提供实测体重样结果，体重取值缺实测依据" % a,
                           "±3%", RULE_SOURCE_NORM, {"块段体重": a})
    dev = _rel_dev(a, b)
    ok = dev <= 0.03
    return CheckResult("体重取值", PASS if ok else FAIL,
                       "块段体重 %g 与实测 %g 偏差 %.1f%%" % (a, b, dev * 100),
                       "±3%", RULE_SOURCE_NORM, {"块段体重": a, "实测": b, "偏差": round(dev, 4)})


def rule_map_table(facts: dict) -> CheckResult:
    pairs = [(k, facts.get("map_" + k), facts.get("table_" + k)) for k in ("area", "thickness")]
    got = [(k, a, b) for k, a, b in pairs if a is not None and b is not None]
    if not got:
        return CheckResult("图数一致", NODATA, "报告未同时给出图件标注值与计算表取用值，无法核对", "完全一致", RULE_SOURCE_NORM, {})
    bad = [(k, a, b) for k, a, b in got if abs(a - b) > 1e-9]
    if bad:
        detail = "；".join("%s 图件 %g 与计算表 %g" % ("面积" if k == "area" else "厚度", a, b) for k, a, b in bad)
        return CheckResult("图数一致", FAIL, "图表取值不一致：" + detail, "完全一致", RULE_SOURCE_NORM, {})
    return CheckResult("图数一致", PASS, "图件与计算表取值一致", "完全一致", RULE_SOURCE_NORM, {})


def rule_category_match(facts: dict) -> CheckResult:
    v = facts.get("inferred_as_measured")
    if v is None:
        return CheckResult("类别匹配", NODATA,
                           "报告中未识别到资源量类别与工程控制程度的对应表述，无法判定是否越级",
                           "不得越级", RULE_SOURCE_NORM, {})
    return CheckResult("类别匹配", FAIL, "推断资源量按控制资源量表述，资源量类别越级",
                       "不得越级", RULE_SOURCE_NORM, {})


def rule_sampling(facts: dict) -> CheckResult:
    inner, outer = facts.get("inner_check_ratio"), facts.get("outer_check_ratio")
    if inner is None and outer is None:
        return CheckResult("采样合规", NODATA, "报告未给出内检、外检比例，无法核验采样合规性",
                           "内检≥10%、外检≥5%", RULE_SOURCE_NORM, {})
    problems = []
    if inner is not None and inner < 10:
        problems.append("内检比例 %.1f%% 低于 10%%" % inner)
    if outer is not None and outer < 5:
        problems.append("外检比例 %.1f%% 低于 5%%" % outer)
    if problems:
        return CheckResult("采样合规", FAIL, "；".join(problems) + "，采样代表性不足",
                           "内检≥10%、外检≥5%", RULE_SOURCE_NORM,
                           {"内检%": inner, "外检%": outer})
    return CheckResult("采样合规", PASS,
                       "内检 %s%%、外检 %s%% 达到规范要求" % (inner, outer),
                       "内检≥10%、外检≥5%", RULE_SOURCE_NORM, {"内检%": inner, "外检%": outer})


COORD_KEYWORDS = re.compile(r"坐标系统?(不一致|不统一|混用|未转换)|坐标系混用|坐标不闭合")


def rule_coordinate(report_text: str) -> CheckResult:
    m = COORD_KEYWORDS.search(report_text)
    if m:
        return CheckResult("坐标闭合", FAIL, "报告自述图件坐标系统不一致（%s），剖面与钻孔标高无法闭合" % m.group(0),
                           "闭合", RULE_SOURCE_NORM, {})
    if re.search(r"坐标系统[^。；]{0,20}(一致|统一|已转换)", report_text):
        return CheckResult("坐标闭合", PASS, "报告说明各图件坐标系统已统一", "闭合", RULE_SOURCE_NORM, {})
    return CheckResult("坐标闭合", NODATA, "报告未说明各图件坐标系统是否统一，无法核验坐标闭合",
                       "闭合", RULE_SOURCE_NORM, {})


BASE_RULES = [
    ("吨位闭合", "块段吨位合计与全矿资源量", "±0.5%", RULE_SOURCE_NORM),
    ("品位加权", "单工程样品加权平均与块段品位", "±5%（相对）", RULE_SOURCE_NORM),
    ("体重取值", "各块段体重与实测体重样结果", "±3%", RULE_SOURCE_NORM),
    ("图数一致", "图件标注面积、厚度与计算表取用值", "完全一致", RULE_SOURCE_NORM),
    ("类别匹配", "资源量类别与工程控制程度", "不得越级", RULE_SOURCE_NORM),
    ("采样合规", "采样长度、内外检比例与规范要求", "按规范", RULE_SOURCE_NORM),
    ("坐标闭合", "剖面、钻孔、储量计算图坐标与标高", "闭合", RULE_SOURCE_NORM),
]

# 七条规则全部针对资源量估算与勘查质量，归地质角色执行。
# 采矿角色禁止“自行重算资源量、质疑化验结果”，只声明沿用，不重复核验。
BASE_RULE_OWNER = "geology"

# 每条规则能对上的库内条款；没有对应条款的（图数一致、坐标闭合）留空，
# 宁可写“库中未收录依据”，也不硬套条号。
RULE_CLAUSE = {
    "吨位闭合": ("GB/T 17766-2020", "5.2"),
    "品位加权": ("GB/T 17766-2020", "5.3"),
    "体重取值": ("GB/T 17766-2020", "5.4"),
    "类别匹配": ("GB/T 17766-2020", "4.2"),
    "采样合规": ("GB/T 17766-2020", "6.2"),
}


def run_base_rules(report_text: str, facts: Optional[dict] = None) -> List[CheckResult]:
    f = facts or extract_facts(report_text)
    return [
        rule_tonnage_closure(f),
        rule_grade_weight(f),
        rule_bulk_density(f),
        rule_map_table(f),
        rule_category_match(f),
        rule_sampling(f),
        rule_coordinate(report_text),
    ]


# ============================================================
# 判据卡可执行形式求值
# ============================================================
_OPS = {
    ">=": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    "<": lambda a, b: a < b,
    "==": lambda a, b: abs(a - b) < 1e-9,
    "!=": lambda a, b: abs(a - b) >= 1e-9,
}


def eval_card(card: CriteriaCard, params: Dict[str, float]) -> CheckResult:
    """按卡的可执行形式对报告参数求值；取不到字段就是无法核验，不推断"""
    fname = card.executable.get("字段名", "")
    op = card.executable.get("比较符", "==")
    thr = card.executable.get("阈值", 0)
    label = card.field_label
    if fname not in params or params[fname] is None:
        return CheckResult(card.review_item, NODATA,
                           "报告未提供%s的可取值（取数位置：%s），本项无法核验" % (
                               label, card.executable.get("取数位置", "-")),
                           card.pass_criteria, card.basis_nature, {}, card.card_id)
    val = params[fname]
    fn = _OPS.get(op)
    if fn is None:
        return CheckResult(card.review_item, NODATA, "比较符 %s 未实现" % op,
                           str(thr), card.basis_nature, {"取值": val}, card.card_id)
    try:
        ok = fn(float(val), float(thr))
    except (TypeError, ValueError):
        return CheckResult(card.review_item, NODATA, "取值 %s 非数值，无法比较" % val,
                           str(thr), card.basis_nature, {"取值": val}, card.card_id)
    kind = card.value_kind
    if kind == "flag":
        # flag 只有“是否落实”两种状态，套“不低于/等于”会读成病句
        ok_word = "已落实" if float(val) >= 0.5 else "未落实"
        detail = "%s%s" % (label, ok_word)
        tolerance = ""
    elif op in ("==", "!=") and float(thr) == 0:
        # “处数为 1，要求等于 0”里的等号是给机器的，给用户就说“不得出现”
        detail = "%s为 %s，要求%s%s" % (label, fmt_value(fname, val),
                                      "不得出现" if op == "==" else "不得为空", "")
        tolerance = "不得有" if op == "==" else "必须有"
    else:
        detail = "%s为 %s，要求%s %s" % (label, fmt_value(fname, val),
                                       _OP_WORD.get(op, op), fmt_value(fname, thr))
        tolerance = "%s %s" % (_OP_WORD.get(op, op), fmt_value(fname, thr))
    if not ok:
        detail += "；%s" % card.fail_judgment
    basis_note = "" if card.has_basis else "（依据条号待补，阈值为经验值）"
    return CheckResult(card.review_item, PASS if ok else FAIL, detail + basis_note,
                       tolerance, card.basis_nature, {"取值": val, "阈值": thr}, card.card_id)


_OP_WORD = {">=": "不低于", "<=": "不高于", ">": "高于", "<": "低于",
            "==": "等于", "!=": "不等于"}


def run_cards(cards: List[CriteriaCard], params: Dict[str, float]) -> List[CheckResult]:
    return [eval_card(c, params) for c in cards]


def summarize(results: List[CheckResult]) -> dict:
    return {
        "pass": sum(1 for r in results if r.status == PASS),
        "fail": sum(1 for r in results if r.status == FAIL),
        "nodata": sum(1 for r in results if r.status == NODATA),
        "total": len(results),
    }
