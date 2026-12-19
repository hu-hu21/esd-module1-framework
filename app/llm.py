# -*- coding: utf-8 -*-
"""LLM 抽象层：统一 Provider 接口，改配置即切换，不改代码

- mock   : 离线跑通全链路（无模型时用，输出明确标注未接模型）
- ollama : 本地推理（交付形态）
- openai : 公网 API（仅开发期调试，交付模式启动自检会拒绝）

三者同一接口 chat() / stream()，业务层不感知差异。
"""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Dict, Generator, List, Optional


class ProviderError(RuntimeError):
    pass


class BaseProvider:
    name = "base"

    def __init__(self, cfg: Dict):
        self.cfg = cfg
        self.last_error = ""

    def chat(self, messages: List[Dict[str, str]], temperature: float = 0.1) -> str:
        raise NotImplementedError

    def stream(self, messages: List[Dict[str, str]],
               temperature: float = 0.1) -> Generator[str, None, None]:
        """默认实现：一次性拿到结果后分块吐，子类可覆写为真流式"""
        text = self.chat(messages, temperature)
        if text:
            yield text

    @property
    def is_mock(self) -> bool:
        return self.name == "mock"


class MockProvider(BaseProvider):
    """离线占位：不编造结论，明确说明未接模型"""

    name = "mock"

    def chat(self, messages, temperature=0.1) -> str:
        return {
            "choices": [{"message": {"content": (
                "【离线模式】当前未接入推理模型，以下为检索到的依据清单，"
                "结论需接入模型后生成。\n\n请在 config/settings.yaml 将 llm.provider "
                "设为 ollama 并启动本地模型。"
            )}}]
        }["choices"][0]["message"]["content"]


class OllamaProvider(BaseProvider):
    """本地 Ollama：/api/chat，支持流式"""

    name = "ollama"

    def _url(self, path: str) -> str:
        base = str(self.cfg.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
        if base.endswith("/v1"):
            base = base[:-3]
        return base + path

    def _payload(self, messages, temperature, stream):
        return json.dumps({
            "model": self.cfg.get("model"),
            "messages": messages,
            "stream": stream,
            "keep_alive": self.cfg.get("keep_alive", "24h"),
            "options": {
                "temperature": float(temperature),
                "num_predict": int(self.cfg.get("max_tokens", 2000)),
                "num_ctx": int(self.cfg.get("num_ctx", 8192)),
            },
        }).encode()

    def chat(self, messages, temperature=0.1) -> str:
        req = urllib.request.Request(
            self._url("/api/chat"), data=self._payload(messages, temperature, False),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 300)) as resp:
                data = json.loads(resp.read())
            return (data.get("message") or {}).get("content", "")
        except Exception as e:
            self.last_error = "%s: %s" % (type(e).__name__, e)
            raise ProviderError("本地模型调用失败：%s" % self.last_error)

    def stream(self, messages, temperature=0.1) -> Generator[str, None, None]:
        req = urllib.request.Request(
            self._url("/api/chat"), data=self._payload(messages, temperature, True),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 300)) as resp:
                for raw in resp:
                    line = raw.decode("utf-8", "ignore").strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    chunk = (obj.get("message") or {}).get("content", "")
                    if chunk:
                        yield chunk
                    if obj.get("done"):
                        # 记录每次推理的 token 与耗时，便于按机器调参
                        ns = 1e9
                        pe = obj.get("prompt_eval_count", 0)
                        ped = obj.get("prompt_eval_duration", 0) / ns
                        ec = obj.get("eval_count", 0)
                        ed = obj.get("eval_duration", 0) / ns
                        logging.getLogger("esd.llm").info(
                            "推理统计 model=%s prompt=%d tok prefill=%.1fs(%.0f tok/s) "
                            "decode=%d tok %.1fs(%.1f tok/s) load=%.1fs",
                            self.cfg.get("model"), pe, ped, pe / ped if ped else 0,
                            ec, ed, ec / ed if ed else 0,
                            obj.get("load_duration", 0) / ns)
                        break
        except Exception as e:
            self.last_error = "%s: %s" % (type(e).__name__, e)
            raise ProviderError("本地模型流式调用失败：%s" % self.last_error)

    def warmup(self) -> None:
        """按正式请求的 num_ctx 预加载模型，把首问的冷加载时间挪到启动阶段"""
        body = json.dumps({
            "model": self.cfg.get("model"),
            "messages": [{"role": "user", "content": "你好"}],
            "stream": False,
            "keep_alive": self.cfg.get("keep_alive", "24h"),
            "options": {
                "temperature": 0.0,
                "num_predict": 1,
                "num_ctx": int(self.cfg.get("num_ctx", 8192)),
            },
        }).encode()
        req = urllib.request.Request(
            self._url("/api/chat"), data=body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.cfg.get("warmup_timeout", 600)) as resp:
            resp.read()

    # ---------- 模型管理 ----------
    def list_models(self) -> List[Dict]:
        """列出本机 Ollama 已安装模型"""
        with urllib.request.urlopen(self._url("/api/tags"), timeout=8) as resp:
            data = json.loads(resp.read())
        return list(data.get("models") or [])

    def set_model(self, model: str) -> None:
        self.cfg["model"] = model

    def unload(self, model: str) -> None:
        """把指定模型从内存/显存卸载，keep_alive=0"""
        body = json.dumps({"model": model, "keep_alive": 0}).encode()
        req = urllib.request.Request(
            self._url("/api/generate"), data=body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            resp.read()


class OpenAIProvider(BaseProvider):
    """OpenAI 协议兼容（DeepSeek/千问同款）：仅开发期调试用"""

    name = "openai"

    def _key(self) -> str:
        return os.environ.get(self.cfg.get("api_key_env", "OPENAI_API_KEY"), "")

    def chat(self, messages, temperature=0.1) -> str:
        body = json.dumps({
            "model": self.cfg.get("model"),
            "temperature": float(temperature),
            "max_tokens": int(self.cfg.get("max_tokens", 2000)),
            "messages": messages,
            "stream": False,
        }).encode()
        req = urllib.request.Request(
            str(self.cfg.get("base_url", "")).rstrip("/") + "/chat/completions",
            data=body,
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + self._key()})
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 120)) as resp:
                data = json.loads(resp.read())
            return data["choices"][0]["message"]["content"]
        except Exception as e:
            self.last_error = "%s: %s" % (type(e).__name__, e)
            raise ProviderError("公有 API 调用失败：%s" % self.last_error)

    def stream(self, messages, temperature=0.1) -> Generator[str, None, None]:
        body = json.dumps({
            "model": self.cfg.get("model"),
            "temperature": float(temperature),
            "max_tokens": int(self.cfg.get("max_tokens", 2000)),
            "messages": messages,
            "stream": True,
        }).encode()
        req = urllib.request.Request(
            str(self.cfg.get("base_url", "")).rstrip("/") + "/chat/completions",
            data=body,
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + self._key()})
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.get("timeout", 120)) as resp:
                for raw in resp:
                    line = raw.decode("utf-8", "ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    delta = (obj.get("choices") or [{}])[0].get("delta") or {}
                    if delta.get("content"):
                        yield delta["content"]
        except Exception as e:
            self.last_error = "%s: %s" % (type(e).__name__, e)
            raise ProviderError("公有 API 流式调用失败：%s" % self.last_error)


_REGISTRY = {"mock": MockProvider, "ollama": OllamaProvider, "openai": OpenAIProvider}


def build_provider(cfg: Dict) -> BaseProvider:
    llm = cfg.get("llm") or {}
    name = str(llm.get("provider", "mock")).strip().lower()
    cls = _REGISTRY.get(name)
    if not cls:
        raise ProviderError("未知 llm.provider：%s（可选 mock/ollama/openai）" % name)
    return cls(llm)


def probe(provider: BaseProvider) -> Dict:
    """启动时探活：模型是否真的在，避免界面上假装能用"""
    llm = provider.cfg
    if provider.is_mock:
        return {"ok": False, "provider": "mock", "detail": "离线模式，未接模型"}
    if provider.name == "ollama":
        url = str(llm.get("base_url") or "http://127.0.0.1:11434").rstrip("/")
        if url.endswith("/v1"):
            url = url[:-3]
        try:
            with urllib.request.urlopen(url + "/api/tags", timeout=5) as resp:
                tags = json.loads(resp.read())
            names = [m.get("name") for m in tags.get("models", [])]
            want = str(llm.get("model") or "")

            def _hit(n: str) -> bool:
                n = n or ""
                if n == want:
                    return True
                # 配置里没写 tag 时才允许按模型名匹配，避免 qwen3:8b 冒充 qwen3:30b
                return ":" not in want and n.split(":")[0] == want

            hit = any(_hit(n) for n in names)
            return {"ok": hit, "provider": "ollama", "model": want,
                    "available": names,
                    "detail": "模型就绪" if hit else "Ollama 在线但未找到模型 %s" % want}
        except Exception as e:
            return {"ok": False, "provider": "ollama",
                    "detail": "Ollama 未连接：%s" % e, "available": []}
    return {"ok": True, "provider": provider.name, "detail": "公有 API（仅开发模式）"}
