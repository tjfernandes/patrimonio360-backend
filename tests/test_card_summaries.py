"""O texto responde à pergunta e a frase de cada peça vai no cartão dela.
docs/frases-nos-cartoes.md.

    python -m unittest tests.test_card_summaries
"""
from __future__ import annotations

import asyncio

from pydantic import ValidationError

from app.api.routes.logs import FrontendEventPayload
from app.prompts.chat_prompts import build_draft_opening_prompt, build_draft_sentence_prompt
from app.schemas.chat import ArtifactResult, ChatResultsPageRequest, ResponseFormatObject
from app.services.draft_rewrite import AnswerDraft
from tests.test_answer_list_plan import CARDS, _card
from tests.test_author_before_answer import _Flow
from tests.test_draft_rewrite import _FlowThinker, _Thinker
from tests.test_tour_location import _Base

AUTHOR_OPENING = "O museu tem 19 peças de Gregório Lopes. Os cartões mostram as primeiras 8 (as restantes estão em «Ver mais resultados»):"
MODEL_OPENING = "Encontrei estas obras do pintor."


class TestContract(_Base):
    def test_the_card_field(self) -> None:
        self.assertIsNone(ArtifactResult(artifact_id="a").card_summary)
        self.assertIn("card_summary", ArtifactResult(artifact_id="a").model_dump())

    def test_the_frontend_event_objects_loaded_is_accepted(self) -> None:
        self.assertEqual(FrontendEventPayload(event_type="objects_loaded").event_type, "objects_loaded")
        with self.assertRaises(ValidationError):
            FrontendEventPayload(event_type="evento_que_nao_existe")


class TestDraftWithSummaries(_Base):
    def _service_with(self, thinker, **settings):
        service = self._service(self._settings(**settings))
        service.preprocess_llm_service = thinker
        return service

    def _draft(self, thinker, cards=CARDS, **kwargs) -> AnswerDraft:
        return asyncio.run(self._service_with(thinker)._draft_answer(
            user_message="esculturas de barro", cards=cards, language="pt", **kwargs))

    def test_the_sentences_go_to_the_cards_and_the_text_is_the_opening(self) -> None:
        thinker = _Thinker()
        draft = self._draft(thinker)
        self.assertEqual(draft.summaries, ["frase da peça Fé.", "frase da peça Caridade.", "frase da peça 584 Esc."])
        self.assertEqual(draft.opening, "Encontrei estas esculturas.")
        per_piece = [prompt for prompt in thinker.prompts if "FICHA:\n" in prompt]
        self.assertEqual(len(per_piece), 3)   # um pedido por ficha, só com ela
        for prompt in per_piece:
            self.assertEqual(prompt.count("Título: "), 1)
            self.assertIn("no máximo 25 palavras ao todo", prompt)
            self.assertTrue(prompt.user.startswith("O que o visitante procurava: «esculturas de barro»\n"))
            self.assertTrue(prompt.user.endswith("Escreve o texto do cartão desta peça, só com o que esta ficha diz."))
            self.assertNotIn("esculturas de barro", prompt.system)   # as regras são fixas; o pedido vai com a ficha
            self.assertNotIn("Na visita virtual", prompt)
        opening = [prompt for prompt in thinker.prompts if "FICHAS:\n" in prompt]
        self.assertEqual(len(opening), 1)
        self.assertIn("Tu escreves só a resposta ao pedido", opening[0])
        self.assertEqual((draft.info["card_summaries"], draft.info["sentences_from_model"]), (3, 3))

    def test_a_sentence_that_fails_is_the_first_of_the_record(self) -> None:
        draft = self._draft(_Thinker(fail={"Caridade"}))
        self.assertEqual(draft.summaries[1], "Grupo escultórico com uma figura feminina e duas crianças, encomendado por D. Maria I.")
        self.assertEqual(draft.info["sentences_from_model"], 2)
        # sem frase do modelo nem descrição na ficha, o cartão fica sem texto
        self.assertEqual(self._draft(_Thinker(fail={"Sem descrição"}), [_card("x", "1 Esc", "Sem descrição"), CARDS[0]]).summaries,
                         [None, "frase da peça Fé."])

    def test_a_sentence_that_says_what_was_asked_without_the_record_is_written_again(self) -> None:
        # a ficha da Fé não fala de barro: a frase que o diz não serve, e pede-se outra sem o pedido
        class _Copies(_Thinker):
            async def generate(self, *, message, **kwargs):
                response = await super().generate(message=message, **kwargs)
                if "FICHA:\n" in message and "O que o visitante procurava" in message and "Título: Fé " in message:
                    response.parsed_json["frase"] = "Escultura de barro que representa a Fé."
                return response

        thinker = _Copies()
        service = self._service_with(thinker)
        draft = asyncio.run(service._draft_answer(user_message="esculturas de barro", cards=CARDS, language="pt"))
        self.assertEqual(draft.summaries[0], "frase da peça Fé.")
        about_faith = [prompt for prompt in thinker.prompts if "FICHA:\n" in prompt and "Título: Fé " in prompt]
        self.assertEqual(["O que o visitante procurava" in prompt for prompt in about_faith], [True, False])
        self.assertEqual(sum("FICHA:\n" in prompt for prompt in thinker.prompts), 4)   # as outras duas ficam como vieram
        words = service._asked_words_without_record
        record = "Título: Retrato de senhora | Categoria: Pintura\nAspeto na fotografia: motivos: vestido branco, jóia, fieira de pérolas"
        self.assertEqual(words("Retrato de senhora com colar e vestido branco.", "retratos de senhoras com colares", record), ["colares"])
        self.assertEqual(words("Retrato de senhora com uma fieira de pérolas.", "retratos de senhoras com colares de pérolas", record), [])
        # as palavras do pedido que não dizem nada («mostra-me», «peças», «século») não contam
        self.assertEqual(words("Esta pintura do século XVI mostra uma senhora.", "Mostra-me peças do século XVI", record), [])

    def test_in_english_a_question_about_looks_goes_without_the_request(self) -> None:
        # a ficha está em português e a frase em inglês: não há como conferir, e o pedido não vai (como antes)
        thinker = _Thinker()
        service = self._service_with(thinker)
        facts = {CARDS[0].artifact_id: "motivos: mulher, cruz"}
        for language, sent in (("en", False), ("pt", True)):
            thinker.prompts.clear()
            asyncio.run(service._draft_card_sentence(CARDS[0], user_message="statues with a cross", language=language, visual_facts=facts))
            self.assertIn("Aspeto na fotografia: ", thinker.prompts[0])
            self.assertEqual("«statues with a cross»" in thinker.prompts[0], sent, language)

    def test_the_authors_opening_is_the_text(self) -> None:
        thinker = _Thinker()
        draft = self._draft(thinker, fixed_opening="O museu tem 3 peças de X. São estas:")
        self.assertEqual((draft.opening, draft.fixed_opening, len(thinker.prompts)), ("O museu tem 3 peças de X. São estas:", True, 3))

    def test_pieces_of_the_same_set_get_one_sentence_each(self) -> None:
        same_set = [ArtifactResult(artifact_id=f"p{n}", inventory_number=f"{n} Cer", title=f"Prato {n}", set_ids=["c:1"], sets=["Serviço"])
                    for n in (1, 2, 3)]
        thinker = _Thinker()
        draft = self._draft(thinker, same_set)
        self.assertEqual(draft.summaries, ["frase da peça Prato 1.", "frase da peça Prato 2.", "frase da peça Prato 3."])
        self.assertEqual(sum("FICHA:\n" in prompt for prompt in thinker.prompts), 3)

    def test_a_card_text_fits_in_three_lines(self) -> None:
        service = self._service_with(_Thinker())
        short = "Pintura a óleo sobre madeira, do século XVI."
        self.assertEqual(service._card_summary_text(f" **{short[:-1]}** "), short)
        two = "Desenho a pena e aguada, do séc. XVII, atribuído a um mestre flamengo. " + "Mostra uma paisagem com um rio e figuras na margem, " * 4
        self.assertEqual(service._card_summary_text(two), "Desenho a pena e aguada, do séc. XVII, atribuído a um mestre flamengo.")
        self.assertLessEqual(len(service._card_summary_text("Frase curta. " * 40)), 220)
        # nem a primeira frase cabe: fica a da ficha
        self.assertEqual(service._card_summary_text("palavra " * 60), "")
        self.assertEqual(service._card_summary_text("Linha\numa só."), "Linha uma só.")

    def test_a_gerund_that_escapes_becomes_the_infinitive(self) -> None:
        service = self._service_with(_Thinker())
        fixed = service._without_gerund
        self.assertEqual(fixed("Um anjo segurando uma coroa, com chamas saindo do peito."), "Um anjo a segurar uma coroa, com chamas a sair do peito.")
        self.assertEqual(fixed("Pintura a óleo, representando São Jerónimo e erguendo-se sobre uma base."),
                         "Pintura a óleo, a representar São Jerónimo e a erguer-se sobre uma base.")
        # nomes, o início da frase e o que não é gerúndio (ou se escreve assim em Portugal) ficam como estão
        for text in ("Retrato de Fernando II, quando era príncipe.", "Tendo sido feita em Goa, é uma peça do século XVI.",
                     "Serviço de chá, incluindo bule e açucareiro, datando do século XVIII.", "Um bando de aves num fundo lindo.",
                     "Estuário com navios, destacando-se um grande navio no primeiro plano."):
            self.assertEqual(fixed(text), text)
        self.assertEqual(service._card_summary_text("Santa Ana ensinando a Virgem a ler"), "Santa Ana a ensinar a Virgem a ler.")

    def test_prompts(self) -> None:
        sentence = build_draft_sentence_prompt(user_message="pinturas com barcos", card="FICHA-DE-TESTE")
        self.assertIn("«pinturas com barcos»", sentence)
        # a frase responde ao pedido quanto a essa peça; sem nada na ficha sobre o pedido, diz o que a peça é
        self.assertIn("responde ao pedido do visitante quanto a esta peça, com o que a ficha tem sobre o que ele pediu", sentence)
        self.assertIn("não digas que a peça o tem nem que não o tem: diz só, brevemente, o que a peça é", sentence)
        self.assertIn("mesmo quando não é o que foi pedido", sentence)
        self.assertIn("só com o que está na ficha", sentence)
        self.assertIn("nunca com o gerúndio", sentence)
        self.assertIn("não fales da visita virtual", sentence)
        self.assertTrue(sentence.system.startswith("És a Amália, a guia virtual de um museu."))
        self.assertTrue(sentence.system.endswith('Responde só com JSON: {"frase": "..."}'))
        self.assertEqual(sentence.user, "O que o visitante procurava: «pinturas com barcos»\n"
                                        "Esta é uma das peças que lhe vão ser mostradas.\n\nFICHA:\nFICHA-DE-TESTE\n\n"
                                        "Escreve o texto do cartão desta peça, só com o que esta ficha diz.")
        # sem o pedido (a frase que se pede outra vez): não vai, nem a instrução que fala dele
        visual = build_draft_sentence_prompt(user_message=None, card="x")
        self.assertNotIn("O que o visitante procurava", visual)
        self.assertNotIn("o pedido", visual)
        self.assertEqual(visual.user, "FICHA:\nx")
        self.assertIn("diz brevemente o que a peça é, em uma ou duas frases curtas", visual)
        opening = build_draft_opening_prompt(user_message="Quem pintou as Tentações?", cards="FICHA-DE-TESTE")
        self.assertIn("Se o visitante perguntou quem, quando, onde ou se há, a frase responde a isso", opening)
        self.assertIn("não fale de nenhuma em particular", opening)
        self.assertIn("Não escrevas títulos de peças", opening)
        self.assertIn("nunca com o gerúndio", opening)
        self.assertTrue(opening.system.startswith("És a Amália, a guia virtual de um museu."))
        self.assertTrue(opening.system.endswith('{"abertura": "..."}'))
        self.assertNotIn("Tentações", opening.system)   # o pedido do visitante não entra nas regras
        self.assertEqual(opening.user, "FICHAS:\nFICHA-DE-TESTE\n\nPEDIDO DO VISITANTE: «Quem pintou as Tentações?»\n\n"
                                       "Devolve o JSON com a frase que responde a este pedido.")
        # sem exemplos com objetos: o modelo copiava-os para as frases (docs/rascunho-e-reescrita.md)
        for prompt in (sentence, visual, opening):
            self.assertNotIn("livro", prompt)
            self.assertNotIn("por exemplo", prompt)
        english = build_draft_sentence_prompt(user_message="boats", card="x", language="en")
        self.assertIn("at most 25 words in all", english)
        self.assertIn("answer the visitor's request as far as this object goes", english)
        self.assertIn("speaks of none in particular", build_draft_opening_prompt(user_message="boats", cards="x", language="en"))


class TestInTheSearch(_Flow):
    ALL = [f"doc_{n}" for n in range(1, 9)]
    FLAGS = dict(draft=True)   # com o rascunho a funcionar, como em produção
    OTHERS = "Mostra-me obras de Gregório Lopes e de outros pintores."

    def test_the_text_answers_and_each_card_carries_its_sentence(self) -> None:
        pre = _FlowThinker(cards=self.ALL, only="B")
        service, llm = self._flow(pre, "isto não devia ser pedido", **self.FLAGS)
        response, streamed = self._ask(service, self.OTHERS)
        # o texto é só a abertura do pré-processamento: sem lista, sem negrito, e a AMÁLIA não é chamada
        self.assertEqual(response.reply, MODEL_OPENING)
        self.assertEqual(streamed, response.reply)
        self.assertEqual(llm.prompts, [])
        self.assertEqual(response.model_hint, service.settings.llm_model_resolved)
        self.assertEqual([card.card_summary for card in response.artifact_results],
                         [f"frase de Peça {c}." for c in ["l1", "o1", "l2", "o2", "l3", "o3", "l4", "o4"]])
        self.assertEqual(sum("FICHA:\n" in p for p in pre.prompts), 8)
        self.assertEqual(sum("FICHAS:\n" in p for p in pre.prompts), 1)
        state = service.session_store.get(response.conversation_id)
        self.assertEqual(state.history[-1].text, response.reply)
        # os cartões guardados para a conversa seguinte são os mesmos; a frase fica só na resposta
        stored = state.paged_results_by_request_id[response.results_request_id]["retrieval_request"]
        self.assertEqual(stored["card_summaries"], {"question": self.OTHERS, "visual": False})

    def test_an_answer_by_author_keeps_the_catalogue_numbers(self) -> None:
        service, llm = self._flow(_FlowThinker(cards=self.ALL), "isto não devia ser pedido", **self.FLAGS)
        response, streamed = self._ask(service)
        self.assertEqual(response.reply, AUTHOR_OPENING)
        self.assertEqual(streamed, response.reply)
        self.assertEqual(llm.prompts, [])   # a abertura é a dos números do catálogo: o modelo final não é chamado
        self.assertEqual(response.model_hint, "deterministic:author_counts")
        self.assertEqual([card.card_summary for card in response.artifact_results], [f"frase de Peça l{n}." for n in range(1, 9)])

    def test_when_the_draft_fails_the_list_stays_in_the_text(self) -> None:
        wrote = "Aqui ficam.\n" + "\n".join(f"{n}. **Peça l{n}** – reescrita {n}." for n in range(1, 9))
        service, llm = self._flow(_FlowThinker(cards=self.ALL), wrote)   # sem draft: o rascunho está em baixo
        response, _streamed = self._ask(service)
        self.assertIn("CARTÕES CONFIRMADOS:", llm.prompts[0])   # a AMÁLIA escreve com o prompt final, sobre os cartões
        self.assertIn("1. **Peça l1** – reescrita 1.", response.reply)
        self.assertEqual({card.card_summary for card in response.artifact_results}, {None})
        stored = service.session_store.get(response.conversation_id).paged_results_by_request_id[response.results_request_id]
        self.assertNotIn("card_summaries", stored["retrieval_request"])

    def test_one_card_stays_as_it_was(self) -> None:
        service, llm = self._flow(_FlowThinker(cards=["doc_1"], name="B"), "A Peça l1 é uma pintura.", **self.FLAGS)
        response, _streamed = self._ask(service, "Mostra-me a peça da rua Gregório Lopes.")
        self.assertEqual(len(response.artifact_results), 1)
        self.assertIn("CARTÕES CONFIRMADOS:", llm.prompts[0])   # o prompt de sempre: o texto já é sobre a peça
        self.assertIsNone(response.artifact_results[0].card_summary)
        self.assertEqual(response.reply, "A Peça l1 é uma pintura.")

    def _page(self, service, response, page: int = 2):
        return asyncio.run(service.get_results_page(ChatResultsPageRequest(
            museum_slug="mnaa", museum_id="mnaa", conversation_id=response.conversation_id, results_page=page,
            results_request_id=response.results_request_id)))

    def test_see_more_results_carries_the_sentences_too(self) -> None:
        pre = _FlowThinker(cards=self.ALL, only="B")
        service, _llm = self._flow(pre, "x", **self.FLAGS)
        response, _streamed = self._ask(service, self.OTHERS)
        before = len(pre.prompts)
        page = self._page(service, response)
        self.assertEqual(len(page.artifact_results), 8)
        self.assertEqual([card.card_summary for card in page.artifact_results],
                         [f"frase de {card.title}." for card in page.artifact_results])
        asked = pre.prompts[before:]
        self.assertEqual(len(asked), 8)   # uma frase por cartão; a abertura não se pede outra vez
        self.assertTrue(all("FICHA:\n" in prompt and f"«{self.OTHERS}»" in prompt for prompt in asked))
        # a terceira página também (o pedido vem guardado com a pesquisa)
        self.assertTrue(all(card.card_summary for card in self._page(service, response, 3).artifact_results))

    def test_see_more_results_of_a_search_paged_from_the_stored_results(self) -> None:
        # a pesquisa pelo aspeto (multimodal_text) não volta ao OpenSearch: pagina os resultados guardados
        pre = _FlowThinker(cards=self.ALL, only="B")
        service, _llm = self._flow(pre, "x", **self.FLAGS)
        text_search = service._retrieve_context

        async def by_appearance(**kwargs):
            context, count, docs, request = await text_search(**kwargs)
            return context, count, docs, {**request, "kind": "multimodal_text"}

        service._retrieve_context = by_appearance
        response, _streamed = self._ask(service, self.OTHERS)
        self.assertTrue(all(card.card_summary for card in response.artifact_results))
        searches = len(service.opensearch_gateway.search_calls)
        page = self._page(service, response)
        self.assertEqual(len(service.opensearch_gateway.search_calls), searches)
        self.assertTrue(page.artifact_results)
        self.assertEqual([card.card_summary for card in page.artifact_results],
                         [f"frase de {card.title}." for card in page.artifact_results])

    def test_see_more_results_falls_back_to_the_record_when_the_model_is_down(self) -> None:
        pre = _FlowThinker(cards=self.ALL, only="B")
        service, _llm = self._flow(pre, "x", **self.FLAGS)
        response, _streamed = self._ask(service, self.OTHERS)

        async def down(**_kwargs):
            raise RuntimeError("modelo em baixo")

        pre.generate = down
        page = self._page(service, response)
        self.assertEqual(len(page.artifact_results), 8)
        self.assertEqual({card.card_summary for card in page.artifact_results}, {None})   # estas fichas de teste não têm descrição

    def test_see_more_results_stays_a_grid_when_the_first_page_was_one(self) -> None:
        pre = _FlowThinker(cards=self.ALL, only="B")
        wrote = "Aqui ficam.\n" + "\n".join(f"{n}. **Peça** – x." for n in range(1, 9))
        service, _llm = self._flow(pre, wrote)   # o rascunho falhou na primeira página: os cartões foram sem frase
        response, _streamed = self._ask(service, self.OTHERS)
        before = len(pre.prompts)
        page = self._page(service, response)
        self.assertEqual({card.card_summary for card in page.artifact_results}, {None})
        self.assertEqual(len(pre.prompts), before)


class TestSplitPrompts(_Base):
    """A instrução vai na mensagem de sistema e os dados na do utilizador (docs/pre-processamento-na-amalia.md)."""

    def test_the_draft_prompts_keep_the_record_for_the_user_message(self) -> None:
        from app.prompts.parts import SplitPrompt, split_prompt

        sentence = build_draft_sentence_prompt(user_message="pinturas com barcos", card="FICHA-DE-TESTE")
        opening = build_draft_opening_prompt(user_message="Quem pintou?", cards="FICHAS-DE-TESTE")
        for prompt, data, asked in ((sentence, "FICHA:\nFICHA-DE-TESTE", "pinturas com barcos"),
                                    (opening, "FICHAS:\nFICHAS-DE-TESTE", "Quem pintou?")):
            self.assertIsInstance(prompt, SplitPrompt)
            # as regras, fixas, na mensagem de sistema; a ficha e o pedido do visitante na do utilizador
            self.assertIn(data, prompt.user)
            self.assertIn(f"«{asked}»", prompt.user)
            self.assertNotIn(asked, prompt.system)
            self.assertTrue(prompt.system.startswith("És a Amália, a guia virtual de um museu."))
            # como texto é a instrução seguida dos dados: é o que os registos e os modelos falsos dos testes leem
            self.assertEqual(str(prompt), f"{prompt.system}\n\n{prompt.user}")
        self.assertEqual(split_prompt(sentence, None), (sentence.user, sentence.system))
        self.assertEqual(split_prompt("texto simples", "sistema"), ("texto simples", "sistema"))
        self.assertEqual(split_prompt(sentence, "antes"), (sentence.user, "antes\n\n" + sentence.system))

    def test_the_model_service_sends_the_instruction_as_the_system_message(self) -> None:
        from app.prompts.parts import SplitPrompt
        from app.services.llm_service import LLMService

        service = LLMService(self._settings(LLM_BASE_URL="http://127.0.0.1:9/v1/chat/completions", LLM_MODEL="m", LLM_API_KEY="k"))
        sent: dict = {}

        async def complete(_client, payload):
            sent.update(payload)
            message = type("M", (), {"content": '{"ok": true}'})()
            choice = type("C", (), {"message": message, "finish_reason": "stop"})()
            return type("R", (), {"choices": [choice], "usage": None, "model": "m"})()

        service._complete = complete
        asyncio.run(service.generate(message=SplitPrompt(system="INSTRUÇÃO", user="DADOS"), response_format=ResponseFormatObject(type="json_object")))
        self.assertEqual([(m["role"], m["content"]) for m in sent["messages"]], [("system", "INSTRUÇÃO"), ("user", "DADOS")])
