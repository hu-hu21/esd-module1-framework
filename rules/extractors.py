# -*- coding: utf-8 -*-
"""判据卡取数：把报告里能读到的表述/数值，映射成各卡可执行形式所需的字段

规则只有一条：能从报告原文确定性推出的才给值，推不出就返回 None，
由 eval_card 统一输出“无法核验”。这里不做任何行业经验补数。
"""
from __future__ import annotations

import re
from typing import Dict, Optional

from rules.verifiers import NUM, _grab, _rel_dev, extract_facts


def _pct(text: str, pats) -> Optional[float]:
    """百分比一律归一到 0—1，报告写 8% 与写 0.08 等价"""
    v = _grab(text, pats)
    if v is None:
        return None
    return round(v / 100.0, 4) if v > 1 else v


def _flag(text: str, pos_pats, neg_pats=None) -> Optional[int]:
    """有正面表述记 1，有反面表述记 0，都没有就是没写（None）"""
    for p in (neg_pats or []):
        if re.search(p, text):
            return 0
    for p in pos_pats:
        if re.search(p, text):
            return 1
    return None


def _count(text: str, pats) -> Optional[float]:
    return _grab(text, pats)


# ------------------------------------------------------------
# 地质
# ------------------------------------------------------------
def _geology_params(text: str, facts: dict) -> Dict[str, Optional[float]]:
    p: Dict[str, Optional[float]] = {}

    stage = _flag(
        text,
        [r"(普查|详查|勘探|预查)[^。；]{0,40}(完成|达到|满足)[^。；]{0,20}阶段要求",
         r"勘查阶段[^。；]{0,20}(普查|详查|勘探)",
         r"(普查|详查|勘探)阶段"],
        [r"(普查|预查)[^。；]{0,30}(直接|按)[^。；]{0,10}(勘探|详查)"])
    p["declared_stage_workload_ratio"] = (1.0 if stage == 1 else (0.0 if stage == 0 else None))

    spacing = _grab(text, [r"工程间距[^0-9]{0,14}" + NUM + r"\s*m",
                           r"勘探线间距[^0-9]{0,14}" + NUM])
    norm_spacing = _grab(text, [r"(?:规范|设计)工程间距[^0-9]{0,14}" + NUM,
                                r"网度[^0-9]{0,14}" + NUM])
    p["actual_spacing_over_norm"] = (
        round(spacing / norm_spacing, 3) if spacing and norm_spacing else None)

    cross = re.search(r"(跨层|跨段|合并采样)", text)
    p["sample_cross_layer_count"] = (1.0 if cross else (
        0.0 if re.search(r"(未跨层|不跨层|分层采样|单层采样)", text) else None))

    # 内检要求≥10%、外检要求≥5%，两个门槛不同，不能取 min 后统一比 10%。
    # 这里换算成“相对各自下限的完成比例”，最差的一项即整体达标度。
    inner = facts.get("inner_check_ratio")
    outer = facts.get("outer_check_ratio")
    ratios = []
    if inner is not None:
        ratios.append(inner / 10.0)
    if outer is not None:
        ratios.append(outer / 5.0)
    p["inner_check_ratio"] = round(min(ratios), 4) if ratios else None
    p["assay_pass_ratio"] = _pct(text, [r"(?:化验|分析|内检)[^。；]{0,12}合格率[^0-9]{0,10}" + NUM + r"\s*%"])

    a, b = facts.get("block_tonnage_sum"), facts.get("total_tonnage")
    p["tonnage_closure_dev"] = round(_rel_dev(a, b), 5) if (a and b) else None

    g1, g2 = facts.get("block_grade"), facts.get("sample_weighted_grade")
    p["grade_weight_dev"] = round(_rel_dev(g1, g2), 4) if (g1 and g2) else None

    d1, d2 = facts.get("block_density"), facts.get("measured_density")
    p["bulk_density_dev"] = round(_rel_dev(d1, d2), 4) if (d1 and d2) else None

    mism = _count(text, [r"图数不一致[^0-9]{0,8}" + NUM + r"\s*(?:处|项)",
                         r"图数不符[^0-9]{0,8}" + NUM])
    if mism is not None:
        p["map_table_mismatch_count"] = mism
    else:
        ma, ta = facts.get("map_area"), facts.get("table_area")
        mt, tt = facts.get("map_thickness"), facts.get("table_thickness")
        probes = [(ma, ta), (mt, tt)]
        got = [(x, y) for x, y in probes if x is not None and y is not None]
        p["map_table_mismatch_count"] = (
            float(sum(1 for x, y in got if abs(x - y) > 1e-9)) if got else None)

    p["category_upgrade_count"] = (1.0 if facts.get("inferred_as_measured") else (
        0.0 if re.search(r"(推断资源量)[^。；]{0,30}(单独|分别)[^。；]{0,10}(统计|表述)", text) else None))

    p["industrial_index_argued"] = _flag(
        text,
        [r"工业指标[^。；]{0,30}(论证|经济技术|推荐)"],
        [r"工业指标[^。；]{0,20}(未论证|沿用|直接引用)"])

    p["high_grade_handled"] = _flag(
        text,
        [r"特高品位[^。；]{0,30}(处理|剔除|单独|圈出)"],
        [r"(未处理特高品位|特高品位[^。；]{0,20}未处理)"])

    p["extrapolation_over_limit"] = _flag(
        text,
        [r"(无限外推|超过[^。；]{0,10}外推|外推[^。；]{0,10}过度)"],
        [r"(未外推|不外推|外推[^。；]{0,10}(合理|未超))"])
    if p["extrapolation_over_limit"] is not None:
        p["extrapolation_over_limit"] = float(p["extrapolation_over_limit"])

    p["method_fit_argued"] = _flag(
        text,
        [r"(估算方法)[^。；]{0,30}(适用|论证|比选|选择依据)"],
        [r"(估算方法)[^。；]{0,20}(未论证|未说明)"])

    p["volume_calc_traceable"] = _flag(
        text,
        [r"(块段|断面)[^。；]{0,20}(参数)[^。；]{0,20}(可追溯|可复核|有计算表)",
         r"体积计算[^。；]{0,20}(计算表|可复核|过程)"],
        [r"(块段参数)[^。；]{0,20}(未给出|无计算表|无法追溯)"])

    p["hydro_geo_measured"] = _flag(
        text,
        [r"水文地质[^。；]{0,30}(抽水试验|观测|测试|实测)",
         r"工程地质[^。；]{0,30}(岩芯|测试|试验)"],
        [r"(水文地质|工程地质)[^。；]{0,20}(未做|未开展|缺)"])

    p["missing_section_count"] = _count(text, [r"缺[^。；]{0,6}" + NUM + r"\s*(?:个)?章节",
                                               r"缺失章节[^0-9]{0,8}" + NUM])
    if p["missing_section_count"] is None and re.search(r"(章节|目录)[^。；]{0,20}(完整|齐全|齐备)", text):
        p["missing_section_count"] = 0.0

    p["cross_section_mismatch_count"] = _count(
        text, [r"前后[^。；]{0,10}不一致[^0-9]{0,8}" + NUM + r"\s*(?:处|项)",
               r"数据不一致[^0-9]{0,8}" + NUM + r"\s*(?:处|项)"])

    p["coord_system_mismatch_count"] = _count(
        text, [r"坐标系统?[^。；]{0,10}(?:不统一|不一致|混用)[^0-9]{0,8}" + NUM])
    if p["coord_system_mismatch_count"] is None:
        if re.search(r"坐标系统[^。；]{0,20}(一致|统一|已转换)", text):
            p["coord_system_mismatch_count"] = 0.0
        elif re.search(r"坐标系统?(不一致|不统一|混用|未转换)", text):
            p["coord_system_mismatch_count"] = 1.0

    p["peer_magnitude_dev"] = _pct(
        text, [r"(?:与|同)类比[^。；]{0,16}偏差[^0-9]{0,10}" + NUM + r"\s*%"])
    return p


# ------------------------------------------------------------
# 采矿
# ------------------------------------------------------------
def _mining_params(text: str, facts: dict) -> Dict[str, Optional[float]]:
    p: Dict[str, Optional[float]] = {}

    p["mining_method_compared"] = _flag(
        text,
        [r"开采方式[^。；]{0,30}(比选|技术经济比较|方案比较|论证)"],
        [r"开采方式[^。；]{0,20}(未比选|直接确定|未论证)"])

    bench = _grab(text, [r"台阶(?:坡面角|高度)[^0-9]{0,12}" + NUM])
    bench_norm = _grab(text, [r"(?:设计|规范)台阶(?:坡面角|高度)[^0-9]{0,12}" + NUM,
                              r"允许(?:台阶)?坡面角[^0-9]{0,12}" + NUM])
    p["slope_angle_over_limit"] = (round(bench / bench_norm, 3)
                                   if bench and bench_norm else None)

    p["pit_limit_optimized"] = _flag(
        text,
        [r"境界[^。；]{0,30}(优化|圈定|浮动圆锥|经济合理剥采比)"],
        [r"境界[^。；]{0,20}(未优化|直接给定)"])

    loss = _grab(text, [r"损失率[^0-9]{0,10}" + NUM + r"\s*%"])
    loss_norm = _grab(text, [r"(?:设计|规范|同类矿山)损失率[^0-9]{0,10}" + NUM + r"\s*%"])
    p["loss_rate_dev_from_norm"] = (round(_rel_dev(loss, loss_norm), 4)
                                    if loss is not None and loss_norm else None)

    dil = _grab(text, [r"贫化率[^0-9]{0,10}" + NUM + r"\s*%"])
    p["dilution_rate_zero"] = (0.0 if dil == 0 else (1.0 if dil is not None else None))

    p["param_consistency_dev"] = _pct(
        text, [r"(?:损失贫化|参数)[^。；]{0,16}(?:不一致|偏差)[^0-9]{0,10}" + NUM + r"\s*%"])

    life = _grab(text, [r"服务年限[^0-9]{0,12}" + NUM + r"\s*年",
                        r"矿山服务年限[^0-9]{0,12}" + NUM])
    p["service_life_years"] = life

    p["service_life_traceable"] = _flag(
        text,
        [r"(服务年限)[^。；]{0,30}(可采储量|生产规模)[^。；]{0,20}(核算|计算|反算)",
         r"服务年限[^。；]{0,20}(核算表|计算过程)"],
        [r"(服务年限)[^。；]{0,20}(未核算|直接给定|无计算)"])

    p["development_compared"] = _flag(
        text,
        [r"(开拓|运输)[^。；]{0,30}(比选|方案比较|技术经济)"],
        [r"(开拓|运输)[^。；]{0,20}(未比选|未论证)"])

    p["slope_stability_calc"] = _flag(
        text,
        [r"边坡[^。；]{0,30}(稳定性|安全系数)[^。；]{0,20}(计算|分析|验算)"],
        [r"边坡[^。；]{0,20}(未计算|未验算|缺稳定性)"])

    dump_cap = _grab(text, [r"排土场[^。；]{0,16}容量[^0-9]{0,12}" + NUM])
    dump_need = _grab(text, [r"(?:所需|设计)排土(?:容量|量)[^0-9]{0,12}" + NUM])
    p["dump_capacity_ratio"] = (round(dump_cap / dump_need, 3)
                                if dump_cap and dump_need else None)

    tail_life = _grab(text, [r"尾矿(?:库)?[^。；]{0,20}(?:服务年限|寿命)[^0-9]{0,12}" + NUM])
    mine_life = life
    p["tailings_life_ratio"] = (round(tail_life / mine_life, 3)
                                if tail_life and mine_life else None)

    drain = _grab(text, [r"(?:防排水|排水)[^。；]{0,16}(?:能力|流量)[^0-9]{0,12}" + NUM])
    inflow = _grab(text, [r"(?:矿坑|正常)?涌水量[^0-9]{0,12}" + NUM])
    p["drainage_capacity_ratio"] = (round(drain / inflow, 3)
                                    if drain and inflow else None)

    p["three_rate_pass"] = _flag(
        text,
        [r"三率[^。；]{0,30}(达标|符合|满足|考核合格)"],
        [r"三率[^。；]{0,20}(未达标|不符合|超限)"])

    p["external_condition_confirmed"] = _flag(
        text,
        [r"(供电|供水|外部运输|用地|外部配套)[^。；]{0,30}(已落实|已确认|有协议|已取得)"],
        [r"(供电|供水|外部运输|用地)[^。；]{0,20}(未落实|未确认|待定)"])

    return p


def build_card_params(role: str, text: str, facts: Optional[dict] = None) -> Dict[str, Optional[float]]:
    """汇总基础规则事实 + 角色专属取数，作为判据卡求值入参"""
    f = dict(facts or extract_facts(text))
    p = _geology_params(text, f) if role.startswith("geo") else _mining_params(text, f)
    for k, v in f.items():
        p.setdefault(k, v)
    return p
