"""As funções que o modelo de texto pode pedir: a leitura da chamada, a conferência dos campos e o que o
chat faz com cada função. O modelo aqui é um guião; a escolha mede-se com o modelo real
(scripts/medir_funcoes.py).

    python -m unittest tests.test_function_calls
"""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace

from app.services import function_calls
from app.services.catalogue_analytics import count_query
from app.services.function_calls import FunctionCall, build_function_choice_prompt, build_tools, check, parse_call, read_call, usable_categories
from tests.test_catalogue_listings import _ListingGateway
from tests.test_tour_location import _Base, _RouterCalled, function_call_text

CATEGORIES = ["pintura", "desenho", "escultura", "mobiliario", "texteis"]


class TestTools(unittest.TestCase):
    def test_eight_functions_with_english_names(self) -> None:
        tools = build_tools(CATEGORIES)
        self.assertEqual([tool["function"]["name"] for tool in tools], list(function_calls.NAMES))
        search = tools[0]["function"]["parameters"]
        # os filtros vêm antes de `query`: com `query` à frente o modelo deixava o tipo por preencher
        self.assertEqual(list(search["properties"]), ["type", "author", "century", "material", "in_tour_only", "query"])
        self.assertEqual((search["required"], search["properties"]["type"]["enum"]), (["query"], CATEGORIES))
        self.assertIn("«pinturas» ou «quadros» → pintura", search["properties"]["type"]["description"])
        self.assertIn("nunca se escolhe o tipo mais parecido", search["properties"]["type"]["description"])
        self.assertEqual(tools[2]["function"]["parameters"]["properties"]["field"]["enum"], list(function_calls.LISTING_LETTERS))
        # a peça concreta: o título e o número de inventário são campos separados, e nenhum é obrigatório
        artwork = tools[3]["function"]
        self.assertEqual((artwork["name"], list(artwork["parameters"]["properties"]), artwork["parameters"]["required"]),
                         ("get_artwork", ["title", "inventory_number", "question"], []))
        explain = tools[4]["function"]
        self.assertEqual((explain["name"], list(explain["parameters"]["properties"]), explain["parameters"]["required"]),
                         ("explain_term", ["term"], ["term"]))

    def test_the_types_are_the_categories_of_the_museum(self) -> None:
        values = [("Pintura", 1465), ("Têxteis", 214), ("", 32), ("Diversos", 16), ("Metais", 1), ("pintura", 3)]
        self.assertEqual(usable_categories(values), ["pintura", "texteis"])
        # um museu sem categorias: o campo não vai, e a descrição não fala de tipos que o museu não tem
        self.assertNotIn("type", build_tools([])[0]["function"]["parameters"]["properties"])
        self.assertNotIn("quadros", build_tools(["ceramica"])[0]["function"]["parameters"]["properties"]["type"]["description"])

    def test_the_instruction(self) -> None:
        prompt = build_function_choice_prompt(message=" pinturas com barcos ", museum_name="Museu Nacional de Arte Antiga")
        self.assertEqual(prompt.user, "pinturas com barcos")
        self.assertIn("visita 360° ao Museu Nacional de Arte Antiga", prompt.system)
        self.assertIn(function_calls.CHOICE_MARKER, prompt.system)
        self.assertTrue(prompt.system.endswith("Chama sempre uma função."))


class TestReading(unittest.TestCase):
    def _read(self, text: str, message: str) -> FunctionCall | None:
        return read_call(text, message=message, categories=CATEGORIES)

    def test_the_call_as_the_model_writes_it(self) -> None:
        # o modelo põe espaços e linhas onde o formato não os tem
        text = "<tool_call> \n<function= search_artworks>\n<parameter= type>\npintura\n</parameter>\n<parameter= query>\nbarcos\n</parameter>\n</function> \n</tool_call>"
        self.assertEqual(parse_call(text), ("search_artworks", {"type": "pintura", "query": "barcos"}))
        self.assertEqual(parse_call("<function=small_talk><parameter=kind>thanks</parameter>"), ("small_talk", {"kind": "thanks"}))
        self.assertIsNone(parse_call("Olá! Em que posso ajudar?"))
        self.assertIsNone(parse_call(""))

    def test_a_type_needs_its_word_in_the_message(self) -> None:
        call = function_call_text("search_artworks", type="pintura", query="barcos")
        self.assertEqual(self._read(call, "pinturas com barcos").args, {"query": "barcos", "type": "pintura"})
        self.assertEqual(self._read(call, "Tens quadros com barcos?").args["type"], "pintura")
        dropped = self._read(function_call_text("search_artworks", type="texteis", query="leques"), "encontra leques")
        self.assertEqual((dropped.args, dropped.dropped), ({"query": "leques"}, ("type=texteis (a mensagem não o diz)",)))
        # «pintura» dentro de outra palavra não conta, e um tipo que o museu não tem também não
        self.assertNotIn("type", self._read(call, "peças repintadas com barcos").args)
        self.assertNotIn("type", self._read(function_call_text("search_artworks", type="azulejo", query="azulejos"), "azulejos").args)

    def test_the_other_fields_need_support_too(self) -> None:
        call = function_call_text("search_artworks", author="Gregório Lopes", material="ouro", century="16", in_tour_only="true", query="x")
        read = self._read(call, "obras de Gregorio Lopes do século XVI")
        self.assertEqual(read.args, {"query": "x", "author": "Gregório Lopes", "century": 16})
        self.assertEqual(len(read.dropped), 2)
        self.assertTrue(self._read(call, "peças de ouro nesta visita").args["in_tour_only"])
        self.assertNotIn("century", self._read(function_call_text("count_artworks", century="XVI"), "quantas?").args)

    def test_values_outside_the_lists(self) -> None:
        self.assertIsNone(self._read(function_call_text("procurar_pecas", query="x"), "x"))
        self.assertIsNone(self._read(function_call_text("list_values", field="colors"), "que cores há?"))
        self.assertEqual(self._read(function_call_text("list_values", field="styles"), "Que estilos há neste museu?").args, {"field": "styles"})
        self.assertIsNone(self._read(function_call_text("small_talk", kind="joke"), "conta uma anedota"))
        self.assertEqual(self._read(function_call_text("small_talk", kind="greeting"), "Olá, tudo bem?").args, {"kind": "greeting"})
        self.assertIsNone(self._read(function_call_text("get_artwork", question="quem a fez"), "quem a fez?"))
        # uma informação prática fora da lista é «outra»: a resposta é a mesma
        self.assertEqual(self._read(function_call_text("museum_info", topic="shop"), "Há loja?").args, {"topic": "other"})
        self.assertEqual(self._read(function_call_text("museum_info", topic="tickets"), "Quanto custa o bilhete?").args, {"topic": "tickets"})
        route = self._read(function_call_text("plan_route", theme="azulejos", minutes="30", stops="5"), "um percurso de 30 minutos sobre azulejos")
        self.assertEqual(route.args, {"theme": "azulejos", "minutes": 30})
        self.assertEqual(check("list_values", {"field": "Authors"}, message="que artistas há?", categories=[]).args, {"field": "authors"})

    def test_a_listing_says_what_it_lists_and_points_at_no_piece(self) -> None:
        # o modelo manda para as listagens pedidos que não o são: sem a palavra do que se lista, é uma pesquisa
        for field, message in (("styles", "Fala-me do barroco"), ("styles", "Fala-me do estilo manuelino"), ("periods", "Tens peças góticas?"),
                               ("authors", "Que tesouros nacionais há?"), ("styles", "Que estilos tem este quadro?"),
                               ("materials", "De que materiais é feita esta?")):
            self.assertIsNone(self._read(function_call_text("list_values", field=field), message), message)
        for field, message in (("origins", "De que países são as peças deste museu?"), ("types", "Que tipos de peças há nesta visita?"),
                               ("periods", "Que épocas estão representadas?"), ("authors", "Which artists are in the collection?")):
            self.assertIsNotNone(self._read(function_call_text("list_values", field=field), message), message)

    def test_small_talk_and_practical_information_need_their_words(self) -> None:
        # mensagens reais a que o modelo respondeu mal: sem a palavra, seguem para a pesquisa
        for kind, message in (("goodbye", "salva"), ("greeting", "What is this?"), ("off_topic", "O que é um biombo?"),
                              ("off_topic", "Quem foi D. Sebastião?"), ("off_topic", "Quem ganhou o campeonato?")):
            self.assertIsNone(self._read(function_call_text("small_talk", kind=kind), message), message)
        for topic, message in (("location", "mostra a entrada lateral do museu"), ("opening_hours", "Quanto tempo demora a visita?")):
            self.assertIsNone(self._read(function_call_text("museum_info", topic=topic), message), message)

    def test_one_piece_by_its_title_or_by_its_inventory_number(self) -> None:
        read = lambda message, **args: self._read(function_call_text("get_artwork", **args), message)  # noqa: E731
        self.assertEqual(read("Fala-me da custodia de belem", title="Custódia de Belém", question="o que é").args,
                         {"title": "Custódia de Belém", "question": "o que é"})
        self.assertEqual(read("Quem pintou a 2301 Pint?", inventory_number="2301 Pint").args, {"inventory_number": "2301 Pint"})
        # um número que a mensagem não diz é inventado: sai, e fica o título
        call = read("Fala-me da Custódia de Belém", title="Custódia de Belém", inventory_number="740 Our")
        self.assertEqual((call.args, call.dropped), ({"title": "Custódia de Belém"}, ("inventory_number=740 Our (a mensagem não o diz)",)))
        # o modelo põe um número sozinho no título: é o número de inventário
        self.assertEqual(read("1086 Pint", title="1086 Pint").args, {"inventory_number": "1086 Pint"})
        self.assertEqual(read("Custódia de Belém (740 Our)", title="Custódia de Belém", inventory_number="740 Our").args,
                         {"inventory_number": "740 Our", "title": "Custódia de Belém"})
        # um título que a mensagem não diz («Quem a fez?») não é uma peça: segue para a pesquisa
        self.assertIsNone(read("Quem a fez?", title="Mona Lisa"))
        self.assertIsNone(read("Quem a fez?", question="quem fez"))
        self.assertIsNone(read("O que é isto?", title="isto"))
        self.assertIsNone(read("Fala-me da Custódia de Belém", name="Custódia de Belém"))   # o campo antigo

    def test_a_term_to_explain_has_to_be_in_the_message(self) -> None:
        read = lambda message, term: self._read(function_call_text("explain_term", term=term), message)  # noqa: E731
        self.assertEqual(read("Fala-me do barroco", "barroco").args, {"term": "barroco"})
        self.assertEqual(read("Quem foi D. Sebastião?", "D. Sebastião").args, {"term": "D. Sebastião"})
        self.assertIsNone(read("Fala-me disso", "barroco"))
        # «isto» e «this» apontam, não dizem um termo (mensagens reais)
        self.assertIsNone(read("O que é isto?", "isto"))
        self.assertIsNone(read("What is this?", "this"))
        self.assertEqual(read("Quem foi Eva?", "Eva").args, {"term": "Eva"})
        self.assertIsNone(read("Fala-me do barroco", ""))

    def test_a_count_needs_a_counting_word(self) -> None:
        self.assertEqual(count_query("Há quantas peças de prata nesta visita?").subject, "prata")
        self.assertTrue(count_query("Há quantas peças de prata nesta visita?").in_tour)
        self.assertIsNone(count_query("Mostra-me peças de prata"))
        self.assertIsNone(count_query("Quantas peças há nesta sala?"))   # um lugar nunca é analítica


class _Chooser:
    """O modelo de pré-processamento: responde à escolha da função com o texto dado. Outro pedido é a
    mensagem a seguir para a pesquisa."""

    def __init__(self, text: str, *, down: bool = False) -> None:
        self.text, self.down, self.calls = text, down, []

    async def generate(self, *, message, **kwargs):
        if function_calls.CHOICE_MARKER in str(message):
            self.calls.append(kwargs)
            return SimpleNamespace(text=self.text)
        if self.down:
            raise RuntimeError("modelo em baixo")   # os outros passos do pré-processamento ficam pelas regras
        raise _RouterCalled("outra chamada ao modelo")


class TestInTheChat(_Base):
    def _service_with(self, text: str, *, down: bool = False, **settings):
        service = self._service(self._settings(**settings))      # _FailingLLM: o LLM do texto final nunca pode ser chamado
        service.preprocess_llm_service = _Chooser(text, down=down)
        service.opensearch_gateway = _ListingGateway()
        return service

    def _ask(self, service, message: str, **kwargs):
        return asyncio.run(service.handle_message(self._request(message, museum_slug="mnaa", museum_id="mnaa", **kwargs)))

    def test_the_request_goes_in_the_models_own_format(self) -> None:
        service = self._service_with(function_call_text("small_talk", kind="greeting"))
        self._ask(service, "Olá, tudo bm?")
        call = service.preprocess_llm_service.calls[0]
        self.assertEqual((call["step"], call["response_format"].type, call["max_tokens"]), ("escolha_da_funcao", "text", 200))
        self.assertEqual(len(call["tools"]), 8)

    def test_practical_information_is_not_made_up(self) -> None:
        response = self._ask(self._service_with(function_call_text("museum_info", topic="opening_hours")), "A que horas abre o museu?")
        self.assertIn("o melhor é consultar o site oficial", response.reply)
        self.assertEqual(response.artifact_results, [])
        response = self._ask(self._service_with(function_call_text("museum_info", topic="location")), "Onde fica o museu?")
        self.assertTrue(response.reply.startswith("O museu fica em "), response.reply)

    def test_small_talk(self) -> None:
        # uma saudação que as regras não apanham (mensagem real)
        response = self._ask(self._service_with(function_call_text("small_talk", kind="greeting")), "Olá, tudo bm?")
        self.assertTrue(response.reply.startswith("Olá!"), response.reply)
        self.assertEqual(response.artifact_results, [])
        # «fora do tema» não se usa: o modelo dizia-o de perguntas sobre o museu
        with self.assertRaises(_RouterCalled):
            self._ask(self._service_with(function_call_text("small_talk", kind="off_topic")), "Qual é a capital de França?")
        # uma mensagem comprida não é conversa de circunstância, diga o modelo o que disser
        with self.assertRaises(_RouterCalled):
            self._ask(self._service_with(function_call_text("small_talk", kind="greeting")),
                      "Olá, gostava de ver as pinturas flamengas do século XVI que o museu tem com paisagens e rios")

    def test_a_count_the_rules_do_not_catch(self) -> None:
        service = self._service_with(function_call_text("count_artworks", material="prata"))
        response = self._ask(service, "Há quantas peças de prata?")
        self.assertIn("100", response.reply)
        self.assertEqual(service.opensearch_gateway.artifact_calls[-1]["subject"], "prata")
        # sem palavra de contagem na mensagem, a escolha do modelo não chega
        with self.assertRaises(_RouterCalled):
            self._ask(self._service_with(function_call_text("count_artworks", material="prata")), "Mostra-me peças de prata")

    def test_without_a_call_the_message_is_a_search(self) -> None:
        for text in ("Olá, posso ajudar.", function_call_text("get_artwork", title="Custódia de Belém"), function_call_text("plan_route", theme="azulejos")):
            with self.assertRaises(_RouterCalled):
                self._ask(self._service_with(text), "Fala-me da Custódia de Belém")

    def _search(self, text: str, message: str, found: dict[str, int]):
        """A pesquisa com o que a função trouxe: devolve os filtros de cada ida ao índice. `found` diz quantas
        peças há com cada categoria ("" = sem filtro)."""
        service = self._service_with(text, down=True, CHAT_ROUTER_MODE="deterministic")
        seen: list[dict] = []

        async def _retrieve_context(*, filters, **_kwargs):
            seen.append(dict(filters))
            total = found.get(str(filters.get("category") or ""), 0)
            return ("ctx" if total else ""), total, [], {"kind": "text", "filters": dict(filters), "results_total": total}

        service._retrieve_context = _retrieve_context
        try:
            self._ask(service, message)
        except _RouterCalled:
            pass
        return seen

    def test_the_type_the_visitor_said_filters_the_search(self) -> None:
        call = function_call_text("search_artworks", type="pintura", query="barcos")
        # o filtro leva o nome da categoria como o catálogo o escreve
        self.assertEqual(self._search(call, "pinturas com barcos", {"Pintura": 7}), [{"category": "Pintura"}])
        # sem nada desse tipo, procura-se outra vez sem o filtro
        self.assertEqual(self._search(call, "pinturas com barcos", {"": 3}), [{"category": "Pintura"}, {}])
        # o tipo que a mensagem não diz não filtra
        self.assertEqual(self._search(call, "peças com barcos", {"": 3}), [{}])


if __name__ == "__main__":
    unittest.main()
