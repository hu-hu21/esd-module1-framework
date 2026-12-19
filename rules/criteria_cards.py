# -*- coding: utf-8 -*-
"""判据卡加载器（框架层）

判据卡是数据，不是代码。框架从 ``rules/cards/*.yaml`` 读取判据卡，
每张卡固定八项 + 可执行形式：

    审查项 / 判定问句 / 合格标准 / 依据条号 / 需核验证据 /
    不合格判定 / 常见注水手法 / 可执行形式

可执行形式 = ``{字段名, 比较符, 阈值, 取数位置}``，由 ``rules.verifiers`` 执行。
阈值有规范明文依据的写 ``规范值``，没有明文的写 ``经验值``，输出时必须分开表述。

本仓库是模块一框架交付，不附带正式 20+15 张判据卡；
把卡按 ``rules/cards/README.md`` 的格式放进 ``rules/cards/`` 即可生效，不需要改代码。
"""
from __future__ import annotations

import glob
import os
from dataclasses import dataclass, field, asdict
from typing import List, Dict

import yaml

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CARDS_DIR = os.path.join(BASE, "rules", "cards")

NORM = "规范值"
EXP = "经验值"

# 字段名 → 中文说法。报告出来的必须是行内话，不能把变量名漏给用户。
# 这张表是通用显示映射，新增字段可在卡里直接用中文或在这里补充。
FIELD_LABEL = {
    "declared_stage_workload_ratio": "阶段工作量匹配情况",
    "actual_spacing_over_norm": "工程间距与规范网度之比",
    "sample_cross_layer_count": "跨层合并采样处数",
    "inner_check_ratio": "内检外检比例达标度",
    "assay_pass_ratio": "化验合格率",
    "tonnage_closure_dev": "块段吨位与全矿偏差",
    "grade_weight_dev": "块段品位与加权品位偏差",
    "bulk_density_dev": "体重取值与实测偏差",
    "map_table_mismatch_count": "图数不一致处数",
    "category_upgrade_count": "资源量类别越级处数",
    "industrial_index_argued": "工业指标论证情况",
    "high_grade_handled": "特高品位处理情况",
    "extrapolation_over_limit": "矿体外推超限情况",
    "method_fit_argued": "估算方法适用性论证情况",
    "volume_calc_traceable": "块段参数可追溯情况",
    "hydro_geo_measured": "水文工程地质实测情况",
    "missing_section_count": "缺章缺节处数",
    "cross_section_mismatch_count": "前后数据不一致处数",
    "coord_system_mismatch_count": "坐标系统不一致处数",
    "peer_magnitude_dev": "与同类矿山规模偏差",
    "mining_method_compared": "开采方式比选情况",
    "slope_angle_over_limit": "台阶坡角超限情况",
    "pit_limit_optimized": "境界优化情况",
    "loss_rate_dev_from_norm": "损失率与规范值偏差",
    "dilution_rate_zero": "设计贫化率取值",
    "param_consistency_dev": "损失贫化与资源量参数偏差",
    "service_life_years": "服务年限",
    "service_life_traceable": "服务年限可核算情况",
    "development_compared": "开拓运输方案比选情况",
    "slope_stability_calc": "边坡稳定性验算情况",
    "dump_capacity_ratio": "排土容量与废石量之比",
    "tailings_life_ratio": "尾矿库服务年限比",
    "drainage_capacity_ratio": "防排水能力与涌水量之比",
    "three_rate_pass": "三率指标达标情况",
    "external_condition_confirmed": "外部建设条件落实情况",
}

# 取值形态：ratio 显示成百分比，flag 显示成“有/无”，num 按原值
FIELD_KIND = {
    "inner_check_ratio": "ratio", "assay_pass_ratio": "ratio",
    "tonnage_closure_dev": "ratio", "grade_weight_dev": "ratio",
    "bulk_density_dev": "ratio", "loss_rate_dev_from_norm": "ratio",
    "param_consistency_dev": "ratio", "peer_magnitude_dev": "ratio",
    "declared_stage_workload_ratio": "flag", "industrial_index_argued": "flag",
    "high_grade_handled": "flag", "method_fit_argued": "flag",
    "volume_calc_traceable": "flag", "hydro_geo_measured": "flag",
    "mining_method_compared": "flag", "pit_limit_optimized": "flag",
    "service_life_traceable": "flag", "development_compared": "flag",
    "slope_stability_calc": "flag", "three_rate_pass": "flag",
    "external_condition_confirmed": "flag",
}

REQUIRED_FIELDS = (
    "card_id", "role", "review_item", "judge_question", "pass_criteria",
    "basis_clause", "evidence_needed", "fail_judgment", "common_inflation",
    "executable",
)
EXEC_FIELDS = ("字段名", "比较符", "阈值", "取数位置")


def _text(raw: dict, key: str, source: str) -> str:
    value = str(raw.get(key) or "").strip()
    if not value:
        raise ValueError("%s：判据卡缺字段 %s" % (source, key))
    return value


def fmt_value(field_name: str, value) -> str:
    """把内部取值翻成人看得懂的表述，避免 1.0 / 0.03 这类裸数字"""
    kind = FIELD_KIND.get(field_name, "num")
    if value is None:
        return "无法取数"
    if kind == "ratio":
        return "%.1f%%" % (float(value) * 100)
    if kind == "flag":
        return "已落实" if float(value) >= 0.5 else "未落实"
    if float(value) == int(float(value)):
        return "%d" % int(float(value))
    return "%.3g" % float(value)


@dataclass
class CriteriaCard:
    card_id: str
    role: str                 # geology / mining
    review_item: str          # 审查项
    judge_question: str       # 判定问句
    pass_criteria: str        # 合格标准
    basis_clause: str         # 依据条号（库内条号或「待补」）
    evidence_needed: str      # 需核验证据
    fail_judgment: str        # 不合格判定
    common_inflation: str     # 常见注水手法
    executable: Dict          # 可执行形式：字段名 / 比较符 / 阈值 / 取数位置
    basis_nature: str = NORM  # 依据性质：规范值 / 经验值

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def has_basis(self) -> bool:
        return bool(self.basis_clause) and self.basis_clause not in ("待补", "-")

    @property
    def field_label(self) -> str:
        fname = self.executable.get("字段名", "")
        return FIELD_LABEL.get(fname, self.review_item)

    @property
    def value_kind(self) -> str:
        return FIELD_KIND.get(self.executable.get("字段名", ""), "num")


def _parse_card(raw: dict, source: str) -> CriteriaCard:
    missing = [k for k in REQUIRED_FIELDS if not raw.get(k)]
    if missing:
        raise ValueError("%s：判据卡缺字段 %s" % (source, "、".join(missing)))
    executable = raw.get("executable") or {}
    if not isinstance(executable, dict):
        raise ValueError("%s：executable 必须是对象" % source)
    missing_exec = [k for k in EXEC_FIELDS if executable.get(k) in (None, "")]
    if missing_exec:
        raise ValueError("%s：executable 缺字段 %s" % (source, "、".join(missing_exec)))
    role = str(raw.get("role") or "").strip().lower()
    if role not in ("geology", "mining"):
        raise ValueError("%s：role 只能是 geology 或 mining" % source)
    nature = str(raw.get("basis_nature") or NORM).strip()
    if nature not in (NORM, EXP):
        raise ValueError("%s：basis_nature 只能是 %s 或 %s" % (source, NORM, EXP))
    return CriteriaCard(
        card_id=str(raw["card_id"]).strip(),
        role=role,
        review_item=str(raw["review_item"]).strip(),
        judge_question=str(raw["judge_question"]).strip(),
        pass_criteria=str(raw["pass_criteria"]).strip(),
        basis_clause=str(raw["basis_clause"]).strip(),
        evidence_needed=str(raw["evidence_needed"]).strip(),
        fail_judgment=str(raw["fail_judgment"]).strip(),
        common_inflation=str(raw["common_inflation"]).strip(),
        executable={k: executable[k] for k in EXEC_FIELDS},
        basis_nature=nature,
    )


def load_cards(directory: str = "") -> List[CriteriaCard]:
    """读取目录下所有 *.yaml / *.yml 判据卡；目录不存在时返回空列表"""
    directory = directory or CARDS_DIR
    cards: List[CriteriaCard] = []
    seen = set()
    for path in sorted(glob.glob(os.path.join(directory, "*.y*ml"))):
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        items = data.get("cards") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError("%s：顶层必须是 {cards: [...]}" % os.path.basename(path))
        for item in items:
            card = _parse_card(item, "%s/%s" % (
                os.path.basename(path), item.get("card_id") or "未命名"))
            if card.card_id in seen:
                raise ValueError("判据卡编号重复：%s" % card.card_id)
            seen.add(card.card_id)
            cards.append(card)
    return cards


_CARDS: List[CriteriaCard] = load_cards()
GEOLOGY_CARDS: List[CriteriaCard] = [c for c in _CARDS if c.role == "geology"]
MINING_CARDS: List[CriteriaCard] = [c for c in _CARDS if c.role == "mining"]


def all_cards() -> List[CriteriaCard]:
    return list(_CARDS)


def cards_for(role: str) -> List[CriteriaCard]:
    return [c for c in _CARDS if c.role == role]


def card_stats() -> dict:
    return {
        "geology": len(GEOLOGY_CARDS),
        "mining": len(MINING_CARDS),
        "total": len(_CARDS),
        "with_norm_basis": sum(1 for c in _CARDS if c.has_basis and c.basis_nature == NORM),
        "pending_basis": sum(1 for c in _CARDS if not c.has_basis),
        "exp_threshold": sum(1 for c in _CARDS if c.basis_nature == EXP),
    }


def missing_basis_cards() -> List[dict]:
    """依据条号待补的卡，交付时单独列给甲方补录"""
    return [{"编号": c.card_id, "角色": c.role, "审查项": c.review_item}
            for c in _CARDS if not c.has_basis]
