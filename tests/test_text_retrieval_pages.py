"""As páginas da pesquisa de texto, com a lista real de «botões com insetos»:
«Botões (dez)», 38195/1 a 38195/10, têm título e descrição iguais e cada ficha
vem no seu cartão (quem as junta é o frontend). A primeira página pede o seu
tamanho e as seguintes pedem pelo `from` do OpenSearch.

    python -m unittest tests.test_text_retrieval_pages
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings  # noqa: E402
from app.schemas.chat import ChatResultsPageRequest  # noqa: E402
from app.services.chat_service import ChatService  # noqa: E402
from app.services.chat_session_store import ChatSessionStore  # noqa: E402

BORBOLETA = "Botão de madeira de cor natural pintada representando borboleta a preto e branco."


def botao(n: int, **extra) -> dict:
    doc = {
        "artifact_id": f"raiz:movel:10634{n:02d}", "inventory_number": f"38195/{n}", "title": "Botão",
        "description": BORBOLETA, "sets": ["Botões (dez)"], "set_ids": ["raiz:conjunto:30964"],
        "set_numbers": ["38195"], "museum_id": "mnt", "in_tour": False, "image_count": 1, "score": 1.0 - n / 100,
    }
    doc.update(extra)
    return doc


def outro(inv: str, title: str, **extra) -> dict:
    doc = {"artifact_id": f"a-{inv}", "inventory_number": inv, "title": title, "description": f"Descrição de {inv}.",
           "museum_id": "mnt", "in_tour": False, "image_count": 1}
    doc.update(extra)
    return doc


# A ordem da produção para «encontra botões com insetos» (janela alargada a 24):
# uma caixa, os dez botões iguais, e depois as fichas que estavam em 12.º a 24.º.
PRODUCAO = (
    [outro("1704", "Caixa/Masculino")]
    + [botao(n) for n in (1, 7, 4, 9, 5, 8, 6, 10, 3, 2)]
    + [outro(inv, t) for inv, t in [("14988", "Botões (três)"), ("13913", "Botões (oito)"), ("8250", "Botão"),
                                    ("21429", "Botão"), ("13682", "Cartela com botões"), ("11472", "Botões (dois)"),
                                    ("4658", "Botão"), ("4659", "Botão"), ("10288", "Botão"), ("8252", "Botão"),
                                    ("37253", "Botão"), ("18957", "Botão"), ("21443", "Botão")]]
)


def _service(**flags) -> ChatService:
    service = object.__new__(ChatService)
    base = dict(_env_file=None, QUERY_LOG_ENABLED=False, BACKEND_LOG_ENABLED=False,
                CHAT_COMPACT_ANSWER_CONTEXT=True)
    base.update(flags)
    service.settings = Settings(**base)
    service.session_store = ChatSessionStore(service.settings)
    return service


class _Gateway:
    """Devolve a lista da produção por fatias, como o OpenSearch faz com from/size."""

    def __init__(self, docs=PRODUCAO) -> None:
        self.docs, self.calls = docs, []

    async def enriched_vocabulary(self, *, museum_id, fields):
        return {field: [] for field in fields}   # museu sem campos enriquecidos

    async def search_relevant_context_page(self, *, from_offset, page_size, **kwargs):
        self.calls.append({"from_offset": from_offset, "page_size": page_size, **kwargs})
        return SimpleNamespace(results=[dict(d) for d in self.docs[from_offset:from_offset + page_size]],
                               total=len(self.docs), query_body={})

    async def fetch_images_by_artifact_ids(self, **_kwargs):
        return []

    async def search_artifacts_by_inventory_candidates(self, **_kwargs):
        return []


class _Embedder:
    async def embed_text(self, text, **_kwargs):
        return [0.1, 0.2]


def _retrieval_service(**flags) -> ChatService:
    service = _service(CHAT_RETRIEVAL_TOP_K=8,
                       CHAT_RETRIEVAL_RESULTS_PAGE_SIZE=8, CHAT_ENABLE_RERANKING=False,
                       **flags)
    service.opensearch_gateway = _Gateway()
    service.embedding_provider = _Embedder()
    service.llm_service = None
    service.tour_navigation_service = SimpleNamespace(resolve_targets=lambda **_k: [])
    service._get_panorama_object_store = lambda: None   # sem peças localizadas nos panoramas (nem os ficheiros reais)
    service.query_logger = None
    return service


class TestRetrieval(unittest.TestCase):
    def _retrieve(self, service):
        return asyncio.run(service._retrieve_context(
            museum_slug="mnt", museum_id="mnt", query="botões com insetos", filters={}, sort={}, result_window_size=8,
        ))

    def test_the_first_page_asks_for_its_size_and_keeps_every_record(self) -> None:
        service = _retrieval_service()
        _context, _total, docs, _request = self._retrieve(service)
        self.assertEqual(service.opensearch_gateway.calls[0]["page_size"], 8)
        self.assertEqual([d["inventory_number"] for d in docs], ["1704", "38195/1", "38195/7", "38195/4", "38195/9", "38195/5", "38195/8", "38195/6"])

    def test_the_next_page_uses_the_offset(self) -> None:
        service = _retrieval_service()
        state = service.session_store.load_or_create(conversation_id="c2", museum_slug="mnt")
        payload = ChatResultsPageRequest(museum_slug="mnt", museum_id="mnt", conversation_id="c2", results_page=2, results_page_size=8)
        request = {"kind": "text", "museum_slug": "mnt", "museum_id": "mnt", "query_text": "q", "lexical_query": "q",
                   "query_embedding": [0.1, 0.2], "filters": {}, "sort": {}, "results_total": len(PRODUCAO)}
        service._generate_results_page_reply = _no_reply
        response = asyncio.run(service._materialize_text_results_page(state=state, payload=payload, request=request, page=2, page_size=8))
        call = service.opensearch_gateway.calls[0]
        self.assertEqual((call["from_offset"], call["page_size"]), (8, 8))
        self.assertEqual(len(response.artifact_results), 8)


async def _no_reply(**_kwargs):
    return None


if __name__ == "__main__":
    unittest.main()
