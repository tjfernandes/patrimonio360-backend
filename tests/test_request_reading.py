"""Pesquisa do chat, Bloco C: leitura do pedido pelo modelo de pré-processamento.
O modelo é simulado; a medição com o modelo real usa os
casos de tests/request_reading_cases.py (docs/pesquisa-bloco-c.md).
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings  # noqa: E402
from app.prompts.query_planner_prompts import build_request_reading_prompt  # noqa: E402
from app.services.chat_service import ChatService  # noqa: E402
from app.services.chat_session_store import ChatSessionState, ChatTurn  # noqa: E402
from tests.request_reading_cases import CASES  # noqa: E402

CARDS = [
    {"title": "Tentações de Santo Antão", "inventory_number": "1498 Pint", "creators": ["Bosch, Hieronymus"]},
    {"title": "Tentações de Santo Antão", "inventory_number": "1470 Pint", "creators": []},
]


class _LLM:
    def __init__(self, parsed=None, error: Exception | None = None) -> None:
        self.parsed, self.error, self.calls = parsed, error, []

    async def generate(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(parsed_json=self.parsed)


def _service(llm: _LLM | None = None, **flags) -> ChatService:
    service = object.__new__(ChatService)
    service.settings = Settings(_env_file=None, QUERY_LOG_ENABLED=False, BACKEND_LOG_ENABLED=False, **flags)
    service._preprocess_llm_service = llm
    service.llm_service = llm
    return service


def _state(*turns: tuple[str, str], cards=None) -> ChatSessionState:
    state = ChatSessionState(conversation_id="c", museum_slug="mnaa")
    state.history = [ChatTurn(role=role, text=text) for role, text in turns]
    state.last_paged_artifact_results = list(cards or [])
    return state


FOLLOW_UP = _state(("user", "Onde estão as Tentações de Santo Antão?"), ("assistant", "Estão na sala 61."),
                   ("user", "Quem o pintou e quando?"), cards=CARDS)


class TestFlagAndPrompt(unittest.TestCase):
    def test_prompt_has_the_three_fields_the_museum_and_the_conversation(self) -> None:
        prompt = build_request_reading_prompt(museum_name="Museu Nacional de Arte Antiga",
                                              history_lines=["Visitante: Olá", "Guia: mostrou 1 peça: Custódia (740 Our)"], message="Quem a fez?")
        # a instrução na mensagem de sistema; a conversa e a mensagem na do utilizador, com o lembrete no fim
        self.assertIn('{"lingua": "...", "seguimento": false|true, "pedido": "..."}', prompt.system)
        self.assertIn("visita virtual 360° ao Museu Nacional de Arte Antiga", prompt.system)
        self.assertIn("Não respondes ao visitante nem à pergunta dele", prompt.system)
        self.assertEqual(prompt.user, "CONVERSA ANTERIOR:\nVisitante: Olá\nGuia: mostrou 1 peça: Custódia (740 Our)\n\n"
                                      "MENSAGEM DO VISITANTE:\n«Quem a fez?»\n\nDevolve o JSON da leitura desta mensagem (não lhe respondas).")

    def test_prompt_without_conversation(self) -> None:
        self.assertIn("CONVERSA ANTERIOR:\n(nenhuma)", build_request_reading_prompt(museum_name=None, history_lines=[], message="Olá"))

    def test_the_measured_cases_are_kept(self) -> None:
        self.assertEqual(len(CASES), 120)
        self.assertEqual(sum(1 for case in CASES if case[4] is True), 16)   # seguimentos


class TestHistory(unittest.TestCase):
    def test_last_guide_turn_lists_the_cards_with_inventory_and_author(self) -> None:
        lines = _service()._request_reading_history(FOLLOW_UP)
        self.assertEqual(lines, [
            "Visitante: Onde estão as Tentações de Santo Antão?",
            "Guia: mostrou 2 peças: Tentações de Santo Antão (1498 Pint, Bosch, Hieronymus); Tentações de Santo Antão (1470 Pint)",
        ])

    def test_without_cards_the_guide_turn_is_the_start_of_its_text(self) -> None:
        state = _state(("user", "Olá"), ("assistant", "Olá!\n\nSou o guia. " + "x" * 400), ("user", "E agora?"))
        lines = _service()._request_reading_history(state)
        self.assertEqual(lines[0], "Visitante: Olá")
        self.assertTrue(lines[1].startswith("Guia: Olá! Sou o guia. xxx"))
        self.assertLessEqual(len(lines[1]), 206)

    def test_current_message_is_not_part_of_the_history(self) -> None:
        self.assertEqual(_service()._request_reading_history(_state(("user", "Olá"))), [])


class _TwoAnswers(_LLM):
    """A leitura diz que é seguimento; a segunda pergunta responde `second` (ou nada)."""

    def __init__(self, second, reading_request: str = "Quem o pintou e quando?") -> None:
        super().__init__()
        self.second, self.reading_request = second, reading_request

    async def generate(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("step") == "pedido_completo":
            return SimpleNamespace(parsed_json=self.second)
        return SimpleNamespace(parsed_json={"lingua": "pt", "seguimento": True, "pedido": self.reading_request})


class TestReading(unittest.TestCase):
    def _read(self, llm, state=FOLLOW_UP):
        return asyncio.run(_service(llm)._read_request_with_llm(message="Quem o pintou e quando?", state=state, museum_name="MNAA"))

    def test_a_standalone_message_is_one_question(self) -> None:
        llm = _LLM({"lingua": "PT", "seguimento": False, "pedido": " Quem pintou as Tentações de Santo Antão? "})
        self.assertEqual(self._read(llm), {"language": "pt", "follow_up": False, "request": "Quem pintou as Tentações de Santo Antão?"})
        (call,) = llm.calls
        self.assertEqual(call["response_format"].type, "json_object")
        self.assertIn("MENSAGEM DO VISITANTE:\n«Quem o pintou e quando?»", call["message"])
        self.assertIn("Bosch, Hieronymus", call["message"])

    def test_a_follow_up_is_always_completed_by_the_second_question(self) -> None:
        # o pedido da leitura perdia o resto do pedido («e depois de cristo?» → «Depois de Cristo?»): o que fica é o da
        # segunda pergunta, que parte do último pedido completo e do que o guia mostrou
        llm = _TwoAnswers({"pedido": "A mensagem reescrita é: 'Quem pintou as Tentações de Santo Antão e quando?'"},
                          reading_request="Quem pintou e quando?")
        self.assertEqual(self._read(llm), {"language": "pt", "follow_up": True, "request": "Quem pintou as Tentações de Santo Antão e quando?"})
        self.assertEqual([call.get("step") for call in llm.calls], ["leitura_do_pedido", "pedido_completo"])
        second = llm.calls[1]["message"]
        self.assertIn("PEDIDO ANTERIOR", second.system)
        self.assertEqual(second.user, "PEDIDO ANTERIOR: Onde estão as Tentações de Santo Antão?\n"
                                      "O GUIA: mostrou 2 peças: Tentações de Santo Antão (1498 Pint, Bosch, Hieronymus); "
                                      "Tentações de Santo Antão (1470 Pint)\nMENSAGEM NOVA: «Quem o pintou e quando?»")
        self.assertGreaterEqual(len(second.turns), 8)

    def test_it_starts_from_the_last_complete_request(self) -> None:
        # um seguimento de um seguimento: «e do século XIX?» depois de «e em ouro, apenas» parte de «brincos de ouro»
        state = _state(("user", "Mostra-me brincos de prata"), ("assistant", "Estes."), ("user", "e em ouro, apenas"),
                       ("assistant", "Estes."), ("user", "e do século XIX?"))
        state.last_request = "Mostra-me brincos de ouro"
        llm = _TwoAnswers({"pedido": "Mostra-me brincos de ouro do século XIX"})
        asyncio.run(_service(llm)._read_request_with_llm(message="e do século XIX?", state=state, museum_name="MNAA"))
        self.assertIn("PEDIDO ANTERIOR: Mostra-me brincos de ouro\n", llm.calls[1]["message"].user)
        state.last_request = ""
        llm = _TwoAnswers({"pedido": "x"})
        asyncio.run(_service(llm)._read_request_with_llm(message="e do século XIX?", state=state, museum_name="MNAA"))
        self.assertIn("PEDIDO ANTERIOR: e em ouro, apenas\n", llm.calls[1]["message"].user)

    def test_a_message_the_second_question_leaves_alone_is_standalone(self) -> None:
        # a leitura tomava por seguimento 3 de 4 mensagens completas depois de uma conversa («Há esculturas de marfim?»)
        llm = _TwoAnswers({"pedido": "Quem o pintou e quando?"})
        self.assertEqual(self._read(llm), {"language": "pt", "follow_up": False, "request": "Quem o pintou e quando?"})

    def test_without_an_answer_from_the_second_question_the_reading_stays(self) -> None:
        for second in ({"pedido": ""}, ["x"], None):
            llm = _TwoAnswers(second, reading_request="Quem pintou as Tentações de Santo Antão?")
            self.assertEqual(self._read(llm)["request"], "Quem pintou as Tentações de Santo Antão?")
            self.assertTrue(self._read(llm)["follow_up"])

    def test_without_a_previous_request_there_is_no_second_question(self) -> None:
        llm = _TwoAnswers({"pedido": "x"})
        state = _state(("assistant", "Olá!"), ("user", "Quem o pintou e quando?"))
        asyncio.run(_service(llm)._read_request_with_llm(message="Quem o pintou e quando?", state=state, museum_name="MNAA"))
        self.assertEqual([call.get("step") for call in llm.calls], ["leitura_do_pedido"])

    def test_the_rewritten_request_comes_without_what_the_model_puts_around_it(self) -> None:
        bare = ChatService._bare_rewritten_request
        self.assertEqual(bare("A mensagem completa e reescrita é: 'Mostra-me brincos de prata.'"), "Mostra-me brincos de prata.")
        self.assertEqual(bare('"Quem fez a Custódia de Belém?"'), "Quem fez a Custódia de Belém?")
        self.assertEqual(bare("Quem pintou «O Inferno»?"), "Quem pintou «O Inferno»?")
        self.assertEqual(bare(None), "")

    def test_unknown_language_is_none(self) -> None:
        self.assertIsNone(self._read(_LLM({"lingua": "outra", "seguimento": False, "pedido": "x"}))["language"])

    def test_malformed_answer_or_error_changes_nothing(self) -> None:
        self.assertIsNone(self._read(_LLM({"lingua": "pt", "pedido": "x"})))
        self.assertIsNone(self._read(_LLM({"lingua": "pt", "seguimento": "sim", "pedido": "x"})))
        self.assertIsNone(self._read(_LLM(["x"])))
        self.assertIsNone(self._read(_LLM(error=RuntimeError("sem modelo"))))


class TestApply(unittest.TestCase):
    def setUp(self) -> None:
        self.service = _service()

    def _apply(self, reading, state=FOLLOW_UP, message="Quem o pintou e quando?"):
        policy = self.service._derive_context_policy(message=message, state=state)
        return policy, self.service._apply_request_reading(reading=reading, context_policy=policy, message=message, state=state)

    def test_follow_up_the_regex_missed(self) -> None:
        before, (policy, request) = self._apply({"language": "pt", "follow_up": True, "request": "Quem pintou as Tentações de Santo Antão e quando?"})
        self.assertFalse(before["use_history_for_query"])
        self.assertEqual(request, "Quem pintou as Tentações de Santo Antão e quando?")
        self.assertEqual((policy["is_follow_up"], policy["use_history_for_query"], policy["use_history_for_answer"], policy["reason"]),
                         (True, True, True, "request_reading_follow_up"))

    def test_follow_up_the_regex_also_saw_keeps_its_policy(self) -> None:
        state = _state(("user", "Que peças de ourivesaria tens?"), ("assistant", "Estas."), ("user", "E de prata?"))
        before, (policy, request) = self._apply({"language": "pt", "follow_up": True, "request": "Peças de ourivesaria de prata"}, state, "E de prata?")
        self.assertTrue(before["use_history_for_query"])
        self.assertEqual(policy, before)
        self.assertEqual(request, "Peças de ourivesaria de prata")

    def test_standalone_message_overrides_a_regex_follow_up(self) -> None:
        state = _state(("user", "Que peças de ourivesaria tens?"), ("assistant", "Estas."), ("user", "E agora mostra-me os coches."))
        before, (policy, request) = self._apply({"language": "pt", "follow_up": False, "request": "E agora mostra-me os coches."}, state,
                                                "E agora mostra-me os coches.")
        self.assertTrue(before["use_history_for_query"])
        self.assertEqual((policy["use_history_for_query"], policy["carry_filters"], policy["reason"]), (False, False, "request_reading_standalone"))
        self.assertEqual(request, "")

    def test_no_previous_conversation_is_never_a_follow_up(self) -> None:
        state = _state(("user", "Quem o pintou?"))
        before, (policy, request) = self._apply({"language": "pt", "follow_up": True, "request": "Quem pintou o quadro?"}, state, "Quem o pintou?")
        self.assertEqual((policy, request), (before, ""))

    def test_follow_up_without_a_real_rewrite_changes_nothing(self) -> None:
        before, (policy, request) = self._apply({"language": "pt", "follow_up": True, "request": "quem o pintou e quando"})
        self.assertEqual((policy, request), (before, ""))
        before, (policy, request) = self._apply({"language": "pt", "follow_up": True, "request": ""})
        self.assertEqual((policy, request), (before, ""))


class TestGuardrail(unittest.TestCase):
    def _resolve(self, service, rewritten, original="And who made it?", from_reading=True):
        state = _state(("user", "Mostra-me as Tentações."), ("assistant", "Aqui estão."), ("user", original), cards=CARDS)
        return service._resolve_contextual_retrieval_query(original_query=original, rewritten_query=rewritten, state=state, requested_museum=None,
                                                           museum_slug="mnaa", museum_id="mnaa", museum_name="Museu Nacional de Arte Antiga",
                                                           from_request_reading=from_reading)

    def test_other_rewrites_keep_the_old_rules(self) -> None:
        on = _service()
        self.assertEqual(self._resolve(on, "Who made the Tentações de Santo Antão?", from_reading=False), ("And who made it?", "user_message"))
        self.assertEqual(self._resolve(on, "obras de Bosch", "E desse autor?", from_reading=False)[1], "user_message")

    def test_a_full_sentence_may_bring_short_function_words(self) -> None:
        on = _service()
        self.assertEqual(self._resolve(on, "Quem pintou as Tentações de Santo Antão e por que razão?", "Quem o pintou e por que razão?")[1], "router_rewrite")

    def test_on_the_titles_and_authors_of_the_shown_cards_are_accepted(self) -> None:
        on = _service()
        self.assertEqual(self._resolve(on, "Who made the Tentações de Santo Antão?"), ("Who made the Tentações de Santo Antão?", "router_rewrite"))

    def test_on_invented_words_are_still_rejected(self) -> None:
        on = _service()
        self.assertEqual(self._resolve(on, "Who made the Mona Lisa?")[1], "user_message")

    def test_last_shown_card_texts(self) -> None:
        self.assertEqual(ChatService._last_shown_card_texts(_state(cards=CARDS + ["lixo", {}])),
                         ["Tentações de Santo Antão 1498 Pint Bosch, Hieronymus", "Tentações de Santo Antão 1470 Pint"])


class _FakeClient:
    def __init__(self) -> None:
        self.bodies: list[dict] = []

    def search(self, *, index, body):
        self.bodies.append(body)
        return {"hits": {"total": {"value": 0}, "hits": []}, "aggregations": {}}

    def count(self, *, index, body):
        return {"count": 0}


class TestAnalyticsSubject(unittest.TestCase):
    """«Qual delas é a mais antiga?» chega à estatística como «…obras de Gregório Lopes…»."""

    @staticmethod
    def _subject_match(**flags):
        from app.services.opensearch_client import OpenSearchGateway

        gateway = OpenSearchGateway(Settings(_env_file=None, OPENSEARCH_INDEX_ARTIFACT="arts", **flags))
        gateway._client = _FakeClient()
        asyncio.run(gateway.aggregate_artifacts(museum_slug="mnaa", museum_id="mnaa", subject="gregorio lopes", order="asc", size=8))
        return gateway._client.bodies[0]["query"]["bool"]["must"][0]["multi_match"]

    def test_every_word_is_required_and_the_author_counts(self) -> None:
        match = self._subject_match()
        self.assertEqual((match["type"], match["operator"]), ("cross_fields", "and"))
        self.assertNotIn("minimum_should_match", match)
        self.assertIn("creators.text^3", match["fields"])
        self.assertIn("title^3", match["fields"])


if __name__ == "__main__":
    unittest.main()


class TestFollowUpPrompt(unittest.TestCase):
    def test_rules_in_the_system_examples_as_turns_and_the_data_last(self) -> None:
        from app.prompts.query_planner_prompts import build_follow_up_request_prompt

        prompt = build_follow_up_request_prompt(previous_request="Mostra-me cómodas", shown="mostrou 2 peças: Cómoda; Cómoda",
                                                message="e do século XVIII?")
        self.assertIn("muda só isso; o resto fica igual", prompt.system)
        self.assertIn("copia-a tal como está", prompt.system)
        self.assertEqual(prompt.user, "PEDIDO ANTERIOR: Mostra-me cómodas\nO GUIA: mostrou 2 peças: Cómoda; Cómoda\n"
                                      "MENSAGEM NOVA: «e do século XVIII?»")
        asked, answered = prompt.turns[0]
        self.assertEqual(asked, "PEDIDO ANTERIOR: Mostra-me jarras do século XVIII\nO GUIA: mostrou 2 peças: Jarra; Jarra (par)\n"
                                "MENSAGEM NOVA: «e do século XVII?»")
        self.assertEqual(answered, '{"pedido": "Mostra-me jarras do século XVII"}')
        # duas mensagens que se percebem sozinhas ficam como vieram
        self.assertEqual(sum(1 for asked, answered in prompt.turns if f'"{asked.rsplit("«", 1)[1][:-1]}"' in answered), 2)
        # nenhum exemplo é uma das perguntas de medição
        from tests.follow_up_cases import ALL
        examples = {asked.rsplit("«", 1)[1][:-1] for asked, _ in prompt.turns}
        self.assertFalse(examples & {case[3] for case in ALL})
        self.assertEqual(build_follow_up_request_prompt(previous_request="a", shown="", message="b").user,
                         "PEDIDO ANTERIOR: a\nO GUIA: (nada)\nMENSAGEM NOVA: «b»")


class TestTurnsGoToTheModel(unittest.TestCase):
    def test_the_examples_are_sent_as_earlier_turns(self) -> None:
        from app.prompts.parts import SplitPrompt
        from app.services.llm_service import LLMService

        service = object.__new__(LLMService)
        service.settings = Settings(_env_file=None, QUERY_LOG_ENABLED=False, BACKEND_LOG_ENABLED=False)
        prompt = SplitPrompt(system="regras", user="pergunta", turns=(("p1", "r1"), ("p2", "r2")))
        payload, *_ = service._build_payload(message=prompt.user, response_format=SimpleNamespace(type="json_object"),
                                             system_prompt=prompt.system, model_override=None, turns=prompt.turns)
        self.assertEqual([(m["role"], m["content"]) for m in payload["messages"]], [
            ("system", "regras"), ("user", "p1"), ("assistant", "r1"), ("user", "p2"), ("assistant", "r2"), ("user", "pergunta")])
        # como texto (registos, modelos falsos dos testes) leva os exemplos entre as regras e a pergunta
        self.assertEqual(str(prompt), "regras\n\np1\nr1\n\np2\nr2\n\npergunta")


class TestReplyLanguage(unittest.TestCase):
    """A língua da leitura só substitui a da interface quando a mensagem não tem palavras só da da interface:
    «Encontra cruzes de ouro» foi lido como inglês e a resposta saiu em inglês (2026-12-09)."""

    def test_a_portuguese_message_keeps_portuguese(self) -> None:
        for message in ("Encontra cruzes de ouro", "Mostra-me o Painel do Infante", "e apenas de prata", "Quem pintou isto?"):
            with self.subTest(message=message):
                self.assertTrue(ChatService._written_in(message, "pt", rather_than="en"))

    def test_english_or_unclear_messages_follow_the_reading(self) -> None:
        for message in ("Who painted it?", "And who made it?", "Hello", "Bosch", "Paintings by Bosch", "Quem fez the Last Supper?"):
            with self.subTest(message=message):
                self.assertFalse(ChatService._written_in(message, "pt", rather_than="en"))
        self.assertTrue(ChatService._written_in("Show me the gold crosses", "en", rather_than="pt"))

    def test_no_english_case_is_held_in_portuguese(self) -> None:
        held = [case[1] for case in CASES if case[5] == "en" and ChatService._written_in(case[1], "pt", rather_than="en")]
        self.assertEqual(held, [])
