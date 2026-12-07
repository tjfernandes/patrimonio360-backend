"""As salvaguardas do chat: o modelo AMALIAGuard diz se a mensagem do visitante é segura.

O guia de RAG da AMÁLIA põe um filtro de segurança antes de tudo o resto
(https://amalia-llm.github.io/rag.html). O `amalia-llm/amaliaguard-4b` (vLLM
na :8006, deploy/guard/amalia_guard.sh) classifica a mensagem em «Safe» ou
«Unsafe», com as categorias: G1 a G6 são do RGPD (dados pessoais), U1 a U6 da
segurança em geral. Uma mensagem insegura recebe uma resposta fixa e não chega
à pesquisa nem ao modelo de texto.

Sem resposta do modelo (desligado, lento, erro, resposta que não se lê) não há
veredicto e o chat segue como se não houvesse salvaguardas: mais vale responder
sem filtro do que deixar de responder. Cerca de 80 ms por mensagem (2026-12-07).
"""

from __future__ import annotations

import asyncio
import logging
import re
import socket
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_SAFETY = re.compile(r"(?im)^\s*Safety:\s*(?P<label>[A-Za-z]+)")
_CATEGORIES = re.compile(r"(?im)^\s*Categories:\s*(?P<list>.+)$")


@dataclass(frozen=True)
class GuardVerdict:
    safe: bool
    categories: tuple[str, ...]
    elapsed_ms: float

    def payload(self) -> dict[str, Any]:
        return {"safe": self.safe, "categories": list(self.categories), "elapsed_ms": round(self.elapsed_ms, 1)}


def parse_verdict(text: str) -> tuple[bool, tuple[str, ...]] | None:
    """«Safety: Safe|Unsafe» e «Categories: G1, U3» (ou «None»). None quando não se lê."""
    found = _SAFETY.search(text or "")
    if not found:
        return None
    label = found.group("label").strip().lower()
    if label not in {"safe", "unsafe"}:
        return None
    categories: tuple[str, ...] = ()
    listed = _CATEGORIES.search(text or "")
    if listed:
        categories = tuple(
            item.strip() for item in re.split(r"[,;]", listed.group("list")) if item.strip() and item.strip().lower() != "none"
        )
    return label == "safe", categories


class GuardService:
    """Cliente do modelo de salvaguardas; uma instância por ChatService."""

    def __init__(self, *, base_url: str, model: str, api_key: str = "", timeout_seconds: float = 2.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key or "no-key"
        self.timeout = float(timeout_seconds)
        self._client: Any | None = None

    def _llm(self):
        if self._client is None:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(api_key=self.api_key, base_url=self.base_url, timeout=self.timeout, max_retries=0)
        return self._client

    def reachable(self, timeout: float = 0.3) -> bool:
        """No WSL um porto sem ninguém à escuta fica pendurado até ao timeout: liga-se ao porto antes do pedido."""
        parsed = urlparse(self.base_url)
        host, port = parsed.hostname or "127.0.0.1", parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    async def classify(self, message: str) -> GuardVerdict | None:
        """O veredicto para a mensagem do visitante, ou None quando não há (o chat segue)."""
        text = (message or "").strip()
        if not text:
            return None
        started = time.perf_counter()
        try:
            if not await asyncio.to_thread(self.reachable):
                return None
            response = await self._llm().chat.completions.create(
                model=self.model, temperature=0.0, max_tokens=24,
                messages=[{"role": "user", "content": text[:4000]}],
            )
            raw = (response.choices[0].message.content or "") if response.choices else ""
        except Exception as exc:  # noqa: BLE001 — sem salvaguardas o chat responde na mesma
            logger.warning("chat.guard.failed: %s: %s", type(exc).__name__, exc)
            return None
        parsed = parse_verdict(raw)
        if parsed is None:
            logger.warning("chat.guard.unreadable: %r", raw[:80])
            return None
        safe, categories = parsed
        return GuardVerdict(safe=safe, categories=categories, elapsed_ms=(time.perf_counter() - started) * 1000)


def guard_from_settings(settings: Any) -> GuardService | None:
    """As salvaguardas configuradas, ou None quando GUARD_BASE_URL está vazio (desligadas)."""
    base_url = str(getattr(settings, "GUARD_BASE_URL", "") or "").strip()
    if not base_url:
        return None
    return GuardService(
        base_url=base_url,
        model=str(getattr(settings, "GUARD_MODEL", "") or "amalia-llm/amaliaguard-4b"),
        api_key=str(getattr(settings, "GUARD_API_KEY", "") or ""),
        timeout_seconds=float(getattr(settings, "GUARD_TIMEOUT_SECONDS", 2.0) or 2.0),
    )
