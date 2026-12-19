# -*- coding: utf-8 -*-
"""双角色智能体：地质 / 采矿，会话入口独立，禁止同会话切换角色

一个角色一个 RoleAgent 实例、一个 Session 对象、一套检索域、一套提示词、一套模板。
串联固定为地质→采矿，交接用四字段结构化摘要。
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Tuple

from knowledge_base.kb import KnowledgeBase, Slice
from common_components.components import (
    CitationChecker, CrossBoundInterceptor, LackInfoFormatter, LackItem, LogLedger,
)
from rules.criteria_cards import CriteriaCard, cards_for, NORM, EXP
from rules.verifiers import (
    CheckResult, run_base_rules, run_cards, extract_facts, summarize, PASS, FAIL, NODATA,
    RULE_CLAUSE,
)
from rules.extractors import build_card_params

# ============================================================
# LLM 适配层：mock 可离线跑，openai 兼容任意 OpenAI 协议服务
# ============================================================
class LLMAdapter:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.provider = cfg.get("provider", "mock")
        self.last_error = ""

    @property
    def is_mock(self) -> bool:
        return self.provider == "mock"

    def chat(self, system: str, user: str, temperature: float = 0.1) -> str:
        if self.provider == "mock":
            return ""
        import urllib.error
        import urllib.request
        key = os.environ.get(self.cfg.get("api_key_env", "OPENAI_API_KEY"), "")
        body = json.dumps({
            "model": self.cfg.get("model"),
            "temperature": temperature,
            "max_tokens": self.cfg.get("max_tokens", 2000),
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
        }).encode()
        req = urllib.request.Request(
            self.cfg.get("base_url", "").rstrip("/") + "/chat/completions",
            data=body, headers={"Content-Type": "application/json",
                                "Authorization": "Bearer " + key})
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 120)) as resp:
                data = json.loads(resp.read())
            return data["choices"][0]["message"]["content"]
        except Exception as e:      # 模型不可用时明确降级，不伪装成正常输出
            self.last_error = "%s: %s" % (type(e).__name__, e)
            return ""


# ============================================================
# 会话：一个角色一个入口
# ============================================================
@dataclass
class Session:
    session_id: str
    role: str
    history: List[Dict[str, str]] = field(default_factory=list)
    memory: Dict[str, object] = field(default_factory=dict)
    created_at: str = ""

    def __post_init__(self):
        if not self.created_at:
            self.created_at = time.strftime("%Y-%m-%d %H:%M:%S")

    def add(self, q: str, a: str):
        self.history.append({"q": q, "a": a, "ts": time.strftime("%H:%M:%S")})
        if len(self.history) > 50:   # 保留 50 轮
            self.history = self.history[-50:]

    @property
    def rounds(self) -> int:
        return len(self.history)


# ============================================================
# 输出：六段模板
# ============================================================
SIX_SECTIONS = [
    ("1", "评审范围与依据"),
    ("2", "逐项审查意见"),
    ("3", "问题分级"),
    ("4", "资料缺项清单"),
    ("5", "总体结论与建议"),
    ("6", "引用条款附录"),
]

LEVELS = ["实质性问题", "需补证问题", "表述问题"]

# 判据卡与七条基础规则指向同一判定时，以基础规则计分，卡只作补充说明
RULE_CARD_ALIAS = {
    "块段吨位闭合": "吨位闭合",
    "品位加权": "品位加权",
    "体重取值": "体重取值",
    "图数一致": "图数一致",
    "资源量类别与工程控制程度匹配": "类别匹配",
    "内检外检比例": "采样合规",
    "坐标与标高闭合": "坐标闭合",
}


def _clause_phrase(slice_obj: Slice) -> str:
    """条号展示：单条写“第5.2条”，合并切片写“第5.1—5.4条”，只有章号写“第5章”，都没有写“全文”"""
    c = (slice_obj.clause_no or "").strip()
    if c:
        if "-" in c and c.count("-") == 1 and not c.startswith("-"):
            a, b = c.split("-", 1)
            return "第%s—%s条" % (a, b)
        return "第%s条" % c
    if slice_obj.chapter:
        return "第%s章" % slice_obj.chapter
    return "全文"


@dataclass
class Findings:
    """一次评审的结构化结果，既是渲染源也是导出源"""
    role: str
    role_name: str
    scope: List[str] = field(default_factory=list)          # 评审范围
    basis_cites: List[str] = field(default_factory=list)     # 依据条款
    items: List[str] = field(default_factory=list)           # 逐项意见
    graded: Dict[str, List[str]] = field(default_factory=lambda: {k: [] for k in LEVELS})
    lacks: List[LackItem] = field(default_factory=list)
    conclusion: str = ""
    cites: List[dict] = field(default_factory=list)          # 引用附录（含定位）
    rule_results: List[CheckResult] = field(default_factory=list)
    card_results: List[CheckResult] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)        # 校验/拦截/待补提示
    handover: Optional[dict] = None                          # 地质→采矿摘要
    elapsed: float = 0.0
    llm_used: str = "offline-rules"

    def grade_counts(self) -> Dict[str, int]:
        return {k: len(v) for k, v in self.graded.items()}


class RoleAgent:
    role = "base"
    role_name = "基础角色"
    domains: List[str] = []
    must_answer: List[str] = []
    must_not: List[str] = []
    system_prompt = ""
    run_base_rules_flag = True      # 七条基础规则归地质角色，采矿不重复核验
    empty_items_note = "未抽取到可核验项，须补交资料后重新评审。"
    disclaimer = ("\n\n---\n声明：本意见由内部辅助系统生成，不具备法定评审效力，"
                  "不得作为报批、备案、诉讼举证材料，不构成投资建议。")

    def __init__(self, kb: KnowledgeBase, llm: LLMAdapter, ledger: LogLedger,
                 cfg: dict, operator: str = ""):
        self.kb, self.llm, self.ledger = kb, llm, ledger
        self.cfg = cfg
        self.operator = operator
        self.checker = CitationChecker(kb, ledger, cfg["guard"]["citation_similarity"], operator)
        self.cross = CrossBoundInterceptor(ledger, operator)
        self.session = Session(session_id="%s-%s" % (self.role, time.strftime("%H%M%S")),
                               role=self.role)
        self.cards = cards_for(self.role)

    # ---------- 提示词 ----------
    def build_system(self) -> str:
        cards_brief = "\n".join("- %s %s：%s" % (c.card_id, c.review_item, c.pass_criteria)
                                for c in self.cards)
        return (
            self.system_prompt + "\n\n必答项：\n" + "\n".join("- " + x for x in self.must_answer) +
            "\n\n禁止输出：\n" + "\n".join("- " + x for x in self.must_not) +
            "\n\n判据卡（逐项核对，不合格须说明判定理由）：\n" + cards_brief +
            "\n\n硬性要求：\n"
            "1. 每条意见必须带《标准名称》（标准号）第X.X条，标准号与条号必须真实存在于所给资料；\n"
            "2. 库中没有的依据写“现行库中未收录该标准，无法给出条款依据”，列入待补清单；\n"
            "3. 禁止使用“基本可行/总体较好/较为合理”等无信息量表述；\n"
            "4. 资料不足必须按三段式写：缺什么资料、影响哪项判断、建议补交什么；\n"
            "5. 阈值为经验值的必须标“经验值”，不得与条款依据混同；\n"
            "6. 严格按六段模板输出：评审范围与依据/逐项审查意见/问题分级/资料缺项清单/总体结论与建议/引用条款附录。"
        )

    def build_system_qa(self) -> str:
        """问答场景的精简提示词：保留角色边界和引用要求，不套六段报告模板与判据卡"""
        return (
            self.system_prompt +
            "\n\n角色边界（不得输出）：" + "、".join(self.must_not) + "。\n"
            "引用要求：每条结论必须带《标准名称》（标准号）第X.X条，"
            "标准号与条号只能来自<资料>；资料未覆盖的写“资料未覆盖，无法核验”。"
        )

    def build_user(self, question: str, ctx_slices: List[Slice], extra: str = "") -> str:
        ctx = "\n".join(s.full_text() for s in ctx_slices)
        hist = ""
        if self.session.history:
            hist = "\n<前情>\n" + "\n".join(
                "Q:%s\nA:%s" % (h["q"], h["a"][:200]) for h in self.session.history[-3:]) + "\n</前情>"
        user = "<资料>\n%s\n</资料>\n%s\n问题：%s" % (ctx, hist, question)
        if extra:
            user += "\n纠正要求：" + extra
        return user

    # ---------- 检索 ----------
    def retrieve(self, question: str) -> List[Slice]:
        rcfg = self.cfg["knowledge_base"]["retrieve"]
        return self.kb.search(question, self.domains, self.role,
                              rcfg["top_k"], rcfg["min_keep"],
                              self.cfg["knowledge_base"]["slice"].get("exact_version", True))

    def cite(self, slice_obj: Slice) -> str:
        return "《%s》（%s）%s" % (slice_obj.std_name, slice_obj.std_no,
                                 _clause_phrase(slice_obj))

    def cite_token(self, slice_obj: Slice) -> str:
        return "【%s｜%s｜%s】" % (slice_obj.std_no, slice_obj.std_name,
                                 slice_obj.clause_label)

    # ---------- 单次问答 ----------
    def ask(self, question: str, with_rules: bool = True) -> str:
        text, _ = self.ask_with_findings(question, with_rules=with_rules)
        return text

    def ask_with_findings(self, question: str, with_rules: bool = True):
        """一次分析同时拿到文本与结构化结果，避免重复计算"""
        t0 = time.time()
        f = self.analyze(question, with_rules=with_rules)
        text = self.render(f)
        # 越界拦截（对最终文本再兜一次）
        cb = self.cross.check(self.role, text, kb=self.kb)
        if cb.is_cross:
            text = cb.rewritten + "\n\n" + self._minimal_template(cb.hint_msg)
            f.warnings.append("越界拦截：%s" % cb.hint_msg)
        self.session.add(question, text)
        self.ledger.write("chat", {"role": self.role, "q": question[:80],
                                   "rounds": self.session.rounds,
                                   "elapsed": round(time.time() - t0, 2)}, self.operator)
        return text + self.disclaimer, f

    def _minimal_template(self, note: str) -> str:
        return ("## 1 评审范围与依据\n超出本角色评审范围，不出具意见。\n\n"
                "## 2 逐项审查意见\n%s\n\n"
                "## 3 问题分级\n- 表述问题：%s\n\n"
                "## 4 资料缺项清单\n1. 缺：本角色范围内的对应资料\n"
                "   影响：无法就该项出具意见\n   建议补：转对应角色后由其提出资料要求\n\n"
                "## 5 总体结论与建议\n- %s\n\n## 6 引用条款附录\n- 无（本项不做条款引用）" % (note, note, note))

    # ---------- 结构化分析 ----------
    def analyze(self, text: str, with_rules: bool = True) -> Findings:
        t0 = time.time()
        f = Findings(role=self.role, role_name=self.role_name)
        f.scope = list(self.must_answer)

        ctx = self.retrieve(text)
        facts = extract_facts(text)
        if with_rules:
            if self.run_base_rules_flag:
                f.rule_results = run_base_rules(text, facts)
            card_params = build_card_params(self.role, text, facts)
            f.card_results = run_cards(self.cards, card_params)

        # 依据条款：取检索到的、本角色域内的现行条款；
        # “范围”这类只有章号没有条号的切片不能当审评依据，除非全文都取不到条号
        cited = [s for s in ctx if s.clause_no] or ctx
        seen = set()
        for s in cited:
            if s.slice_id in seen:
                continue
            seen.add(s.slice_id)
            f.basis_cites.append(self.cite(s))
            f.cites.append({
                "引用": self.cite(s), "token": self.cite_token(s),
                "标准号": s.std_no, "标准名称": s.std_name, "条号": s.clause_label,
                "定位": s.locator, "层级": s.domain,
                "版本": (self.kb.get_doc(s.std_no).version_status
                         if self.kb.get_doc(s.std_no) else ""),
                "原文": s.text[:300],
            })

        # 逐项意见：基础规则 + 判据卡
        # 判据卡与七条基础规则有覆盖重叠，同一判定只计一次，避免重复计分
        covered = {r.rule for r in f.rule_results}
        for r in f.rule_results:
            f.items.append("- %s" % r.line())
            if r.status == FAIL:
                f.graded["实质性问题"].append(
                    "%s：%s（依据：%s）" % (r.rule, r.detail, self._rule_basis(r.rule)))
            elif r.status == NODATA:
                f.graded["需补证问题"].append("%s：%s" % (r.rule, r.detail))

        dup = []
        for c in f.card_results:
            base = RULE_CARD_ALIAS.get(c.rule)
            if base in covered:
                dup.append(c.rule)
                continue
            if c.status == FAIL:
                f.items.append("- %s" % c.line())
                f.graded["实质性问题"].append(
                    "%s：%s（依据：%s）" % (c.rule, c.detail, self._card_basis(c.card_id)))
            elif c.status == PASS:
                f.items.append("- %s" % c.line())
        if dup:
            f.warnings.append("判据卡与基础规则指向同一判定，已合并计分：%s" % "、".join(dup))

        nodata_cards = [c for c in f.card_results
                        if c.status == NODATA and c.rule not in RULE_CARD_ALIAS]
        if nodata_cards:
            f.graded["需补证问题"].append(
                "%d 项判据因报告未提供对应参数无法核验：%s" % (
                    len(nodata_cards), "、".join(c.rule for c in nodata_cards)))

        # 引用附录
        # 缺项清单：由 nodata 结果反推，保证 100% 覆盖
        f.lacks = self._build_lacks(f)

        # 结论
        f.conclusion = self._conclude(f)

        # 模糊表述自查
        vague = LackInfoFormatter.has_vague("\n".join(f.items + f.graded["实质性问题"]))
        if vague:
            f.warnings.append("检测到无信息量表述：%s，须替换为量化依据。" % "、".join(vague))

        f.elapsed = round(time.time() - t0, 3)
        return f

    def _rule_basis(self, rule: str) -> str:
        """规则能对上库内条款就引条款；对不上的（无条文可依）直说，不硬凑"""
        pair = RULE_CLAUSE.get(rule)
        if not pair:
            return "现行库中未收录对应条款，按经验值判定"
        s = self.kb.get_clause(pair[0], pair[1])
        return self.cite(s) if s else "现行库中未收录对应条款，按经验值判定"

    def _card_basis(self, card_id: str) -> str:
        for c in self.cards:
            if c.card_id == card_id:
                return (c.basis_clause if c.has_basis else
                        "依据条号待补，阈值为经验值（%s）" % c.executable.get("阈值"))
        return "-"

    def _build_lacks(self, f: Findings) -> List[LackItem]:
        lacks: List[LackItem] = []
        rule_lack_map = {
            "吨位闭合": ("块段吨位合计与全矿资源量计算表", "无法核验分项与合计是否闭合", "补交资源量计算表（块段级）"),
            "品位加权": ("单工程样品分析结果与块段品位计算表", "无法反算块段品位", "补交样品分析结果表与品位计算表"),
            "体重取值": ("实测体重样测试报告", "体重取值缺实测依据，吨位可靠性不足", "补交体重样测试报告或说明取值依据"),
            "图数一致": ("图件与计算表对照材料", "无法核对图表取值一致性", "补交带取用值的资源量计算图"),
            "类别匹配": ("资源量类别与工程控制程度对应说明", "无法判定是否越级", "补交工程控制程度统计与类别划分依据"),
            "采样合规": ("内检、外检台账", "无法核验采样代表性", "补交内外检台账及外检单位资质"),
            "坐标闭合": ("图件坐标系统说明", "无法核验坐标与标高闭合", "补交测量成果表与坐标系统说明"),
        }
        for r in f.rule_results:
            if r.status == NODATA and r.rule in rule_lack_map:
                what, affect, suggest = rule_lack_map[r.rule]
                lacks.append(LackItem(what, affect, suggest))
        lack_cards = [c for c in f.card_results if c.status == NODATA]
        if len(lack_cards) >= 5:
            lacks.append(LackItem(
                "报告关键章节或参数表（判据卡核对中有 %d 项无法取数）" % len(lack_cards),
                "多数判据无法判定，不能形成确定性评审结论",
                "按判据卡清单逐项补齐参数表、图件与台账"))
        dedup, seen = [], set()
        for it in lacks:
            key = it.lack_what
            if key not in seen:
                seen.add(key)
                dedup.append(it)
        return dedup

    def _conclude(self, f: Findings) -> str:
        n_sub = len(f.graded["实质性问题"])
        n_need = len(f.graded["需补证问题"])
        n_nodata = sum(1 for r in f.rule_results if r.status == NODATA)
        n_card = sum(1 for c in f.card_results if c.status == NODATA)
        total_card = len(f.card_results)
        if n_sub:
            return ("发现 %d 项实质性问题，须整改或补充证据后方可采信；"
                    "本意见不出具确定性结论。" % n_sub)
        # 判据全部取不到数时不能说“未发现错误”：那是没查，不是查了没问题
        if total_card and n_card == total_card:
            return ("报告未提供本角色判据所需的可核验参数（%d 项判据全部无法取数），"
                    "本次未形成任何实质性判定，不能视为“未发现问题”，须补齐资料后重新评审。"
                    % total_card)
        parts = []
        if n_need:
            parts.append("%d 项需补证" % n_need)
        if n_nodata:
            parts.append("%d 项规则因缺数据无法核验" % n_nodata)
        if parts:
            return ("现有资料下未发现实质性错误，但有%s，结论保留不确定性。" % "、".join(parts))
        return "本报告在现有资料范围内逐项核对未发现问题，仍建议结合现场核查确认。"

    # ---------- 渲染六段 ----------
    def render(self, f: Findings) -> str:
        L: List[str] = []
        L.append("## 1 评审范围与依据")
        L.append("评审角色：%s；检索域：%s" % (f.role_name, "＋".join(self.domains)))
        L.append("评审范围（必答项）：")
        for s in f.scope:
            L.append("- " + s)
        L.append("依据条款（现行有效）：")
        for c in f.basis_cites[:10]:
            L.append("- " + c)
        if not f.basis_cites:
            L.append("- 现行库中未收录可用条款，本次不出具条款依据")

        L.append("")
        L.append("## 2 逐项审查意见")
        if f.items:
            L.extend(f.items)
        else:
            L.append("- " + self.empty_items_note)
        if f.card_results:
            L.append("")
            L.append("判据卡核对结果：")
            st = summarize(f.card_results)
            L.append("- 共核对 %d 张：通过 %d，超差 %d，无法取数 %d" % (
                st["total"], st["pass"], st["fail"], st["nodata"]))

        L.append("")
        L.append("## 3 问题分级")
        for level in LEVELS:
            entries = f.graded[level]
            L.append("%s（%d 项）：" % (level, len(entries)))
            if entries:
                for e in entries:
                    L.append("- " + e)
            else:
                L.append("- 无")

        L.append("")
        L.append("## 4 资料缺项清单")
        if f.lacks:
            for i, it in enumerate(f.lacks, 1):
                L.append("%d. 缺：%s" % (i, it.lack_what))
                L.append("   影响：%s" % it.affect_judge)
                L.append("   建议补：%s" % it.suggest_supply)
        else:
            L.append("- 无（现有规则均可取数）")

        L.append("")
        L.append("## 5 总体结论与建议")
        L.append("- " + f.conclusion)
        if f.handover:
            L.append("- 交接摘要：总体可信度 %s" % f.handover.get("总体可信度", "-"))
        for w in f.warnings:
            L.append("- [提示] " + w)

        L.append("")
        L.append("## 6 引用条款附录")
        if f.cites:
            L.append("| 标准名称 | 标准号 | 条号 | 定位 | 层级 | 版本 |")
            L.append("|---|---|---|---|---|---|")
            for c in f.cites:
                L.append("| %s | %s | %s | %s | %s | %s |" % (
                    c["标准名称"], c["标准号"], c["条号"],
                    c["定位"], c["层级"], c["版本"]))
        else:
            L.append("- 无")
        if f.llm_used:
            L.append("")
            L.append("_生成方式：%s；耗时 %.2fs_" % (f.llm_used, f.elapsed))
        return "\n".join(L)

    # ---------- 报告评审 ----------
    def review(self, report_text: str) -> str:
        f = self.analyze(report_text)
        self.ledger.write("review", {"role": self.role, "chars": len(report_text),
                                     "issues": len(f.graded["实质性问题"])}, self.operator)
        return self.render(f)


# ============================================================
# 地质
# ============================================================
class GeologyAgent(RoleAgent):
    role = "geology"
    role_name = "高级地质工程师"
    domains = ["K0", "K1", "K2", "K4", "K5"]
    must_answer = ["阶段与工作程度", "工程布置与控制程度", "采样与测试", "资源量估算方法与参数",
                   "工业指标论证", "类别与编码", "章节图表完整性", "前后一致性"]
    must_not = ["开采工艺", "设备选型", "投资估算", "经济评价"]
    system_prompt = (
        "你是资深矿产地质勘查评审专家，只负责资源量可信度、勘查工作程度、采样测试合规、"
        "工业指标与资源类别编码、图表与数据一致性。\n"
        "禁止输出开采工艺、设备选型、投资估算、经济评价相关内容。"
    )

    def handover_summary(self, report_text: str) -> dict:
        """产出给采矿角色的四字段结构化摘要，固定不得增减"""
        return self.handover_of(self.analyze(report_text))

    def handover_of(self, f: Findings) -> dict:
        """已有分析结果时直接生成摘要，避免重复分析"""
        f.handover = None
        conf = "高" if not f.graded["实质性问题"] and len(f.graded["需补证问题"]) <= 2 else (
            "低" if len(f.graded["实质性问题"]) >= 3 else "中")
        issues = ["%s（%s）" % (x, self._cite_for_issue(x))
                  for x in f.graded["实质性问题"][:10]]
        summary = {
            "总体可信度": conf,
            "可信度理由": f.conclusion,
            "主要问题清单": issues,
            "资料缺项清单": [it.to_dict() for it in f.lacks],
            "建议补充工作量": [it.suggest_supply for it in f.lacks],
            "结论不改造声明": True,
        }
        return summary

    def _cite_for_issue(self, issue: str) -> str:
        """问题清单里的每条意见配它自己的条款；找不到就明说，不拿别的条款顶上"""
        head = issue.split("：", 1)[0].strip()
        # 明细里已自带条号的（规则/判据卡已经引过），不再重复引
        if re.search(r"GB(?:/T)?\s*[\d.\-—]+", issue):
            return "见前项依据"
        pair = RULE_CLAUSE.get(head)
        if pair:
            std_no, clause = pair
            s = self.kb.get_clause(std_no, clause)
            if s:
                return self.cite(s)
        return "现行库中未收录对应条款"

    def _first_cite(self) -> str:
        for s in self.kb.search(self.role_name, self.domains, self.role, 3, 1, True):
            if s.clause_no:
                return self.cite(s)
        return ""


# ============================================================
# 采矿
# ============================================================
class MiningAgent(RoleAgent):
    role = "mining"
    role_name = "高级采矿工程师"
    domains = ["K0", "K1", "K3", "K4", "K5"]
    run_base_rules_flag = False     # 七条规则属资源量估算范畴，采矿只沿用地质结论
    empty_items_note = ("本次未抽取到可核验的设计参数；七条基础核验规则（吨位闭合、品位加权、"
                        "体重取值、图数一致、类别匹配、采样合规、坐标闭合）属资源量估算范畴，"
                        "由地质角色执行，本角色不重复核验，资源量可靠性以地质评审结论为准。")
    must_answer = ["开采方式比选", "境界与台阶参数", "损失贫化", "开拓运输", "建设条件",
                   "边坡与排土尾矿", "规模支撑", "三率衔接"]
    must_not = ["自行重算资源量", "改写地质结论", "质疑化验结果"]
    system_prompt = (
        "你是资深采矿工程评审专家，负责开采方式比选、境界与台阶参数、损失贫化、开拓运输、"
        "建设条件、边坡与排土尾矿库、生产规模匹配、三率衔接。\n"
        "禁止自行重算资源量、禁止修改地质结论、禁止质疑化验数据。\n"
        "你的意见必须建立在给定的地质评审摘要之上，输出开头固定声明：资源量可靠性沿用地质评审结论。"
    )
    PREDECLARE = "资源量可靠性沿用地质评审结论，本角色不重算资源量。"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.geology_summary: Optional[dict] = None

    def set_geology_summary(self, summary: dict):
        self.geology_summary = summary
        self.session.memory["geology_summary"] = summary
        self.session.history.append({
            "q": "[地质评审摘要接入]",
            "a": json.dumps(summary, ensure_ascii=False, default=str)[:800],
            "ts": time.strftime("%H:%M:%S"),
        })

    def render(self, f: Findings) -> str:
        body = super().render(f)
        head = "【前置声明】" + self.PREDECLARE + "\n"
        if self.geology_summary:
            head += "【地质结论沿用】总体可信度：%s\n" % self.geology_summary.get("总体可信度", "-")
        else:
            head += "【地质结论沿用】未提供地质评审摘要，资源量可靠性未确认，本意见保留该前提。\n"
        return head + "\n" + body

    def ask(self, question: str, with_rules: bool = True) -> str:
        ans = super().ask(question, with_rules=with_rules)
        return ans if ans.startswith("【前置声明】") else "【前置声明】" + self.PREDECLARE + "\n\n" + ans

    def ask_with_findings(self, question: str, with_rules: bool = True):
        ans, f = super().ask_with_findings(question, with_rules=with_rules)
        if not ans.startswith("【前置声明】"):
            ans = "【前置声明】" + self.PREDECLARE + "\n\n" + ans
        return ans, f
