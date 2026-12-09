"""«Apontar e perguntar»: o modelo de visão confirma a peça entre as melhores
candidatas do índice.

O kNN do Qwen3-VL-Embedding devolve peças parecidas; só o cosseno não
distingue duas casacas gémeas nem percebe que um painel pintado na parede não
é um leque. Dado o recorte e a fotografia de cada candidata, o modelo de
visão (vLLM na :8005) diz, candidata a candidata, se é exatamente a mesma
peça. Medido offline em 10 panoramas com o Qwen3-VL-8B (2026-10-28): a
cobertura das peças com hotspot passou de 1/67 para 31/72.

Desde 2026-12-09 decide só o modelo, sem o cosseno da pesquisa: de cada
resposta conta a probabilidade que ele dá ao «sim» (logprobs), e a primeira
candidata com P(sim) ≥ POINT_VERIFY_MIN_YES é a peça, apresentada sempre sem
certeza («parece ser…»). Ver docs/amalia-vl-e-salvaguardas.md.

Sem resposta do VLM (desligado, lento, erro) o fluxo segue como antes.

Desde 2026-12-07 o modelo é o amalia-llm/AMALIA-VL-DPO, com outra pergunta
(ver PROMPT_SIDE). O Qwen3-VL-8B continua em disco para o varrimento offline
de objetos (tools/apontar) e as outras ferramentas offline, que têm os seus
próprios prompts: arranca-se à mão quando forem precisas
(AMALIA_VLM_MODEL=Qwen/Qwen3-VL-8B-Instruct-FP8 deploy/vlm/amalia_vlm.sh).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import re
import socket
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

LETTERS = "ABCDE"

# Par a par: o recorte e UMA candidata por pedido. Com a grelha de três, o
# modelo projetava os pormenores do recorte na candidata mais parecida (um
# medalhão oval com Ecce Homo «confirmado» num relicário hexagonal, 2026-10-28).
#
# Desde 2026-12-07 quem confirma é o AMALIA-VL, e a pergunta mudou com ele
# (docs/amalia-vl-e-salvaguardas.md): o recorte e a candidata vão numa só imagem,
# lado a lado, e o modelo descreve as duas peças antes de decidir. Com duas
# imagens no pedido cada par gastava mais de 10 mil tokens e, perguntado
# diretamente, o modelo dizia «é a mesma» a metade das peças diferentes; com
# uma imagem (cerca de 2 mil tokens) e a descrição primeiro, em 24 pares de
# fotografias do acervo reconheceu 6 das 8 iguais e nenhuma das 16 diferentes
# passou por igual. A pergunta em inglês mediu melhor do que em português
# (3 das 8 iguais). Demora cerca de 1,1 s por par.
PROMPT_SIDE = (
    "The image has two halves separated by a white bar. On the LEFT is a crop of an object photographed in a museum room. "
    "On the RIGHT is the catalogue photograph of a candidate object. First say in a few words what the left object is and "
    "what the right object is (kind of object, shape, colours, what it depicts). Then decide whether they are the very "
    "same physical object: \"yes\" only if they are the same piece; if they are different kinds of object, or the same "
    "kind with a different shape, motif or decoration, \"no\".\n"
    'Answer with JSON only: {"left": "...", "right": "...", "same_object": "no" or "yes"}'
)
# o que parse_pair dá a uma resposta lida (sem logprobs, um «sim» vale P(sim) = 1)
SIDE_CONFIDENCE = 0.9
# P(sim) mínima para a candidata contar (2026-12-09, 135 toques reais): o AMALIA-VL descreve as duas
# peças como iguais e responde «no» porque as fotografias são diferentes, mas nas peças certas ainda dá
# alguma probabilidade ao «yes» e nas outras praticamente nenhuma
MIN_YES = 0.005

PROMPT_PT = (
    "A primeira imagem é um recorte de uma peça fotografada numa sala de museu (pode estar atrás de vidro, de lado, "
    "ou ser só parte da peça). A segunda imagem é uma grelha com fotografias de catálogo de peças candidatas, "
    "marcadas com as letras {letters} no canto vermelho. Qual das candidatas é EXATAMENTE a mesma peça física "
    "que está no recorte? Compara forma, decoração, cores, pormenores e inscrições; peças do mesmo tipo mas "
    "diferentes não contam. Se nenhuma for a mesma, responde none. "
    'Responde só com JSON: {{"match": "A" | "B" | "C" | "none", "confidence": 0.0 a 1.0, "reason": "poucas palavras"}}'
)


@dataclass(frozen=True)
class VerifyResult:
    status: str                 # «ok», «unavailable», «error»
    match: int | None           # índice da candidata escolhida, None = nenhuma
    confidence: float
    reason: str
    elapsed_ms: float
    yes: tuple[float, ...] = ()  # P(sim) de cada candidata, pela ordem em que foram vistas

    def payload(self) -> dict[str, Any]:
        return {"status": self.status, "match": self.match, "confidence": round(self.confidence, 4),
                "reason": self.reason[:80], "elapsed_ms": round(self.elapsed_ms, 1), "yes": [round(p, 4) for p in self.yes]}


def resolve_image_path(root: Path | None, image_name: str | None) -> Path | None:
    """A foto da ficha no disco, como a rota /api/v1/chat/images a resolve:
    «Images/…» relativo à raiz, com o primeiro segmento igual ao nome da raiz
    retirado."""
    if root is None or not image_name:
        return None
    parts = [p for p in str(image_name).replace("\\", "/").split("/") if p and p not in {".", ".."}]
    if parts and parts[0].lower() == root.name.lower():
        parts = parts[1:]
    if not parts:
        return None
    path = (root / Path(*parts)).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        return None
    return path if path.exists() else None


def _jpeg_data_url(image: Any, quality: int = 85) -> str:
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def crop_data_url(crop_jpeg: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(crop_jpeg).decode("ascii")


def grid_data_url(paths: list[Path], cell: int = 360) -> str:
    """As candidatas numa só imagem, cada uma com a sua letra, grande, no canto
    (o vLLM aceita poucas imagens por pedido)."""
    from PIL import Image, ImageDraw, ImageFont

    cols = 3 if len(paths) > 2 else max(len(paths), 1)
    rows = (len(paths) + cols - 1) // cols
    grid = Image.new("RGB", (cols * (cell + 12), max(rows, 1) * (cell + 44)), (245, 245, 245))
    draw = ImageDraw.Draw(grid)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 34)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
    for index, path in enumerate(paths):
        x, y = (index % cols) * (cell + 12) + 6, (index // cols) * (cell + 44) + 40
        try:
            with Image.open(path) as im:
                im = im.convert("RGB")
                im.thumbnail((cell, cell))
                grid.paste(im, (x + (cell - im.width) // 2, y + (cell - im.height) // 2))
        except Exception:  # noqa: BLE001
            pass
        draw.rectangle([x, y - 38, x + 46, y - 2], fill=(220, 30, 30))
        draw.text((x + 10, y - 38), LETTERS[index], fill=(255, 255, 255), font=font)
    return _jpeg_data_url(grid)


def side_by_side_data_url(crop_jpeg: bytes, photo: Path, side: int = 384) -> str | None:
    """O recorte à esquerda e a fotografia da candidata à direita, numa só imagem,
    cada um num quadrado cinzento e com uma barra branca ao meio."""
    from PIL import Image

    def square(image: Any) -> Any:
        image = image.convert("RGB")
        image.thumbnail((side, side))
        canvas = Image.new("RGB", (side, side), (128, 128, 128))
        canvas.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
        return canvas

    try:
        with Image.open(BytesIO(crop_jpeg)) as crop, Image.open(photo) as candidate:
            canvas = Image.new("RGB", (side * 2 + 16, side), (255, 255, 255))
            canvas.paste(square(crop), (0, 0))
            canvas.paste(square(candidate), (side + 16, 0))
            return _jpeg_data_url(canvas, quality=88)
    except Exception:  # noqa: BLE001
        return None


def parse_pair(text: str) -> tuple[bool, float, str]:
    """{"left": …, "right": …, "same_object": "no"|"yes"}: (é a mesma, confiança, as duas descrições).
    Só um «yes» lido do JSON confirma; sem JSON, ou sem a resposta, não é a mesma."""
    found = re.search(r"\{.*\}", text or "", flags=re.S)
    if not found:
        return False, 0.0, (text or "").strip()[:80]
    try:
        data = json.loads(found.group(0))
    except json.JSONDecodeError:
        return False, 0.0, (text or "").strip()[:80]
    answer = str(data.get("same_object") if data.get("same_object") is not None else "").strip().lower()
    reason = " / ".join(part for part in (str(data.get("left") or "").strip(), str(data.get("right") or "").strip()) if part)[:80]
    if answer in {"yes", "sim", "true"}:
        return True, SIDE_CONFIDENCE, reason
    if answer in {"no", "não", "nao", "false"}:
        return False, SIDE_CONFIDENCE, reason
    return False, 0.0, reason


def yes_probability(tokens: Any) -> float | None:
    """P(sim) / (P(sim) + P(não)) no passo em que o modelo escreveu a resposta: o último
    «yes»/«no» gerado, com as alternativas desse passo (top_logprobs). None sem logprobs."""
    for token in reversed(list(tokens or [])):
        if str(getattr(token, "token", "")).strip().strip('"').lower() not in ("yes", "no"):
            continue
        probs = {"yes": 0.0, "no": 0.0}
        for alternative in getattr(token, "top_logprobs", None) or []:
            key = str(getattr(alternative, "token", "")).strip().strip('"').lower()
            if key in probs:
                probs[key] += math.exp(float(alternative.logprob))
        total = probs["yes"] + probs["no"]
        return probs["yes"] / total if total else None
    return None


def parse_answer(text: str, count: int) -> tuple[int | None, float, str]:
    found = re.search(r"\{.*\}", text or "", flags=re.S)
    if not found:
        return None, 0.0, (text or "")[:80]
    try:
        data = json.loads(found.group(0))
    except json.JSONDecodeError:
        return None, 0.0, (text or "")[:80]
    letter = str(data.get("match") or "none").strip().upper()[:1]
    try:
        confidence = float(data.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    reason = str(data.get("reason") or "")[:80]
    index = LETTERS.index(letter) if letter in LETTERS[:count] else None
    return index, confidence, reason


class PointVerifier:
    """Cliente do VLM para a confirmação; uma instância por PointAskService."""

    def __init__(self, *, base_url: str, model: str, api_key: str = "", timeout_seconds: float = 6.0, min_yes: float = MIN_YES) -> None:
        self.base_url = base_url.rstrip("/")
        self.min_yes = float(min_yes)
        self.model = model
        self.api_key = api_key or "no-key"
        self.timeout = float(timeout_seconds)
        self._client: Any | None = None

    def _vlm(self):
        if self._client is None:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(api_key=self.api_key, base_url=self.base_url, timeout=self.timeout, max_retries=0)
        return self._client

    def reachable(self, timeout: float = 0.5) -> bool:
        """No WSL um porto sem ninguém à escuta fica pendurado até ao timeout:
        liga-se ao porto antes do pedido."""
        parsed = urlparse(self.base_url)
        host, port = parsed.hostname or "127.0.0.1", parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    async def _pair(self, crop_url: str, photo: Path) -> tuple[float, str]:
        """(P(sim), as duas descrições). Sem resposta lida, 0."""
        pair_url = await asyncio.to_thread(side_by_side_data_url, base64.b64decode(crop_url.split(",", 1)[1]), photo)
        if pair_url is None:
            return 0.0, "foto ilegível"
        response = await self._vlm().chat.completions.create(
            # as descrições chegam a 180 tokens; cortada antes do «yes»/«no», a resposta vale 0
            model=self.model, temperature=0.0, max_tokens=300, logprobs=True, top_logprobs=10,
            messages=[{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": pair_url}},
                {"type": "text", "text": PROMPT_SIDE},
            ]}],
        )
        choice = response.choices[0] if response.choices else None
        same, answered, reason = parse_pair((choice.message.content or "") if choice else "")
        if not answered:
            return 0.0, reason
        logprobs = getattr(choice, "logprobs", None)
        probability = yes_probability(getattr(logprobs, "content", None))
        return (probability if probability is not None else (1.0 if same else 0.0)), reason

    async def verify(self, crop_jpeg: bytes, photos: list[Path]) -> VerifyResult:
        """Uma pergunta por candidata, todas em paralelo. A primeira, pela ordem da
        pesquisa, a que o modelo dá P(sim) ≥ min_yes → essa; nenhuma → None."""
        started = time.perf_counter()
        if not photos:
            return VerifyResult("error", None, 0.0, "sem fotos das candidatas", 0.0)
        if not await asyncio.to_thread(self.reachable):
            return VerifyResult("unavailable", None, 0.0, f"VLM sem resposta em {self.base_url}", (time.perf_counter() - started) * 1000)
        crop_url = crop_data_url(crop_jpeg)
        results = await asyncio.gather(*(self._pair(crop_url, p) for p in photos), return_exceptions=True)
        answers: list[tuple[float, str]] = []
        for item in results:
            if isinstance(item, BaseException):
                logger.warning("point.verify.failed: %s: %s", type(item).__name__, item)
                return VerifyResult("error", None, 0.0, f"{type(item).__name__}", (time.perf_counter() - started) * 1000)
            answers.append(item)
        elapsed = (time.perf_counter() - started) * 1000
        yes = tuple(p for p, _ in answers)
        index = next((i for i, p in enumerate(yes) if p >= self.min_yes), None)
        if index is None:
            reasons = "; ".join(f"{LETTERS[i]}: {r}" for i, (_, r) in enumerate(answers) if r)[:80]
            return VerifyResult("ok", None, max(yes, default=0.0), reasons, elapsed, yes)
        return VerifyResult("ok", index, yes[index], answers[index][1], elapsed, yes)
