# -*- coding: utf-8 -*-
"""知识库：元数据校验 / 按条切片（合并 + 重叠）/ 父级定位 / 混合检索 / 版本时点判断"""
from __future__ import annotations

import json
import os
import re
import hashlib
from dataclasses import dataclass, field, asdict
from datetime import date, datetime
from typing import List, Dict, Optional, Iterable, Tuple

try:
    import jieba
    jieba.setLogLevel(60)
    _HAS_JIEBA = True
except Exception:  # 没装就用字 bigram 兜底
    _HAS_JIEBA = False

# 一级类目固定，禁止增删，K6/K7 由模块二与二期填充，此处只预留
DOMAINS = {
    "K0": "法律法规与规章",
    "K1": "共用基础标准",
    "K2": "地质专业标准",
    "K3": "采矿专业标准",
    "K4": "模板与案例",
    "K5": "甲方私有",
    "K6": "评估类扩展（预留，模块二填充）",
    "K7": "扩展预留",
}

REQUIRED_FIELDS = [
    "file_no", "standard_no", "standard_name", "domain", "version_status",
    "publish_date", "implement_date", "applicable_role", "professional_scope",
    "key_clause_index", "source_channel", "text_quality", "slice_count",
    "update_record",
]

# 著录字段中文名（入库核对单与报错都用它，避免甲方看不懂英文字段）
FIELD_LABEL = {
    "file_no": "文件编号", "standard_no": "标准号", "standard_name": "标准名称",
    "domain": "层级", "version_status": "版本状态", "publish_date": "发布日期",
    "implement_date": "实施日期", "applicable_role": "适用角色",
    "professional_scope": "专业范围", "key_clause_index": "关键条款索引",
    "source_channel": "来源渠道", "text_quality": "文本质量",
    "slice_count": "切片数量", "update_record": "更新记录",
}

VALID_VERSION = {"现行", "已废止", "被替代"}


class MetadataError(Exception):
    pass


def _as_date(s: str) -> Optional[date]:
    if not s:
        return None
    s = str(s).strip().replace("/", "-").replace(".", "-")
    for fmt in ("%Y-%m-%d", "%Y-%m", "%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


@dataclass
class DocMeta:
    file_no: str
    standard_no: str
    standard_name: str
    domain: str                       # K0~K7
    version_status: str               # 现行 / 已废止 / 被替代
    publish_date: str
    implement_date: str
    applicable_role: str              # geology / mining / common
    professional_scope: str
    key_clause_index: str = ""
    source_channel: str = "官方平台"
    text_quality: str = "可检索文本"
    slice_count: int = 0
    update_record: str = ""
    superseded_by: str = ""           # 换版后指向新标准号
    content: str = field(default="", repr=False)

    def validate(self, allow_non_current: bool = False) -> None:
        missing = [FIELD_LABEL[f] for f in REQUIRED_FIELDS
                   if f != "slice_count" and getattr(self, f, "") in ("", None)]
        if not self.standard_no or not str(self.standard_no).strip():
            missing.append(FIELD_LABEL["standard_no"])
        if missing:
            raise MetadataError("著录字段缺失，禁止入库: %s" % "、".join(sorted(set(missing))))
        if self.domain not in DOMAINS:
            raise MetadataError("未知一级类目: %s" % self.domain)
        if self.domain in ("K6", "K7"):
            raise MetadataError("类目 %s 为预留，模块一不得占用" % self.domain)
        if self.version_status not in VALID_VERSION:
            raise MetadataError("版本状态非法: %s（只能是 现行/已废止/被替代）" % self.version_status)
        if self.applicable_role not in ("geology", "mining", "common"):
            raise MetadataError("适用角色非法: %s（geology/mining/common）" % self.applicable_role)
        if not _as_date(self.publish_date):
            raise MetadataError("发布日期无法解析: %s" % self.publish_date)
        if not _as_date(self.implement_date):
            raise MetadataError("实施日期无法解析: %s" % self.implement_date)
        # 废止版本直接剔除，不入库（对应一票否决项）
        # 但换版后重启需要把“被替代”的文档原样恢复出来：否则旧版从库里消失，
        # 引用旧条号会被误判成“标准不存在”而不是“版本已废止”，二者结论不同。
        if self.version_status != "现行" and not allow_non_current:
            raise MetadataError("非现行版本禁止入库: %s %s" % (self.standard_no, self.version_status))


@dataclass
class Slice:
    slice_id: str
    std_no: str
    std_name: str
    clause_no: str                    # 展示用条号（合并后为区间，如 5.1-5.4）
    domain: str
    applicable_role: str
    text: str
    clauses: List[str] = field(default_factory=list)   # 覆盖到的逐条条号
    chapter: str = ""
    file_no: str = ""
    overlap_len: int = 0

    @property
    def chapter_label(self) -> str:
        return ("第%s章" % self.chapter) if self.chapter else ""

    @property
    def clause_label(self) -> str:
        """条号展示：条号优先，只有章号时写章号，两者都没有写“全文”"""
        return self.clause_no or self.chapter_label or "全文"

    @property
    def prefix(self) -> str:
        return "【%s｜%s｜%s】" % (self.std_no, self.std_name, self.clause_label)

    @property
    def locator(self) -> str:
        """引用定位串：文件编号 + 条号（章级切片退化为章号），供界面点开核对原始条文"""
        return "%s#%s" % (self.file_no or "-", self.clause_label)

    def full_text(self) -> str:
        return self.prefix + "\n" + self.text

    def covers(self, clause_no: str) -> bool:
        return clause_no in self.clauses or clause_no == self.clause_no


CLAUSE_RE = re.compile(r"^\s*(\d+(?:\.\d+){0,5})\s*[、\.．\s]\s*(\S.*)$")


def tokenize(text: str) -> List[str]:
    text = text.lower()
    if _HAS_JIEBA:
        toks = [t.strip() for t in jieba.lcut(text) if t.strip()]
    else:
        toks = re.findall(r"[a-z0-9]+", text)
        zh = re.findall(r"[\u4e00-\u9fa5]", text)
        toks += ["".join(zh[i:i + 2]) for i in range(len(zh) - 1)]
    return [t for t in toks if t and not t.isspace()]


def _is_table_row(line: str) -> bool:
    return "\t" in line or line.count("|") >= 3


def _parse_blocks(content: str) -> List[Dict]:
    """把正文按条拆成块，保留 章 / 条 父标识；表格整表成块，不按行拆散"""
    chapter, clause = "", ""
    blocks: List[Dict] = []
    buf: List[str] = []

    def flush():
        nonlocal buf
        if buf and "".join(buf).strip():
            blocks.append({"chapter": chapter, "clause": clause, "text": "\n".join(buf)})
        buf = []

    for raw in content.splitlines():
        line = raw.rstrip()
        if _is_table_row(line):
            if buf and not _is_table_row(buf[-1]):
                flush()
            buf.append(line)
            continue
        m = CLAUSE_RE.match(line)
        if m and not line.strip().startswith("图"):
            num = m.group(1)
            # 条标题一般较长；纯章号（如“1 范围”）很短，只作为父标识，不当作可引用条号
            if "." in num and len(line.strip()) > 4:
                flush()
                clause = num
            elif "." not in num and len(num) <= 2 and len(line.strip()) <= 30:
                flush()
                chapter, clause = num, ""
        buf.append(line)
    flush()
    return blocks


def _split_long(text: str, max_chars: int) -> List[str]:
    sents = re.split(r"(?<=[。；;！？!?])", text)
    pieces, cur = [], ""
    for s in sents:
        if len(cur) + len(s) > max_chars and cur:
            pieces.append(cur)
            cur = s
        else:
            cur += s
    if cur:
        pieces.append(cur)
    return pieces


def split_slices(doc: DocMeta, min_chars=400, max_chars=800,
                 hard_max=1000, overlap=0.12) -> List[Slice]:
    """按条切分并合并到 400—800 字；相邻切片重叠 10%—15%；保留 文件→章→条 三级父标识"""
    blocks = _parse_blocks(doc.content)
    if not blocks:  # 无条号，按长度硬切
        blocks = [{"chapter": "", "clause": "",
                   "text": doc.content[i:i + max_chars]}
                  for i in range(0, len(doc.content), max_chars)]

    # ① 同章相邻块合并到目标长度（不跨章合并，保证父级唯一）
    groups: List[List[Dict]] = []
    cur: List[Dict] = []
    cur_len = 0
    for b in blocks:
        L = len(b["text"])
        if not cur:
            cur, cur_len = [b], L
            continue
        same_chapter = b["chapter"] == cur[0]["chapter"]
        can_grow = (cur_len + 1 + L <= max_chars) or (cur_len < min_chars and cur_len + 1 + L <= hard_max)
        if same_chapter and can_grow:
            cur.append(b)
            cur_len += 1 + L
        else:
            groups.append(cur)
            cur, cur_len = [b], L
    if cur:
        groups.append(cur)

    # ② 超出硬上限的组按句再分
    final: List[Tuple[str, str, List[str]]] = []   # (chapter, clause_range, texts)
    for g in groups:
        text = "\n".join(x["text"] for x in g).strip()
        if not text:
            continue
        clauses = [x["clause"] for x in g if x["clause"]]
        chapter = g[0]["chapter"]
        if len(text) <= hard_max:
            final.append((chapter, clauses, [text]))
        else:
            final.append((chapter, clauses, _split_long(text, max_chars)))
    # 展开成 (chapter, clauses, text)
    expanded = []
    for chapter, clauses, texts in final:
        for t in texts:
            expanded.append((chapter, clauses, t))

    # ③ 组装切片并加相邻重叠
    slices: List[Slice] = []
    prev_text = ""
    for chapter, clauses, text in expanded:
        text = text.strip()
        if len(text) < 20:
            prev_text = text or prev_text
            continue
        ov = int(len(prev_text) * min(max(overlap, 0.10), 0.15)) if prev_text else 0
        body = (prev_text[-ov:] + "\n" + text) if ov else text
        clause_range = ("%s-%s" % (clauses[0], clauses[-1])
                        if len(clauses) > 1 else (clauses[0] if clauses else ""))
        sid = hashlib.md5(("%s|%s|%s" % (doc.standard_no, clause_range, text[:40])).encode()).hexdigest()[:12]
        slices.append(Slice(
            slice_id=sid, std_no=doc.standard_no, std_name=doc.standard_name,
            clause_no=clause_range, domain=doc.domain,
            applicable_role=doc.applicable_role, text=body,
            clauses=clauses or ([clause_range] if clause_range else []),
            chapter=chapter, file_no=doc.file_no, overlap_len=ov,
        ))
        prev_text = text
    return slices


class KnowledgeBase:
    """内存 BM25 检索；生产环境把 search() 换成向量库 + 关键词混检即可"""

    def __init__(self, cache_path: str = ""):
        self.docs: Dict[str, DocMeta] = {}
        self.slices: List[Slice] = []
        self._df: Dict[str, int] = {}
        self._tf: List[Dict[str, int]] = []
        self._len: List[int] = []
        self._avg_len = 0.0
        self.cache_path = cache_path

    # ---------- 入库 ----------
    def add_document(self, doc: DocMeta, slice_cfg: Optional[dict] = None,
                     from_cache: bool = False) -> int:
        doc.validate(allow_non_current=from_cache)
        cfg = slice_cfg or {}
        sl = split_slices(doc, cfg.get("min_chars", 400), cfg.get("max_chars", 800),
                          cfg.get("hard_max", 1000), cfg.get("overlap", 0.12))
        doc.slice_count = len(sl)
        # 同一标准重复入库时先清旧切片，保证多次 ingest 结果一致
        if doc.standard_no in self.docs:
            self.slices = [s for s in self.slices if s.std_no != doc.standard_no]
        self.docs[doc.standard_no] = doc
        self.slices.extend(sl)
        self._reindex()
        return len(sl)

    def set_version_status(self, std_no: str, status: str, record: str,
                           superseded_by: str = "") -> bool:
        """换版：旧版标记被替代后立即停止召回，新版单独入库"""
        doc = self.docs.get(std_no)
        if not doc:
            return False
        doc.version_status = status
        doc.update_record = "%s；%s" % (doc.update_record, record)
        if superseded_by:
            doc.superseded_by = superseded_by
        return True

    def _reindex(self):
        self._df.clear()
        self._tf, self._len = [], []
        for s in self.slices:
            toks = tokenize(s.full_text())
            tf: Dict[str, int] = {}
            for t in toks:
                tf[t] = tf.get(t, 0) + 1
            self._tf.append(tf)
            self._len.append(len(toks))
            for t in tf:
                self._df[t] = self._df.get(t, 0) + 1
        self._avg_len = (sum(self._len) / len(self._len)) if self._len else 0.0

    # ---------- 检索 ----------
    def bm25(self, query: str, idxs: Iterable[int], k1=1.5, b=0.75) -> Dict[int, float]:
        import math
        q = tokenize(query)
        N = max(len(self.slices), 1)
        scores: Dict[int, float] = {}
        for i in idxs:
            tf, dl, sc = self._tf[i], self._len[i], 0.0
            for t in q:
                if t not in tf:
                    continue
                idf = math.log(1 + (N - self._df.get(t, 0) + 0.5) / (self._df.get(t, 0) + 0.5))
                f = tf[t]
                sc += idf * (f * (k1 + 1)) / (f + k1 * (1 - b + b * dl / (self._avg_len or 1)))
            if sc > 0:
                scores[i] = sc
        return scores

    def search(self, query: str, domains: List[str], role: str,
               top_k: int = 15, min_keep: int = 5,
               exact_version: bool = True, min_score: float = 0.0) -> List[Slice]:
        idxs = []
        for i, s in enumerate(self.slices):
            if s.domain not in domains:
                continue
            # 角色字段过滤（检索层隔离，不靠提示词）
            if s.applicable_role not in ("common", role):
                continue
            if exact_version:
                d = self.docs.get(s.std_no)
                if d and d.version_status != "现行":
                    continue
            idxs.append(i)
        scores = self.bm25(query, idxs)
        if not scores:
            return []                      # 一个字都没命中，直接判未检索到
        # 相关性闸门：最高分低于阈值时视为无关，不做补位，
        # 否则 min_keep 会把无关切片硬塞进上下文，绕过拒答规则
        best = max(scores.values())
        if best < min_score:
            return []
        ranked = sorted(scores.items(), key=lambda x: -x[1])[:top_k]
        out = [self.slices[i] for i, _ in ranked]
        if len(out) < min_keep:  # 召回不足时按域补位，保证上下文不少于 min_keep
            seen = {s.slice_id for s in out}
            for i in idxs:
                if len(out) >= min_keep:
                    break
                if self.slices[i].slice_id not in seen:
                    out.append(self.slices[i])
        return out

    # ---------- 条号校验支撑 ----------
    def has_standard(self, std_no: str) -> bool:
        return std_no in self.docs

    def get_doc(self, std_no: str) -> Optional[DocMeta]:
        return self.docs.get(std_no)

    def get_clause(self, std_no: str, clause_no: str) -> Optional[Slice]:
        want = (clause_no or "").strip()
        chap = ""
        m = re.fullmatch(r"第?\s*(\d+)\s*章", want)
        if m:
            chap, want = m.group(1), ""
        for s in self.slices:
            if s.std_no != std_no:
                continue
            if want and s.covers(want):
                return s
            if chap and s.chapter == chap and not s.clause_no:
                return s
        return None

    def list_doc_slices(self, std_no: str) -> List[Slice]:
        return [s for s in self.slices if s.std_no == std_no]

    def list_standards(self) -> List[dict]:
        return [{
            "文件编号": d.file_no, "标准号": d.standard_no, "标准名称": d.standard_name,
            "层级": d.domain, "版本状态": d.version_status,
            "适用角色": d.applicable_role, "实施日期": d.implement_date,
            "切片数": d.slice_count, "被替代为": d.superseded_by,
        } for d in sorted(self.docs.values(), key=lambda x: (x.domain, x.standard_no))]

    # ---------- 版本时点分列判断 ----------
    def timepoint_judgment(self, std_no: str, compile_date: str = "") -> dict:
        """编制时点是否合规 / 当前是否可用，两项分开判断，不得合并"""
        doc = self.get_doc(std_no)
        if not doc:
            return {
                "in_library": False,
                "编制时点判断": "现行库中未收录该标准，无法给出条款依据",
                "现行判断": "未收录，无法判断",
            }
        pub, imp = _as_date(doc.publish_date), _as_date(doc.implement_date)
        cdate = _as_date(compile_date)
        if cdate is None:
            tp = "未提供报告编制日期，无法判断编制时点合规性"
        elif imp and cdate < imp:
            tp = "编制时点（%s）早于实施日期（%s），该标准在编制时尚未生效" % (cdate, imp)
        elif pub and cdate < pub:
            tp = "编制时点（%s）早于发布日期（%s），该标准尚未发布" % (cdate, pub)
        else:
            tp = "编制时点（%s）该标准已生效，按当时版本判断合规" % cdate
        cur = ("现行有效，可作为当前依据" if doc.version_status == "现行"
               else "当前为%s版本，不得作为现行依据%s" % (
                   doc.version_status, "（已被 %s 替代）" % doc.superseded_by if doc.superseded_by else ""))
        return {"in_library": True, "编制时点判断": tp, "现行判断": cur,
                "发布日期": doc.publish_date, "实施日期": doc.implement_date}

    # ---------- 持久化 ----------
    def save(self):
        if not self.cache_path:
            return
        os.makedirs(os.path.dirname(self.cache_path) or ".", exist_ok=True)
        with open(self.cache_path, "w", encoding="utf-8") as f:
            for s in self.slices:
                f.write(json.dumps(asdict(s), ensure_ascii=False) + "\n")

    def save_docs(self):
        """把文档元数据（含正文）落盘，供下次启动自动恢复知识库"""
        if not self.cache_path:
            return
        path = self.cache_path.replace(".jsonl", "_docs.jsonl")
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            for d in self.docs.values():
                f.write(json.dumps(asdict(d), ensure_ascii=False) + "\n")

    def load(self, slice_cfg: Optional[dict] = None) -> int:
        """启动时从磁盘恢复：自动重读文档并重建切片索引"""
        if not self.cache_path:
            return 0
        path = self.cache_path.replace(".jsonl", "_docs.jsonl")
        if not os.path.exists(path):
            return 0
        n = 0
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                d = json.loads(line)
                doc = DocMeta(**d)
                self.add_document(doc, slice_cfg, from_cache=True)
                n += 1
        return n

    def stats(self) -> dict:
        from collections import Counter
        return {
            "documents": len(self.docs),
            "slices": len(self.slices),
            "by_domain": dict(sorted(Counter(s.domain for s in self.slices).items())),
            "by_role": dict(Counter(d.applicable_role for d in self.docs.values())),
            "by_version": dict(Counter(d.version_status for d in self.docs.values())),
        }
