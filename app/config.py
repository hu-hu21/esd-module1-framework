# -*- coding: utf-8 -*-
"""配置加载与交付模式启动自检

交付模式（runtime.mode=delivery）下，LLM 若指向公有 API 直接拒绝启动，
从机制上杜绝“遗留公有 API 调用”，而不是靠人记得改配置。
"""
from __future__ import annotations

import os
from typing import Any, Dict

import yaml

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DELIVERY = "delivery"
DEV = "dev"


class ConfigError(RuntimeError):
    pass


def _as_bool(v: Any) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def load_config(overrides: Dict[str, Any] | None = None) -> Dict[str, Any]:
    path = os.environ.get("ESD_CONFIG", os.path.join(BASE, "config", "settings.yaml"))
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}

    # 环境变量优先，便于交付现场按机器改而不改文件
    mode = os.environ.get("ESD_RUNTIME_MODE")
    if mode:
        cfg.setdefault("runtime", {})["mode"] = mode
    provider = os.environ.get("LLM_PROVIDER")
    if provider:
        cfg.setdefault("llm", {})["provider"] = provider
    base_url = os.environ.get("LLM_BASE_URL")
    if base_url:
        cfg.setdefault("llm", {})["base_url"] = base_url
    model = os.environ.get("LLM_MODEL")
    if model:
        cfg.setdefault("llm", {})["model"] = model

    for k, v in (overrides or {}).items():
        cfg[k] = v

    cfg["_base"] = BASE
    return cfg


def _check_model_family(cfg: Dict[str, Any]) -> None:
    """需求书约束：问答模型只允许千问（Qwen）系列，模型大小可按机器性能更换"""
    llm = cfg.get("llm") or {}
    provider = str(llm.get("provider", "")).strip().lower()
    if provider not in ("ollama", "openai"):
        return
    model = str(llm.get("model", "")).strip()
    prefixes = llm.get("allowed_model_prefixes") or ["qwen"]
    prefixes = [str(p).strip().lower() for p in prefixes if str(p).strip()]
    if not any(model.lower().startswith(p) for p in prefixes):
        raise ConfigError(
            "模型白名单：只允许千问（Qwen）系列，模型大小可更换。"
            "当前 llm.model=%s，请改为 qwen2.5:14b / qwen3:30b-a3b-instruct-2507-q4_K_M "
            "等千问模型。" % (model or "未配置"))


def check_delivery_guard(cfg: Dict[str, Any]) -> None:
    """交付模式启动自检：命中公有 API 直接抛错，进程不启动"""
    _check_model_family(cfg)
    runtime = cfg.get("runtime") or {}
    mode = str(runtime.get("mode", DEV)).strip().lower()
    if mode != DELIVERY:
        return

    llm = cfg.get("llm") or {}
    provider = str(llm.get("provider", "")).strip().lower()
    base_url = str(llm.get("base_url", "")).strip().lower()
    hosts = [str(h).strip().lower() for h in (llm.get("public_api_hosts") or [])]

    if provider == "openai":
        raise ConfigError(
            "交付模式禁止使用公有 API：当前 llm.provider=openai。"
            "请改为 provider=ollama 并完成本地模型部署后再以 delivery 模式启动。"
        )
    for h in hosts:
        if h and h in base_url:
            raise ConfigError(
                "交付模式禁止连接公有 API：llm.base_url 指向 %s。"
                "交付版本只允许本地 Ollama（127.0.0.1:11434）。" % h
            )
    if provider == "ollama" and base_url and "127.0.0.1" not in base_url and "localhost" not in base_url:
        raise ConfigError(
            "交付模式要求本地推理：llm.base_url=%s 不是本地回环地址。" % base_url
        )


def public_base_url(cfg: Dict[str, Any]) -> str:
    """返回给前端展示的推理地址（脱敏，不带凭证）"""
    llm = cfg.get("llm") or {}
    return "%s · %s" % (llm.get("provider", "-"), llm.get("model", "-"))
