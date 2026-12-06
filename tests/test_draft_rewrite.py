"""O pré-processamento escreve o rascunho da resposta (docs/rascunho-e-reescrita.md,
docs/frases-nos-cartoes.md).

    python -m unittest tests.test_draft_rewrite
"""
from __future__ import annotations

import asyncio
import json
import re

from app.prompts.chat_prompts import build_draft_opening_prompt, build_draft_sentence_prompt
from app.schemas.chat import ResponseFormatObject
from app.services.draft_rewrite import AnswerDraft
from app.services.llm_service import LLMResponse
from tests.test_answer_list_plan import CARDS
from tests.test_author_before_answer import _Flow, _Pre
from tests.test_tour_location import _Base

class _Thinker:
    """O modelo de pré-processamento: uma frase por ficha e a abertura; guarda os pedidos."""

    def __init__(self, *, fail: set[str] = frozenset(), opening: str = "Encontrei estas esculturas.") -> None:
        self.fail, self.opening, self.prompts = set(fail), opening, []

    async def generate(self, *, message, response_format=ResponseFormatObject(type="json_object"), **_kwargs):
        self.prompts.append(message)
        if "FICHAS:\n" in message:
            reply: object = {"abertura": self.opening}
        else:
            title = re.search(r"\[doc_1\] Título: (.*?) \|", message)[1]
            if title in self.fail:
                raise RuntimeError("modelo em baixo")
            reply = {"frase": f"frase da peça {title}"}
        return LLMResponse(text=json.dumps(reply), model="pre", response_format=response_format, parsed_json=reply, finish_reason="stop")


class TestDraft(_Base):
    def _draft(self, thinker: _Thinker, cards=CARDS, **kwargs) -> AnswerDraft:
        service = self._service(self._settings(CHAT_COMPACT_ANSWER_CONTEXT=True))
        service.preprocess_llm_service = thinker
        return asyncio.run(service._draft_answer(user_message="esculturas de barro", cards=cards, language="pt", **kwargs))

    def test_the_authors_opening_is_not_asked_for(self) -> None:
        thinker = _Thinker()
        draft = self._draft(thinker, fixed_opening="O museu tem 3 peças de X. São estas:")
        self.assertEqual((draft.opening, draft.fixed_opening, len(thinker.prompts)), ("O museu tem 3 peças de X. São estas:", True, 3))

    def test_the_instructions_carry_no_example_object(self) -> None:
        # com «a segurar um livro» de exemplo, 31 de 260 linhas inventavam um livro que a ficha não tinha
        for prompt in (build_draft_sentence_prompt(user_message="retratos", card="FICHA-DE-TESTE"),
                       build_draft_opening_prompt(user_message="retratos", cards="FICHA-DE-TESTE")):
            self.assertNotIn("livro", prompt)
        self.assertIn("nunca com o gerúndio", build_draft_sentence_prompt(user_message="retratos", card="x"))


class _FlowThinker(_Pre):
    """Como _Pre, e também escreve as frases e a abertura do rascunho."""

    async def generate(self, *, message, response_format=ResponseFormatObject(type="json_object"), **kwargs):
        if "FICHAS:\n" in message or "FICHA:\n" in message:
            self.prompts.append(message)
            if "FICHAS:\n" in message:
                reply: object = {"abertura": "Encontrei estas obras do pintor."}
            else:
                reply = {"frase": "frase de " + re.search(r"\[doc_1\] Título: (.*?) \|", message)[1]}
            return LLMResponse(text=json.dumps(reply), model="pre", response_format=response_format, parsed_json=reply, finish_reason="stop")
        return await super().generate(message=message, response_format=response_format, **kwargs)


class TestInTheSearch(_Flow):
    ALL = [f"doc_{n}" for n in range(1, 9)]
    FLAGS = dict(draft=True)   # com o rascunho a funcionar, como em produção

    def test_when_the_draft_fails_the_answer_is_written_from_the_cards(self) -> None:
        service, llm = self._flow(_FlowThinker(cards=self.ALL), "Encontrei:\n1. Peça l1 – a.")   # sem draft: o rascunho está em baixo
        self._ask(service)
        self.assertIn("CARTÕES CONFIRMADOS:", llm.prompts[0])

    def test_one_card_keeps_the_usual_prompt(self) -> None:
        service, llm = self._flow(_FlowThinker(cards=["doc_1"]), "A Peça l1 é uma pintura.", **self.FLAGS)
        response, _streamed = self._ask(service)
        self.assertEqual(len(response.artifact_results), 8)   # a página do autor enche-se: há lista
        service, llm = self._flow(_FlowThinker(cards=["doc_1"], name="B"), "A Peça l1 é uma pintura.", **self.FLAGS)
        response, _streamed = self._ask(service, "Mostra-me a peça da rua Gregório Lopes.")
        self.assertEqual(len(response.artifact_results), 1)
        self.assertIn("CARTÕES CONFIRMADOS:", llm.prompts[0])
