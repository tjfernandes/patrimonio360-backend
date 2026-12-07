"""Perguntas analíticas sobre o acervo, reconhecidas por regras.

«Qual é a peça mais antiga?», «quantos vestidos há nesta visita?», «de que
século é a maioria das peças?», «que autor tem mais obras?». O LLM não sabe
calcular isto a partir de oito cartões; o OpenSearch sabe. Aqui só se decide
se a pergunta é destas, de que tipo, com que assunto («vestidos») e com que
âmbito (a visita ou o museu). A pesquisa e a resposta ficam no serviço.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

OLDEST, NEWEST, COUNT, CENTURIES, TOP_CREATORS = "oldest", "newest", "count", "centuries", "top_creators"

_TOUR_SCOPE = re.compile(
    r"\b(?:nesta|neste|nessa|nesse|na|no|desta|deste|da|do)\s+(?:visita|tour|percurso)(?:\s+(?:virtual|360|digital|guiad[ao]))?\b"
    r"|\b(?:visita|tour|percurso)\s+(?:virtual|360|digital)\b"
    r"|\b(?:in\s+|of\s+|on\s+)?(?:this|the)\s+(?:virtual\s+|360\s+)?(?:tour|visit)\b"
)
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (TOP_CREATORS, re.compile(
        r"\b(?:autor|autores|autora|autoras|artista|artistas|criador|criadores|pintor|pintores|author|authors|artist|artists|maker|makers)\b"
        r".*\b(?:mais\s+(?:obras|pecas|objetos|trabalhos|representad\w*)|most\s+(?:works|pieces|objects|represented)|more\s+works)\b"
        r"|\b(?:mais\s+(?:obras|pecas|objetos)|most\s+(?:works|pieces))\b.*\b(?:autor|autores|artista|artistas|author|authors|artist|artists)\b"
    )),
    (CENTURIES, re.compile(
        r"\b(?:de|em|a)\s+que\s+secul\w*\b.*\b(?:maioria|maior\s+parte|mais\s+pecas|predomin\w*|mais\s+comum)\b"
        r"|\b(?:maioria|maior\s+parte)\b.*\bsecul\w*\b"
        r"|\b(?:distribui\w*|repartid\w*|divid\w*|contag\w*)\b.*\bsecul\w*\b"
        r"|\bpor\s+secul\w*\b"
        r"|\b(?:which|what)\s+century\b.*\b(?:most|majority)\b|\bby\s+century\b"
    )),
    (OLDEST, re.compile(r"\bmais\s+(?:antig[ao]s?|velh[ao]s?|remot[ao]s?)\b|\b(?:oldest|earliest|most\s+ancient)\b")),
    (NEWEST, re.compile(r"\bmais\s+(?:recentes?|nov[ao]s?|modern[ao]s?|atuais?|atual)\b|\b(?:newest|most\s+recent|latest)\b")),
    (COUNT, re.compile(r"^\s*(?:quantas|quantos|how\s+many)\b|\b(?:numero|total|contagem)\s+de\s+(?:pecas|objetos|obras|artefactos)\b|\bnumber\s+of\b")),
)
# Nunca é analítica: lugares («nesta sala»), semelhança, posição.
_NOT_ANALYTICS = re.compile(
    r"\b(?:sala|salas|zona|zonas|piso|pisos|room|rooms|area|areas|onde|where|parecid\w*|semelhante\w*|similar|igual|iguais|like\s+this)\b"
)
_STOPWORDS = frozenset(
    # ligação, determinantes, verbos de pedido
    "o a os as um uma uns umas de do da dos das em no na nos nas que qual quais quem e ou com sem por para ha existe existem "
    "existir tem temos tens sao es este esta estes estas deste desta neste nesta esse essa isso isto aqui ca la mais menos muito "
    "me diz diga dizer mostra mostrar mostre encontra encontrar procura procurar lista listar indica indicar sabes sabe podes "
    "pode posso podemos quero queria gostava ver conhecer saber dizes apresenta todas todos toda todo tambem entao ai "
    "the a an of in on at to for and or is are was were there be this that these those which what who how many much me show "
    "tell find list give do does can could i we you please all any some its it has have had from with by as "
    # nomes genéricos da peça e do acervo
    "peca pecas objeto objetos objecto objectos obra obras artefacto artefactos artefato artefatos item itens coisa coisas "
    "exemplar exemplares piece pieces object objects work works artifact artifacts item items thing things "
    "museu museus acervo colecao coleccao catalogo collection museum catalogue inventory inventario "
    "visita visitas tour percurso virtual digital guiada guiado visit "
    # as próprias palavras das perguntas
    "antiga antigo antigas antigos velha velho velhas velhos remota remoto recente recentes nova novo novas novos moderna "
    "moderno modernas modernos atual atuais oldest earliest ancient newest recent latest most quantas quantos numero total "
    "contagem number maioria maior parte predomina predominante comum seculo seculos century centuries distribuicao distribuição "
    "repartidas divididas por autor autores autora autoras artista artistas criador criadores pintor pintores author authors "
    "artist artists maker makers representados representadas represented trabalhos".split()
)


@dataclass(frozen=True)
class AnalyticsQuery:
    kind: str
    subject: str      # o que restringe a contagem ou a ordenação («vestidos»); vazio = tudo
    in_tour: bool     # «nesta visita»


@dataclass(frozen=True)
class ListingFacet:
    """O que uma listagem do acervo agrega."""

    key: str            # nome da mensagem em chat_i18n: message.listing_<key>
    field: str | None   # campo do índice; None quando a resposta não é uma agregação desse campo
    top: int            # quantos valores se mostram


# Letra -> o que se lista. As letras vêm do campo `field` da função list_values (function_calls.LISTING_LETTERS).
LISTING_FACETS: dict[str, ListingFacet] = {
    "B": ListingFacet("creators", "creator_ids", 15),
    "C": ListingFacet("categories", "category", 40),
    "D": ListingFacet("materials", "support_or_material", 15),
    "E": ListingFacet("techniques", "technique", 12),
    "F": ListingFacet("places", "production_center", 15),
    "G": ListingFacet("centuries", None, 0),   # responde a contagem por século da analítica
    "H": ListingFacet("styles", None, 0),      # as fichas não registam o estilo
}


def mentions_tour_scope(message: str) -> bool:
    """«nesta visita», «in this tour»: o âmbito é a visita e não o museu."""
    return bool(_TOUR_SCOPE.search(fold(message)))


def fold(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", (text or "").casefold())
    stripped = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", stripped).strip()


def names_something(text: str) -> bool:
    """O texto tem alguma palavra que diga uma coisa («biombo», «Eva»), e não só palavras de ligação ou de
    apontar («isto», «this», «o que»)?"""
    return any(len(word) >= 3 and word not in _STOPWORDS for word in fold(text).split())


def content_words(text: str) -> list[str]:
    """As palavras de um pedido que dizem alguma coisa (sem acentos): de fora ficam as de ligação, os
    verbos de pedido e os nomes genéricos («peças», «museu», «século»), e as de menos de quatro letras."""
    return [word for word in dict.fromkeys(fold(text).split()) if len(word) >= 4 and word not in _STOPWORDS]


def parse_catalogue_analytics(message: str) -> AnalyticsQuery | None:
    """Tipo, assunto e âmbito de uma pergunta analítica; None se não for uma."""
    folded = fold(message)
    if not folded or _NOT_ANALYTICS.search(folded):
        return None
    kind = next((name for name, pattern in _PATTERNS if pattern.search(folded)), None)
    if kind is None:
        return None
    return _query(kind, folded)


def _query(kind: str, folded: str) -> AnalyticsQuery:
    in_tour = bool(_TOUR_SCOPE.search(folded))
    rest = _TOUR_SCOPE.sub(" ", folded)
    subject = " ".join(token for token in rest.split() if token not in _STOPWORDS and not token.isdigit())
    return AnalyticsQuery(kind=kind, subject=subject, in_tour=in_tour)


_COUNT_WORDS = re.compile(r"\b(?:quantas|quantos|how\s+many|numero|total|contagem|number)\b")


def count_query(message: str) -> AnalyticsQuery | None:
    """Uma contagem que as regras de cima não apanham («Há quantas peças do século XVII?»), para quando
    o modelo já disse que o pedido é uma contagem (função count_artworks). None se a mensagem não tem
    uma palavra de contagem: a escolha do modelo sozinha não chega."""
    folded = fold(message)
    if not folded or _NOT_ANALYTICS.search(folded) or not _COUNT_WORDS.search(folded):
        return None
    return _query(COUNT, folded)


def roman(century: int) -> str:
    """18 → XVIII; -1 → I a.C. é tratado por quem chama."""
    value = abs(century)
    out = ""
    for arabic, letters in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
                            (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while value >= arabic:
            out += letters
            value -= arabic
    return out


def century_of(year: int) -> int:
    return (year - 1) // 100 + 1 if year > 0 else -((-year - 1) // 100 + 1)


def century_label(century: int, *, english: bool = False) -> str:
    if english:
        return f"{roman(century)} BC" if century < 0 else roman(century)
    return f"{roman(century)} a.C." if century < 0 else roman(century)


# O formato do export do RAIZ: um ou dois números, séculos ou anos («16»,
# «18–19», «-5», «1505–1506», «-590–-580»).
_EXPORT_DATE = re.compile(r"-?\d{1,4}(?:\s*[-–—]\s*-?\d{1,4})?")


def _as_year(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return None


def readable_catalogue_date(text: object, start_year: object, end_year: object) -> str:
    """A data de uma ficha como um visitante a lê.

    («16», 1501, 1600) → «século XVI»; («18–19», 1701, 1900) → «séculos
    XVIII–XIX»; («-5», -500, -401) → «século V a.C.»; («-590–-580») → «590–580
    a.C.». O rótulo sai dos anos normalizados no índice, não do texto: é uma
    conversão de formato com uma só resposta certa, por isso não passa por
    um modelo. Só o texto no formato do export é refeito; texto livre («Lisboa,
    c. 1715-1730», «Séc. XVI») e fichas sem anos ficam como estão. É sempre
    em português, como o resto da ficha.
    """
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    start = _as_year(start_year)
    if start is None or (raw and not _EXPORT_DATE.fullmatch(raw)):
        return raw
    end = _as_year(end_year)
    end = start if end is None else end
    if end < start:
        start, end = end, start
    first, last = century_of(start), century_of(end)

    def bounds(century: int) -> tuple[int, int]:
        return ((century - 1) * 100 + 1, century * 100) if century > 0 else (century * 100, century * 100 + 99)

    def year(value: int) -> str:
        return f"{-value} a.C." if value < 0 else str(value)

    # datado só por século: o intervalo cobre os séculos inteiros
    if start == bounds(first)[0] and end == bounds(last)[1]:
        if first == last:
            return f"século {century_label(first)}"
        if (first < 0) == (last < 0):
            return f"séculos {roman(first)}–{century_label(last)}"
        return f"século {century_label(first)} – século {roman(last)} d.C."
    if start == end:
        return year(start)
    if end < 0:
        return f"{-start}–{-end} a.C."
    if start < 0:
        return f"{-start} a.C. – {end} d.C."
    return f"{start}–{end}"
