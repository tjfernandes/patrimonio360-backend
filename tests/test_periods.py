"""As épocas e os estilos do pedido (app/services/periods.py): a tabela, a leitura da mensagem, os anos na
pesquisa e na contagem, e a abertura.

    python -m unittest tests.test_periods
"""
from __future__ import annotations

import asyncio
import unittest

from app.prompts.chat_prompts import build_draft_opening_prompt, build_term_opening_prompt
from app.services import periods
from app.services.chat_service import ChatService, TemporalQuery
from app.services.function_calls import FunctionCall
from tests.test_catalogue_analytics import DOCS, _AnalyticsGateway
from tests.test_function_filters import _Chooser, _Gateway
from tests.test_national_treasures import _service as _search_service
from tests.test_tour_location import _Base, function_call_text

# (mensagem, a época que diz ou None): as de tests/function_choice_cases.PERIODOS e mais algumas
SAID = [
    ("Mostra-me peças barrocas", "barroco"), ("pinturas barrocas", "barroco"), ("escultura gótica", "gotico"),
    ("pintura do Renascimento", "renascimento"), ("Tens pinturas renascentistas?", "renascimento"),
    ("ourivesaria manuelina", "manuelino"), ("mobiliário rococó", "rococo"), ("peças medievais", "medieval"),
    ("arte da Idade Média", "medieval"), ("pintura maneirista", "maneirismo"), ("peças do tempo de D. João V", "joanino"),
    ("mobiliário joanino", "joanino"), ("peças neoclássicas", "neoclassico"), ("pintura romântica", "romantismo"),
    ("esculturas românicas", "romanico"), ("Há peças da época dos Descobrimentos?", "descobrimentos"),
    ("cómodas estilo D. Maria", "d_maria"), ("móveis Luís XV", "luis_xv"), ("cómoda Luís XVI", "luis_xvi"),
    ("peças pombalinas", "pombalino"), ("época do Marquês de Pombal", "pombalino"), ("Quantas peças barrocas há?", "barroco"),
    ("baroque paintings", "barroco"), ("Renaissance sculpture", "renascimento"),
    # não são épocas
    ("mobiliário setecentista", None), ("colares de pérolas barrocas", None), ("cenas românticas", None),
    ("retrato de D. João V", None), ("retrato de D. João VI", None), ("do tempo de D. João VI", None),
    ("retrato de D. Maria II", None), ("estilo D. Maria II", None), ("reinado de D. Manuel II", None),
    ("pinturas flamengas do século XV", None), ("Mostra-me mobiliário indo-português", None), ("obras do século XIV", None),
    ("Museu Nacional de Arte Antiga", None), ("pinturas com barcos", None),
]


class TestTable(unittest.TestCase):
    def test_what_each_message_says(self) -> None:
        for message, expected in SAID:
            with self.subTest(message):
                found = periods.found_in(message)
                self.assertEqual(found[0][0].key if found else None, expected)

    def test_the_table_is_sound(self) -> None:
        self.assertEqual(len(set(periods.KEYS)), len(periods.PERIODS))
        for period in periods.PERIODS:
            self.assertLess(period.start_year, period.end_year, period.key)
            self.assertIs(periods.by_key(period.key), period)
        self.assertIs(periods.by_key("Luís XV"), periods.by_key("luis_xv"))
        self.assertIsNone(periods.by_key("namban"))
        self.assertIsNone(periods.by_key(""))

    def test_several_periods_come_in_the_order_they_are_said(self) -> None:
        self.assertEqual([period.key for period, _ in periods.found_in("do gótico ao manuelino")], ["gotico", "manuelino"])
        self.assertEqual(periods.found_in("pinturas barrocas")[0][1], "barrocas")

    def test_years_text(self) -> None:
        self.assertEqual(periods.years_text(periods.by_key("barroco")), "o barroco, de cerca de 1600 a 1750")
        self.assertEqual(periods.years_text(periods.by_key("barroco"), english=True), "the Baroque, from about 1600 to 1750")


class TestYears(unittest.TestCase):
    def setUp(self) -> None:
        self.service = ChatService.__new__(ChatService)

    def years(self, text: str, period: str | None = None) -> TemporalQuery:
        return asyncio.run(self.service._interpret_temporal_query(text, period=periods.by_key(period) if period else None))

    def test_the_period_gives_the_years_and_keeps_its_name(self) -> None:
        found = self.years("pinturas barrocas", "barroco")
        self.assertEqual((found.start_year, found.end_year, found.expression, found.period), (1600, 1750, "barrocas", "barroco"))
        self.assertEqual(self.service._temporal_query_filter_payload(found)["period"], "barroco")

    def test_written_dates_come_first(self) -> None:
        for text, limits in (("barroco do século XVII", (1601, 1700)), ("pintura barroca entre 1650 e 1700", (1650, 1700))):
            found = self.years(text, "barroco")
            self.assertEqual((found.start_year, found.end_year, found.period), (*limits, None))
        self.assertNotIn("period", self.service._temporal_query_filter_payload(self.years("século XVII")))

    def test_a_century_said_by_its_hundred(self) -> None:
        for text, limits in (("mobiliário setecentista", (1701, 1800)), ("pintura quinhentista", (1501, 1600)),
                             ("gravuras seiscentistas", (1601, 1700)), ("retratos oitocentistas", (1801, 1900))):
            found = self.service._extract_century_temporal_query(text)
            self.assertEqual((found.start_year, found.end_year), limits, text)

    def test_which_requests_have_a_period(self) -> None:
        period = lambda call, message: getattr(self.service._request_period(call, message), "key", None)  # noqa: E731
        self.assertEqual(period(None, "peças barrocas"), "barroco")
        self.assertEqual(period(FunctionCall("search_artworks", {"query": "peças barrocas"}), "peças barrocas"), "barroco")
        self.assertEqual(period(FunctionCall("count_artworks", {}), "Quantas esculturas góticas há?"), "gotico")
        self.assertEqual(period(FunctionCall("explain_term", {"term": "barroco"}), "Fala-me do barroco"), "barroco")
        # uma listagem que segue para a pesquisa leva a época da mensagem
        self.assertEqual(period(FunctionCall("list_values", {"field": "periods"}), "Há peças da época dos Descobrimentos?"), "descobrimentos")
        self.assertIsNone(period(FunctionCall("explain_term", {"term": "biombo"}), "O que é um biombo barroco?"))
        # o título de uma peça não é um filtro de datas
        self.assertIsNone(period(FunctionCall("get_artwork", {"title": "Presépio barroco"}), "De quando é o Presépio barroco?"))
        self.assertIsNone(period(FunctionCall("plan_route", {"theme": "barroco"}), "Faz-me um percurso pelo barroco"))


class TestCount(_Base):
    """«Quantas peças barrocas há?»: os anos da época filtram e a palavra dela não fica no assunto."""

    def _service_with(self, gateway):
        service = self._service(self._settings())      # _FailingLLM: o LLM nunca pode ser chamado
        service.opensearch_gateway = gateway
        return service

    def test_count_by_period(self) -> None:
        for message, subject, years, reply in (
            ("quantas peças barrocas há?", "", (1600, 1750), "entre 1600 e 1750"),
            ("quantos vestidos barrocos há nesta visita?", "vestidos", (1600, 1750), "«vestidos» entre 1600 e 1750"),
            ("quantas peças medievais tem o museu?", "", (476, 1500), "entre 476 e 1500"),
        ):
            with self.subTest(message):
                gateway = _AnalyticsGateway(DOCS, total_all=3, total_dated=3)
                response = asyncio.run(self._service_with(gateway).handle_message(self._request(message)))
                call = gateway.calls[0]
                interval = call["filters"]["_temporal_interval"]
                self.assertEqual((call["subject"], interval["start_year"], interval["end_year"]), (subject, *years))
                self.assertIn(reply, response.reply)


class TestSearch(unittest.TestCase):
    """Na pesquisa os anos da época filtram e a palavra dela fica no texto, para ordenar dentro deles."""

    def _retrieve(self, message: str, period: str | None):
        service = _search_service()
        _ctx, _total, _docs, request = asyncio.run(service._retrieve_context(
            museum_slug="mnaa", museum_id="mnaa", query=message, filters={}, sort={}, result_window_size=8,
            inventory_query=message, period=periods.by_key(period) if period else None,
        ))
        return service.opensearch_gateway.search_calls[0], request

    def test_the_period_filters_and_its_word_stays_in_the_text(self) -> None:
        call, request = self._retrieve("pinturas barrocas", "barroco")
        interval = call["filters"]["_temporal_interval"]
        self.assertEqual((interval["start_year"], interval["end_year"], interval["period"]), (1600, 1750, "barroco"))
        self.assertIn("barrocas", call["query_text"])
        self.assertEqual(request["temporal_query"]["period"], "barroco")

    def test_a_century_still_leaves_the_text(self) -> None:
        call, request = self._retrieve("pinturas do século XVII", None)
        self.assertEqual(call["filters"]["_temporal_interval"]["start_year"], 1601)
        self.assertNotIn("XVII", call["query_text"])
        self.assertNotIn("period", request["temporal_query"])

    def test_without_a_period_there_is_no_filter(self) -> None:
        call, _request = self._retrieve("pinturas barrocas", None)
        self.assertNotIn("_temporal_interval", call["filters"])


class TestInTheChat(_Base):
    """O chat lê a época do pedido e dá-a à pesquisa."""

    def _period(self, text: str, message: str, **kwargs) -> list[str | None]:
        service = self._service(self._settings(CHAT_ROUTER_MODE="deterministic"))
        service.preprocess_llm_service = _Chooser(text)
        service.opensearch_gateway = kwargs.get("gateway") or _Gateway()
        seen: list[str | None] = []

        async def _retrieve_context(*, filters, period=None, **_kwargs):
            seen.append(period.key if period else None)
            return "ctx", 5, [], {"kind": "text", "filters": dict(filters), "results_total": 5}

        service._retrieve_context = _retrieve_context
        try:
            asyncio.run(service.handle_message(self._request(message, museum_slug="mnaa", museum_id="mnaa")))
        except Exception as exc:  # noqa: BLE001 — o guião do modelo acaba na pesquisa
            if type(exc).__name__ != "_RouterCalled":
                raise
        return seen

    def test_a_search_a_term_and_no_function(self) -> None:
        self.assertEqual(self._period(function_call_text("search_artworks", type="pintura", query="pinturas barrocas"), "pinturas barrocas"), ["barroco"])
        self.assertEqual(self._period(function_call_text("explain_term", term="barroco"), "Fala-me do barroco"), ["barroco"])
        self.assertEqual(self._period("Não sei que função usar.", "esculturas góticas"), ["gotico"])
        self.assertEqual(self._period(function_call_text("search_artworks", query="barcos"), "pinturas com barcos"), [None])

    def test_the_title_of_a_piece_is_not_a_period(self) -> None:
        gateway = _Gateway(texts={("Presépio barroco", "title"): ["p1"]})
        seen = self._period(function_call_text("get_artwork", title="Presépio barroco"), "De quando é o Presépio barroco?", gateway=gateway)
        self.assertEqual(seen, [None])


class TestOpening(unittest.TestCase):
    CARDS = "[doc_1] Título: Arcaz | Inventário: 1 Mov\n    Categoria: Mobiliário | Data: século XVII"

    def test_the_opening_is_told_the_period(self) -> None:
        barroco = periods.by_key("barroco")
        for language, line, rule in (
            ("pt", "ÉPOCA DO PEDIDO: o barroco, de cerca de 1600 a 1750. As peças são dessas datas.\nPEDIDO DO VISITANTE: «peças barrocas»",
             "Não diz de cada peça que é desse estilo, nem que não é."),
            ("en", "PERIOD OF THE REQUEST: the Baroque, from about 1600 to 1750. The objects are of these dates.\nVISITOR'S REQUEST: «peças barrocas»",
             "It does not say that each object is of that style, nor that it is not."),
        ):
            with self.subTest(language=language):
                prompt = build_draft_opening_prompt(user_message="peças barrocas", cards=self.CARDS, language=language, period=barroco)
                self.assertIn(line, prompt.user)
                self.assertIn(rule, prompt.system)
                term = build_term_opening_prompt(user_message="Fala-me do barroco", term="barroco", cards=self.CARDS, language=language, period=barroco)
                self.assertIn(line.split("\n")[0], term.user)
                self.assertIn(rule, term.system)

    def test_without_a_period_nothing_changes(self) -> None:
        for language in ("pt", "en"):
            prompt = build_draft_opening_prompt(user_message="pinturas com barcos", cards=self.CARDS, language=language)
            self.assertNotIn("ÉPOCA DO PEDIDO", prompt.user)
            self.assertNotIn("PERIOD OF THE REQUEST", prompt.user)
            self.assertNotIn("estilo das peças", prompt.system)
            self.assertNotIn("style of the objects", prompt.system)


if __name__ == "__main__":
    unittest.main()
