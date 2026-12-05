"""A gramática dos números de inventário reais («793 Mob MNSR», «MNAz 1 Az»,
«MJ_ES032/1»), reconhecidos como fast-path.

    python -m unittest tests.test_inventory_grammar_v2
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.chat_service import ChatService  # noqa: E402


def _service() -> ChatService:
    service = object.__new__(ChatService)
    service.settings = SimpleNamespace()
    return service


class TestGrammarV2(unittest.TestCase):
    def setUp(self) -> None:
        self.service = _service()

    def first(self, text: str) -> str | None:
        candidates = self.service._extract_inventory_candidates(text)
        return candidates[0] if candidates else None

    def test_mnsr_number_first_real_query(self) -> None:
        # Query real do estudo (linha 180 dos logs) que hoje cai em pesquisa híbrida.
        self.assertEqual(self.first("esta mesa 793 Mob MNSR, está em que lugar do museu?"), "793 mob mnsr")
        self.assertEqual(self.first("793 Mob MNSR"), "793 mob mnsr")
        self.assertEqual(self.first("qual é a peça 255 Cer MNSR?"), "255 cer mnsr")

    def test_mnsr_prefix_first(self) -> None:
        self.assertIn("793 mob mnsr", self.service._extract_inventory_candidates("MNSR 793 Mob"))

    def test_mnsr_collection_variants(self) -> None:
        candidates = self.service._extract_inventory_candidates("339 Pin CMP/ MNSR")
        self.assertEqual(candidates[:2], ["339 pin cmp/ mnsr", "339 pin mnsr"])
        candidates = self.service._extract_inventory_candidates("1 Pin CMP (DHL)/ MNSR")
        self.assertEqual(candidates[0], "1 pin cmp/ mnsr")
        candidates = self.service._extract_inventory_candidates("47 Cer CMFC/ MNSR")
        self.assertEqual(candidates[0], "47 cer cmfc/ mnsr")

    def test_mnsr_slash_number(self) -> None:
        self.assertEqual(self.first("91/ 51 Pin MNSR"), "91 51 pin mnsr")

    def test_mnaz_prefix_type(self) -> None:
        self.assertEqual(self.first("mostra-me o MNAz 1 Az"), "mnaz 1 az")
        self.assertEqual(self.first("MNAz 1151 Proj"), "mnaz 1151 proj")
        self.assertEqual(self.first("MNAz 12/3 Cer"), "mnaz 12 3 cer")

    def test_mj_underscore_forms(self) -> None:
        candidates = self.service._extract_inventory_candidates("onde está o MJ_ES032/1?")
        self.assertEqual(candidates[:2], ["mj_es032/1", "mj_es032"])
        self.assertEqual(self.first("MJ_SN_10"), "mj_sn_10")
        self.assertEqual(self.first("MJ_IM01/2"), "mj_im01/2")

    def test_years_and_plain_numbers_are_not_inventories(self) -> None:
        for text in [
            "pinturas de 1920",
            "vestidos de 1920 no mnsr",
            "quadros do século XIX",
            "onde é que no museu encontro peças de 1780 - 1800",
            "quantos azulejos há no mnaz",
            "mob 12",
        ]:
            self.assertEqual(self.service._extract_inventory_candidates(text), [], text)

    def test_year_like_number_with_full_grammar_is_accepted(self) -> None:
        self.assertEqual(self.first("1920 Pin MNSR"), "1920 pin mnsr")

    def test_marker_path_still_works(self) -> None:
        self.assertIn("12", self.service._extract_inventory_candidates("objeto 12"))


class TestHistoricalForms(unittest.TestCase):
    def test_the_historical_forms_are_still_candidates(self) -> None:
        # as formas que a leitura antiga dava continuam na lista, depois das canónicas
        service = _service()
        for text, forms in (("MNSR 793 Mob", ["mnsr 793", "mnsr793"]), ("MNAz 1 Az", ["mnaz 1", "mnaz1"]), ("objeto 12", ["12"])):
            for form in forms:
                self.assertIn(form, service._extract_inventory_candidates(text), text)


if __name__ == "__main__":
    unittest.main()
