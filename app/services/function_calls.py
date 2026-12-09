"""As funções que o modelo de texto pode pedir, e a leitura do que ele pede.

O AMALIA-S-9B-1226-DPO foi treinado a pedir funções num formato próprio (está no
`chat_template.jinja` do modelo): as funções vão em `tools` e o modelo responde com
`<tool_call><function=nome><parameter=campo>valor</parameter></function></tool_call>`.
Aqui estão as sete funções do Património 360, a instrução, a leitura dessa resposta e a
conferência dos campos contra a mensagem. Quem executa cada função é o serviço do chat.

Os nomes das funções e dos campos estão em inglês, as descrições e os valores em português:
com os nomes em português o modelo escreveu mal o nome de uma função em 3 de 26 chamadas, e
em inglês em nenhuma de mais de 600. As redações foram medidas a 2026-12-07 com o modelo real
(docs/funcoes-no-chat.md); qualquer alteração repete a medição (scripts/medir_funcoes.py).

Nada na geração obriga o modelo a respeitar os valores permitidos: obrigar a resposta a um
JSON piorou muito a escolha da função. Por isso `check` confere tudo o que chega.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.prompts.parts import SplitPrompt
from app.services.catalogue_analytics import fold, mentions_tour_scope, names_something

SEARCH, COUNT, LIST, ARTWORK, EXPLAIN, ROUTE, INFO, SMALL_TALK = (
    "search_artworks", "count_artworks", "list_values", "get_artwork", "explain_term", "plan_route", "museum_info", "small_talk",
)
NAMES = (SEARCH, COUNT, LIST, ARTWORK, EXPLAIN, ROUTE, INFO, SMALL_TALK)
# valor de `field` em list_values -> letra de LISTING_FACETS (catalogue_analytics)
LISTING_LETTERS = {"authors": "B", "types": "C", "materials": "D", "techniques": "E", "origins": "F", "periods": "G", "styles": "H"}
# Uma listagem é uma pergunta geral pelo que existe, e diz o que quer listado: sem uma destas palavras na
# mensagem (sem acentos), a escolha do modelo não chega («Fala-me do barroco» ia para a lista dos estilos).
# Os estilos só no plural: «de que estilo é», «o estilo manuelino» falam de uma peça ou de um estilo.
_LISTING_WORDS = {
    "authors": r"autor(?:es|a|as)?|artistas?|pintor(?:es|a|as)?|escultor(?:es|a|as)?|criador(?:es|a|as)?|mestres?|authors?|artists?|makers?|painters?|sculptors?|creators?",
    "types": r"tipos?|categorias?|generos?|colecoes|classes?|especies?|variedades?|kinds?|types?|categories|category|sorts?|collections",
    "materials": r"materia(?:l|is)|materials?|feit[ao]s?|made",
    "techniques": r"tecnicas?|techniques?",
    "origins": r"pais(?:es)?|origem|origens|loca(?:l|is)|lugar(?:es)?|onde|centros?|regioes|countr(?:y|ies)|where|origins?|places?|proveniencias?|vem|vieram|come",
    "periods": r"epocas?|seculos?|periodos?|periods?|centur(?:y|ies)|eras?|ages?|datas?|quando|when|cronologia|anos",
    "styles": r"estilos|styles|correntes|movimentos|movements",
}
# A mensagem aponta para uma peça («esta», «este quadro», «dela»): não é uma pergunta geral.
# «neste museu» e «nesta visita» não apontam para peça nenhuma.
_POINTS_AT = re.compile(
    r"\b(?:[dn]?est[ea]s?|[dn]?ess[ea]s?|[dn]?aquel[ea]s?|isto|isso|aquilo|[dn]?el[ea]s?|this|that|these|those|it|its)\b"
    r"(?!\s+(?:museu|visita|colecao|coleccao|acervo|tour|casa|instituicao|espaco|sitio|museum|collection|visit|place)\b)"
)
# Conversa e informações práticas: também só com a palavra na mensagem. Com mensagens reais (2026-12-07) o
# modelo disse «despedida» a «salva», «saudação» a «What is this?» e «fora do tema» a «O que é um biombo?» e a
# «Quem foi D. Sebastião?»: «fora do tema» não tem palavra que o confirme, e por isso não se usa.
_SMALL_TALK_WORDS = {
    "greeting": r"ola|oi|boas|viva|bom dia|boa tarde|boa noite|hello|hi|hey|good morning|good afternoon|good evening",
    "thanks": r"obrigad[oa]s?|agradec\w+|thanks|thank you|thx",
    "goodbye": r"adeus|tchau|xau|ate logo|ate ja|ate breve|ate a proxima|ate amanha|bye|goodbye|see you",
}
_INFO_WORDS = (
    r"horarios?|horas|abre|abrem|abertos?|aberta|fecha|fecham|fechad[oa]s?|encerra\w*|bilhetes?|bilheteira|ingressos?|precos?|custa|custam|"
    r"gratuit\w+|gratis|pagar|paga se|morada|endereco|localizacao|onde fica|como chegar|como chego|contactos?|telefone|telemovel|email|e mail|"
    r"loja|cafetaria|cafe|restaurante|bar|estacionamento|parque|wc|casa de banho|acessibilidade|cadeira de rodas|bengaleiro|"
    r"opening|hours|open|opens|closed?|closes|tickets?|prices?|cost|costs|free|address|where is|directions|phone|contact|shop|parking|toilets?|restroom|wheelchair"
)
TOPICS = ("opening_hours", "tickets", "location", "contacts", "services", "other")
KINDS = ("greeting", "thanks", "goodbye", "off_topic")   # o que o modelo pode dizer; «off_topic» não se usa (ver _SMALL_TALK_WORDS)
# a marca por que os modelos falsos dos testes reconhecem este pedido
CHOICE_MARKER = "escolhes UMA função"

_PT = "Escreve o valor em português, com as palavras do visitante."
# Como o visitante diz cada categoria do catálogo (a chave é a do índice, sem acentos). Uma categoria
# que não esteja aqui reconhece-se pelo próprio nome, no singular ou no plural.
_TYPE_WORDS: dict[str, tuple[str, ...]] = {
    "pintura": ("pintura", "pinturas", "quadro", "quadros", "painting", "paintings"),
    "escultura": ("escultura", "esculturas", "estatua", "estatuas", "sculpture", "sculptures", "statue", "statues"),
    "desenho": ("desenho", "desenhos", "drawing", "drawings"),
    "gravura": ("gravura", "gravuras", "engraving", "engravings"),
    "mobiliario": ("mobiliario", "movel", "moveis", "furniture"),
    "ceramica": ("ceramica", "ceramicas", "ceramic", "ceramics"),
    "texteis": ("textil", "texteis", "tecido", "tecidos", "textile", "textiles"),
    "vidros": ("vidro", "vidros", "glass"),
    "ourivesaria": ("ourivesaria",),
    "traje": ("traje", "trajes", "costume", "costumes"),
    "brinquedos": ("brinquedo", "brinquedos", "toy", "toys"),
    "fotografia": ("fotografia", "fotografias", "photograph", "photographs"),
}
# os exemplos da descrição do campo `type`, só para as categorias que o museu tem
_TYPE_EXAMPLES: tuple[tuple[str, str], ...] = (
    ("pintura", "«pinturas» ou «quadros»"), ("escultura", "«esculturas» ou «estátuas»"), ("desenho", "«desenhos»"),
    ("gravura", "«gravuras»"), ("mobiliario", "«móveis»"), ("texteis", "«tecidos»"), ("ceramica", "«cerâmicas»"),
    ("traje", "«trajes»"), ("brinquedos", "«brinquedos»"),
)
_NOT_A_TYPE = frozenset({"", "diversos"})


def type_words(category: str) -> tuple[str, ...]:
    """As palavras (sem acentos) por que um visitante diz esta categoria."""
    known = _TYPE_WORDS.get(category)
    if known:
        return known
    return tuple(dict.fromkeys((category, category + "s", category[:-1] if category.endswith("s") else category)))


def usable_categories(values: list[tuple[str, int]], *, minimum: int = 5, limit: int = 16) -> list[str]:
    """As categorias do museu que entram como valores de `type`: as que têm peças que cheguem."""
    keys: list[str] = []
    for label, count in values:
        key = fold(label)
        if key in _NOT_A_TYPE or int(count or 0) < minimum or key in keys:
            continue
        keys.append(key)
    return keys[:limit]


def _function(name: str, description: str, properties: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": list(required), "additionalProperties": False}}}


def _type_description(categories: list[str]) -> str:
    examples = "; ".join(f"{words} → {key}" for key, words in _TYPE_EXAMPLES if key in categories)
    with_theme = " («pinturas de flores» → pintura)" if "pintura" in categories else ""
    return (
        "O tipo de peça. Vê se o pedido tem a palavra de um destes tipos, no singular ou no plural"
        + (f" ({examples})" if examples else "") + ". "
        f"Se tem, preenche SEMPRE, quer o pedido tenha também um tema{with_theme}, quer não diga mais nada. Se não tem, NÃO "
        "incluas este campo: «peças», «objetos», «obras», «retratos» e os nomes de objetos («relógios», «caixas», «leques») não "
        "são tipos, e nunca se escolhe o tipo mais parecido."
    )


def build_tools(categories: list[str]) -> list[dict[str, Any]]:
    """As oito funções, com os tipos de peça que este museu tem. Sem categorias, o campo `type` não vai."""
    filters: dict[str, Any] = {}
    if categories:
        filters["type"] = {"type": "string", "enum": list(categories), "description": _type_description(categories)}
    filters.update({
        "author": {"type": "string", "description": "O nome do artista, sempre que o pedido tem o nome de uma pessoa que fez as peças («obras de Rafael» → Rafael). Só o nome. Sem nome de artista, não incluas este campo."},
        "century": {"type": "integer", "description": "O século em número, sempre que o pedido diz um século («século XVI» → 16). Sem século, não incluas este campo."},
        "material": {"type": "string", "description": "O material de que as peças são feitas, sempre que o pedido o nomeia («de prata», «em marfim», «de madeira» → prata, marfim, madeira). Só o material, numa ou duas palavras. Sem material, não incluas este campo. " + _PT},
        "in_tour_only": {"type": "boolean", "description": "Só existe com o valor true, e só quando o pedido tem as palavras «nesta visita», «na visita virtual» ou «na tour». Em todos os outros pedidos não incluas este campo."},
    })
    query = {"type": "string", "description": (
        "O pedido do visitante em poucas palavras, como ele o disse (por exemplo: barcos, colares de pérolas, biombos japoneses). "
        "Pôr uma palavra aqui não te dispensa de preencher o campo dela: se o pedido nomeia um tipo, um autor, um século ou um "
        "material, esse campo tem de ir também. " + _PT)}
    return [
        _function(
            SEARCH,
            "Procura peças do acervo para mostrar ao visitante. É a função para quase todos os pedidos: usa-a quando o visitante quer ver ou "
            "encontrar peças e as descreve por um tema, um tipo, um autor, um material ou uma época, sem dizer o título de uma peça concreta "
            "(«Mostra-me esculturas de santos», «desenhos do século XVII», «obras de Rafael»), e quando pergunta se o museu tem alguma coisa "
            "ou que peças há de uma coisa concreta («Tens relógios?», «Que pinturas de Rafael há?»).",
            {**filters, "query": query}, ("query",),
        ),
        _function(COUNT, "Conta peças do acervo. Usa quando o visitante pergunta quantas há («Quantas pinturas há?», «Quantas obras de X tem o museu?»).", dict(filters)),
        _function(
            LIST,
            "Diz o que existe no museu EM GERAL: que autores, que tipos de peças, que materiais, que técnicas, que origens, que épocas ou que "
            "estilos há. Só quando a pergunta é geral e não nomeia nenhum autor, tipo, material, época, tema ou peça em concreto. Uma pergunta "
            "por peças de uma coisa concreta («Que pinturas de Rafael há?», «Há esculturas em bronze?») não é para esta função: é search_artworks.",
            {"field": {"type": "string", "enum": list(LISTING_LETTERS), "description": (
                "authors: autores e artistas; types: tipos ou categorias de peças; materials: materiais; techniques: técnicas; "
                "origins: países e locais de origem; periods: séculos e épocas; styles: estilos.")}},
            ("field",),
        ),
        _function(
            ARTWORK,
            "Vai buscar a ficha de UMA peça concreta. Usa sempre que o visitante diz o título ou o número de inventário de uma peça, mesmo "
            "que só pergunte uma coisa sobre ela («De quando é a Adoração dos Magos?», «De que é feita a Salomé?», «O que representa o "
            "Ecce Homo?», «2301 Pint»), e quando continua a falar de uma peça de que já se falou («Quem a fez?», «De que é feita?»).",
            {"title": {"type": "string", "description": "O título da peça, por extenso, quando o visitante o diz. Sem título, não incluas este campo."},
             "inventory_number": {"type": "string", "description": (
                 "O número de inventário da peça, como o visitante o escreveu, quando ele o diz: um número seguido de letras "
                 "(«2301 Pint», «740 Our», «1560 Mov»). Sem número de inventário, não incluas este campo.")},
             "question": {"type": "string", "description": "O que o visitante quer saber dela, em poucas palavras. " + _PT}},
        ),
        _function(
            EXPLAIN,
            "Explica uma coisa ao visitante. Usa quando ele pergunta o que é uma coisa, quem foi uma pessoa, ou pede para lhe falarem de um "
            "estilo, de uma técnica, de uma época ou de um tema, sem pedir para ver peças e sem dizer o título de uma peça («O que é um "
            "biombo?», «Fala-me do barroco», «Quem foi D. Sebastião?», «O que é a arte namban?»).",
            {"term": {"type": "string", "description": "A coisa ou a pessoa de que o visitante quer saber, em poucas palavras, sem o resto da pergunta (biombo, barroco, D. Sebastião). " + _PT}},
            ("term",),
        ),
        _function(
            ROUTE,
            "Faz um percurso pela visita virtual. Só quando o visitante pede um percurso, um roteiro, um itinerário ou uma visita guiada, ou "
            "diz «leva-me». Um pedido para ver ou encontrar peças não é um percurso: é search_artworks. Uma pergunta sobre uma peça não é um "
            "percurso: é get_artwork.",
            {"theme": {"type": "string", "description": "O tema do percurso. " + _PT},
             "minutes": {"type": "integer", "description": "A duração em minutos. Só quando o visitante diz um tempo; senão não incluas este campo."},
             "stops": {"type": "integer", "description": "O número de paragens. Só quando o visitante diz um número; senão não incluas este campo."}},
            ("theme",),
        ),
        _function(
            INFO,
            "Informações práticas sobre o museu, que não estão nas fichas das peças: horários, bilhetes e preços, morada e como chegar, contactos, serviços.",
            {"topic": {"type": "string", "enum": list(TOPICS)}}, ("topic",),
        ),
        _function(
            SMALL_TALK,
            "Quando a mensagem não pede nada sobre o museu: uma saudação, um agradecimento, uma despedida, ou uma pergunta que não tem a ver com o museu nem com as peças.",
            {"kind": {"type": "string", "enum": list(KINDS)}}, ("kind",),
        ),
    ]


def build_function_choice_prompt(*, message: str, museum_name: str | None) -> SplitPrompt:
    """A instrução para escolher a função (mensagem de sistema) e a mensagem do visitante. A mensagem vem
    já completa: quando é um seguimento, é o pedido reescrito pela leitura do pedido."""
    museum = (museum_name or "").strip()
    where = f"de uma visita 360° ao {museum}" if museum else "de uma visita 360° a um museu"
    return SplitPrompt(
        system=(
            f"És a Amália, guia virtual {where}. Para cada mensagem do visitante {CHOICE_MARKER} e preenches os campos "
            "só com o que o visitante disse. Chama sempre uma função."
        ),
        user=(message or "").strip(),
    )


_CALL = re.compile(r"<function=\s*([A-Za-z_0-9]+)\s*>(.*?)(?:</function>|$)", re.S)
_PARAMETER = re.compile(r"<parameter=\s*([A-Za-z_0-9]+)\s*>\s*(.*?)\s*</parameter>", re.S)
_TRUE = frozenset({"true", "1", "sim", "yes"})


# um número de inventário e mais nada: algarismos e, se houver, as letras da coleção («1086 pint», «740 our»)
_INVENTORY_ALONE = re.compile(r"^\d[\d ]*(?: [a-z]{2,6})?$")


@dataclass(frozen=True)
class FunctionCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    dropped: tuple[str, ...] = ()   # campos que vieram e não se aproveitaram, e porquê

    def as_log(self) -> dict[str, Any]:
        return {"name": self.name, "args": dict(self.args), "dropped": list(self.dropped)}


_TEXT_FIELDS = ("query", "question", "theme")


def fields_text(args: dict[str, Any]) -> str:
    """Os campos de uma chamada numa linha, para o registo: «type=pintura · material=marfim · query=barcos».
    Os campos de texto livre vão no fim, para os que filtram se lerem primeiro."""
    ordered = sorted(args.items(), key=lambda item: item[0] in _TEXT_FIELDS)
    return " · ".join(f"{key}={' '.join(str(value).split())}" for key, value in ordered)


def parse_call(text: str) -> tuple[str, dict[str, str]] | None:
    """(nome, campos em texto) da primeira chamada que o modelo escreveu; None se respondeu em texto."""
    match = _CALL.search(text or "")
    if match is None:
        return None
    args = {key: value.strip() for key, value in _PARAMETER.findall(match.group(2)) if value.strip()}
    return match.group(1), args


def _supported(value: str, folded_message: str) -> bool:
    """O valor tem apoio na mensagem: todas as suas palavras lá estão."""
    words = fold(value).split()
    return bool(words) and all(re.search(rf"\b{re.escape(word)}", folded_message) for word in words)


def check(name: str, raw: dict[str, str], *, message: str, categories: list[str]) -> FunctionCall | None:
    """A chamada conferida: o nome existe, os valores são permitidos e cada campo tem apoio na
    mensagem. Um campo sem apoio cai (um filtro errado esconde as peças certas); uma chamada cujo
    campo obrigatório não se aproveita não serve (None), e o pedido segue como uma pesquisa."""
    if name not in NAMES:
        return None
    folded = fold(message)
    args: dict[str, Any] = {}
    dropped: list[str] = []

    def drop(key: str, why: str) -> None:
        dropped.append(f"{key}={raw.get(key)!s:.40} ({why})")

    if name == LIST:
        value = fold(raw.get("field", "")).replace(" ", "_")
        if value not in LISTING_LETTERS or _POINTS_AT.search(folded) or not re.search(rf"\b(?:{_LISTING_WORDS[value]})\b", folded):
            return None
        return FunctionCall(name, {"field": value})
    if name == SMALL_TALK:
        value = fold(raw.get("kind", "")).replace(" ", "_")
        if value not in _SMALL_TALK_WORDS or not re.search(rf"\b(?:{_SMALL_TALK_WORDS[value]})\b", folded):
            return None
        return FunctionCall(name, {"kind": value})
    if name == INFO:
        if not re.search(rf"\b(?:{_INFO_WORDS})\b", folded):
            return None
        value = fold(raw.get("topic", "")).replace(" ", "_")
        if value not in TOPICS:
            if raw.get("topic"):
                drop("topic", "fora da lista")
            value = "other"
        return FunctionCall(name, {"topic": value}, tuple(dropped))
    if name == ARTWORK:
        # o título e o número de inventário vêm separados: o número vai buscar a ficha, o título procura-se.
        # Um número que a mensagem não tem é inventado; um título sem apoio na mensagem também não serve.
        number = " ".join((raw.get("inventory_number") or "").split())
        if number:
            if re.search(r"\d", number) and fold(number) in folded:
                args["inventory_number"] = number
            else:
                drop("inventory_number", "a mensagem não o diz")
        title = " ".join((raw.get("title") or "").split())
        if title and "inventory_number" not in args and _INVENTORY_ALONE.match(fold(title)) and fold(title) in folded:
            # «1086 Pint» sozinho: o modelo põe-no no título
            args["inventory_number"], title = title, ""
        if title:
            # «O que é isto?»: «isto» não é o título de uma peça
            if _supported(title, folded) and names_something(title):
                args["title"] = title
            else:
                drop("title", "a mensagem não o diz")
        if raw.get("question"):
            args["question"] = raw["question"]
        return FunctionCall(name, args, tuple(dropped)) if ("title" in args or "inventory_number" in args) else None
    if name == EXPLAIN:
        term = " ".join((raw.get("term") or "").split())
        # «O que é isto?» não diz termo nenhum: segue para a pesquisa, que sabe da peça em foco
        return FunctionCall(name, {"term": term}) if term and names_something(term) and _supported(term, folded) else None
    if name == ROUTE:
        args["theme"] = (raw.get("theme") or "").strip()
        for key in ("minutes", "stops"):
            digits = re.sub(r"\D", "", raw.get(key, ""))
            if digits and re.search(rf"\b{int(digits)}\b", folded):
                args[key] = int(digits)
            elif raw.get(key):
                drop(key, "a mensagem não o diz")
        return FunctionCall(name, args, tuple(dropped))

    # search_artworks e count_artworks
    if raw.get("query"):
        args["query"] = raw["query"]
    category = fold(raw.get("type", ""))
    if category:
        if category not in categories:
            drop("type", "fora da lista")
        elif not any(re.search(rf"\b{re.escape(word)}\b", folded) for word in type_words(category)):
            drop("type", "a mensagem não o diz")
        else:
            args["type"] = category
    for key in ("author", "material"):
        if raw.get(key):
            if _supported(raw[key], folded):
                args[key] = raw[key]
            else:
                drop(key, "a mensagem não o diz")
    digits = re.sub(r"\D", "", raw.get("century", ""))
    if digits and 1 <= int(digits) <= 21:
        args["century"] = int(digits)
    elif raw.get("century"):
        drop("century", "não é um século")
    if fold(raw.get("in_tour_only", "")) in _TRUE:
        if mentions_tour_scope(message):
            args["in_tour_only"] = True
        else:
            drop("in_tour_only", "a mensagem não fala da visita")
    return FunctionCall(name, args, tuple(dropped))


def read_call(text: str, *, message: str, categories: list[str]) -> FunctionCall | None:
    """A chamada que o modelo escreveu, já conferida; None se não escreveu nenhuma que sirva."""
    parsed = parse_call(text)
    return check(parsed[0], parsed[1], message=message, categories=categories) if parsed else None
