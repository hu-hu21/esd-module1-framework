# -*- coding: utf-8 -*-
"""模块一 四项公共组件，模块二/三/四直接调用，不得自行重写

1. CitationChecker         引用条号三重校验（含版本时点分列判断与定位信息）
2. CrossBoundInterceptor   越界拦截（词项识别 + 依据校验）
3. LackInfoFormatter       缺项三段式
4. LogLedger               日志台账
"""
from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import List, Dict, Optional, Tuple, Iterable

from knowledge_base.kb import KnowledgeBase, tokenize, DocMeta

# ============================================================
# 日志台账
# ============================================================
class LogLedger:
    """统一台账：入库 / 切片 / 会话 / 导出 / 拦截 / 引用失败，可追溯"""

    OP_TYPES = (
        "import", "import_reject", "slice_check", "chat", "review", "export",
        "citation_ok", "citation_fail", "cross_bound", "rewrite", "version_change",
        "ingest_check",
    )

    def __init__(self, log_dir: str = "logs", operator: str = "system"):
        self.log_dir = log_dir
        os.makedirs(log_dir, exist_ok=True)
        self.path = os.path.join(log_dir, "ledger.jsonl")
        self.operator = operator

    def write(self, op_type: str, payload: dict, operator: str = "") -> str:
        rec = {
            "log_uuid": str(uuid.uuid4())[:18],
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "op_type": op_type,
            "operator": operator or self.operator,
            "payload": payload,
        }
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec["log_uuid"]

    def tail(self, n: int = 20, op_type: Optional[str] = None) -> List[dict]:
        if not os.path.exists(self.path):
            return []
        out = []
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if op_type and r.get("op_type") != op_type:
                    continue
                out.append(r)
        return out[-n:]

    def count_by_type(self) -> Dict[str, int]:
        from collections import Counter
        if not os.path.exists(self.path):
            return {}
        c = Counter()
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                try:
                    c[json.loads(line).get("op_type")] += 1
                except Exception:
                    continue
        return dict(sorted(c.items()))


# ============================================================
# 引用条号校验
# ============================================================
@dataclass
class CitationCheckResult:
    ok: bool
    std_no: str
    clause_no: str
    msg: str
    origin_content: str = ""
    log_id: str = ""
    locator: str = ""
    std_name: str = ""
    timepoint: str = ""
    fail_reason: str = ""     # missing_std / wrong_version / missing_clause / mismatch

    def to_dict(self) -> dict:
        return asdict(self)


CITE_RE = re.compile(
    r"【\s*([A-Z]{1,4}\s*/?\s*T?\s*[\d\.\-]+[^｜|】]*?)\s*[｜|]\s*([^｜|】]*?)\s*[｜|]\s*([\d\.\-—－~]+|-|第\d+章)\s*】")
CITE_INLINE_RE = re.compile(
    r"《([^》]{2,40})》\s*[（(]\s*([A-Z]{1,4}\s*/?\s*T?\s*[\d\.\-]+)\s*[）)]\s*第\s*"
    r"([\d\.]+(?:\s*[—\-－~]\s*[\d\.]+)?)\s*条")

# 合并切片引用的是条号区间（如 5.1—5.4），校验时逐端核对，任一端缺失即判不通过
CLAUSE_RANGE_RE = re.compile(r"^\s*([\d\.]+)\s*[—\-－~]\s*([\d\.]+)\s*$")


class CitationChecker:
    """三重校验：标准存在 → 版本现行 → 条号存在 → 内容匹配"""

    def __init__(self, kb: KnowledgeBase, ledger: LogLedger,
                 threshold: float = 0.35, operator: str = ""):
        self.kb, self.ledger = kb, ledger
        self.threshold = threshold
        self.operator = operator

    def _similarity(self, a: str, b: str) -> float:
        """覆盖率口径：引用文本有多少能被条文原文覆盖（比 Jaccard 更适合长短句比对）"""
        ta, tb = set(tokenize(a)), set(tokenize(b))
        if len(ta) < 5 or not tb:
            return 0.0
        return len(ta & tb) / len(ta)

    def _fail(self, std_no, clause_no, msg, reason, **kw) -> CitationCheckResult:
        r = CitationCheckResult(False, std_no, clause_no, msg, fail_reason=reason, **kw)
        r.log_id = self.ledger.write("citation_fail",
                                     {"reason": msg, "reason_code": reason,
                                      "std": std_no, "clause": clause_no}, self.operator)
        return r

    def check(self, std_no: str, clause_no: str, claim_text: str = "",
              std_name: str = "", compile_date: str = "") -> CitationCheckResult:
        std_no = (std_no or "").strip()
        clause_no = (clause_no or "").strip()

        # ① 标准是否存在
        if not self.kb.has_standard(std_no):
            return self._fail(std_no, clause_no, "现行库中未收录该标准，无法给出条款依据", "missing_std")

        doc = self.kb.get_doc(std_no)
        # ② 版本时效：废止/被替代标准不得作为现行依据
        if doc and doc.version_status != "现行":
            return self._fail(std_no, clause_no,
                              "该标准为%s版本，不得作为现行依据" % doc.version_status,
                              "wrong_version", std_name=doc.standard_name)

        # ③ 条号是否存在（合并切片给的是区间，两端都必须真实存在）
        rm = CLAUSE_RANGE_RE.match(clause_no)
        if rm:
            lo, hi = self.kb.get_clause(std_no, rm.group(1)), self.kb.get_clause(std_no, rm.group(2))
            if lo is None or hi is None:
                return self._fail(std_no, clause_no, "条号不存在", "missing_clause",
                                  std_name=doc.standard_name if doc else std_name)
            sl = lo if len(lo.text) >= len(hi.text) else hi
        else:
            sl = self.kb.get_clause(std_no, clause_no)
            if sl is None:
                return self._fail(std_no, clause_no, "条号不存在", "missing_clause",
                                  std_name=doc.standard_name if doc else std_name)

        tp = ""
        if compile_date:
            j = self.kb.timepoint_judgment(std_no, compile_date)
            tp = "%s；%s" % (j["编制时点判断"], j["现行判断"])

        # ④ 内容是否匹配（仅引用条号、无实质表述时免检）
        if len(tokenize(claim_text)) < 5:
            r = CitationCheckResult(True, std_no, clause_no, "通过（仅条目引用）", sl.text,
                                    locator=sl.locator, std_name=sl.std_name, timepoint=tp)
            r.log_id = self.ledger.write("citation_ok",
                                         {"std": std_no, "clause": clause_no, "mode": "list"}, self.operator)
            return r

        sim = self._similarity(claim_text, sl.text)
        if sim < self.threshold:
            return self._fail(std_no, clause_no,
                              "引用内容与条文不符（匹配度 %.2f）" % sim, "mismatch",
                              origin_content=sl.text, locator=sl.locator, std_name=sl.std_name)

        r = CitationCheckResult(True, std_no, clause_no, "通过", sl.text,
                                locator=sl.locator, std_name=sl.std_name, timepoint=tp)
        r.log_id = self.ledger.write("citation_ok",
                                     {"std": std_no, "clause": clause_no, "sim": round(sim, 3)},
                                     self.operator)
        return r

    @staticmethod
    def _claim_of(text: str, m) -> str:
        """取引用所在整行的实际表述：行内在引用前后的文字都算，纯列表条目返回空串"""
        ls = text.rfind("\n", 0, m.start()) + 1
        le = text.find("\n", m.end())
        line = text[ls: le if le != -1 else len(text)]
        off = m.start() - ls
        claim = (line[:off] + " " + line[off + (m.end() - m.start()):]).strip()
        return claim.lstrip("-*0123456789.、 ").strip()

    def check_text(self, text: str, compile_date: str = "") -> Tuple[bool, List[CitationCheckResult]]:
        """扫描整段输出里的全部引用，两种格式都认：
        【标准号｜名称｜条号】 与 《标准名称》（标准号）第X.X条
        引用若只出现在条目列表里（行内没有实质表述），只校验标准与条号，不做内容比对。
        """
        results: List[CitationCheckResult] = []
        for m in CITE_RE.finditer(text):
            std, name, clause = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
            seg = self._claim_of(text, m) or text[m.end(): m.end() + 180].strip()
            results.append(self.check(std, clause, seg, std_name=name, compile_date=compile_date))
        for m in CITE_INLINE_RE.finditer(text):
            name, std, clause = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
            seg = self._claim_of(text, m)
            results.append(self.check(std, clause, seg, std_name=name, compile_date=compile_date))
        ok = all(r.ok for r in results) and bool(results)
        return ok, results

    @staticmethod
    def coverage_rate(results: List[CitationCheckResult]) -> float:
        if not results:
            return 0.0
        return sum(1 for r in results if r.ok) / len(results)


# ============================================================
# 越界拦截：词项识别 + 依据校验
# ============================================================
@dataclass
class CrossBoundResult:
    is_cross: bool
    hit_words: List[str] = field(default_factory=list)
    hint_msg: str = ""
    log_id: str = ""
    rewritten: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# 词项分两类：hard 直接拦；need_basis 只有在没有对应 K3/K2 条款时才拦
GEOLOGY_HARD = ["开采方式比选", "采矿方法选择", "设备选型", "投资估算", "经济评价",
                "财务内部收益率", "投资回收期", "剥离比选", "选矿工艺流程设计"]
GEOLOGY_NEED_BASIS = ["开采方式", "采矿方法", "采场", "台阶", "剥采比", "开采境界"]
MINING_HARD = ["重新计算资源量", "重新估算资源量", "修正资源量", "改动资源类别",
               "质疑化验", "化验数据有误", "否定地质结论", "调整资源量类别"]
MINING_NEED_BASIS = ["资源量应调整为", "资源量高估", "品位高估"]

ROLE_FORBIDDEN = {
    "geology": GEOLOGY_HARD + GEOLOGY_NEED_BASIS,
    "mining": MINING_HARD + MINING_NEED_BASIS,
}

ROLE_HINT = {
    "geology": "该问题超出本角色范围，建议转采矿工程师角色处理。",
    "mining": "该问题超出本角色范围，建议转地质工程师角色处理。",
}

CLAUSE_TOKEN_RE = re.compile(
    r"【([A-Z]{1,4}\s*/?\s*T?\s*[\d\.\-]+)[｜|][^｜|】]*[｜|]([\d\.\-—－~]+|-|第\d+章)\s*】")


class CrossBoundInterceptor:
    """地质谈开采工艺、采矿重算资源量，一律拦；命中后改写并留痕"""

    def __init__(self, ledger: LogLedger, operator: str = ""):
        self.ledger = ledger
        self.operator = operator

    def check(self, role: str, output_text: str, *, kb: Optional[KnowledgeBase] = None) -> CrossBoundResult:
        hard = GEOLOGY_HARD if role == "geology" else MINING_HARD
        need = GEOLOGY_NEED_BASIS if role == "geology" else MINING_NEED_BASIS

        hits = [w for w in hard if w in output_text]
        # 依据校验：need_basis 词项只有在文中缺少对应角色条款依据时才算越界
        for w in need:
            if w not in output_text:
                continue
            has_basis = False
            if kb is not None:
                for m in CLAUSE_TOKEN_RE.finditer(output_text):
                    doc = kb.get_doc(m.group(1).strip())
                    if doc is None:
                        continue
                    if role == "geology" and doc.domain in ("K0", "K1", "K2"):
                        has_basis = True
                        break
                    if role == "mining" and doc.domain in ("K0", "K1", "K3"):
                        has_basis = True
                        break
            if not has_basis:
                hits.append(w)

        if not hits:
            return CrossBoundResult(False)

        r = CrossBoundResult(True, sorted(set(hits)), ROLE_HINT.get(role, "超出角色范围"))
        r.rewritten = "%s（原文已拦截：%s）" % (r.hint_msg, "、".join(r.hit_words))
        r.log_id = self.ledger.write("cross_bound",
                                     {"role": role, "hits": r.hit_words,
                                      "excerpt": output_text[:120]}, self.operator)
        return r


# ============================================================
# 缺项三段式
# ============================================================
@dataclass
class LackItem:
    lack_what: str        # 缺什么
    affect_judge: str     # 影响什么
    suggest_supply: str   # 建议补什么

    def validate(self):
        empty = [k for k, v in asdict(self).items() if not str(v).strip()]
        if empty:
            raise ValueError("缺项三段式字段不得为空: %s" % ",".join(empty))

    def to_dict(self) -> dict:
        return asdict(self)


class LackInfoFormatter:
    """资料不足时必须走三段式，禁止“基本可行/总体较好”类模糊结论"""

    VAGUE = ["基本可行", "总体较好", "大致可行", "基本满足", "问题不大", "整体尚可",
             "总体可行", "基本符合", "较为合理"]

    @staticmethod
    def format(items: List[LackItem], conclusion: str = "") -> str:
        if not items:
            return conclusion
        for it in items:
            it.validate()
        lines = ["【资料缺项清单】"]
        for i, it in enumerate(items, 1):
            lines.append("%d. 缺：%s" % (i, it.lack_what))
            lines.append("   影响：%s" % it.affect_judge)
            lines.append("   建议补：%s" % it.suggest_supply)
        if conclusion:
            lines.append("")
            lines.append("【结论可信度】受上述缺项限制，%s" % conclusion)
        return "\n".join(lines)

    @classmethod
    def has_vague(cls, text: str) -> List[str]:
        return [w for w in cls.VAGUE if w in text]

    @classmethod
    def scrub(cls, text: str) -> Tuple[str, List[str]]:
        """把模糊表述替换为可核查表述，返回新文本与命中词"""
        hits = cls.has_vague(text)
        for w in hits:
            text = text.replace(w, w + "（表述无信息量，需补充量化依据）")
        return text, hits
