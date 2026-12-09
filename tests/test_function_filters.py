"""Os campos da função na pesquisa: o material, o autor, o título, o número de inventário e o termo que o
modelo leu na mensagem passam a filtros, depois de conferidos com os dados do museu. E a abertura que nega o
que os cartões mostram. O modelo aqui é um guião; mede-se com o modelo real (scripts/medir_funcoes.py,
scripts/medir_abertura.py).

    python -m unittest tests.test_function_filters
"""
from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace

from app.schemas.chat import ChatMessageResponse, ResponseFormatObject
from app.services import enriched_fields, function_calls
from app.services.chat_service import ChatService
from app.services.author_cards import author_named, build_author_directory
from app.services.function_calls import FunctionCall
from tests.test_author_before_answer import _Flow, _Pre
from tests.test_author_card import ROWS, _AuthorGateway
from tests.test_author_only_results import LOPES, OUTROS, _card, _WithStoredSearch
from tests.test_catalogue_listings import _ListingGateway
from tests.test_tour_location import _Base, _RouterCalled, function_call_text


class TestAuthorNamed(unittest.TestCase):
    DIRECTORY = build_author_directory([
        *ROWS,
        {"id": "a:rembrandt", "name": "Rembrandt van Rijn (1606-1669)", "count": 1},
        {"id": "a:rembrandt-atr", "name": "Rembrandt van Rijn, atribuído a", "count": 1},
        {"id": "a:velho", "name": "Lucas Cranach, o Velho", "count": 1},
        {"id": "a:jovem", "name": "Lucas Cranach, o Jovem", "count": 1},
        {"id": "a:nao", "name": "Autor desconhecido", "count": 900},
    ])

    def _named(self, name: str) -> str | None:
        group = author_named(name, self.DIRECTORY)
        return group.name if group else None

    def test_every_word_of_the_name_has_to_be_in_the_authors(self) -> None:
        self.assertEqual(self._named("Gregório Lopes"), "Gregório Lopes")
        self.assertEqual(self._named("sequeira"), "Sequeira, Domingos António de")
        self.assertEqual(self._named("Soares dos Reis"), "Reis, António Soares dos")
        self.assertIsNone(self._named("Gregório Fernandes"))
        self.assertIsNone(self._named("Bosch"))
        self.assertIsNone(self._named(""))
        self.assertIsNone(self._named("desconhecido"))

    def test_the_plain_name_wins_over_the_attributions(self) -> None:
        self.assertEqual(self._named("Rembrandt"), "Rembrandt van Rijn (1606-1669)")

    def test_a_name_two_authors_share_names_neither(self) -> None:
        self.assertIsNone(self._named("Cranach"))     # o Velho e o Jovem
        self.assertIsNone(self._named("Gregório"))    # Gregório Lopes e Gregório Francisco de Queirós
        self.assertEqual(self._named("Cranach, o Velho"), "Lucas Cranach, o Velho")


class TestValuesIn(unittest.TestCase):
    def test_the_vocabulary_values_a_text_says(self) -> None:
        vocabulary = ["mármore", "prata", "prata dourada", "madeira", "pau-santo"]
        self.assertEqual(enriched_fields.values_in("mármore branco", vocabulary), ["mármore"])
        self.assertEqual(enriched_fields.values_in("prata dourada", vocabulary), ["prata", "prata dourada"])
        self.assertEqual(enriched_fields.values_in("Madeiras", vocabulary), ["madeira"])
        self.assertEqual(enriched_fields.values_in("pau-santo", vocabulary), ["pau-santo"])
        self.assertEqual(enriched_fields.values_in("cristal", vocabulary), [])


class _Gateway(_ListingGateway, _AuthorGateway):
    """O índice: o vocabulário dos materiais, as peças com cada material e as fichas com cada texto."""

    def __init__(self, *, texts: dict[tuple[str, str], list[str]] | None = None, fail: bool = False) -> None:
        _ListingGateway.__init__(self)
        _AuthorGateway.__init__(self)
        self.texts, self.fail, self.text_calls, self.inventory_docs = texts or {}, fail, [], []

    async def enriched_vocabulary(self, *, museum_id, fields):
        vocabulary = {"enr_materiais": ["marfim", "prata", "prata dourada"], "enr_tipo": ["brincos", "cruz", "pintura"]}
        return {field: vocabulary.get(field, []) for field in fields}

    async def enriched_artifact_ids(self, *, museum_id, clauses):
        (field, values), = clauses[0].items()
        return [f"enr-{value}" for value in values]

    async def artifact_ids_with_text(self, *, museum_id, text, fields, size=5000):
        self.text_calls.append((text, tuple(fields)))
        if self.fail:
            raise RuntimeError("OpenSearch em baixo")
        return list(self.texts.get((text, fields[0]), []))

    async def search_artifacts_by_inventory_candidates(self, *, inventory_numbers, **_kwargs):
        return [dict(doc) for doc in self.inventory_docs]


class _Model:
    """O modelo de pré-processamento nas duas perguntas do autor; guarda os passos pedidos."""

    def __init__(self, *, artist: str | None = "A", only: str | None = "A") -> None:
        self.artist, self.only, self.steps = artist, only, []

    async def generate(self, *, step, **_kwargs):
        self.steps.append(step)
        answer = {"ficha_do_autor": self.artist, "so_pecas_do_autor": self.only}.get(step)
        if answer is None:
            raise RuntimeError("modelo em baixo")
        return SimpleNamespace(parsed_json={"resposta": answer})


class TestFunctionScope(_Base):
    def _scope(self, call: FunctionCall | None, message: str, *, model: _Model | None = None, gateway: _Gateway | None = None,
               said: str | None = None):
        service = self._service(self._settings())
        service.preprocess_llm_service = self.model = model or _Model()
        service.opensearch_gateway = self.gateway = gateway or _Gateway()
        return asyncio.run(service._function_scope(call, message=message, museum_slug="mnaa", museum_id="mnaa", said=said))

    def test_no_function_no_filters(self) -> None:
        empty = {"ids": None, "author": None, "author_only": False, "inventory_number": None, "term": None, "read_as": {}, "only": False}
        self.assertEqual(self._scope(None, "olá"), empty)
        self.assertEqual(self._scope(FunctionCall(function_calls.SEARCH, {"query": "barcos"}), "barcos"), empty)
        self.assertEqual(self._scope(FunctionCall(function_calls.ROUTE, {"theme": "azulejos"}), "percurso de azulejos"), empty)

    def test_the_material_is_the_pieces_that_have_it(self) -> None:
        gateway = _Gateway(texts={("marfim", "search_text"): ["a1", "enr-marfim"]})
        scope = self._scope(FunctionCall(function_calls.SEARCH, {"material": "marfim"}), "esculturas em marfim", gateway=gateway)
        # o material normalizado dos campos enriquecidos e as fichas que o escrevem
        self.assertEqual(scope["ids"], {"enr-marfim", "a1"})
        self.assertEqual(scope["read_as"], {"material": {"said": "marfim", "values": ["marfim"], "pieces": 2}})
        # um material fora do vocabulário procura-se como o visitante o disse
        gateway = _Gateway(texts={("cristal", "search_text"): ["c1"]})
        scope = self._scope(FunctionCall(function_calls.SEARCH, {"material": "cristal"}), "objetos de cristal", gateway=gateway)
        self.assertEqual((scope["ids"], scope["read_as"]["material"]["values"]), ({"c1"}, []))
        # nenhuma ficha o tem: não filtra
        scope = self._scope(FunctionCall(function_calls.SEARCH, {"material": "kryptonite"}), "peças de kryptonite")
        self.assertEqual((scope["ids"], scope["read_as"]), (None, {}))

    def test_the_author_filters_when_the_visitor_wants_only_his_works(self) -> None:
        call = FunctionCall(function_calls.SEARCH, {"author": "Gregório Lopes"})
        scope = self._scope(call, "Mostra-me obras de Gregório Lopes")
        self.assertEqual((scope["author"].name, scope["author_only"]), ("Gregório Lopes", True))
        self.assertEqual(scope["read_as"], {"author": {"name": "Gregório Lopes", "only": True}})
        # o modelo já disse que é um artista (o campo `author`): só se pergunta se são só as obras dele
        self.assertEqual(self.model.steps, ["so_pecas_do_autor"])
        # «parecidas com as de…»: há ficha do autor, mas a pesquisa não filtra
        scope = self._scope(call, "Há obras parecidas com as de Gregório Lopes?", model=_Model(only="C"))
        self.assertEqual((scope["author"].name, scope["author_only"]), ("Gregório Lopes", False))
        # a pergunta falhou, ou o museu não tem esse autor: o autor decide-se depois da pesquisa, como sempre
        self.assertIsNone(self._scope(call, "Mostra-me obras de Gregório Lopes", model=_Model(only=None))["author"])
        scope = self._scope(FunctionCall(function_calls.SEARCH, {"author": "Bosch"}), "obras de Bosch")
        self.assertEqual((scope["author"], self.model.steps), (None, []))

    def test_one_piece_by_its_number_or_by_its_title(self) -> None:
        scope = self._scope(FunctionCall(function_calls.ARTWORK, {"inventory_number": "1086 Pint", "title": "Retrato"}), "Retrato (1086 Pint)")
        self.assertEqual((scope["inventory_number"], scope["ids"], self.gateway.text_calls), ("1086 Pint", None, []))
        gateway = _Gateway(texts={("Ecce Homo", "title"): ["e1", "e2"]})
        scope = self._scope(FunctionCall(function_calls.ARTWORK, {"title": "Ecce Homo"}), "Quem pintou o Ecce Homo?", gateway=gateway)
        self.assertEqual((scope["ids"], scope["read_as"]), ({"e1", "e2"}, {"title": {"said": "Ecce Homo", "pieces": 2}}))
        # nenhuma peça com esse título: a pesquisa corre como sem ele
        scope = self._scope(FunctionCall(function_calls.ARTWORK, {"title": "Custódia de Belém"}), "Fala-me da Custódia de Belém")
        self.assertEqual((scope["ids"], scope["read_as"]), (None, {}))

    def test_a_term_is_the_pieces_whose_records_speak_of_it(self) -> None:
        gateway = _Gateway(texts={("barroco", "search_text"): ["b1", "b2"], ("manuelino", "search_text"): ["m1"]})
        scope = self._scope(FunctionCall(function_calls.EXPLAIN, {"term": "barroco"}), "Fala-me do barroco", gateway=gateway)
        self.assertEqual((scope["ids"], scope["term"], scope["read_as"]), ({"b1", "b2"}, "barroco", {"term": {"said": "barroco", "pieces": 2}}))
        # as fichas dizem «manuelino», sem «estilo»
        scope = self._scope(FunctionCall(function_calls.EXPLAIN, {"term": "estilo manuelino"}), "Fala-me do estilo manuelino", gateway=gateway)
        self.assertEqual((scope["ids"], scope["term"]), ({"m1"}, "estilo manuelino"))
        # nenhuma ficha fala disso: sem filtro e sem a abertura do termo
        scope = self._scope(FunctionCall(function_calls.EXPLAIN, {"term": "astrolábio"}), "O que é um astrolábio?", gateway=gateway)
        self.assertEqual((scope["ids"], scope["term"]), (None, None))

    def test_a_term_that_names_an_author_of_the_museum(self) -> None:
        call = FunctionCall(function_calls.EXPLAIN, {"term": "Gregório Lopes"})
        scope = self._scope(call, "Quem foi Gregório Lopes?")
        self.assertEqual((scope["author"].name, scope["author_only"], scope["term"]), ("Gregório Lopes", True, None))
        # aqui o modelo ainda não disse que é um artista: pergunta-se primeiro
        self.assertEqual(self.model.steps, ["ficha_do_autor", "so_pecas_do_autor"])
        # «Quem foi a rainha D. Maria?»: há uma autora Maria, mas o nome é de uma rainha — fica um termo
        gateway = _Gateway(texts={("Maria", "search_text"): ["r1"]})
        scope = self._scope(FunctionCall(function_calls.EXPLAIN, {"term": "Maria"}), "Quem foi a rainha D. Maria?", model=_Model(artist="C"), gateway=gateway)
        self.assertEqual((scope["author"], scope["ids"], self.model.steps), (None, {"r1"}, ["ficha_do_autor"]))

    def test_a_failure_means_no_filters(self) -> None:
        scope = self._scope(FunctionCall(function_calls.EXPLAIN, {"term": "barroco"}), "Fala-me do barroco", gateway=_Gateway(fail=True))
        self.assertEqual((scope["ids"], scope["term"], scope["read_as"]), (None, None, {}))

    def test_the_pieces_join_what_already_restricts_the_search(self) -> None:
        service = self._service(self._settings())
        self.assertEqual(service._within_ids({"category": "Pintura"}, None), {"category": "Pintura"})
        self.assertEqual(service._within_ids({"category": "Pintura"}, {"b", "a"}), {"category": "Pintura", "artifact_id": ["a", "b"]})
        # com os Tesouros Nacionais ou o filtro dos campos enriquecidos: as que estão nos dois
        self.assertEqual(service._within_ids({"artifact_id": ["t1", "t2", "t3"]}, {"t3", "t1", "x"}), {"artifact_id": ["t1", "t3"]})
        self.assertEqual(service._within_ids({"artifact_id": ["t1"]}, {"x"}), {"artifact_id": ["(nenhuma)"]})


class _Chooser:
    """O modelo de pré-processamento no chat: a escolha da função e a pergunta «só as obras do autor?»; os
    outros passos ficam pelas regras."""

    def __init__(self, text: str) -> None:
        self.text, self.steps = text, []

    async def generate(self, *, message, step=None, **_kwargs):
        self.steps.append(step)
        if function_calls.CHOICE_MARKER in str(message):
            return SimpleNamespace(text=self.text)
        if step == "so_pecas_do_autor":
            return SimpleNamespace(parsed_json={"resposta": "A"})
        raise RuntimeError("modelo em baixo")


def _piece(id, title, category, *, material="", technique="", center="", years=(None, None), creators=(), **enr):
    return {"artifact_id": id, "title": title, "category": category, "support_or_material": material, "technique": technique,
            "production_center": center, "start_year": years[0], "end_year": years[1], "creator_ids": list(creators),
            "enr": {f"enr_{key}": values for key, values in enr.items()}}


# um museu pequeno: as fichas, os campos enriquecidos (que nem sempre as acompanham) e os autores do ROWS
PIECES = [
    _piece("b1", "Par de brincos", "Ourivesaria", material="Ouro fundido e cinzelado", center="Portugal", years=(1760, 1780),
           tipo=["brincos"], materiais=["ouro"], origem_pais=["Portugal"]),
    _piece("b2", "Brincos", "Ourivesaria", material="Prata fundida; gemas lapidadas", years=(1725, 1775),
           tipo=["brincos"], materiais=["prata", "gemas"]),
    _piece("b3", "Par de brincos", "Ourivesaria", material="Prata e ouro fundidos", center="Portugal", years=(1825, 1850),
           materiais=["prata", "ouro"]),
    _piece("k1", "Colar", "Ourivesaria", material="Ouro", center="Lisboa", years=(1801, 1850), tipo=["colar"]),
    _piece("c1", "Cruz processional", "Ourivesaria", material="Prata dourada", years=(1501, 1550), tipo=["cruz"], materiais=["prata dourada"]),
    _piece("c2", "Cruz", "Ourivesaria", material="Ouro; esmalte", years=(1214, 1214), tipo=["cruz"], materiais=["ouro", "esmalte"]),
    _piece("c3", "Cruz de altar", "Ourivesaria", material="Prata; cobre", years=(1601, 1700), tipo=["cruz"]),
    _piece("p1", "Adoração dos Magos", "Pintura", technique="Pintura a óleo", years=(1501, 1525), creators=["a:lopes"],
           tecnicas=["pintura a óleo"]),
    _piece("p2", "Retrato do rei", "Pintura", technique="Pintura a óleo", years=(1790, 1800), creators=["a:sequeira-1"]),
    _piece("p3", "Paisagem", "Pintura", technique="Pintura a óleo", years=(1880, 1890), creators=["a:porto"]),
    _piece("p4", "Santo António", "Pintura", technique="Pintura a têmpera", center="Sevilha", years=(1601, 1650), origem_pais=["Espanha"]),
    _piece("e1", "Santa Ana", "Escultura", material="Madeira policromada", center="Goa", years=(1601, 1700),
           materiais=["madeira"], origem_pais=["Índia"]),
    _piece("e2", "Virgem", "Escultura", material="Calcário", center="Coimbra", years=(1350, 1400), materiais=["pedra"],
           origem_pais=["Portugal"]),
    _piece("e3", "São Miguel", "Escultura", material="Madeira", center="Lisboa", years=(1650, 1700), materiais=["madeira"]),
    _piece("e4", "Busto", "Escultura", material="Mármore", center="Roma", years=(1750, 1800), origem_pais=["Itália"]),
    # fichas que não dizem o material, a origem nem as datas
    _piece("e5", "Cristo", "Escultura", technique="Baixo relevo. Vestígios de policromia."),
    _piece("p5", "Natureza-morta", "Pintura", technique="Pintura a óleo"),
]


class _Index(_Gateway):
    """O índice do museu pequeno: cada pesquisa de peças (as das ligações do pedido) lê as fichas."""

    TEXT_FIELDS = {"support_or_material.text": ("support_or_material",), "technique.text": ("technique",),
                   "production_center.text": ("production_center",), "title": ("title",),
                   "search_text": ("title", "support_or_material", "technique", "production_center")}

    def __init__(self, pieces=PIECES) -> None:
        super().__init__()
        self.pieces = {piece["artifact_id"]: piece for piece in pieces}
        self.clauses: list = []

    @staticmethod
    def _has(piece, words: str, fields) -> bool:
        from app.services.request_logic import fold
        said = f" {fold(words)} "
        return any(said in f" {fold(piece[name])} " for field in fields for name in _Index.TEXT_FIELDS[field])

    def _matches(self, piece, clause) -> bool:
        (kind, body), = clause.items()
        if kind == "term":
            (field, value), = body.items()
            return piece.get(field) == value
        if kind == "terms":
            (field, values), = body.items()
            return bool(set(piece.get(field) or []) & set(values))
        if kind == "range":
            (field, bounds), = body.items()
            value = piece.get(field)
            return value is not None and value >= bounds.get("gte", value) and value <= bounds.get("lte", value)
        if kind == "exists":
            return bool(piece.get(body["field"]))
        if kind == "multi_match":
            return self._has(piece, body["query"], body["fields"])
        if kind == "bool":
            return (all(self._matches(piece, c) for c in body.get("filter", []) + body.get("must", []))
                    and not any(self._matches(piece, c) for c in body.get("must_not", []))
                    and (not body.get("should") or any(self._matches(piece, c) for c in body["should"])))
        raise AssertionError(f"condição que o índice de teste não conhece: {clause}")

    async def artifact_ids_where(self, *, museum_id, clause, size=10000):
        self.clauses.append(clause)
        return [i for i, piece in self.pieces.items() if clause is None or self._matches(piece, clause)]

    async def enriched_vocabulary(self, *, museum_id, fields):
        return {field: sorted({v for piece in self.pieces.values() for v in piece["enr"].get(field, [])}) for field in fields}

    async def enriched_artifact_ids(self, *, museum_id, clauses):
        return [i for i, piece in self.pieces.items()
                if all(set(piece["enr"].get(field, [])) & set(values) for clause in clauses for field, values in clause.items())]

    async def artifact_ids_with_text(self, *, museum_id, text, fields, size=5000):
        return [i for i, piece in self.pieces.items() if self._has(piece, text, fields)]

    async def artifact_ids_with_title_start(self, *, museum_id, starts, size=10000):
        from app.services.request_logic import fold
        return [i for i, piece in self.pieces.items() if any(f"{fold(piece['title'])} ".startswith(f"{fold(start)} ") for start in starts)]

    async def fetch_artifacts_by_ids(self, *, artifact_ids, **_kwargs):
        return [dict(self.pieces[i]) for i in artifact_ids if i in self.pieces]


class TestLogic(TestFunctionScope):
    """«e», «ou», «só/apenas» e «sem/exceto/que não sejam» em todos os campos (docs/e-ou-so-sem.md): as peças que o
    pedido quer, conferidas no museu pequeno. «e apenas de prata» depois de cruzes de ouro mostrava a cruz de ouro de
    1214 (2026-12-09)."""

    def _ids(self, message: str, **args) -> set[str] | None:
        return self._scope(FunctionCall(function_calls.SEARCH, args), message, gateway=_Index())["ids"]

    def test_or_in_every_field(self) -> None:
        self.assertEqual(self._ids("Mostra-me brincos de ouro ou prata", material="ouro", query="brincos"), {"b1", "b2", "b3"})
        self.assertEqual(self._ids("Mostra-me cruzes de ouro ou de prata dourada", query="cruzes"), {"c1", "c2"})
        self.assertEqual(self._ids("esculturas portuguesas ou indianas", type="escultura"), {"e1", "e2", "e3"})
        self.assertEqual(self._ids("pinturas do século XVI ou XVII", type="pintura"), {"p1", "p4"})
        self.assertEqual(self._ids("Mostra-me pinturas ou esculturas do século XVIII", type="pintura"), {"p2", "e4"})

    def test_and_in_materials_wants_both_when_there_are(self) -> None:
        self.assertEqual(self._ids("Mostra-me brincos de ouro e prata", query="brincos"), {"b3"})
        # nenhuma cruz tem ouro e prata dourada: as de um e as do outro
        self.assertEqual(self._ids("cruzes de ouro e prata dourada", query="cruzes"), {"c1", "c2"})

    def test_and_between_types_is_both_kinds(self) -> None:
        self.assertEqual(self._ids("Mostra-me brincos e colares de ouro", query="brincos colares"), {"b1", "b3", "k1"})

    def test_without(self) -> None:
        # «sem» só conta com as fichas que dizem o campo: o Cristo (e5) não diz o material nem a origem, e a
        # natureza-morta (p5) não tem datas; não passam por «não é de madeira», «não é portuguesa», «não é do XVI»
        self.assertEqual(self._ids("esculturas que não sejam de madeira", type="escultura", material="madeira"), {"e2", "e4"})
        self.assertEqual(self._ids("Há esculturas que não sejam portuguesas?", type="escultura"), {"e1", "e4"})
        self.assertEqual(self._ids("pinturas que não sejam do século XVI", type="pintura"), {"p2", "p3", "p4"})
        self.assertEqual(self._ids("brincos sem pedras", query="brincos"), {"b1", "b3"})

    def test_only(self) -> None:
        # a prata sem outro metal: c3 também é de cobre; a prata dourada é prata
        self.assertEqual(self._ids("Encontra cruzes apenas de prata", material="prata", query="cruzes"), {"c1"})
        # «só portuguesas»: nenhuma outra origem; Lisboa e Coimbra são Portugal
        self.assertEqual(self._ids("Mostra-me só esculturas portuguesas", type="escultura"), {"e2", "e3"})
        # as datas cabem inteiras no século
        self.assertEqual(self._ids("peças só do século XVII", query="peças"), {"c3", "e1", "e3", "p4"})
        # só brincos: sem as peças parecidas
        scope = self._scope(FunctionCall(function_calls.SEARCH, {"query": "brincos"}), "Mostra-me só brincos", gateway=_Index())
        self.assertEqual((scope["ids"], scope["only"]), ({"b1", "b2", "b3"}, True))

    def test_the_follow_up_message_wins_over_the_completed_request(self) -> None:
        # o modelo completou «e apenas de prata» como «Encontra cruzes de prata»: o «apenas» do visitante conta
        call = FunctionCall(function_calls.SEARCH, {"material": "prata", "query": "cruzes"})
        scope = self._scope(call, "Encontra cruzes de prata", said="e apenas de prata", gateway=_Index())
        self.assertEqual(scope["ids"], {"c1"})

    def test_without_a_function_only_without_and_only_filter(self) -> None:
        # o modelo escreveu uma função que não existe para «Há esculturas que não sejam portuguesas?»
        self.assertEqual(self._scope(None, "Há esculturas que não sejam portuguesas?", gateway=_Index())["ids"], {"e1", "e4"})
        self.assertEqual(self._scope(None, "Mostra-me só brincos", gateway=_Index())["ids"], {"b1", "b2", "b3"})
        # «ou» e «e» sem função não filtram: podem ser uma pergunta sobre as duas coisas
        self.assertIsNone(self._scope(None, "Qual a diferença entre pintura a óleo e têmpera?", gateway=_Index())["ids"])
        self.assertIsNone(self._scope(None, "brincos de ouro ou prata", gateway=_Index())["ids"])

    def test_only_nothing_found_is_the_answer(self) -> None:
        scope = self._scope(FunctionCall(function_calls.SEARCH, {"query": "brincos"}), "brincos só de ouro do século XIX", gateway=_Index())
        self.assertEqual((scope["ids"], scope["only"]), (set(), True))

    def test_authors_joined(self) -> None:
        call = FunctionCall(function_calls.SEARCH, {"author": "Gregório Lopes e Sequeira", "query": "obras"})
        scope = self._scope(call, "obras de Gregório Lopes e de Sequeira", gateway=_Index())
        self.assertEqual(scope["ids"], {"p1", "p2"})
        self.assertIsNone(scope["author"])   # os dois já estão nas peças
        call = FunctionCall(function_calls.SEARCH, {"author": "Silva Porto", "type": "pintura"})
        scope = self._scope(call, "pinturas que não sejam de Silva Porto", gateway=_Index())
        self.assertEqual(scope["ids"], {"p1", "p2", "p4", "p5"})   # sem autor na ficha também não é dele

    def test_one_author_stays_with_the_author_step(self) -> None:
        call = FunctionCall(function_calls.SEARCH, {"author": "Gregório Lopes", "query": "obras"})
        scope = self._scope(call, "Mostra-me só as obras de Gregório Lopes", gateway=_Index())
        self.assertEqual((scope["ids"], scope["author"].name, scope["author_only"]), (None, "Gregório Lopes", True))

    def test_nothing_to_join_changes_nothing(self) -> None:
        self.assertIsNone(self._ids("Mostra-me cruzes de prata", query="cruzes"))
        # o material da função filtra como sempre; a pergunta com «não» não tira nada
        scope = self._scope(FunctionCall(function_calls.SEARCH, {"material": "ouro", "query": "brincos"}), "Não tens brincos de ouro?",
                            gateway=_Index())
        self.assertEqual((scope["ids"], scope["only"], "logic" in scope["read_as"]), ({"b1", "b3", "k1", "c2"}, False, False))

    def test_origin_the_records_do_not_say_does_not_filter(self) -> None:
        # das 4 pinturas, só uma diz a origem: «pinturas portuguesas ou espanholas» fica com a pesquisa por palavras
        scope = self._scope(FunctionCall(function_calls.SEARCH, {"type": "pintura"}), "pinturas portuguesas ou espanholas", gateway=_Index())
        self.assertIsNone(scope["ids"])
        self.assertEqual(scope["read_as"]["origin_unknown"], {"pieces": 5, "with_origin": 1})

    def test_the_log_and_the_search(self) -> None:
        scope = self._scope(FunctionCall(function_calls.SEARCH, {"type": "pintura"}), "pinturas do século XVI ou XVII", gateway=_Index())
        self.assertEqual(ChatService._function_filter_parts("Pintura", scope["read_as"])[-1],
                         "ligações «tipo: pintura · epoca: 1501:1600 ou 1601:1700»: 2 peças")
        # o tipo e as datas já estão nas peças: a categoria e os anos da pesquisa não filtram outra vez
        self.assertEqual((scope["drop_category"], scope["dates_in_ids"]), (True, True))
        # a origem que as fichas não dizem também se escreve
        scope = self._scope(FunctionCall(function_calls.SEARCH, {"type": "pintura"}), "pinturas portuguesas ou espanholas", gateway=_Index())
        self.assertEqual(ChatService._function_filter_parts("Pintura", scope["read_as"])[-1],
                         "origem: só 1 de 5 peças a dizem nas fichas, não filtra")

    def test_a_failure_leaves_the_rest(self) -> None:
        class Broken(_Index):
            async def artifact_ids_where(self, **_kwargs):
                raise RuntimeError("OpenSearch em baixo")
        call = FunctionCall(function_calls.SEARCH, {"author": "Gregório Lopes"})
        scope = self._scope(call, "obras do século XVI ou XVII de Gregório Lopes", gateway=Broken())
        self.assertEqual(scope["author"].name, "Gregório Lopes")
        self.assertNotIn("logic", scope["read_as"])


class TestInTheSearch(_Base):
    def _search(self, text: str, message: str, *, gateway: _Gateway | None = None, found=lambda call: 5):
        """As idas à pesquisa com o que a função trouxe: [{"filters", "only_ids", "inventory_number"}]."""
        service = self._service(self._settings(CHAT_ROUTER_MODE="deterministic"))
        service.preprocess_llm_service = _Chooser(text)
        service.opensearch_gateway = gateway or _Gateway()
        seen: list[dict] = []

        async def _retrieve_context(*, filters, only_ids=None, inventory_number=None, **_kwargs):
            seen.append({"filters": dict(filters), "only_ids": only_ids, "inventory_number": inventory_number})
            total = found(seen[-1])
            return ("ctx" if total else ""), total, [], {"kind": "text", "filters": dict(filters), "results_total": total}

        service._retrieve_context = _retrieve_context
        try:
            asyncio.run(service.handle_message(self._request(message, museum_slug="mnaa", museum_id="mnaa")))
        except _RouterCalled:
            pass
        return seen

    def test_the_material_and_the_type_filter_together(self) -> None:
        call = function_call_text("search_artworks", type="escultura", material="marfim", query="esculturas em marfim")
        seen = self._search(call, "esculturas em marfim")
        self.assertEqual(seen, [{"filters": {"category": "Escultura"}, "only_ids": {"enr-marfim"}, "inventory_number": None}])

    def test_nothing_with_the_fields_of_the_function_searches_again_without_them(self) -> None:
        call = function_call_text("search_artworks", type="escultura", material="marfim", query="esculturas em marfim")
        seen = self._search(call, "esculturas em marfim", found=lambda call: 0 if call["only_ids"] else 3)
        self.assertEqual(seen[1:], [{"filters": {}, "only_ids": None, "inventory_number": None}])

    def test_with_a_connective_nothing_found_is_the_answer(self) -> None:
        # com as ligações a pesquisa não volta a correr sem os filtros: as peças parecidas não enchem os cartões
        call = function_call_text("search_artworks", type="escultura", query="esculturas de ouro ou de prata")
        seen = self._search(call, "esculturas de ouro ou de prata", found=lambda call: 0 if call["only_ids"] is not None else 3, gateway=_Index())
        self.assertEqual(seen, [{"filters": {}, "only_ids": set(), "inventory_number": None}])

    def test_the_author_goes_in_the_filters(self) -> None:
        seen = self._search(function_call_text("search_artworks", author="Gregório Lopes", query="obras"), "Mostra-me obras de Gregório Lopes")
        self.assertEqual(seen, [{"filters": {"creator_ids": ["a:lopes"]}, "only_ids": None, "inventory_number": None}])

    def test_one_piece_by_its_number_and_by_its_title(self) -> None:
        seen = self._search(function_call_text("get_artwork", title="1086 Pint"), "1086 Pint")
        self.assertEqual(seen, [{"filters": {}, "only_ids": None, "inventory_number": "1086 Pint"}])
        gateway = _Gateway(texts={("Ecce Homo", "title"): ["e1", "e2"]})
        seen = self._search(function_call_text("get_artwork", title="Ecce Homo"), "Quem pintou o Ecce Homo?", gateway=gateway)
        self.assertEqual(seen, [{"filters": {}, "only_ids": {"e1", "e2"}, "inventory_number": None}])

    def test_a_term_restricts_the_search_to_the_records_that_speak_of_it(self) -> None:
        gateway = _Gateway(texts={("barroco", "search_text"): ["b1", "b2"]})
        seen = self._search(function_call_text("explain_term", term="barroco"), "Fala-me do barroco", gateway=gateway)
        self.assertEqual(seen, [{"filters": {}, "only_ids": {"b1", "b2"}, "inventory_number": None}])


class TestInTheLog(TestInTheSearch):
    """O registo diz a função, os campos e o que eles filtraram, e o deploy/amalia_logs.sh mostra-o por extenso."""

    def _logged(self, text: str, message: str, **kwargs) -> tuple[str, str, str]:
        """(as linhas do backend, o pedido como o visualizador o mostra, a linha dele no índice)."""
        from tests.test_amalia_logs import V, _Capture, _load, _render

        with _Capture() as capture:
            self._search(text, message, **kwargs)
        request = _load(capture.text)[0]["rid123"]
        return capture.text, _render(request), V.Renderer(V.Style(False), full=False, width=160).index_line(request)

    def test_the_function_and_its_fields_are_written_out(self) -> None:
        call = function_call_text("search_artworks", type="escultura", material="marfim", query="esculturas em marfim")
        raw, shown, index = self._logged(call, "esculturas em marfim")
        self.assertIn("chat.function_choice", raw)
        self.assertIn("function=search_artworks fields='type=escultura · material=marfim · query=esculturas em marfim'", raw)
        self.assertNotIn("dict(len=", raw)
        self.assertIn("função: search_artworks · type=escultura · material=marfim · query=esculturas em marfim", shown)
        self.assertIn("filtros da função: tipo Escultura · material «marfim»: 1 peça → 5 resultados", shown)
        self.assertIn("função search_artworks", shown.splitlines()[2])  # no cabeçalho do pedido
        self.assertIn("search_artworks", index)

    def test_a_field_the_check_took_out_is_said_with_what_the_model_wrote(self) -> None:
        call = function_call_text("search_artworks", type="pintura", author="Rembrandt", query="barcos")
        _raw, shown, _index = self._logged(call, "pinturas com barcos")
        self.assertIn("função: search_artworks · type=pintura · query=barcos", shown)
        self.assertIn("campos que a conferência tirou: author=Rembrandt", shown)
        self.assertIn("o modelo escreveu: search_artworks · type=pintura · author=Rembrandt · query=barcos", shown)

    def test_no_function_is_said_too(self) -> None:
        raw, shown, index = self._logged("Não sei que função usar.", "pinturas com barcos")
        self.assertIn("function=none", raw)
        self.assertIn("função: nenhuma serviu", shown)
        self.assertIn("o modelo escreveu: (texto, sem função) Não sei que função usar.", shown)
        self.assertIn(" —  ", index)

    def test_the_filters_that_found_nothing_are_named(self) -> None:
        call = function_call_text("search_artworks", type="escultura", material="marfim", query="esculturas em marfim")
        _raw, shown, _index = self._logged(call, "esculturas em marfim", found=lambda call: 0 if call["only_ids"] else 3)
        self.assertIn("nada com os filtros da função (tipo Escultura · material «marfim»: 1 peça): a pesquisa repete-se sem eles", shown)
        self.assertNotIn("filtros da função:", shown)

    def test_the_author_the_title_and_the_term(self) -> None:
        call = function_call_text("search_artworks", author="Gregório Lopes", query="obras")
        self.assertIn("filtros da função: autor Gregório Lopes: só as obras dele → 5 resultados",
                      self._logged(call, "Mostra-me obras de Gregório Lopes")[1])
        gateway = _Gateway(texts={("Ecce Homo", "title"): ["e1", "e2"]})
        shown = self._logged(function_call_text("get_artwork", title="Ecce Homo"), "Quem pintou o Ecce Homo?", gateway=gateway)[1]
        self.assertIn("função: get_artwork · title=Ecce Homo", shown)
        self.assertIn("filtros da função: título «Ecce Homo»: 2 peças → 5 resultados", shown)
        gateway = _Gateway(texts={("barroco", "search_text"): ["b1", "b2"]})
        shown = self._logged(function_call_text("explain_term", term="barroco"), "Fala-me do barroco", gateway=gateway)[1]
        self.assertIn("filtros da função: termo «barroco»: 2 peças → 5 resultados", shown)

    def test_the_inventory_number_says_whether_the_record_was_found(self) -> None:
        shown = self._logged(function_call_text("get_artwork", title="1086 Pint"), "1086 Pint")[1]
        self.assertIn("função: get_artwork · inventory_number=1086 Pint", shown)
        self.assertIn("número de inventário «1086 Pint»: nenhuma ficha com esse número", shown)


class TestInventoryNumberOfTheFunction(_Base):
    def _fetch(self, docs: list[dict], message: str, number: str | None):
        service = self._service(self._settings())
        service.opensearch_gateway = _Gateway()
        service.opensearch_gateway.inventory_docs = docs
        return asyncio.run(service._retrieve_inventory_context(museum_slug="mnaa", museum_id="mnaa", raw_query=message, inventory_number=number))

    def test_the_record_with_exactly_that_number(self) -> None:
        docs = [{"artifact_id": "a", "inventory_number": "1086 Pint", "title": "Retrato"}, {"artifact_id": "b", "inventory_number": "1086 Our", "title": "Salva"}]
        _context, total, found, request = self._fetch(docs, "1086 Pint", "1086 Pint")
        self.assertEqual((total, [doc["artifact_id"] for doc in found], request["kind"], request["inventory_candidates"]),
                         (1, ["a"], "inventory", ["1086 Pint"]))

    def test_without_the_exact_record_the_number_of_the_function_is_not_used(self) -> None:
        # «parecidos» seriam outra peça: a mensagem segue para a pesquisa
        self.assertIsNone(self._fetch([{"artifact_id": "b", "inventory_number": "1086 Our"}], "De quando é a 1086 Pint?", "1086 Pint"))
        self.assertIsNone(self._fetch([], "olá", None))


class _Opener:
    """O modelo de pré-processamento na abertura: responde pela ordem dada; guarda os pedidos."""

    def __init__(self, *openings: str) -> None:
        self.openings, self.prompts = list(openings), []

    async def generate(self, *, message, response_format=ResponseFormatObject(type="json_object"), **_kwargs):
        self.prompts.append(str(message))
        reply = {"abertura": self.openings.pop(0)}
        return SimpleNamespace(text=json.dumps(reply), parsed_json=reply, finish_reason="stop", model="pre", response_format=response_format)


class TestOpening(_Base):
    CARDS = "[doc_1] Título: Biombo | Inventário: 1560 Mov\n    Centro de fabrico: Japão"

    def _opening(self, *openings: str, term: str | None = None, language: str = "pt"):
        service = self._service(self._settings())
        service.preprocess_llm_service = self.model = _Opener(*openings)
        return asyncio.run(service._draft_opening(user_message="Tens biombos japoneses?", cards_text=self.CARDS, language=language, term=term))

    def test_an_opening_that_answers_is_kept(self) -> None:
        self.assertEqual(self._opening("São biombos japoneses do século XVII."), ("São biombos japoneses do século XVII.", {}))
        self.assertEqual(len(self.model.prompts), 1)
        self.assertIn("«Tens biombos japoneses?»", self.model.prompts[0])

    def test_an_opening_that_denies_what_the_cards_show_is_asked_again_without_the_request(self) -> None:
        denied = "Não temos biombos japoneses, mas temos outros tipos de mobiliário."
        written, info = self._opening(denied, "Estes biombos são peças de mobiliário japonês do século XVII.")
        self.assertEqual((written, info), ("Estes biombos são peças de mobiliário japonês do século XVII.", {"asked_again": denied}))
        # o segundo pedido não leva o pedido do visitante: diz só o que as peças são
        self.assertNotIn("biombos japoneses?", self.model.prompts[1])
        self.assertIn("não digas o que não são nem o que falta", self.model.prompts[1])
        for denied in ("Não existem retratos de mulheres de preto.", "Não há cobras em nenhuma das peças.", "There are no Japanese screens here."):
            self.assertTrue(self._opening(denied, "São retratos.")[1]["asked_again"], denied)

    def test_denying_twice_leaves_the_stock_sentence(self) -> None:
        self.assertEqual(self._opening("Não temos biombos japoneses.", "Não há biombos japoneses nestas peças.")[0], "")

    def test_a_term_is_answered_with_what_the_records_say_about_it(self) -> None:
        written, info = self._opening("Um biombo é um painel articulado de várias folhas.", term="biombo")
        self.assertEqual((written, info), ("Um biombo é um painel articulado de várias folhas.", {"opening_term": "biombo"}))
        # as regras, fixas, primeiro; o termo e a pergunta vão depois das fichas, na mensagem do utilizador
        rules, _, data = self.model.prompts[0].partition("\n\nFICHAS:\n")
        self.assertIn("TERMO: «biombo»\nPERGUNTA DO VISITANTE: «", data)
        self.assertNotIn("biombo", rules)
        self.assertIn("não expliques com o que sabes de memória", self.model.prompts[0])
        self._opening("A screen is a folding panel.", term="screen", language="en")
        self.assertIn("TERM: «screen»\nVISITOR'S QUESTION: «", self.model.prompts[0])


class TestAuthorOfTheFunction(_WithStoredSearch):
    """O autor veio no campo `author` e a pesquisa já filtrou por ele: depois da pesquisa não há perguntas."""

    def _before_answer(self, first_page: list[dict], *, only: bool):
        class _Silent:
            prompts: list = []

            async def generate(self, **kwargs):
                self.prompts.append(kwargs)
                raise AssertionError("o modelo não pode ser chamado")

        self.model = _Silent()
        service = self._service_with(self.model, first_page)
        payload = self._request("Mostra-me obras de Gregório Lopes.", museum_slug="mnaa", museum_id="mnaa", conversation_id="c1")
        stored = asyncio.run(service._handle_message_routed(payload))
        provisional = ChatMessageResponse(**{**stored.model_dump(), "reply": "", "query_id": "q1"})
        group = author_named("Gregório Lopes", asyncio.run(service._author_directory(museum_slug="mnaa", museum_id="mnaa")))
        return asyncio.run(service._author_before_answer(
            payload, provisional, group=group, group_only=only, group_message="Mostra-me obras de Gregório Lopes.",
        ))

    def test_the_card_and_only_his_pieces_without_asking_the_model(self) -> None:
        result = self._before_answer(LOPES[:8], only=True)
        self.assertEqual((result["author"].name, result["applied"], self.model.prompts), ("Gregório Lopes", True, []))
        self.assertEqual([card.artifact_id for card in result["response"].artifact_results], [doc["artifact_id"] for doc in LOPES[:8]])
        self.assertEqual(result["response"].results_total, 19)

    def test_when_it_is_not_only_his_works_the_card_goes_and_the_cards_stay(self) -> None:
        page = [LOPES[0], OUTROS[0], LOPES[1]]
        result = self._before_answer(page, only=False)
        self.assertEqual((result["author"].name, result["applied"], self.model.prompts), ("Gregório Lopes", False, []))
        self.assertEqual(len(result["response"].artifact_results), 3)

    def test_no_card_when_none_of_the_pieces_is_his(self) -> None:
        result = self._before_answer(OUTROS[:3], only=False)
        self.assertEqual((result["author"], result["applied"]), (None, False))


class _PreWithFunction(_Pre):
    """Como _Pre, mas a escolha da função responde com a chamada dada."""

    def __init__(self, call: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self.call = call

    async def generate(self, *, message, **kwargs):
        if function_calls.CHOICE_MARKER in str(message):
            return SimpleNamespace(text=self.call)
        return await super().generate(message=message, **kwargs)


class TestAuthorFlow(_Flow):
    """De ponta a ponta: com o autor no campo da função, o modelo é chamado uma vez pelo autor, e não três."""

    def test_one_question_about_the_author_instead_of_three(self) -> None:
        pre = _PreWithFunction(function_call_text("search_artworks", author="Gregório Lopes", query="obras"), cards=[])
        service, _llm = self._flow(pre)
        response, _streamed = self._ask(service)
        # só os dele, com a ficha do autor e os números do catálogo
        self.assertEqual([card.artifact_id for card in response.artifact_results], [f"l{n}" for n in range(1, 9)])
        self.assertEqual((response.author.name, response.results_total), ("Gregório Lopes", 19))
        self.assertTrue(response.reply.startswith("O museu tem 19 peças de Gregório Lopes."), response.reply)
        # «só as obras dele?» pergunta-se antes da pesquisa; «é o nome de um artista?» e a escolha dos cartões
        # (que aqui diria «nenhum») já não se fazem
        self.assertEqual((pre.asked("é o nome de quê?"), pre.asked("[doc_1]")), (0, 0))
        self.assertEqual(len(pre.prompts), 1)

    def test_without_the_function_the_three_questions_are_asked_as_before(self) -> None:
        pre = _Pre(cards=[f"doc_{n}" for n in range(1, 9)])
        service, _llm = self._flow(pre)
        response, _streamed = self._ask(service)
        self.assertEqual(response.author.name, "Gregório Lopes")
        self.assertEqual((pre.asked("é o nome de quê?"), pre.asked("[doc_1]"), len(pre.prompts)), (1, 1, 3))


if __name__ == "__main__":
    unittest.main()
