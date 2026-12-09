"""As ligações entre os valores de um pedido (app/services/request_logic.py, docs/e-ou-so-sem.md): que valores o
pedido nomeia, em que campo, e como se ligam. Só o texto; as peças de cada valor estão em
tests/test_function_filters.py (TestLogic).

    python -m unittest tests.test_request_logic
"""
from __future__ import annotations

import unittest

from app.services import request_logic as rl

VOCABULARY = {
    "enr_tipo": ["brincos", "colar", "cruz", "prato", "cálice", "leque", "tapete", "pintura", "escultura", "objeto",
                 "copo", "vidro", "cómoda", "mesa", "retrato"],
    "enr_materiais": ["ouro", "prata", "prata dourada", "madeira", "marfim", "mármore", "alabastro", "porcelana",
                      "faiança", "vidro", "pedra", "gemas", "castanho", "tela"],
    "enr_tecnicas": ["pintura a óleo", "pintura a têmpera", "filigrana"],
}
CATEGORIES = ["Pintura", "Escultura", "Ourivesaria", "Mobiliário", "Cerâmica", "Vidros"]
PATTERNS = rl.vocabulary_patterns(VOCABULARY, CATEGORIES)


def read(message: str, extra=()) -> str:
    logic = rl.parse(rl.fold(message), PATTERNS, list(extra))
    return ("ATIVO " if logic.active else "") + logic.describe()


class TestOr(unittest.TestCase):
    def test_or_joins_values_of_every_field(self) -> None:
        self.assertEqual(read("Mostra-me brincos de ouro ou prata"), "ATIVO tipo: brincos · material: ouro ou prata")
        self.assertEqual(read("Mostra-me brincos de ouro ou de prata"), "ATIVO tipo: brincos · material: ouro ou prata")
        self.assertEqual(read("pinturas portuguesas ou espanholas"), "ATIVO tipo: pintura · origem: Portugal ou Espanha")
        self.assertEqual(read("pinturas do século XVI ou XVII"), "ATIVO tipo: pintura · epoca: 1501:1600 ou 1601:1700")
        self.assertEqual(read("pinturas a óleo ou têmpera"), "ATIVO tecnica: pintura a oleo ou pintura a tempera")
        self.assertEqual(read("pratos de faiança ou porcelana"), "ATIVO tipo: prato · material: faianca ou porcelana")
        self.assertEqual(read("Mostra-me pinturas ou esculturas do século XVII"),
                         "ATIVO tipo: pintura ou escultura · epoca: 1601:1700")

    def test_lists_with_commas(self) -> None:
        self.assertEqual(read("pratos portugueses, espanhóis ou italianos"),
                         "ATIVO tipo: prato · origem: Portugal ou Espanha ou Itália")

    def test_values_far_apart_are_not_joined(self) -> None:
        # «de ouro» e «prata» com outras palavras pelo meio: dois grupos do mesmo campo, cada um sozinho
        logic = rl.parse(rl.fold("brincos de ouro que pareçam flores de prata"), PATTERNS)
        self.assertEqual([g.values for g in logic.groups if g.field == "material"], [["ouro"], ["prata"]])
        self.assertFalse(logic.active)


class TestAnd(unittest.TestCase):
    def test_and_in_materials_wants_both(self) -> None:
        logic = rl.parse(rl.fold("brincos de ouro e prata"), PATTERNS)
        self.assertEqual([(g.field, g.values, g.op) for g in logic.groups],
                         [("tipo", ["brincos"], "or"), ("material", ["ouro", "prata"], "and")])

    def test_and_in_other_fields_is_one_or_the_other(self) -> None:
        # «brincos e colares», «portuguesas e espanholas», «séculos XVI e XVII»: as peças de um e as do outro
        self.assertEqual(read("Mostra-me brincos e colares de ouro"), "ATIVO tipo: brincos ou colar · material: ouro")
        self.assertEqual(read("pinturas dos séculos XVI e XVII"), "ATIVO tipo: pintura · epoca: 1501:1600 ou 1601:1700")
        self.assertEqual(read("Mostra-me cómodas e mesas"), "ATIVO tipo: comoda ou mesa")


class TestWithout(unittest.TestCase):
    def test_the_words_that_leave_out(self) -> None:
        self.assertEqual(read("esculturas que não sejam de madeira"), "ATIVO tipo: escultura · material: sem madeira")
        self.assertEqual(read("peças sem ouro"), "ATIVO material: sem ouro")
        self.assertEqual(read("Há esculturas que não sejam portuguesas?"), "ATIVO tipo: escultura · origem: sem Portugal")
        self.assertEqual(read("cálices de prata, exceto os de prata dourada"),
                         "ATIVO tipo: calice · material: prata · material: sem prata dourada")
        self.assertEqual(read("pinturas que não sejam do século XVI"), "ATIVO tipo: pintura · epoca: sem 1501:1600")
        self.assertEqual(read("nem de ouro nem de prata"), "ATIVO material: sem ouro ou prata")

    def test_a_question_with_no_is_not_leaving_out(self) -> None:
        self.assertEqual(read("Não tens brincos de ouro?"), "tipo: brincos · material: ouro")
        self.assertEqual(read("Não há pinturas do século XVI?"), "tipo: pintura · epoca: 1501:1600")

    def test_stones_in_jewels_are_gems(self) -> None:
        self.assertEqual(read("brincos de prata sem pedras"), "ATIVO tipo: brincos · material: prata · material: sem gemas")
        self.assertEqual(read("esculturas de pedra"), "tipo: escultura · material: pedra")


class TestOnly(unittest.TestCase):
    def test_only_marks_what_comes_after(self) -> None:
        self.assertEqual(read("Encontra cruzes apenas de prata"), "ATIVO tipo: cruz · material: só prata")
        self.assertEqual(read("Mostra-me só peças portuguesas"), "ATIVO origem: só Portugal")
        self.assertEqual(read("leques do século XVIII ou XIX, só de marfim"),
                         "ATIVO tipo: leque · epoca: 1701:1800 ou 1801:1900 · material: só marfim")

    def test_only_at_the_end_marks_what_comes_before(self) -> None:
        self.assertEqual(read("e em ouro, apenas"), "ATIVO material: só ouro")

    def test_the_words(self) -> None:
        for message in ("somente de prata", "unicamente de prata", "exclusivamente de prata", "só de prata"):
            with self.subTest(message=message):
                self.assertTrue(rl.parse(rl.fold(message), PATTERNS).only)
        for message in ("Há sobretudo pinturas de prata?", "Mostra-me a Sosa", "um santo sozinho"):
            with self.subTest(message=message):
                self.assertFalse(rl.parse(rl.fold(message), PATTERNS).only)


class TestValues(unittest.TestCase):
    def test_nothing_to_join_is_not_active(self) -> None:
        for message in ("Há pratos de porcelana?", "Mostra-me azulejos portugueses do século XVII", "peças indo-portuguesas",
                        "esculturas do século XV ao XVII", "Tens copos de vidro?"):
            with self.subTest(message=message):
                self.assertFalse(rl.parse(rl.fold(message), PATTERNS).active)

    def test_the_longest_value_wins(self) -> None:
        self.assertEqual(read("cálices de prata dourada"), "tipo: calice · material: prata dourada")
        self.assertEqual(read("mobiliário indo-português ou chinês"), "ATIVO tipo: mobiliario · origem: Índia ou China")

    def test_a_type_that_is_also_a_material_is_the_material(self) -> None:
        self.assertEqual(read("copos de vidro"), "tipo: copo · material: vidro")

    def test_words_that_are_not_values(self) -> None:
        # «castanho» é uma cor e «objeto» não é um tipo para quem pergunta
        self.assertEqual(read("um leque castanho de marfim"), "tipo: leque · material: marfim")
        self.assertEqual(read("objetos de madeira ou de marfim"), "ATIVO material: madeira ou marfim")

    def test_centuries_ranges_and_eras(self) -> None:
        self.assertEqual(read("do século XV ao XVII"), "epoca: 1401:1700")
        self.assertEqual(read("pinturas do século 16 ou 17"), "ATIVO tipo: pintura · epoca: 1501:1600 ou 1601:1700")
        self.assertEqual(read("estátuas do século V a.C. ou IV a.C."), "ATIVO epoca: -500:-401 ou -400:-301")
        self.assertEqual(read("peças antes de Cristo"), "epoca: -10000:-1")

    def test_forms(self) -> None:
        self.assertEqual(rl.forms("cálice"), ["calice", "calices"])
        self.assertEqual(rl.forms("pintura a óleo"), ["pintura a oleo", "pinturas a oleo", "pinturas as oleos"])
        self.assertEqual(rl.forms("brincos"), ["brincos", "brinco"])
        self.assertIn("colares", rl.forms("colar"))
        self.assertIn("castiçais", [rl.fold(f) for f in rl.forms("castiçal")] + ["castiçais"])

    def test_authors_from_the_service(self) -> None:
        text = rl.fold("obras de Cranach e de Holbein")
        extra = [rl.Mention("autor", "cranach", text.index("cranach"), text.index("cranach") + 7),
                 rl.Mention("autor", "holbein", text.index("holbein"), text.index("holbein") + 7)]
        self.assertEqual(read("obras de Cranach e de Holbein", extra), "ATIVO autor: cranach ou holbein")
        text = rl.fold("pinturas que não sejam de Bosch")
        extra = [rl.Mention("autor", "bosch", text.index("bosch"), text.index("bosch") + 5)]
        self.assertEqual(read("pinturas que não sejam de Bosch", extra), "ATIVO tipo: pintura · autor: sem bosch")



class TestFollowUp(unittest.TestCase):
    """O que a mensagem de um seguimento liga vale por cima do pedido completado pelo modelo."""

    def _overlay(self, request: str, message: str) -> str:
        logic = rl.overlay(rl.parse(rl.fold(request), PATTERNS), rl.parse(rl.fold(message), PATTERNS))
        return ("ATIVO " if logic.active else "") + logic.describe()

    def test_the_word_the_model_dropped(self) -> None:
        # «e apenas de prata» → o modelo devolveu «Encontra cruzes de prata» (2026-12-09)
        self.assertEqual(self._overlay("Encontra cruzes de prata", "e apenas de prata"), "ATIVO tipo: cruz · material: só prata")
        self.assertEqual(self._overlay("Mostra-me pinturas do século XVII", "mas sem as portuguesas"),
                         "ATIVO tipo: pintura · epoca: 1601:1700 · origem: sem Portugal")
        self.assertEqual(self._overlay("Mostra-me brincos de prata", "e de ouro ou prata?"), "ATIVO tipo: brincos · material: ouro ou prata")

    def test_a_message_without_connectives_changes_nothing(self) -> None:
        self.assertEqual(self._overlay("Mostra-me cruzes apenas de prata", "e de prata"), "ATIVO tipo: cruz · material: só prata")
        self.assertEqual(self._overlay("Mostra-me brincos de ouro", "e colares?"), "tipo: brincos · material: ouro")


if __name__ == "__main__":
    unittest.main()
