# -*- coding: utf-8 -*-
"""ESD 桌面 APP 后端服务：FastAPI + SSE

只监听 127.0.0.1，供本机 Electron 三窗口调用。
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from logging.handlers import TimedRotatingFileHandler

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEPS = os.path.join(BASE, ".deps")
for _p in (DEPS, BASE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

LOG_DIR = os.path.join(BASE, "logs")
os.makedirs(LOG_DIR, exist_ok=True)


def _setup_logging():
    """运行日志落盘 logs/backend.log：按天切分，历史文件永不删除。"""
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S")
    fh = TimedRotatingFileHandler(
        os.path.join(LOG_DIR, "backend.log"),
        when="midnight", backupCount=0, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers = [fh, sh]
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True


_setup_logging()
log = logging.getLogger("esd.app")

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.config import load_config, check_delivery_guard, public_base_url, ConfigError
from app.agents import AgentRuntime
from app.llm import probe

CFG = load_config()
check_delivery_guard(CFG)          # 交付模式下公有 API 直接拒绝启动
RUNTIME = AgentRuntime(CFG)

app = FastAPI(title="ESD Module1 Framework API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],           # 本机 Electron file:// 与 localhost 均可访问
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _access_log(request, call_next):
    """每个 HTTP 请求写一行访问日志，异常带完整堆栈落盘。"""
    t0 = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        log.exception("HTTP %s %s 处理异常", request.method, request.url.path)
        raise
    log.info("HTTP %s %s -> %s (%.1f ms)", request.method, request.url.path,
             response.status_code, (time.perf_counter() - t0) * 1000)
    return response


class ChatIn(BaseModel):
    agent_id: str
    session_id: str = "main"
    question: str


class ModelIn(BaseModel):
    model: str


@app.on_event("startup")
def _startup():
    info = probe(RUNTIME.provider)
    log.info("启动完成 mode=%s provider=%s model_ok=%s",
             CFG.get("runtime", {}).get("mode"), info.get("provider"), info.get("ok"))
    RUNTIME.ledger.write("startup", {
        "mode": CFG.get("runtime", {}).get("mode"),
        "provider": info.get("provider"), "model_ok": info.get("ok")})

    # 启动预热：模型加载要 30 秒左右，放在后台做，首问就不用再等冷加载
    llm_cfg = CFG.get("llm") or {}
    if info.get("ok") and str(llm_cfg.get("provider")) == "ollama" and llm_cfg.get("warmup", False):
        import threading

        def _warm():
            t0 = time.time()
            log.info("开始预热模型 %s", llm_cfg.get("model"))
            try:
                RUNTIME.provider.warmup()
                log.info("模型预热完成 %.1fs", time.time() - t0)
            except Exception as e:
                log.warning("模型预热失败：%s", e)

        threading.Thread(target=_warm, daemon=True, name="llm-warmup").start()


@app.get("/api/health")
def health():
    info = probe(RUNTIME.provider)
    return {
        "ok": True,
        "mode": CFG.get("runtime", {}).get("mode", "dev"),
        "llm": info,
        "llm_label": public_base_url(CFG),
        "kb": RUNTIME.kb.stats(),
        "agents": len(RUNTIME.specs),
    }


# ---------------- 模型选择 ----------------
def _ram_gb() -> float:
    try:
        return float(os.environ.get("ESD_RAM_GB") or 0)
    except (TypeError, ValueError):
        return 0.0


def _model_prefixes():
    llm = CFG.get("llm") or {}
    prefixes = llm.get("allowed_model_prefixes") or ["qwen"]
    return [str(p).strip().lower() for p in prefixes if str(p).strip()]


def _model_allowed(name: str) -> bool:
    low = (name or "").strip().lower()
    return bool(low) and any(low.startswith(p) for p in _model_prefixes())


def _model_warning(model: str) -> str:
    ram = _ram_gb()
    if ram and ram < 32 and "30b" in str(model).lower():
        return "当前内存 %.1f GB，30B 模型建议 32 GB；问答耗时可能超过 30 秒。" % ram
    return ""


def _model_choice_path() -> str:
    return os.path.join(BASE, "data", "model-choice.json")


# 连续点击切换时，只让最后一次切换执行卸载与预热，避免旧的预热线程把模型抢回来
_switch_lock = threading.Lock()
_switch_seq = 0


def _save_model_choice(model: str) -> None:
    path = _model_choice_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"model": model, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")},
                  f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


@app.get("/api/models")
def models():
    current = str((CFG.get("llm") or {}).get("model") or "")
    if RUNTIME.provider.name != "ollama":
        return {"ok": False, "current": current, "models": [],
                "error": "当前推理引擎不是 Ollama，不支持模型切换"}
    try:
        raw = RUNTIME.provider.list_models()
    except Exception as e:
        return {"ok": False, "current": current, "models": [],
                "error": "Ollama 未连接：%s" % e}
    items = []
    for m in raw:
        name = str(m.get("name") or "")
        details = m.get("details") or {}
        size = int(m.get("size") or 0)
        items.append({
            "name": name,
            "size": size,
            "size_gb": round(size / (1024 ** 3), 2),
            "parameter_size": details.get("parameter_size") or "",
            "quantization": details.get("quantization_level") or "",
            "family": details.get("family") or "",
            "modified_at": m.get("modified_at") or "",
            "allowed": _model_allowed(name),
            "current": name == current,
        })
    items.sort(key=lambda x: (not x["allowed"], -x["size"]))
    return {"ok": True, "current": current, "models": items,
            "ram_gb": _ram_gb(), "warning": _model_warning(current)}


@app.post("/api/model")
def switch_model(body: ModelIn):
    global _switch_seq
    name = (body.model or "").strip()
    if not name:
        raise HTTPException(400, "模型名不能为空")
    if RUNTIME.provider.name != "ollama":
        raise HTTPException(400, "当前推理引擎不是 Ollama，不支持模型切换")
    if not _model_allowed(name):
        raise HTTPException(400, "只允许选择千问（Qwen）系列模型")
    try:
        installed = RUNTIME.provider.list_models()
    except Exception as e:
        raise HTTPException(503, "Ollama 未连接：%s" % e)
    if not any(str(m.get("name") or "") == name for m in installed):
        raise HTTPException(404, "本机未安装模型 %s" % name)

    with _switch_lock:
        old = str((CFG.get("llm") or {}).get("model") or "")
        _switch_seq += 1
        my_seq = _switch_seq
        _save_model_choice(name)
        CFG.setdefault("llm", {})["model"] = name
        RUNTIME.provider.set_model(name)
    log.info("切换模型 %s -> %s", old, name)

    def _superseded() -> bool:
        return my_seq != _switch_seq

    def _after_switch():
        if _superseded():
            log.info("切换 %s 已被后续选择取代，跳过卸载", name)
            return
        if old and old != name:
            try:
                RUNTIME.provider.unload(old)
                log.info("已卸载旧模型 %s", old)
            except Exception as e:
                log.warning("卸载旧模型 %s 失败：%s", old, e)
        if _superseded():
            log.info("切换 %s 已被后续选择取代，跳过预热", name)
            return
        try:
            t0 = time.time()
            RUNTIME.provider.warmup()
            log.info("新模型 %s 预热完成 %.1fs", name, time.time() - t0)
        except Exception as e:
            log.warning("新模型 %s 预热失败：%s", name, e)
        if _superseded():
            # 预热期间用户又切走了：把刚加载的模型卸掉，内存留给最新选择
            current = str((CFG.get("llm") or {}).get("model") or "")
            if current and current != name:
                try:
                    RUNTIME.provider.unload(name)
                    log.info("模型 %s 已被后续选择取代，已卸载", name)
                except Exception as e:
                    log.warning("卸载被取代的模型 %s 失败：%s", name, e)

    threading.Thread(target=_after_switch, daemon=True, name="model-switch").start()
    return {"ok": True, "model": name, "label": public_base_url(CFG),
            "warning": _model_warning(name)}


@app.get("/api/agents")
def agents():
    out = []
    for spec in RUNTIME.specs.values():
        out.append({
            "agent_id": spec.agent_id, "name": spec.name, "short": spec.short,
            "role": spec.role, "accent": spec.accent, "desc": spec.desc,
            "allowed_kbs": spec.allowed_kbs,
            "allowed_kb_labels": [_kb_label(k) for k in spec.allowed_kbs],
            "examples": spec.examples, "pipeline": spec.pipeline,
        })
    return {"agents": out}


@app.get("/api/agents/{agent_id}")
def agent_detail(agent_id: str):
    spec = RUNTIME.specs.get(agent_id)
    if not spec:
        raise HTTPException(404, "未知智能体")
    return {
        "agent_id": spec.agent_id, "name": spec.name, "short": spec.short, "role": spec.role,
        "accent": spec.accent, "desc": spec.desc,
        "allowed_kbs": spec.allowed_kbs,
        "allowed_kb_labels": [_kb_label(k) for k in spec.allowed_kbs],
        "examples": spec.examples, "pipeline": spec.pipeline,
    }


@app.get("/api/kb")
def kb_overview():
    stats = RUNTIME.kb.stats()
    docs = RUNTIME.kb.list_standards()
    domains = {}
    for d in docs:
        domains.setdefault(d["层级"], []).append(
            {"标准号": d["标准号"], "名称": d["标准名称"], "适用角色": d["适用角色"],
             "切片数": d["切片数"], "版本": d["版本状态"]})
    return {"stats": stats, "by_domain": domains,
            "labels": {k: _kb_label(k) for k in
                       ["K0", "K1", "K2", "K3", "K4", "K5", "K6", "K7"]}}


@app.get("/api/cards")
def cards(role: str = ""):
    from rules.criteria_cards import all_cards, card_stats
    cs = [c for c in all_cards() if not role or c.role.startswith(role)]
    return {
        "stats": card_stats(),
        "cards": [{
            "card_id": c.card_id, "role": c.role, "review_item": c.review_item,
            "question": c.question, "pass_criteria": c.pass_criteria,
            "basis_nature": c.basis_nature, "basis_clause": c.basis_clause,
            "executable": c.executable,
        } for c in cs],
    }


@app.get("/api/sessions/{agent_id}")
def sessions(agent_id: str):
    if agent_id not in RUNTIME.specs:
        raise HTTPException(404, "未知智能体")
    return {"sessions": RUNTIME.sessions.list_sessions(agent_id)}


@app.get("/api/sessions/{agent_id}/{session_id}")
def session_detail(agent_id: str, session_id: str):
    if agent_id not in RUNTIME.specs:
        raise HTTPException(404, "未知智能体")
    return {"turns": RUNTIME.sessions.load(agent_id, session_id)}


@app.post("/api/chat")
def chat_stream(body: ChatIn):
    spec = RUNTIME.specs.get(body.agent_id)
    if not spec:
        raise HTTPException(404, "未知智能体")
    if not body.question.strip():
        raise HTTPException(400, "问题不能为空")
    gen = (RUNTIME.assess_stream if spec.pipeline else RUNTIME.chat_stream)(
        body.agent_id, body.session_id, body.question.strip())

    def sse():
        try:
            for ev in gen:
                yield "data: " + json.dumps(ev, ensure_ascii=False) + "\n\n"
        except Exception as e:
            log.exception("对话流异常 agent=%s session=%s", body.agent_id, body.session_id)
            yield "data: " + json.dumps(
                {"type": "error", "message": "%s: %s" % (type(e).__name__, e)},
                ensure_ascii=False) + "\n\n"
        yield "data: {\"type\":\"end\"}\n\n"

    return StreamingResponse(sse(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# ---------- 越权自检：给验收用 ----------
@app.get("/api/selftest/permission")
def selftest_permission():
    """对每个智能体做一次越权探测：检索结果中不得出现白名单外的库"""
    problems, detail = [], []
    for spec in RUNTIME.specs.values():
        q = "开采方式 采场结构参数 边坡角 损失率 贫化率 资源量估算 采样 工业指标"
        hits = RUNTIME.retrieve(spec, q)
        leaked = sorted({s.domain for s in hits if s.domain not in spec.allowed_kbs})
        detail.append({
            "agent_id": spec.agent_id, "allowed_kbs": spec.allowed_kbs,
            "hits": len(hits),
            "returned_domains": sorted({s.domain for s in hits}),
            "leaked": leaked,
        })
        if leaked:
            problems.append("%s 越权拿到 %s" % (spec.agent_id, leaked))
    return {"pass": not problems, "problems": problems, "detail": detail}


def _kb_label(domain: str) -> str:
    return {"K0": "法规", "K1": "基础标准", "K2": "地质标准", "K3": "采矿标准",
            "K4": "模板案例", "K5": "甲方私有", "K6": "评估扩展", "K7": "扩展预留"}.get(domain, domain)


if __name__ == "__main__":
    import uvicorn
    srv = CFG.get("server") or {}
    uvicorn.run(app, host=srv.get("host", "127.0.0.1"),
                port=int(os.environ.get("ESD_PORT", srv.get("port", 8720))),
                log_level="info", log_config=None, access_log=False)
