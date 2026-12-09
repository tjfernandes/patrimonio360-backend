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


class TestBeforeChrist(_Base):
    """«antes de Cristo» e «a.C.»: o catálogo guarda esses anos negativos."""

    def _years(self, text: str):
        service = self._service(self._settings())
        found = asyncio.run(service._interpret_temporal_query(text))
        return found.start_year, found.end_year

    def test_before_christ(self) -> None:
        self.assertEqual(self._years("Encontra estátuas antes de cristo de marmore"), (-10000, -1))
        self.assertEqual(self._years("peças a.C."), (-10000, -1))
        self.assertEqual(self._years("esculturas do século V a.C."), (-500, -401))
        self.assertEqual(self._years("cerâmica do séc. VI antes de Cristo"), (-600, -501))

    def test_after_christ(self) -> None:
        self.assertEqual(self._years("esculturas romanas do século II d.C."), (101, 200))
        self.assertEqual(self._years("peças depois de Cristo em mármore"), (1, 9999))
        self.assertEqual(self._years("do século I a.C. ao século I d.C."), (-100, 100))
        self.assertEqual(self._years("peças do século V antes de Cristo e do século II depois de Cristo"), (-500, 200))

    def test_short_forms_and_years(self) -> None:
        self.assertEqual(self._years("esculturas do século V aC"), (-500, -401))
        self.assertEqual(self._years("cerâmica grega do séc. VI BC"), (-600, -501))
        self.assertEqual(self._years("peças do século II dC"), (101, 200))
        self.assertEqual(self._years("peças do século II AD"), (101, 200))
        self.assertEqual(self._years("peças BC"), (-10000, -1))
        self.assertEqual(self._years("peças de 590 a.C."), (-590, -590))
        self.assertEqual(self._years("entre 500 a.C. e 100 d.C."), (-500, 100))
        self.assertEqual(self._years("objetos romanos AD 79"), (79, 79))

    def test_short_words_alone_are_not_an_era(self) -> None:
        for text in ("Mostra-me a cerâmica", "peças da AC Milan", "retratos de D. Carlos", "obras ad hoc"):
            self.assertEqual(self._years(text), (None, None), text)

    def test_d_carlos_is_not_after_christ(self) -> None:
        self.assertEqual(self._years("retratos de D. Carlos"), (None, None))

    def test_without_it_nothing_changes(self) -> None:
        self.assertEqual(self._years("esculturas do século V"), (None, None))
        self.assertEqual(self._years("pinturas do século XVI"), (1501, 1600))
        self.assertEqual(self._years("Mostra-me a cerâmica"), (None, None))

    def test_the_words_leave_the_search_text(self) -> None:
        service = self._service(self._settings())
        text = "Encontra estátuas antes de cristo de marmore"
        found = asyncio.run(service._interpret_temporal_query(text))
        self.assertEqual(service._strip_temporal_expression_from_query(text, found), "Encontra estátuas de marmore")


class TestDeniedOpening(unittest.TestCase):
    def test_nao_sao_is_a_denial(self) -> None:
        for text in ("Estas peças são estátuas de mármore, mas não são anteriores a Cristo.",
                     "Estas peças não são relógios de mesa, mas sim mobiliário do século XVIII."):
            self.assertTrue(ChatService._OPENING_DENIES.search(text), text)
        self.assertFalse(ChatService._OPENING_DENIES.search("Estas peças são esculturas góticas, datadas entre 1350 e 1515."))


class TestLegends(unittest.TestCase):
    """As legendas das fotografias não sabem de datas: de um pedido com anos ficam as peças desses anos."""

    DOCS = [
        {"artifact_id": "a", "start_year": 1633, "end_year": 1633},
        {"artifact_id": "b", "start_year": 1759, "end_year": 1761},
        {"artifact_id": "c", "start_year": 1740, "end_year": 1760},
        {"artifact_id": "d"},
        {"artifact_id": "e", "start_year": 1700},
        {"artifact_id": "f", "start_year": 1590, "end_year": 1599},
    ]

    def _kept(self, request: dict) -> list[str]:
        return [doc["artifact_id"] for doc in ChatService._docs_in_request_years(list(self.DOCS), request)]

    def test_only_the_pieces_of_those_years_stay(self) -> None:
        barroco = {"temporal_query": {"start_year": 1600, "end_year": 1750, "period": "barroco"}}
        self.assertEqual(self._kept(barroco), ["a", "c", "e"])
        self.assertEqual(self._kept({"temporal_query": {"start_year": 1701, "end_year": 1800}}), ["b", "c"])

    def test_without_years_in_the_request_all_stay(self) -> None:
        for request in ({}, {"temporal_query": None}, {"temporal_query": {"start_year": None, "end_year": None}}):
            self.assertEqual(self._kept(request), ["a", "b", "c", "d", "e", "f"])


class TestOpeningLength(unittest.TestCase):
    """Uma abertura de duas frases que passa o limite fica com a primeira, em vez de cair toda."""

    FIRST = "A custódia é um objeto litúrgico em ourivesaria, geralmente em ouro ou prata, usado para guardar a hóstia consagrada."
    SECOND = ("As peças do museu apresentam formas variadas, como bases polilobadas, pés com decoração vegetalista e "
              "volutas, e ostensórios circulares, com técnicas de fundição, cinzelagem e esmalte, de D. Manuel a D. José.")

    def test_the_sentences_that_fit_stay(self) -> None:
        both = f"{self.FIRST} {self.SECOND}"
        self.assertGreater(len(both), 300)
        self.assertEqual(ChatService._whole_sentences_within(both, 300), self.FIRST)
        self.assertEqual(ChatService._whole_sentences_within(both, 400), both)
        self.assertEqual(ChatService._whole_sentences_within(self.FIRST, 300), self.FIRST)

    def test_a_title_is_not_the_end_of_a_sentence(self) -> None:
        text = "O retrato de D. Sebastião e o de S. Vicente são do séc. XVI e vieram de Lisboa. " + "Outra frase que não cabe no limite pedido. " * 3
        self.assertEqual(ChatService._whole_sentences_within(text, 100), "O retrato de D. Sebastião e o de S. Vicente são do séc. XVI e vieram de Lisboa.")

    def test_one_sentence_too_long_is_still_refused(self) -> None:
        long = "Estas peças " + "são muito variadas e " * 20 + "antigas."
        self.assertEqual(ChatService._whole_sentences_within(long, 300), long)
        self.assertEqual(ChatService._draft_sentence(ChatService._whole_sentences_within(long, 300), limit=300), "")


class TestOpeningInTheService(_Base):
    def _prompt(self, **kwargs):
        service = self._service(self._settings())
        asked: list = []

        async def _draft_ask(prompt, *_args, **_kwargs):
            asked.append(prompt)
            return "Uma frase."

        service._draft_ask = _draft_ask
        _written, info = asyncio.run(service._draft_opening(user_message="O que é o maneirismo?", cards_text=TestOpening.CARDS, language="pt", **kwargs))
        return asked[0], info

    def test_the_period_goes_only_without_a_term(self) -> None:
        maneirismo = periods.by_key("maneirismo")
        prompt, info = self._prompt(period=maneirismo)
        self.assertIn("ÉPOCA DO PEDIDO: o maneirismo", prompt.user)
        self.assertEqual(info, {"opening_period": "maneirismo"})
        prompt, info = self._prompt(period=maneirismo, term="maneirismo")
        self.assertNotIn("ÉPOCA DO PEDIDO", prompt.user)
        self.assertIn("TERMO: «maneirismo»", prompt.user)
        self.assertEqual(info, {"opening_term": "maneirismo"})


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
                # quando os cartões são as fichas que falam do termo, a abertura diz o que elas dizem dele
                term = build_term_opening_prompt(user_message="Fala-me do barroco", term="barroco", cards=self.CARDS, language=language)
                self.assertNotIn(line.split("\n")[0], term.user)
                self.assertNotIn(rule, term.system)

    def test_without_a_period_nothing_changes(self) -> None:
        for language in ("pt", "en"):
            prompt = build_draft_opening_prompt(user_message="pinturas com barcos", cards=self.CARDS, language=language)
            self.assertNotIn("ÉPOCA DO PEDIDO", prompt.user)
            self.assertNotIn("PERIOD OF THE REQUEST", prompt.user)
            self.assertNotIn("estilo das peças", prompt.system)
            self.assertNotIn("style of the objects", prompt.system)


if __name__ == "__main__":
    unittest.main()


class TestEraOpening(unittest.TestCase):
    """«antes de Cristo» ou «depois de Cristo» sozinhos: a abertura recebe a era e os séculos das peças, que de
    outro modo inventava («estátuas de religiosas criadas após o ano 1000», ao lado de peças dos séculos XV a XIX)."""

    @staticmethod
    def _cards(*years):
        from app.schemas.chat import ArtifactResult

        return [ArtifactResult(artifact_id=str(i), start_year=start, end_year=end) for i, (start, end) in enumerate(years)]

    def _era(self, request, cards, english=False):
        return object.__new__(ChatService)._era_for_opening(request, cards, english=english)

    def test_the_era_alone_gives_the_era_and_the_centuries_of_the_pieces(self) -> None:
        cards = self._cards((1701, 1900), (1401, 1500), (1650, 1725), (None, None))
        self.assertEqual(self._era("Encontra estátuas depois de Cristo de religiosas", cards), ("depois de Cristo", "dos séculos XV a XIX"))
        self.assertEqual(self._era("esculturas d.C.", cards, english=True), ("AD", "from the 15th to the 19th century"))
        antiguidades = self._cards((-500, -401), (-100, 100))
        self.assertEqual(self._era("estátuas antes de Cristo de mármore", antiguidades),
                         ("antes de Cristo", "do século V a.C. ao século I d.C."))
        self.assertEqual(self._era("statues BC", antiguidades, english=True),
                         ("BC", "from the 5th century BC to the 1st century AD"))
        self.assertEqual(self._era("estátuas antes de Cristo", self._cards((-500, -401))), ("antes de Cristo", "do século V a.C."))
        self.assertEqual(self._era("estátuas antes de Cristo", self._cards((-500, -401), (-300, -201))),
                         ("antes de Cristo", "dos séculos V a III a.C."))
        self.assertEqual(self._era("estátuas antes de Cristo", self._cards((None, None))), ("antes de Cristo", ""))

    def test_a_century_or_a_year_or_no_era_is_not_this(self) -> None:
        cards = self._cards((1701, 1800))
        for request in ("estátuas do século V a.C.", "peças do século II d.C.", "Encontra estátuas de religiosas",
                        "moedas de 79 d.C.", "Há pratos de Macau?"):
            with self.subTest(request=request):
                self.assertIsNone(self._era(request, cards))

    def test_the_line_goes_to_the_opening(self) -> None:
        cards = TestOpening.CARDS
        for language, line in (
            ("pt", "ÉPOCA DO PEDIDO: depois de Cristo. As peças são dos séculos XV a XIX.\nPEDIDO DO VISITANTE:"),
            ("en", "PERIOD OF THE REQUEST: AD. The objects date from the 15th to the 19th century.\nVISITOR'S REQUEST:"),
        ):
            with self.subTest(language=language):
                era = ("AD", "from the 15th to the 19th century") if language == "en" else ("depois de Cristo", "dos séculos XV a XIX")
                prompt = build_draft_opening_prompt(user_message="estátuas", cards=cards, language=language, era=era)
                self.assertIn(line, prompt.user)
                # só a linha: a regra das épocas e dos estilos não vai
                self.assertNotIn("estilo das peças", prompt.system)
                self.assertNotIn("style of the objects", prompt.system)
        prompt = build_draft_opening_prompt(user_message="estátuas", cards=cards, era=("antes de Cristo", ""))
        self.assertIn("ÉPOCA DO PEDIDO: antes de Cristo. As fichas dizem a data de cada peça.\n", prompt.user)
        # uma época nomeada manda
        prompt = build_draft_opening_prompt(user_message="peças barrocas", cards=cards, period=periods.by_key("barroco"),
                                            era=("depois de Cristo", "do século XVII"))
        self.assertNotIn("depois de Cristo", prompt.user)

    def test_the_service_gives_the_era_only_without_a_period_or_a_term(self) -> None:
        service = object.__new__(ChatService)
        seen: list = []

        async def _draft_opening(**kwargs):
            seen.append(kwargs)
            return "Uma frase.", {}

        async def _draft_card_sentence(card, **_kwargs):
            return "Frase."

        service._draft_opening = _draft_opening
        service._draft_card_sentence = _draft_card_sentence
        service._draft_cards_text = lambda cards, facts: "FICHAS"
        cards = self._cards((1401, 1500), (1801, 1900))
        for kwargs, era in (({}, ("depois de Cristo", "dos séculos XV a XIX")), ({"term": "Cristo"}, None),
                            ({"period": periods.by_key("barroco")}, None)):
            with self.subTest(kwargs=kwargs):
                seen.clear()
                try:
                    asyncio.run(service._draft_answer(user_message="estátuas depois de Cristo", cards=cards, language="pt", **kwargs))
                except Exception:  # noqa: BLE001 — o resto do rascunho não interessa aqui
                    pass
                self.assertEqual(seen[0]["era"], era)
