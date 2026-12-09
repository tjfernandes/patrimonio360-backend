"""Confirmação da peça pelo modelo de visão (app/services/point_verify.py): leitura da resposta,
resolução das fotos e a grelha.

    python -m unittest tests.test_point_verify
"""
from __future__ import annotations

import asyncio
import base64
import math
from io import BytesIO
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from PIL import Image

from app.services.point_verify import PROMPT_SIDE, PointVerifier, VerifyResult, grid_data_url, parse_answer, parse_pair, side_by_side_data_url, resolve_image_path, yes_probability


class TestParsePair(unittest.TestCase):
    def test_json_and_loose(self) -> None:
        # o modelo descreve as duas peças e só depois decide; a confiança de uma resposta lida é fixa
        self.assertEqual(parse_pair('{"left": "leque", "right": "leque pintado", "same_object": "yes"}'), (True, 0.9, "leque / leque pintado"))
        self.assertEqual(parse_pair('```json\n{"left": "medalhão oval", "right": "relicário hexagonal", "same_object": "no"}\n```'),
                         (False, 0.9, "medalhão oval / relicário hexagonal"))
        self.assertEqual(parse_pair('{"left": "a", "right": "b", "same_object": "Sim"}')[:2], (True, 0.9))
        # sem a resposta, ou sem JSON, não confirma (um «yes» solto no texto não conta)
        self.assertEqual(parse_pair('{"left": "a", "right": "b"}')[:2], (False, 0.0))
        self.assertEqual(parse_pair("Yes, they are the same object.")[:2], (False, 0.0))
        self.assertEqual(parse_pair("")[:2], (False, 0.0))
        self.assertIn('"same_object": "no" or "yes"', PROMPT_SIDE)


def _token(word, yes, no):
    """Um passo dos logprobs do vLLM: o token gerado e as alternativas com «yes» e «no»."""
    alts = [NS(token=w, logprob=math.log(p)) for w, p in (('"yes', yes), ('"no', no), ("maybe", 0.01)) if p > 0]
    return NS(token=word, top_logprobs=alts)


class TestYesProbability(unittest.TestCase):
    def test_the_last_yes_or_no_and_its_alternatives(self) -> None:
        # «no» escrito, mas com 2 % para «yes» → 0,02 / (0,02 + 0,96)
        tokens = [NS(token='{"', top_logprobs=[]), _token("no", 0.5, 0.5), NS(token=" portrait", top_logprobs=[]), _token('"no', 0.02, 0.96)]
        self.assertAlmostEqual(yes_probability(tokens), 0.02 / 0.98, places=4)
        self.assertAlmostEqual(yes_probability([_token("yes", 0.9, 0.1)]), 0.9, places=4)
        self.assertIsNone(yes_probability(None))
        self.assertIsNone(yes_probability([NS(token="}", top_logprobs=[])]))


class TestPairwiseDecision(unittest.TestCase):
    def _verifier(self, answers, **kwargs):
        verifier = PointVerifier(base_url="http://127.0.0.1:1/v1", model="m", **kwargs)
        verifier.reachable = lambda timeout=0.5: True   # type: ignore[method-assign]

        async def pair(crop_url, photo):
            return answers[photo.name]
        verifier._pair = pair   # type: ignore[method-assign]
        return verifier

    def test_first_with_some_yes_wins(self) -> None:
        # a 1.ª fica abaixo de 0,5 %; a 2.ª tem 3 %, a 3.ª 99 %: conta a ordem da pesquisa, não a maior
        verifier = self._verifier({"a.jpg": (0.001, "oval vs hexagonal"), "b.jpg": (0.03, "mesma cena"), "c.jpg": (0.99, "x")})
        result = asyncio.run(verifier.verify(b"\xff\xd8", [Path("a.jpg"), Path("b.jpg"), Path("c.jpg")]))
        self.assertEqual((result.status, result.match, result.confidence, result.reason), ("ok", 1, 0.03, "mesma cena"))
        self.assertEqual(result.payload()["yes"], [0.001, 0.03, 0.99])
        self.assertIsInstance(result, VerifyResult)

    def test_none_above_the_minimum_is_none_with_reasons(self) -> None:
        verifier = self._verifier({"a.jpg": (0.004, "oval vs hexagonal"), "b.jpg": (0.0, "outra cena")})
        result = asyncio.run(verifier.verify(b"\xff\xd8", [Path("a.jpg"), Path("b.jpg")]))
        self.assertEqual((result.status, result.match), ("ok", None))
        self.assertIn("oval vs hexagonal", result.reason)
        # com outro mínimo, a mesma resposta já conta
        verifier = self._verifier({"a.jpg": (0.004, "x"), "b.jpg": (0.0, "y")}, min_yes=0.001)
        self.assertEqual(asyncio.run(verifier.verify(b"\xff\xd8", [Path("a.jpg"), Path("b.jpg")])).match, 0)


class TestPairRequest(unittest.TestCase):
    """_pair pede os logprobs e lê P(sim) do passo da resposta."""

    def _run(self, content, tokens):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        photo = Path(tmp.name) / "c.jpg"
        Image.new("RGB", (40, 40), (200, 30, 30)).save(photo)
        crop = BytesIO()
        Image.new("RGB", (40, 40), (30, 30, 200)).save(crop, format="JPEG")
        calls = []

        async def create(**kwargs):
            calls.append(kwargs)
            logprobs = NS(content=tokens) if tokens is not None else None
            return NS(choices=[NS(message=NS(content=content), logprobs=logprobs)])

        verifier = PointVerifier(base_url="http://127.0.0.1:1/v1", model="m")
        verifier._client = NS(chat=NS(completions=NS(create=create)))
        crop_url = "data:image/jpeg;base64," + base64.b64encode(crop.getvalue()).decode()
        return asyncio.run(verifier._pair(crop_url, photo)), calls

    def test_reads_the_yes_probability(self) -> None:
        (p, reason), calls = self._run('{"left": "retrato", "right": "retrato", "same_object": "no"}', [_token('"no', 0.06, 0.94)])
        self.assertAlmostEqual(p, 0.06, places=4)
        self.assertEqual(reason, "retrato / retrato")
        self.assertTrue(calls[0]["logprobs"])
        self.assertGreaterEqual(calls[0]["top_logprobs"], 5)

    def test_without_logprobs_the_written_answer_counts(self) -> None:
        self.assertEqual(self._run('{"left": "a", "right": "a", "same_object": "yes"}', None)[0][0], 1.0)
        self.assertEqual(self._run('{"left": "a", "right": "b", "same_object": "no"}', None)[0][0], 0.0)
        # sem resposta lida, 0, mesmo com logprobs
        self.assertEqual(self._run('{"left": "a", "right": "b"}', [_token("yes", 0.9, 0.1)])[0][0], 0.0)


class TestParseAnswer(unittest.TestCase):
    def test_json_plain_and_fenced(self) -> None:
        self.assertEqual(parse_answer('{"match": "B", "confidence": 0.9, "reason": "mesma moldura"}', 3), (1, 0.9, "mesma moldura"))
        self.assertEqual(parse_answer('```json\n{"match":"none","confidence":0.95,"reason":"peças diferentes"}\n```', 3), (None, 0.95, "peças diferentes"))

    def test_letter_outside_the_shown_ones_is_none(self) -> None:
        self.assertEqual(parse_answer('{"match": "E", "confidence": 0.9}', 3)[0], None)
        self.assertEqual(parse_answer("não sei", 3)[0], None)
        self.assertEqual(parse_answer('{"match": "a", "confidence": "0.8"}', 3), (0, 0.8, ""))


class TestImagesAndGrid(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "Images"
        (self.root / "museu" / "obj_1").mkdir(parents=True)
        Image.new("RGB", (40, 60), (200, 30, 30)).save(self.root / "museu" / "obj_1" / "a.jpg")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_resolve_strips_the_root_name_and_stays_inside(self) -> None:
        self.assertEqual(resolve_image_path(self.root, "Images/museu/obj_1/a.jpg"), (self.root / "museu/obj_1/a.jpg").resolve())
        self.assertEqual(resolve_image_path(self.root, "museu/obj_1/a.jpg"), (self.root / "museu/obj_1/a.jpg").resolve())
        self.assertIsNone(resolve_image_path(self.root, "Images/museu/obj_1/nao_existe.jpg"))
        self.assertIsNone(resolve_image_path(self.root, "../../etc/passwd"))
        self.assertIsNone(resolve_image_path(None, "Images/x.jpg"))
        self.assertIsNone(resolve_image_path(self.root, ""))

    def test_the_crop_and_the_candidate_go_side_by_side_in_one_image(self) -> None:
        crop = BytesIO()
        Image.new("RGB", (90, 30), (30, 30, 200)).save(crop, format="JPEG")
        url = side_by_side_data_url(crop.getvalue(), self.root / "museu/obj_1/a.jpg", side=64)
        image = Image.open(BytesIO(base64.b64decode(url.split(",", 1)[1])))
        self.assertEqual(image.size, (64 * 2 + 16, 64))
        self.assertGreater(image.getpixel((72, 32))[0], 240)            # a barra branca ao meio
        self.assertGreater(image.getpixel((32, 32))[2], 150)            # o recorte (azul) à esquerda
        self.assertGreater(image.getpixel((64 + 16 + 32, 32))[0], 150)  # a candidata (vermelha) à direita
        self.assertIsNone(side_by_side_data_url(crop.getvalue(), self.root / "nao_existe.jpg"))

    def test_grid_is_a_jpeg_data_url(self) -> None:
        url = grid_data_url([self.root / "museu/obj_1/a.jpg"] * 3, cell=80)
        self.assertTrue(url.startswith("data:image/jpeg;base64,"))
        raw = base64.b64decode(url.split(",", 1)[1])
        self.assertTrue(raw.startswith(b"\xff\xd8"))


class TestVerifierWithoutServer(unittest.TestCase):
    def test_unreachable_port_is_unavailable_fast(self) -> None:
        verifier = PointVerifier(base_url="http://127.0.0.1:1/v1", model="m", timeout_seconds=1.0)
        result = asyncio.run(verifier.verify(b"\xff\xd8", [Path("/tmp/x.jpg")]))
        self.assertEqual(result.status, "unavailable")
        self.assertIsNone(result.match)

    def test_no_photos_is_an_error(self) -> None:
        verifier = PointVerifier(base_url="http://127.0.0.1:1/v1", model="m")
        self.assertEqual(asyncio.run(verifier.verify(b"\xff\xd8", [])).status, "error")


if __name__ == "__main__":
    unittest.main()
