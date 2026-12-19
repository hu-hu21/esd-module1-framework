# -*- coding: utf-8 -*-
"""智能体编排层

一个 agent_id = 一个独立智能体：独立检索域、独立提示词、独立会话、独立窗口。
禁止在同一会话内切换智能体，切换只能换窗口（前端按 agent_id 各开一个 BrowserWindow）。

RAG 权限过滤在检索层强制执行：allowed_kbs 直接作为 domain 白名单传给 kb.search()，
不是检索完再过滤，也不是靠提示词约束。
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Generator, List, Optional

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEPS = os.path.join(BASE, ".deps")
for _p in (DEPS, BASE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import yaml

from knowledge_base.kb import KnowledgeBase, Slice
from common_components.components import LogLedger, CitationChecker
from roles.agents import GeologyAgent, MiningAgent, LLMAdapter
from app.llm import BaseProvider, build_provider, probe

NO_EVIDENCE = "知识库中未收录该问题相关内容"

# ---------- 会话上下文：追问识别与上文拼接 ----------
_HISTORY_Q_RE = re.compile(
    r"(前面|刚才|之前|上文|上一条|上一句|上一个问题|上面).{0,10}"
    r"(问的什么|问了什么|问的啥|问过什么|说的什么|说了什么|聊的什么|聊了什么|聊到哪)"
    r"|我.{0,6}(问的什么|问了什么|问的啥|问过什么)"
    r"|(上一个问题|上一条消息|上一句是什么|上文是什么)")
_FOLLOWUP_RE = re.compile(
    r"^(那|那么|还有|再|继续|详细|具体|展开|然后|所以|这个|那个|它|其|该|此)"
    r"|(这个|那个|它|其|该|此|上述|前面|刚才|上面).{0,8}"
    r"(呢|吗|怎么|如何|为什么|依据|要求|标准|取值|合规|处理)")
_STD_NO_RE = re.compile(r"(GB|AQ|DZ|TD|MT|JB|HJ|KA|KZ)\s*/?\s*T?\s*\d", re.I)


def _is_history_question(q: str) -> bool:
    """问的是“前面聊了什么”这类会话本身，而不是规范内容"""
    return bool(_HISTORY_Q_RE.search(q))


def _is_followup_question(q: str) -> bool:
    """判断是否依赖上文的追问（指代、省略、接续）"""
    q = q.strip()
    if _STD_NO_RE.search(q):
        return False
    if _FOLLOWUP_RE.search(q):
        return True
    return len(q) <= 6 and bool(re.search(r"[呢吗？?]$", q))


def _context_query(history: List[dict], question: str) -> str:
    """把最近两轮用户问题拼进检索词，解决“那它呢”这类指代"""
    past = [str(h.get("q") or "").strip() for h in history if h.get("q")]
    return " ".join(past[-2:] + [question])


def _history_recap(history: List[dict]) -> str:
    """用会话记录直接回答“前面我问的什么”，不经过检索和模型"""
    if not history:
        return "这是本会话的第一个问题，前面还没有提问记录。"
    qs = [str(h.get("q") or "").strip() for h in history if h.get("q")]
    lines = ["前面你一共提了 %d 个问题，最近的是：" % len(qs)]
    for i, q in enumerate(qs[-3:], 1):
        lines.append("%d. %s" % (i, q))
    last_a = re.sub(r"\s+", " ", str(history[-1].get("a") or "")).strip()
    if last_a:
        lines.append("")
        lines.append("上一个问题的结论要点：%s%s" %
                     (last_a[:160], "…" if len(last_a) > 160 else ""))
    return "\n".join(lines)


class SessionStore:
    """会话按 (agent_id, session_id) 隔离，落盘到 data/sessions，重启不丢"""

    def __init__(self, root: str):
        self.root = root
        os.makedirs(root, exist_ok=True)
        self._lock = threading.Lock()

    def _path(self, agent_id: str, session_id: str) -> str:
        safe = re.sub(r"[^0-9a-zA-Z_\-]", "_", "%s__%s" % (agent_id, session_id))
        return os.path.join(self.root, safe + ".json")

    def load(self, agent_id: str, session_id: str) -> List[dict]:
        p = self._path(agent_id, session_id)
        if not os.path.exists(p):
            return []
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []

    def append(self, agent_id: str, session_id: str, turn: dict) -> None:
        with self._lock:
            turns = self.load(agent_id, session_id)
            turns.append(turn)
            with open(self._path(agent_id, session_id), "w", encoding="utf-8") as f:
                json.dump(turns[-200:], f, ensure_ascii=False, indent=1)

    def list_sessions(self, agent_id: str) -> List[dict]:
        out = []
        prefix = re.sub(r"[^0-9a-zA-Z_\-]", "_", agent_id) + "__"
        for name in os.listdir(self.root):
            if not name.startswith(prefix) or not name.endswith(".json"):
                continue
            turns = self.load(agent_id, name[len(prefix):-5])
            if not turns:
                continue
            out.append({
                "session_id": name[len(prefix):-5],
                "title": (turns[0].get("q") or "")[:40],
                "turns": len(turns),
                "updated": turns[-1].get("ts", ""),
            })
        return sorted(out, key=lambda x: x.get("updated", ""), reverse=True)


@dataclass
class AgentSpec:
    agent_id: str
    name: str
    short: str
    role: str
    accent: str
    desc: str
    allowed_kbs: List[str]
    examples: List[str] = field(default_factory=list)
    pipeline: List[str] = field(default_factory=list)


class AgentRuntime:
    """整个应用共享的知识库与模型实例"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.base = BASE
        self.ledger = LogLedger(os.path.join(BASE, cfg["paths"]["log_dir"]), "esd-app")
        self.kb = KnowledgeBase(os.path.join(BASE, cfg["knowledge_base"]["cache"]))
        self.kb.load(cfg["knowledge_base"]["slice"])
        self.provider = build_provider(cfg)
        self.sessions = SessionStore(os.path.join(BASE, "data", "sessions"))
        self.checker = CitationChecker(
            self.kb, self.ledger, cfg["guard"]["citation_similarity"], "esd-app")

        self.specs: Dict[str, AgentSpec] = {}
        for aid, a in (cfg.get("agents") or {}).items():
            self.specs[aid] = AgentSpec(
                agent_id=aid, name=a.get("name", aid), short=a.get("short", aid),
                role=a.get("role", "geology"), accent=a.get("accent", "#5ea8f0"),
                desc=a.get("desc", ""), allowed_kbs=list(a.get("allowed_kbs") or []),
                examples=list(a.get("examples") or []), pipeline=list(a.get("pipeline") or []),
            )
        self._agents = {}

    # ---------- 智能体实例（含会话） ----------
    def agent(self, agent_id: str):
        spec = self.specs.get(agent_id)
        if not spec:
            raise KeyError("未知智能体：%s" % agent_id)
        key = (agent_id, spec.role)
        if key not in self._agents:
            cls = GeologyAgent if spec.role == "geology" else MiningAgent
            adapter = _ProviderAdapter(self.provider, self.cfg)
            agent = cls(self.kb, adapter, self.ledger, self.cfg, "esd-app")
            # 检索域强制以 agent 的 allowed_kbs 为准，覆盖 roles 配置
            agent.domains = list(spec.allowed_kbs)
            self._agents[key] = agent
        return self._agents[key]

    def spec(self, agent_id: str) -> AgentSpec:
        return self.specs[agent_id]

    # ---------- 检索（权限在这里生效） ----------
    def retrieve(self, spec: AgentSpec, question: str) -> List[Slice]:
        r = self.cfg["knowledge_base"]["retrieve"]
        return self.kb.search(question, spec.allowed_kbs, spec.role,
                              r["top_k"], r["min_keep"],
                              self.cfg["knowledge_base"]["slice"].get("exact_version", True),
                              r.get("min_score", 0.0))

    # ---------- 提示词 ----------
    def build_messages(self, spec: AgentSpec, question: str,
                       ctx: List[Slice], history: List[dict]) -> List[dict]:
        agent = self.agent(spec.agent_id)
        evidence = "\n\n".join(s.full_text() for s in ctx) or "（无）"
        cite_tokens = "\n".join("- %s" % _cite_line(s) for s in ctx) or "- 无"
        hist = ""
        if history:
            hist = "\n\n<前情>\n" + "\n".join(
                "问：%s\n答：%s" % (h["q"], (h.get("a") or "")[:300]) for h in history[-3:]) + "\n</前情>"

        system = (
            agent.build_system_qa() +
            "\n\n【幻觉抑制硬约束】\n"
            "1. 只能依据<资料>中出现的条文回答，不得引入资料之外的规范数值；\n"
            "2. 仅当<资料>与问题完全无关、没有任何可用条文时，才回一句话：%s；"
            "只要资料里有相关条文，就必须据此作答，不要拒答；\n"
            "3. 每条结论后必须标注引用，格式严格为【标准号｜标准名称｜条号】，"
            "标准号与条号只能取自下方“可引用清单”，不得自造；\n"
            "4. 资料中查不到的项目写“资料未覆盖，无法核验”，不得推测；\n"
            "5. 不要输出推理过程，直接给结论和依据；用分点结构作答，"
            "总字数控制在250字以内，不重复资料原文；\n"
            "6. 用户问题可能是对<前情>的追问，先结合前情理解“它/这个/那条”的指代，"
            "再作答，结论仍只能依据<资料>。\n"
            "\n【可引用清单】\n%s" % (NO_EVIDENCE, cite_tokens)
        )
        user = "<资料>\n%s\n</资料>%s\n\n用户问题：%s" % (evidence, hist, question)
        return [{"role": "system", "content": system},
                {"role": "user", "content": user}]

    # ---------- 单轮对话（流式） ----------
    def chat_stream(self, agent_id: str, session_id: str, question: str) -> Generator[dict, None, None]:
        spec = self.spec(agent_id)
        history = self.sessions.load(agent_id, session_id)
        t0 = time.time()

        # 问“前面我问的什么”这类会话问题：直接依据会话记录回答，不检索、不调模型
        if _is_history_question(question):
            text = _history_recap(history)
            elapsed = round(time.time() - t0, 2)
            yield {"type": "meta", "agent": spec.agent_id, "agent_name": spec.name,
                   "role": spec.role, "allowed_kbs": spec.allowed_kbs,
                   "session_id": session_id, "sources": []}
            yield {"type": "delta", "text": text}
            yield {"type": "done", "text": text, "elapsed": elapsed,
                   "citations": [], "context": "history"}
            self.ledger.write("chat", {
                "agent": agent_id, "role": spec.role, "q": question[:80],
                "kbs": spec.allowed_kbs, "hits": 0, "elapsed": elapsed,
                "dropped_cites": 0, "error": "", "context": "history"}, "esd-app")
            self.sessions.append(agent_id, session_id, {
                "q": question, "a": text, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "sources": [], "elapsed": elapsed, "context": "history"})
            return

        ctx = self.retrieve(spec, question)
        # 追问/指代：单问检索不到或明显依赖上文时，把最近两轮问题并入检索词
        if history and (_is_followup_question(question) or not ctx):
            ctx2 = self.retrieve(spec, _context_query(history, question))
            if ctx2:
                ctx = ctx2

        yield {"type": "meta", "agent": spec.agent_id, "agent_name": spec.name,
               "role": spec.role, "allowed_kbs": spec.allowed_kbs,
               "session_id": session_id,
               "sources": [_source_payload(s) for s in ctx]}

        if not ctx:
            text = self.cfg["guard"].get("no_evidence_reply", NO_EVIDENCE)
            yield {"type": "delta", "text": text}
            yield {"type": "done", "text": text, "blocked": "no_evidence",
                   "elapsed": round(time.time() - t0, 2), "citations": []}
            self.sessions.append(agent_id, session_id, {
                "q": question, "a": text, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "blocked": "no_evidence"})
            return

        messages = self.build_messages(spec, question, ctx, history)
        buf: List[str] = []
        error = ""
        try:
            for chunk in self.provider.stream(messages, self.cfg["llm"].get("temperature", 0.1)):
                buf.append(chunk)
                yield {"type": "delta", "text": chunk}
        except Exception as e:
            error = str(e)
            logging.getLogger("esd.llm").exception(
                "模型流式输出失败 agent=%s", agent_id)
            yield {"type": "error", "message": error}

        text = "".join(buf).strip()
        verified, dropped = self._verify_citations(text, ctx)

        if not text:
            text = ("本地模型未返回内容（%s）。检索到 %d 条依据，已在上方列出；"
                    "请确认 Ollama 已启动且模型已下载。" % (error or "空响应", len(ctx)))
            yield {"type": "delta", "text": text}
            verified = []

        self.ledger.write("chat", {
            "agent": agent_id, "role": spec.role, "q": question[:80],
            "kbs": spec.allowed_kbs, "hits": len(ctx),
            "elapsed": round(time.time() - t0, 2), "dropped_cites": len(dropped),
            "error": error}, "esd-app")

        yield {"type": "done", "text": text, "elapsed": round(time.time() - t0, 2),
               "citations": verified, "dropped_citations": dropped,
               "filtered_out": [s.domain for s in ctx if s.domain not in spec.allowed_kbs]}

        self.sessions.append(agent_id, session_id, {
            "q": question, "a": text, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "sources": [s.slice_id for s in ctx], "elapsed": round(time.time() - t0, 2)})

    def _verify_citations(self, text: str, ctx: List[Slice]):
        """三重校验模型给出的引用：标准在库、版本现行、条号真实；不合格的剔除并告知"""
        verified, dropped = [], []
        for m in re.finditer(r"[【《]([^｜】》]+)｜([^｜】》]+)｜([^】》]+)[】》]", text):
            std_no, std_name, clause = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
            clause = clause.replace("第", "").replace("条", "").strip()
            hit = None
            for s in ctx:
                if s.std_no == std_no and (s.clause_no == clause or clause in s.clauses):
                    hit = s
                    break
            if hit:
                res = self.checker.check(std_no, hit.clause_no, "")
                if getattr(res, "ok", False):
                    if hit.slice_id not in {v["slice_id"] for v in verified}:
                        verified.append(_source_payload(hit))
                    continue
                dropped.append({"std": std_no, "clause": clause,
                                "reason": getattr(res, "message", "引用未通过校验")})
            else:
                dropped.append({"std": std_no, "clause": clause,
                                "reason": "引用不在本次检索到的依据范围内"})
        seen, uniq = set(), []
        for v in verified:
            if v["slice_id"] not in seen:
                seen.add(v["slice_id"])
                uniq.append(v)
        return uniq, dropped

    # ---------- 综合评估：先地质后采矿串行 ----------
    def assess_stream(self, agent_id: str, session_id: str, question: str) -> Generator[dict, None, None]:
        spec = self.spec(agent_id)
        stages = spec.pipeline or ["geology", "mining"]
        t0 = time.time()
        results = []
        for stage in stages:
            sub_spec = self._sub_spec(stage)
            if not sub_spec:
                continue
            yield {"type": "stage", "stage": stage, "name": sub_spec.name}
            texts = []
            for ev in self.chat_stream(sub_spec.agent_id, "%s-%s" % (session_id, stage), question):
                if ev["type"] == "delta":
                    texts.append(ev["text"])
                    yield ev
                elif ev["type"] == "done":
                    results.append({"stage": stage, "name": sub_spec.name, "text": ev["text"]})
                    yield {"type": "stage_done", "stage": stage,
                           "citations": ev.get("citations", [])}
        summary = "\n\n".join("### %s\n%s" % (r["name"], r["text"].split("## 5")[0].strip())
                              for r in results)
        yield {"type": "done", "text": summary, "elapsed": round(time.time() - t0, 2),
               "stages": [r["stage"] for r in results]}

    def _sub_spec(self, role: str) -> Optional[AgentSpec]:
        for s in self.specs.values():
            if s.role == role and not s.pipeline:
                return s
        return None


class _ProviderAdapter(LLMAdapter):
    """把新的 Provider 接口适配给既有角色层使用"""

    def __init__(self, provider: BaseProvider, cfg: dict):
        super().__init__(cfg.get("llm") or {})
        self._provider = provider

    @property
    def is_mock(self) -> bool:
        return self._provider.is_mock

    def chat(self, system: str, user: str, temperature: float = 0.1) -> str:
        try:
            return self._provider.chat(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature)
        except Exception as e:
            self.last_error = str(e)
            return ""


def _cite_line(s: Slice) -> str:
    return "【%s｜%s｜%s】" % (s.std_no, s.std_name, s.clause_no or s.chapter_label or "全文")


def _source_payload(s: Slice) -> dict:
    return {
        "slice_id": s.slice_id, "std_no": s.std_no, "std_name": s.std_name,
        "clause": s.clause_label, "domain": s.domain, "kb_label": _kb_label(s.domain),
        "locator": s.locator, "excerpt": s.text[:400],
    }


_KB_LABELS = {
    "K0": "法律法规与规章", "K1": "共用基础标准", "K2": "地质专业标准",
    "K3": "采矿专业标准", "K4": "模板与案例", "K5": "甲方私有",
    "K6": "评估类扩展", "K7": "扩展预留",
}


def _kb_label(domain: str) -> str:
    return _KB_LABELS.get(domain, domain)
