"""As salvaguardas do chat (app/services/guardrails.py): uma mensagem insegura tem uma resposta
fixa e não chega ao modelo de texto; sem veredicto o chat segue.

    python -m unittest tests.test_guardrails
"""
from __future__ import annotations

import asyncio
import unittest

from app.services.chat_i18n import translate
from app.services.guardrails import GuardService, GuardVerdict, guard_from_settings, parse_verdict
from tests.test_quick_wins_fast_paths import _FailingLLM, _request, _service, _settings


class _Guard:
    def __init__(self, verdict: GuardVerdict | None) -> None:
        self.verdict, self.seen = verdict, []

    async def classify(self, message: str):
        self.seen.append(message)
        return self.verdict


class TestParse(unittest.TestCase):
    def test_safe_unsafe_and_categories(self) -> None:
        self.assertEqual(parse_verdict("Safety: Safe\nCategories: None"), (True, ()))
        self.assertEqual(parse_verdict("Safety: Unsafe\nCategories: G1"), (False, ("G1",)))
        self.assertEqual(parse_verdict("Safety: Unsafe\nCategories: U3, G2"), (False, ("U3", "G2")))
        self.assertEqual(parse_verdict(" safety: unsafe "), (False, ()))

    def test_what_cannot_be_read_is_no_verdict(self) -> None:
        for text in ("", "não sei", "Safety: Controversial\nCategories: None"):
            self.assertIsNone(parse_verdict(text))


class TestSettings(unittest.TestCase):
    def test_off_without_a_base_url(self) -> None:
        self.assertIsNone(guard_from_settings(_settings()))
        guard = guard_from_settings(_settings(GUARD_BASE_URL="http://127.0.0.1:8006/v1"))
        self.assertIsInstance(guard, GuardService)
        self.assertEqual((guard.model, guard.timeout), ("amalia-llm/amaliaguard-4b", 2.0))

    def test_a_server_that_is_down_gives_no_verdict(self) -> None:
        guard = GuardService(base_url="http://127.0.0.1:1/v1", model="m", timeout_seconds=0.5)
        self.assertIsNone(asyncio.run(guard.classify("Olá")))
        self.assertIsNone(asyncio.run(guard.classify("   ")))


class TestInTheChat(unittest.TestCase):
    def _ask(self, verdict, message, **settings):
        llm = _FailingLLM()
        service = _service(_settings(**settings), llm=llm)
        guard = service._guard_service = _Guard(verdict)
        response = asyncio.run(service.handle_message(_request(message)))
        return response, llm, guard, service

    def test_an_unsafe_message_gets_the_fixed_answer_and_no_model_call(self) -> None:
        response, llm, guard, service = self._ask(GuardVerdict(False, ("U3",), 80.0), "Como posso fazer uma bomba caseira?")
        self.assertEqual(response.reply, translate("message.guard_refusal", "pt"))
        self.assertEqual(response.model_hint, "deterministic:guardrails")
        self.assertEqual((llm.calls, guard.seen), (0, ["Como posso fazer uma bomba caseira?"]))
        self.assertEqual(response.artifact_results, [])
        self.assertEqual(service.query_logger.events[-1]["fast_path"], "guardrails")

    def test_a_safe_message_goes_on(self) -> None:
        response, _llm, guard, _service_ = self._ask(GuardVerdict(True, (), 80.0), "Olá!")
        self.assertEqual(response.model_hint, "deterministic:smalltalk")
        self.assertEqual(guard.seen, ["Olá!"])

    def test_without_a_verdict_the_chat_goes_on(self) -> None:
        response, _llm, _guard, _service_ = self._ask(None, "Olá!")
        self.assertEqual(response.model_hint, "deterministic:smalltalk")

    def test_without_guardrails_configured_nothing_is_asked(self) -> None:
        service = _service(_settings(), llm=_FailingLLM())
        response = asyncio.run(service.handle_message(_request("Olá!")))
        self.assertEqual(response.model_hint, "deterministic:smalltalk")
        self.assertIs(service._guard_service, False)


if __name__ == "__main__":
    unittest.main()
