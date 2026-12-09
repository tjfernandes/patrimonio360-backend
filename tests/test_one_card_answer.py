"""A resposta a uma pesquisa que dá uma só peça, a proveniência e os limites dos séculos."""
import unittest

from app.prompts.chat_prompts import build_final_answer_prompt_v2
from app.services.chat_service import ChatService

ONE = "[doc_1] Título: Tentações de Santo Antão | Inventário: 1498 Pint\n    Proveniência: Palácio das Necessidades"
TWO = ONE + "\n[doc_2] Título: São Jerónimo | Inventário: 828 Pint"


def prompt(context: str = ONE, **kwargs) -> str:
    base = dict(museum_name="MNAA", intent="search", mode="rag", rolling_summary="", filters_state={},
                user_message="Tens alguma coisa de Bosch?", rewritten_query="Bosch", retrieval_context=context)
    base.update(kwargs)
    return build_final_answer_prompt_v2(**base)


class TestOneCard(unittest.TestCase):
    def test_one_card_asks_for_a_paragraph(self) -> None:
        for language, rule, search, numbered in (
            ("pt", "Há uma só peça: responde ao que o visitante perguntou num parágrafo curto", "Numa pesquisa:", "lista numerada"),
            ("en", "There is a single object: answer what the visitor asked in one short paragraph", "For a search:", "numbered list"),
        ):
            with self.subTest(language=language):
                text = prompt(language=language)
                self.assertIn(rule, text)
                self.assertNotIn(search, text)
                self.assertNotIn(numbered, text)

    def test_the_other_answers_keep_their_rules(self) -> None:
        for name, kwargs in (
            ("vários cartões", dict(context=TWO)),
            ("peça selecionada", dict(intent="selected_artifact_question")),
            ("pesquisa por imagem", dict(input_modality="image", all_cards=False)),
            ("o modelo escolhe os cartões", dict(select_cards=True)),
        ):
            with self.subTest(name):
                text = prompt(**kwargs)
                self.assertNotIn("Há uma só peça", text)
                self.assertIn("Numa pesquisa:", text)
                self.assertIn("lista numerada", text)

    def test_one_piece_found_by_its_look(self) -> None:
        # «pratas barrocas nesta visita»: uma só peça escolhida pelo aspeto saía em lista e com negrito
        text = prompt(visual_answer_rule=True)
        self.assertIn("Há uma só peça", text)
        self.assertNotIn("lista numerada", text)
        self.assertIn("Diz que encontraste esta peça, pelo título", text)
        self.assertNotIn("destaca até três", text)
        several = prompt(visual_answer_rule=True, context=TWO)
        self.assertNotIn("Há uma só peça", several)
        self.assertIn("Diz que encontraste estas peças", several)

    def test_provenance_and_missing_data(self) -> None:
        for kwargs in (dict(), dict(context=TWO), dict(intent="selected_artifact_question")):
            pt, en = prompt(**kwargs), prompt(language="en", **kwargs)
            self.assertIn("«Proveniência» é de onde a peça veio para o museu. A peça está neste museu", pt)
            self.assertIn("diz que não tens essa informação; do que falta e ninguém perguntou, não fales", pt)
            self.assertNotIn("a ficha não indica", pt)
            self.assertIn("is where the object came from before it entered the museum", en)
            self.assertNotIn("the record does not state it", en)


class TestCenturyLimits(unittest.TestCase):
    def test_a_century_ends_in_its_hundredth_year(self) -> None:
        service = ChatService.__new__(ChatService)
        for text, limits in (("cerâmica do século XVII", (1601, 1700)), ("vidros do século XIX", (1801, 1900)),
                             ("ourivesaria do século 17", (1601, 1700)), ("furniture from the 18th century", (1701, 1800))):
            with self.subTest(text):
                found = service._extract_century_temporal_query(text)
                self.assertEqual((found.start_year, found.end_year), limits)


if __name__ == "__main__":
    unittest.main()
