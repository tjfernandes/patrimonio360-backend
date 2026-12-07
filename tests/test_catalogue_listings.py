"""Listagens do acervo: «que autores há?», «que tipos de peças tem o museu?».

Quem diz que um pedido é uma listagem é a escolha da função (list_values, app/services/function_calls.py).
O modelo de pré-processamento aqui é um guião; a redação das funções mede-se com o modelo real
(scripts/medir_funcoes.py, com os casos de tests/listing_request_cases.py).

    python -m unittest tests.test_catalogue_listings
"""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace

from app.core.config import Settings
from app.services import function_calls
from app.services.catalogue_analytics import LISTING_FACETS, mentions_tour_scope
from app.services.opensearch_client import OpenSearchGateway
from tests.test_tour_location import _Base, _RouterCalled, function_call_text


class _Preprocess:
    """Responde à escolha da função com a listagem que o teste dita (o valor de `field`), ou com o texto dado."""

    def __init__(self, field: str | None = None, *, text: str | None = None) -> None:
        self.text = text if text is not None else function_call_text("list_values", field=field)
        self.asked, self.tools = [], None

    async def generate(self, *, message, **kwargs):
        if function_calls.CHOICE_MARKER in str(message):
            self.asked.append("funcao")
            self.tools = kwargs.get("tools")
            return SimpleNamespace(text=self.text)
        raise _RouterCalled("outra chamada ao modelo")


class _ListingGateway:
    VALUES = {
        "creator_ids": [("Gonçalves, Nuno", 12), ("Lopes, Gregório", 9)],
        # o próprio museu assina réplicas: «museu» não pode contar como nome de autor
        "creators": [("museu nacional do traje", 299), ("goncalves, nuno", 12), ("lopes, gregorio", 9)],
        "category": [("Pintura", 1465), ("Escultura", 299), ("Ourivesaria", 294)],
        "support_or_material": [("Madeira de carvalho", 174), ("Tela", 168)],
        "technique": [("Pintura a óleo", 254), ("Buril", 113), ("tafeta de seda", 9), ("cetim de seda", 8), ("veludo de seda", 7),
                      ("damasco de seda", 6), ("sarja de seda", 5)],
        "production_center": [("Portugal", 238), ("Japão", 12), ("Países Baixos", 4)],
    }

    def __init__(self) -> None:
        self.facet_calls: list[dict] = []
        self.artifact_calls: list[dict] = []

    async def enriched_vocabulary(self, *, museum_id, fields):
        return {field: [] for field in fields}   # museu sem campos enriquecidos

    async def aggregate_facet(self, **kwargs):
        self.facet_calls.append(kwargs)
        values = list(self.VALUES[kwargs["field"]])
        if kwargs.get("labels", True) and kwargs["field"] == "technique":
            values = values[:2]   # o que se mostra; o vocabulário (labels=False) vê todos
        return {"values": values, "distinct": 451 if kwargs["field"] == "creator_ids" else len(values), "filled": 2014, "total": 3658, "query_body": {}}

    async def aggregate_artifacts(self, **kwargs):
        self.artifact_calls.append(kwargs)
        return {"docs": [], "total_all": 100, "total_dated": 90, "total_attributed": 0, "centuries": [(18, 30), (19, 60)], "creators": [], "query_body": {}}

    async def fetch_images_by_artifact_ids(self, **_kwargs):
        return []

    async def fetch_artifacts_by_inventory_numbers(self, **_kwargs):
        return []


class TestListings(_Base):
    def _service_with(self, preprocess: _Preprocess, **flags):
        settings = self._settings(**flags)
        service = self._service(settings)      # _FailingLLM: o LLM do texto final nunca pode ser chamado
        service._preprocess_llm_service = preprocess
        service.opensearch_gateway = _ListingGateway()
        return service

    def _ask(self, service, message: str, **kwargs):
        return asyncio.run(service.handle_message(self._request(message, **kwargs)))

    def test_creators(self) -> None:
        preprocess = _Preprocess("authors")
        service = self._service_with(preprocess)
        response = self._ask(service, "Que autores há neste museu?")
        self.assertEqual(response.reply, "Nas fichas do museu há 451 autores identificados; 2014 das 3658 peças têm autor indicado. "
                                         "Os 2 com mais peças: Gonçalves, Nuno (12), Lopes, Gregório (9).")
        self.assertEqual(response.artifact_results, [])
        self.assertEqual(preprocess.asked, ["funcao"])
        # os tipos de peça que o modelo pode escolher são as categorias deste museu
        self.assertEqual(preprocess.tools[0]["function"]["parameters"]["properties"]["type"]["enum"], ["pintura", "escultura", "ourivesaria"])
        call = service.opensearch_gateway.facet_calls[-1]
        self.assertEqual((call["field"], call["in_tour"], call["category"]), ("creator_ids", False, None))

    def test_categories_in_the_tour(self) -> None:
        service = self._service_with(_Preprocess("types"))
        response = self._ask(service, "Que tipos de peças há nesta visita?")
        self.assertEqual(response.reply, "As peças desta visita virtual dividem-se por 3 categorias: Pintura (1465), Escultura (299), Ourivesaria (294).")
        self.assertTrue(service.opensearch_gateway.facet_calls[-1]["in_tour"])

    def test_materials_techniques_and_places(self) -> None:
        for campo, mensagem, comeco in (
            ("materials", "Que materiais existem?", "O material ou suporte está indicado em 2014 das 3658 fichas do museu, pelas palavras do catálogo. Os 2 mais frequentes: Madeira de carvalho (174), Tela (168)."),
            ("techniques", "Que técnicas existem?", "A técnica está indicada em 2014 das 3658 fichas do museu, pelas palavras do catálogo (2 formas diferentes). As 2 mais frequentes: Pintura a óleo (254), Buril (113)."),
            # «países» não é o valor «Países Baixos»: só a frase inteira conta
            ("origins", "De que países são as peças deste museu?", "O local de fabrico está indicado em 2014 das 3658 fichas do museu. Os 3 mais frequentes: Portugal (238), Japão (12), Países Baixos (4)."),
        ):
            response = self._ask(self._service_with(_Preprocess(campo)), mensagem)
            self.assertEqual(response.reply, comeco)

    def test_styles_are_not_in_the_records(self) -> None:
        service = self._service_with(_Preprocess("styles"))
        response = self._ask(service, "Que estilos existem neste museu?")
        self.assertIn("não registam o estilo das peças", response.reply)
        self.assertEqual(self._listed(service), [])

    def test_centuries_use_the_analytics_count(self) -> None:
        service = self._service_with(_Preprocess("periods"))
        response = self._ask(service, "Que épocas estão representadas?")
        self.assertIn("Por século: XVIII 30, XIX 60.", response.reply)
        self.assertTrue(service.opensearch_gateway.artifact_calls[-1]["centuries"])

    def test_a_category_named_in_the_message_limits_the_listing(self) -> None:
        service = self._service_with(_Preprocess("authors"))
        response = self._ask(service, "que autores de pintura há?")
        self.assertTrue(response.reply.startswith("Nas fichas de Pintura do museu há 451 autores identificados"))
        self.assertEqual(service.opensearch_gateway.facet_calls[-1]["category"], "pintura")

    @staticmethod
    def _listed(service) -> list[str]:
        """Os campos que se agregaram para listar (a lista das categorias do museu pede-se sempre)."""
        return [call["field"] for call in service.opensearch_gateway.facet_calls if not (call["field"] == "category" and call.get("size") == 60)]

    def test_a_search_is_not_a_listing(self) -> None:
        preprocess = _Preprocess(text=function_call_text("search_artworks", type="escultura", material="madeira", query="esculturas em madeira"))
        service = self._service_with(preprocess)
        with self.assertRaises(_RouterCalled):
            self._ask(service, "Há esculturas em madeira?")
        self.assertEqual(preprocess.asked, ["funcao"])
        self.assertEqual(self._listed(service), [])

    def test_a_value_of_the_list_in_the_message_goes_to_the_search(self) -> None:
        # o modelo deixou passar; a mensagem diz um dos locais que a lista teria
        with self.assertRaises(_RouterCalled):
            self._ask(self._service_with(_Preprocess("origins")), "Que peças vieram do Japão?")
        with self.assertRaises(_RouterCalled):
            self._ask(self._service_with(_Preprocess("materials")), "Tens esculturas de madeira?")
        # «seda» não é a primeira palavra de nenhum valor, mas aparece em cinco técnicas
        with self.assertRaises(_RouterCalled):
            self._ask(self._service_with(_Preprocess("materials")), "Que peças de seda há?")
        with self.assertRaises(_RouterCalled):
            self._ask(self._service_with(_Preprocess("authors")), "Há obras de Gregório Lopes?")

    def test_a_century_in_the_message_goes_to_the_search(self) -> None:
        service = self._service_with(_Preprocess("periods"))
        with self.assertRaises(_RouterCalled):
            self._ask(service, "Tens peças do século XIX?")
        self.assertEqual(service.opensearch_gateway.artifact_calls, [])

    def test_an_answer_that_is_not_a_listing_goes_to_the_search(self) -> None:
        for text in ("Há vários autores.", function_call_text("list_values", field="cores"), function_call_text("listar", field="authors"), ""):
            with self.assertRaises(_RouterCalled):
                self._ask(self._service_with(_Preprocess(text=text)), "Que autores há neste museu?")

    def test_a_follow_up_is_not_a_listing(self) -> None:
        service = self._service_with(_Preprocess("materials"))
        with self.assertRaises(_RouterCalled):
            self._ask(service, "De que materiais são feitas?", metadata={"session_id": "s1", "selected_artifact": {"artifact_id": "a-1"}})
        self.assertEqual(self._listed(service), [])

    def test_earlier_fast_paths_come_first(self) -> None:
        preprocess = _Preprocess("authors")
        service = self._service_with(preprocess)
        self._ask(service, "que autor tem mais obras no museu?")   # analítica por regras
        self.assertEqual(preprocess.asked, [])


class _FacetClient:
    def __init__(self) -> None:
        self.bodies: list[dict] = []

    def search(self, *, index, body):
        self.bodies.append(body)
        field = body["aggs"]["valores"]["terms"]["field"]
        if field == "creator_ids":
            buckets = [{"key": "raiz:autor:1", "doc_count": 12, "ficha": {"hits": {"hits": [
                {"_source": {"creator_ids": ["raiz:autor:9", "raiz:autor:1"], "creators": ["Outro", "Gonçalves, Nuno"]}}]}}}]
        else:
            buckets = [
                {"key": "tela", "doc_count": 99, "ficha": {"hits": {"hits": [{"_source": {field: "Tela"}}]}}},
                {"key": "tela.", "doc_count": 69, "ficha": {"hits": {"hits": [{"_source": {field: "Tela."}}]}}},
                {"key": "", "doc_count": 1449, "ficha": {"hits": {"hits": [{"_source": {field: ""}}]}}},
                {"key": "ceramica", "doc_count": 45, "ficha": {"hits": {"hits": [{"_source": {field: "Cerâmica"}}]}}},
            ]
        return {"hits": {"total": {"value": 3658}, "hits": []},
                "aggregations": {"valores": {"buckets": buckets}, "distintos": {"value": 120}, "preenchidas": {"doc_count": 2209}}}


class TestGateway(unittest.TestCase):
    def _gateway(self) -> tuple[OpenSearchGateway, _FacetClient]:
        gateway = OpenSearchGateway(Settings(_env_file=None, OPENSEARCH_INDEX_ARTIFACT="arts"))
        fake = _FacetClient()
        gateway._client = fake
        return gateway, fake

    def test_values_keep_the_catalogue_spelling_and_merge_trailing_punctuation(self) -> None:
        gateway, fake = self._gateway()
        result = asyncio.run(gateway.aggregate_facet(museum_slug="mnaa", museum_id="mnaa", field="support_or_material", in_tour=True, category="pintura"))
        self.assertEqual(result["values"], [("Tela", 168), ("Cerâmica", 45)])
        self.assertEqual((result["distinct"], result["filled"], result["total"]), (120, 2209, 3658))
        filters = fake.bodies[0]["query"]["bool"]["filter"]
        self.assertIn({"term": {"museum_id": "mnaa"}}, filters)
        self.assertIn({"term": {"in_tour": True}}, filters)
        self.assertIn({"term": {"category": "pintura"}}, filters)
        self.assertEqual(fake.bodies[0]["size"], 0)

    def test_creators_come_back_by_name(self) -> None:
        gateway, _fake = self._gateway()
        result = asyncio.run(gateway.aggregate_facet(museum_slug="mnaa", museum_id="mnaa", field="creator_ids"))
        self.assertEqual(result["values"], [("Gonçalves, Nuno", 12)])

    def test_without_labels_the_keys_come_back_and_no_record_is_fetched(self) -> None:
        gateway, fake = self._gateway()
        result = asyncio.run(gateway.aggregate_facet(museum_slug="mnaa", museum_id="mnaa", field="technique", size=3000, labels=False))
        self.assertEqual(result["values"], [("tela", 168), ("ceramica", 45)])
        self.assertNotIn("aggs", fake.bodies[0]["aggs"]["valores"])
        self.assertEqual(fake.bodies[0]["aggs"]["valores"]["terms"], {"field": "technique", "size": 3000})


class TestMeasuredWording(unittest.TestCase):
    """A redação foi medida; estes testes avisam quem lhe mexer."""

    def test_the_listing_fields_are_the_facets(self) -> None:
        self.assertEqual(sorted(function_calls.LISTING_LETTERS.values()), list("BCDEFGH"))
        self.assertEqual(sorted(LISTING_FACETS), list("BCDEFGH"))

    def test_tour_scope(self) -> None:
        self.assertTrue(mentions_tour_scope("Que tipos de peças há nesta visita?"))
        self.assertFalse(mentions_tour_scope("Que tipos de peças tem o museu?"))


if __name__ == "__main__":
    unittest.main()
