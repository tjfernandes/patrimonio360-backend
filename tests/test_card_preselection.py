"""Escolha dos cartões antes da resposta: o
pré-processamento diz que cartões correspondem ao pedido, o texto final só vê
esses e deixa de levar o bloco «[[cartões: …]]».

    python -m unittest tests.test_card_preselection
"""
from __future__ import annotations

import asyncio
import json

from app.core.config import Settings
from app.schemas.chat import ResponseFormatObject
from app.services.chat_service import ChatService
from app.prompts.chat_prompts import build_card_preselection_prompt
from app.prompts.parts import SplitPrompt
from app.services.llm_service import LLMResponse, get_llm_service, get_preprocess_llm_service
from tests.test_model_selects_cards import MNAZ_DOCS, TestEndToEnd, _FinalLLM, _SearchGateway
from tests.test_tour_location import _Base, not_a_listing, without_draft

DOCS = [dict(d) for d in MNAZ_DOCS]
DOCS[4]["incorporation"] = "Convento da Madre de Deus, Lisboa"
DOCS[5]["incorporation"] = "Palácio da Mitra, Santo Antão do Tojal"


class _PreLLM:
    """O modelo de pré-processamento: devolve o JSON dado (ou lança o erro)."""

    def __init__(self, reply: object) -> None:
        self.reply, self.prompts = reply, []

    async def generate(self, *, message, response_format=ResponseFormatObject(type="json_object"), **_kwargs):
        if not_a_listing(message) is not None:
            return not_a_listing(message)
        self.prompts.append(message)
        if isinstance(self.reply, Exception):
            raise self.reply
        return LLMResponse(text=json.dumps(self.reply), model="pre", response_format=response_format,
                           parsed_json=self.reply, finish_reason="stop")


class TestPreselectCards(_Base):
    POI_BY_MUSEUM = TestEndToEnd.POI_BY_MUSEUM

    def _search_service(self, llm, pre) -> ChatService:
        settings = self._settings(
            
            CHAT_ROUTER_MODE="deterministic", CHAT_RETRIEVAL_RESULTS_PAGE_SIZE=8,
        )
        service = without_draft(self._service(settings, llm=llm))
        service.preprocess_llm_service = pre
        service.opensearch_gateway = _SearchGateway()

        async def _retrieve_context(**_kwargs):
            return "ctx", 20, [dict(d) for d in DOCS], {"kind": "text", "results_total": 20, "filters": {}, "sort": {}}

        service._retrieve_context = _retrieve_context
        return service

    def _ask(self, service, message):
        request = self._request(message, museum_slug="mnaz", museum_id="mnaz", museum_name="Museu Nacional do Azulejo")
        return asyncio.run(service.handle_message(request))

    def test_the_list_is_read_under_other_spellings_of_the_key(self) -> None:
        # o modelo escreveu «cartoons» em vez de «cartoes» e a escolha contava como falhada (2026-12-07)
        read = ChatService._preselection_labels
        self.assertEqual(read({"o_que_pede": "x", "pede": "várias peças", "cartoons": ["doc_1", "doc_3"]}), ["doc_1", "doc_3"])
        self.assertEqual(read({"cartões": ["doc_2"]}), ["doc_2"])
        self.assertEqual(read({"cards": []}), [])
        self.assertEqual(read({"escolhidos": ["doc_4", "[doc_5]"]}), ["doc_4", "[doc_5]"])
        self.assertEqual(read({"cartoes": ["doc_1"], "cartoons": ["doc_9"]}), ["doc_1"])
        self.assertIsNone(read({"o_que_pede": "x", "palavras": ["azul", "barcos"]}))
        self.assertIsNone(read({"pede": "várias peças"}))
        self.assertIsNone(read("doc_1"))

    def test_preprocess_model_chooses_and_final_model_only_writes(self) -> None:
        llm, pre = _FinalLLM("É a Fuga para o Egipto que veio da Madre de Deus."), _PreLLM({"cartoes": ["doc_5"]})
        service = self._search_service(llm, pre)
        response = self._ask(service, "mostra-me a fuga para o egipto da madre de deus")
        self.assertEqual([a.artifact_id for a in response.artifact_results], ["d5"])
        self.assertEqual([m.artifact_id for m in response.image_matches], ["d5"])
        self.assertEqual([t.overlay_id for t in response.navigation_targets], ["ov-1690"])
        # o pré-processamento viu os oito cartões, com a proveniência
        self.assertIn("[doc_8]", pre.prompts[-1])
        self.assertIn("Proveniência: Convento da Madre de Deus, Lisboa", pre.prompts[-1])
        # a resposta final só viu o escolhido e não lhe pedem o bloco
        self.assertIn("MNAz 1690 Az", llm.prompts[0])
        self.assertNotIn("MNAz 865 Az", llm.prompts[0])
        self.assertNotIn("[[cartões", llm.prompts[0])
        event = service.query_logger.events[-1]
        self.assertEqual(event["card_selection"]["rule"], "preselect")
        self.assertEqual(event["card_selection"]["model_cards"], [5])
        self.assertEqual(len(event["retrieved_artifacts"]), 8)
        self.assertEqual([a["artifact_id"] for a in event["shown_artifacts"]], ["d5"])

    def test_a_request_for_several_pieces_keeps_every_card_of_the_search(self) -> None:
        # num pedido por várias peças a lista da AMÁLIA deixava cartões certos de fora: ficam todos
        reply = {"o_que_pede": "azulejos", "pede": "várias peças", "cartoes": ["doc_2", "doc_5"]}
        llm, pre = _FinalLLM("Encontrei estes azulejos."), _PreLLM(reply)
        service = self._search_service(llm, pre)
        response = self._ask(service, "mostra-me azulejos")
        self.assertEqual(len(response.artifact_results), 8)
        selection = service.query_logger.events[-1]["card_selection"]
        self.assertEqual((selection["rule"], selection["asks_for"], selection["model_cards"]), ("preselect", "several", list(range(1, 9))))

    def test_a_request_that_is_the_title_of_cards_keeps_those_cards(self) -> None:
        # a AMÁLIA leu «Fuga para o Egipto» como várias peças: sem a regra ficavam os oito cartões
        reply = {"o_que_pede": "a fuga para o egipto", "pede": "várias peças", "cartoes": ["doc_1", "doc_2"]}
        llm, pre = _FinalLLM("São estas."), _PreLLM(reply)
        service = self._search_service(llm, pre)
        response = self._ask(service, "fuga para o egito")
        titles = {a.title for a in response.artifact_results}
        self.assertEqual(titles, {"Fuga para o Egipto"})
        self.assertLess(len(response.artifact_results), 8)
        selection = service.query_logger.events[-1]["card_selection"]
        self.assertEqual((selection["asks_for"], selection["titled_as_request"]), ("several", len(response.artifact_results)))
        # uma palavra só não é o nome de uma peça, e um pedido que não é título de nenhum cartão fica com todos
        self.assertEqual(service._cards_titled_as_the_request("azulejos", response.artifact_results), [])
        self.assertEqual(service._cards_titled_as_the_request("mostra-me painéis com flores", response.artifact_results), [])

    def test_a_request_for_one_piece_keeps_the_models_choice(self) -> None:
        reply = {"o_que_pede": "a Fuga para o Egipto da Madre de Deus", "pede": "uma peça concreta", "cartoes": [{"rotulo": "doc_5"}]}
        llm, pre = _FinalLLM("É a Fuga para o Egipto."), _PreLLM(reply)
        service = self._search_service(llm, pre)
        response = self._ask(service, "mostra-me a fuga para o egipto da madre de deus")
        self.assertEqual([a.artifact_id for a in response.artifact_results], ["d5"])
        self.assertEqual(service.query_logger.events[-1]["card_selection"]["asks_for"], "one")

    def test_search_order_is_kept_and_several_cards_stay(self) -> None:
        llm, pre = _FinalLLM("Encontrei três martírios."), _PreLLM({"cartoes": ["doc_3", "doc_1", "doc_2", "doc_3"]})
        response = self._ask(self._search_service(llm, pre), "encontra martírios de santos")
        self.assertEqual([a.artifact_id for a in response.artifact_results], ["d1", "d2", "d3"])
        self.assertTrue(response.results_has_more)
        self.assertNotIn("[[cartões", llm.prompts[0])

    def test_no_usable_choice_falls_back_to_the_block(self) -> None:
        # a lista vazia não é falha: é «nenhum corresponde» (tests/test_search_fixes_block_a.py)
        for reply in ({"cartoes": ["doc_99"]}, {"outra": 1}, RuntimeError("em baixo")):
            with self.subTest(reply=reply):
                llm = _FinalLLM("Encontrei a peça MNAz 1690 Az.\n\n[[cartões: doc_5]]")
                service = self._search_service(llm, _PreLLM(reply))
                response = self._ask(service, "encontra cenas da vida de cristo")
                self.assertIn("[[cartões: nenhum]]", llm.prompts[0])
                self.assertEqual([a.artifact_id for a in response.artifact_results], ["d5"])
                self.assertEqual(service.query_logger.events[-1]["card_selection"]["rule"], "cited")


class TestPreprocessService(_Base):
    def test_default_is_the_main_llm(self) -> None:
        llm = _FinalLLM("x")
        self.assertIs(self._service(self._settings(), llm=llm).preprocess_llm_service, llm)

    def test_the_preprocessing_is_done_by_the_main_model(self) -> None:
        # não há segundo modelo: o serviço do pré-processamento é o da AMÁLIA
        self.assertIs(get_preprocess_llm_service(), get_llm_service())
        self.assertFalse(any(name.startswith("CHAT_PREPROCESS_LLM") for name in Settings.model_fields))

    def test_the_prompt_asks_first_what_is_asked_for(self) -> None:
        prompt = build_card_preselection_prompt(cards_context="[doc_1] Título: Custódia", user_message=" Fala-me da Custódia de Belém. ")
        self.assertIsInstance(prompt, SplitPrompt)
        # a instrução vai na mensagem de sistema; os cartões e o pedido na do utilizador
        self.assertIn('"pede": "uma peça concreta" ou "várias peças", "cartoes": ["doc_N", ...]}', prompt.system)
        self.assertNotIn("Custódia", prompt.system)
        self.assertTrue(prompt.user.startswith("CARTÕES:\n[doc_1] Título: Custódia\n\nPEDIDO DO VISITANTE: «Fala-me da Custódia de Belém.»"))
        self.assertIn("You do not answer the visitor.", build_card_preselection_prompt(cards_context="x", user_message="y", language="en").system)
