"""Os cartões compactos e o prompt final (quick win PR-01).

    python -m unittest tests.test_compact_answer_context
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings  # noqa: E402
from app.prompts.parts import SplitPrompt  # noqa: E402
from app.prompts.chat_prompts import build_final_answer_prompt_v2  # noqa: E402
from app.schemas.chat import ArtifactResult, ChatMessageRequest  # noqa: E402
from app.services.chat_service import ChatService  # noqa: E402
from app.services.chat_session_store import ChatSessionState  # noqa: E402


def _service() -> ChatService:
    service = object.__new__(ChatService)
    service.settings = Settings(_env_file=None, QUERY_LOG_ENABLED=False, BACKEND_LOG_ENABLED=False)
    return service


def _results() -> list[ArtifactResult]:
    long_description = "Vestido de noiva em seda branca com bordados. " * 12
    return [
        ArtifactResult(
            artifact_id="art-1", inventory_number="MNT 1234", title="Vestido de noiva",
            category="Traje", super_category="Traje e adereços", creators=["Autor Desconhecido"],
            date_or_period="1890", support_or_material="Seda", technique="Bordado",
            description=long_description, in_tour=True, museum="Museu Nacional do Traje",
        ),
        ArtifactResult(artifact_id="art-2", title="Capa", start_year=1700, end_year=1750, in_tour=False),
    ]


class TestCompactCards(unittest.TestCase):
    def test_compact_context_shape(self) -> None:
        service = _service()
        context = service._build_visible_results_retrieval_context(
            artifact_results=_results(), image_matches=[], page=1, page_size=8, total=2,
            prefer_artifact_results=True, include_image_matches_section=False,
        )
        self.assertIn("visible_results_count: 2", context)
        self.assertIn("[doc_1] Título: Vestido de noiva | Inventário: MNT 1234", context)
        self.assertIn("Categoria: Traje (Traje e adereços) | Data: 1890 | Materiais: Seda | Técnica: Bordado | Autor: Autor Desconhecido", context)
        self.assertIn("Na visita virtual: sim", context)
        self.assertIn("[doc_2] Título: Capa | Inventário: não indicado", context)
        self.assertIn("Data: 1700–1750", context)
        self.assertIn("Na visita virtual: não", context)
        self.assertNotIn("art-1", context)
        self.assertNotIn("artifact_id", context)
        self.assertNotIn("{", context)
        description_line = next(line for line in context.splitlines() if "Descrição:" in line)
        self.assertLessEqual(len(description_line), len("    Descrição: ") + 282)
        self.assertTrue(description_line.endswith("…"))

    def test_the_sanitizer_drops_the_prompt_lines_the_model_copies(self) -> None:
        service = _service()
        raw = ("Encontrámos 8 resultados para a pesquisa do visitante.\n\nAqui estão os resultados:\n\n"
               "1. Paisagem – um desenho a lápis.\nEncontrámos estas peças no museu.")
        self.assertEqual(service._sanitize_assistant_reply(raw, docs=[], language="pt"),
                         "1. Paisagem – um desenho a lápis.\nEncontrámos estas peças no museu.")
        self.assertEqual(service._sanitize_assistant_reply("We found 1 result for the search: boats\nIt is a painting.", docs=[], language="en"),
                         "It is a painting.")

    def test_sanitizer_alignment_with_compact_cards(self) -> None:
        service = _service()
        docs = service._artifact_results_as_prompt_docs(_results())
        reply = service._sanitize_assistant_reply("Veja doc_2 e [doc_1].", docs=docs, language="pt")
        self.assertNotIn("doc_", reply)
        self.assertIn("Capa", reply)
        self.assertIn("Vestido de noiva", reply)


class TestFinalPromptV2(unittest.TestCase):
    def test_pt_prompt_contains_guards_and_cards(self) -> None:
        prompt = build_final_answer_prompt_v2(
            museum_name="Museu Nacional do Traje", intent="search", mode="rag", rolling_summary="",
            filters_state={"category": "traje", "empty": None}, user_message="Encontra vestidos de noiva",
            rewritten_query="vestidos de noiva", retrieval_context="visible_results_count: 2\n[doc_1] Título: X",
            language="pt",
        )
        self.assertIn("És a Amália", prompt)
        self.assertIn("visible_results_count", prompt)
        self.assertIn("Filtros ativos: {\"category\": \"traje\"}", prompt)
        self.assertIn("TIPO DE RESPOSTA: pesquisa", prompt)
        # a forma do guia de RAG da AMÁLIA: as regras, os resultados da pesquisa e, no fim, o pedido
        self.assertTrue(prompt.endswith(
            "TIPO DE RESPOSTA: pesquisa\n\n"
            "Encontrámos 1 resultado para a pesquisa: vestidos de noiva\n\n"
            "Aqui estão os resultados:\n\n"
            "CARTÕES CONFIRMADOS:\nvisible_results_count: 2\n[doc_1] Título: X\n\n"
            "Com base nesta informação responde ao pedido do visitante com os dados relevantes, citando as peças "
            "pelo título: Encontra vestidos de noiva"
        ))
        self.assertNotIsInstance(prompt, SplitPrompt)   # tudo na mensagem do utilizador
        self.assertNotIn("museum_slug", prompt)
        self.assertNotIn("rolling_summary:", prompt)

    def test_the_guide_layout_in_the_other_kinds_of_answer(self) -> None:
        def prompt(**kwargs):
            base = dict(museum_name="MNAA", intent="search", mode="rag", rolling_summary="", filters_state={},
                        user_message="Quem a pintou?", rewritten_query="Quem a pintou?", language="pt",
                        retrieval_context="[doc_1] Título: Fé | Inventário: 60 Esc\n[doc_2] Título: Caridade | Inventário: 61 Esc")
            return build_final_answer_prompt_v2(**{**base, **kwargs})

        self.assertIn("Encontrámos 2 resultados para a pesquisa: Quem a pintou?\n\nAqui estão os resultados:", prompt())
        # a lista decidida fica com as regras, antes dos resultados
        listed = prompt()
        self.assertLess(listed.index("LISTA A ESCREVER"), listed.index("Encontrámos 2 resultados"))
        selected = prompt(intent="selected_artifact_question", retrieval_context="[doc_1] Título: Fé | Inventário: 60 Esc")
        self.assertIn("O visitante tem esta peça selecionada. Aqui está a ficha dela:\n\nCARTÕES CONFIRMADOS:", selected)
        self.assertNotIn("Encontrámos", selected)
        # contexto sem cartões (a nota dos Tesouros Nacionais, a apresentação do museu)
        note = prompt(retrieval_context="O museu tem 12 Tesouros Nacionais.")
        self.assertIn("Encontrámos esta informação para a pesquisa: Quem a pintou?", note)
        talk = prompt(mode="llm_only", retrieval_context="")
        self.assertTrue(talk.endswith(
            "Não há resultados de pesquisa para este pedido.\n\nCARTÕES CONFIRMADOS:\n(nenhum)\n\n"
            "Responde ao pedido do visitante: Quem a pintou?"))
        chosen = prompt(select_cards=True)
        self.assertLess(chosen.index("citando as peças pelo título: Quem a pintou?"), chosen.index("[[cartões:"))
        english = prompt(language="en", user_message="Who painted it?", rewritten_query="Who painted it?")
        self.assertIn("We found 2 results for the search: Who painted it?\n\nHere are the results:\n\nCONFIRMED CARDS:", english)
        self.assertTrue(english.endswith("naming the objects by their title: Who painted it?"))

    def test_no_cards_and_selected_and_conversation_kinds(self) -> None:
        empty = build_final_answer_prompt_v2(
            museum_name=None, intent="fallback", mode="llm_only", rolling_summary="antes falámos de capas",
            filters_state={}, user_message="explica melhor", rewritten_query="explica melhor",
            retrieval_context="", use_history_for_answer=True, language="pt",
        )
        self.assertIn("TIPO DE RESPOSTA: conversa", empty)
        self.assertIn("CARTÕES CONFIRMADOS:\n(nenhum)", empty)
        self.assertIn("Conversa anterior", empty)
        selected = build_final_answer_prompt_v2(
            museum_name="MNSR", intent="selected_artifact_question", mode="rag", rolling_summary="",
            filters_state={}, user_message="quem fez esta peça?", rewritten_query="quem fez esta peça?",
            retrieval_context="[doc_1] Título: Mesa", language="en",
        )
        self.assertIn("ANSWER TYPE: selected object", selected)
        self.assertIn("You are Amália", selected)

    def test_the_service_writes_the_final_prompt(self) -> None:
        payload = ChatMessageRequest(museum_slug="mnt", museum_id="mnt", museum_name="MNT",
                                     language="pt", message="vestidos")
        state = ChatSessionState(conversation_id="c", museum_slug="mnt", language="pt")
        decision = {"mode": "rag", "intent": "search", "rewritten_query": "vestidos"}
        on = _service()._build_final_prompt(
            payload=payload, state=state, router_decision=decision, retrieval_context="[doc_1] Título: V",
            effective_filters={}, effective_sort={}, use_history_for_answer=False, museum_name="MNT")
        self.assertIn("És a Amália", on)


class TestMediaPromptAndRetries(unittest.TestCase):
    def test_v2_image_and_model_notes(self) -> None:
        image = build_final_answer_prompt_v2(
            museum_name="MNT", intent="image_search", mode="rag", rolling_summary="", filters_state={},
            user_message="Encontra semelhantes mas pretos", rewritten_query="Encontra semelhantes mas pretos",
            retrieval_context="[doc_1] Título: Visite", language="pt", input_modality="image")
        self.assertIn("TIPO DE RESPOSTA: pesquisa por imagem", image)
        self.assertIn("Semelhança não prova identidade", image)
        model = build_final_answer_prompt_v2(
            museum_name="MNT", intent="model_search", mode="rag", rolling_summary="", filters_state={},
            user_message="x", rewritten_query="x", retrieval_context="", language="en", input_modality="model")
        self.assertIn("ANSWER TYPE: 3D model search", model)
        self.assertIn("views of the uploaded 3D model", model)
        text = build_final_answer_prompt_v2(
            museum_name="MNT", intent="search", mode="rag", rolling_summary="", filters_state={},
            user_message="x", rewritten_query="x", retrieval_context="", language="pt")
        self.assertNotIn("pesquisa visual", text)

    def test_media_prompt_helper(self) -> None:
        kwargs = dict(modality="image", museum_name="MNT", filters_state={},
                      user_message="Que peça é esta?", retrieval_context="[doc_1] x", language="pt")
        self.assertIn("pesquisa por imagem", _service()._media_final_prompt(**kwargs))

    def test_compact_context_drops_duplicate_image_json(self) -> None:
        from app.schemas.chat import ImageMatchResult
        matches = [ImageMatchResult(original_image_name="a.jpg", artifact_id="art-1", score=0.9, title="Visite", inventory="7619",
                                    artifact={"title": "Visite", "inventory_number": "7619", "category": "Traje"})]
        compact = _service()._build_visible_results_retrieval_context(
            artifact_results=[], image_matches=matches, page=1, page_size=8, total=1,
            match_section_label="visible_image_retrieval_matches")
        self.assertNotIn("visible_image_retrieval_matches:", compact)
        self.assertIn("[doc_1] Título: Visite", compact)

    def test_output_length_error_is_not_context_overflow(self) -> None:
        service = _service()
        length_msg = ("LLM request failed: Could not parse response content as the length limit was reached - "
                      "CompletionUsage(completion_tokens=450, prompt_tokens=3758, total_tokens=4208)")
        self.assertFalse(service._is_llm_token_limit_error(Exception(length_msg)))
        overflow = ("This model's maximum context length is 16384 tokens. However, you requested 17000 tokens "
                    "(16550 in the messages, 450 in the completion).")
        self.assertTrue(service._is_llm_token_limit_error(Exception(overflow)))


if __name__ == "__main__":
    unittest.main()
