"""As ligações entre os valores de um pedido: «e», «ou», «só/apenas» e «sem/exceto/que não sejam», em todos os
campos que se podem conferir com os dados do museu (docs/e-ou-so-sem.md).

    «brincos de ouro ou prata»                 material: ouro OU prata
    «pinturas portuguesas ou espanholas»       origem: Portugal OU Espanha
    «obras de Cranach e de Holbein»            autor: um OU o outro (as obras de cada um)
    «brincos de ouro e prata»                  material: as que têm os dois (se não houver, um ou o outro)
    «esculturas que não sejam de madeira»      material: SEM madeira
    «cruzes apenas de prata»                   material: prata e nenhum outro metal
    «pinturas do século XVI ou XVII»           época: um século OU o outro
    «brincos e colares de ouro»                tipo: brincos OU colares; material: ouro

Os campos diferentes juntam-se sempre (brincos E de ouro E do século XIX). Este módulo só lê o texto: diz que
valores o pedido nomeia, em que campo, e como se ligam. Que peças tem cada valor diz o serviço
(ChatService._logic_scope), com o índice.

Os valores reconhecem-se pelos vocabulários do museu (os tipos, os materiais e as técnicas dos campos
enriquecidos, as categorias do catálogo), pelos países de origem e os adjetivos deles («portuguesas»,
«flamengo»), pelos séculos, pelas épocas (app/services/periods.py) e pelos autores que o serviço encontrou.
Dois valores do mesmo campo ligam-se quando entre eles só há a ligação e palavras de passagem («de», «em»,
«as»): «de ouro ou de prata», «portuguesas, espanholas ou italianas».
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from app.services import periods

FIELDS = ("tipo", "material", "tecnica", "origem", "autor", "epoca")

# palavras que podem estar entre dois valores ligados («de ouro ou de prata», «portuguesas ou as espanholas»)
_PASSING = frozenset(
    "de do da dos das em no na nos nas o a os as ao aos pelo pela pelos pelas peca pecas obra obras objeto objetos "
    "feito feita feitos feitas tambem seculo seculos sec".split()
)
_CONNECTORS = frozenset({"e", "ou", "nem", "com", ",", "ate"})

# «sem», «exceto», «que não sejam»: o que vem a seguir fica de fora
_NEGATION_BEFORE = re.compile(
    r"(?:\b(?:sem|exceto|excepto|menos|salvo|tirando|excluindo|fora)\b"
    r"|\bnao\s+(?:sejam|seja|sao|forem|for|sendo|e)\b"
    r"|\bnem\b)"
    r"(?:\s+(?:ser|que|as|os|a|o|de|do|da|dos|das|em|no|na|pecas|peca|obras|obra|feitas|feitos|feita|feito|sejam|seja|"
    r"sao|forem|for|sendo|seculo|seculos))*\s*$"
)
_ONLY = re.compile(r"\b(?:so|apenas|somente|unicamente|exclusivamente)\b")

# os países de origem do vocabulário enriquecido (enr_origem_pais) e como o visitante os diz
ORIGINS: dict[str, str] = {
    "Portugal": r"portugal|portugues(?:a|es|as)?|lusitan[oa]s?",
    "Espanha": r"espanha|espanhol(?:a|as)?|espanhois",
    "França": r"franca|frances(?:a|es|as)?",
    "Índia": r"india|indian[oa]s?|indo portugues(?:a|es|as)?|goa|goes(?:a|es|as)?",
    "China": r"china|chines(?:a|es|as)?",
    "Itália": r"italia|italian[oa]s?",
    "Flandres e Países Baixos": r"flandres|flameng[oa]s?|paises baixos|holanda|holandes(?:a|es|as)?|neerlandes(?:a|es|as)?",
    "Egipto": r"egipto|egito|egipci[oa]s?",
    "Alemanha": r"alemanha|alem(?:ao|a|aes|as)",
    "Península Ibérica": r"peninsula iberica|iberic[oa]s?",
    "Japão": r"japao|japones(?:a|es|as)?",
    "Pérsia": r"persia|persas?",
    "Inglaterra": r"inglaterra|ingles(?:a|es|as)?|britanic[oa]s?",
    "Serra Leoa": r"serra leoa|sapi portugues(?:a|es|as)?",
    "Grécia": r"grecia|greg[oa]s?",
}
# como o centro de fabrico das fichas escreve cada país (production_center): o país e as cidades que mais aparecem
ORIGIN_PLACES: dict[str, tuple[str, ...]] = {
    "Portugal": ("portugal", "lisboa", "porto", "coimbra", "marinha grande", "vila vicosa"),
    "Espanha": ("espanha", "la granja", "catalunha", "valencia", "sevilha", "talavera", "toledo"),
    "França": ("franca", "paris", "limoges", "sevres"),
    "Índia": ("india", "goa"),
    "China": ("china", "jingdezhen", "cantao", "macau"),
    "Itália": ("italia", "veneza", "florenca", "roma", "murano", "napoles"),
    "Flandres e Países Baixos": ("flandres", "antuerpia", "bruxelas", "bruges", "holanda", "amesterdao", "delft"),
    "Egipto": ("egipto",),
    "Alemanha": ("alemanha", "augsburg", "nuremberga"),
    "Península Ibérica": ("peninsula iberica",),
    "Japão": ("japao",),
    "Pérsia": ("persia",),
    "Inglaterra": ("inglaterra", "londres"),
    "Serra Leoa": ("serra leoa",),
    "Grécia": ("grecia",),
}

# como o centro de fabrico diz a origem com um adjetivo («India portuguesa», «Flamengo»). No resto das fichas não: a
# descrição e a bibliografia falam de influências e de livros («Pintura Portuguesa» na bibliografia do São Jerónimo de
# Dürer). «grega» fica de fora: «cruz grega» é a forma da cruz
ORIGIN_WORDS: dict[str, tuple[str, ...]] = {
    "Portugal": ("portugues", "portuguesa", "portugueses", "portuguesas"),
    "Espanha": ("espanhol", "espanhola", "espanhois", "espanholas"),
    "França": ("frances", "francesa", "franceses", "francesas"),
    "Índia": ("indo portugues", "indo portuguesa", "indo portugueses", "indo portuguesas", "indiano", "indiana", "indianos", "indianas"),
    "China": ("chines", "chinesa", "chineses", "chinesas"),
    "Itália": ("italiano", "italiana", "italianos", "italianas"),
    "Flandres e Países Baixos": ("flamengo", "flamenga", "flamengos", "flamengas", "holandes", "holandesa", "holandeses",
                                 "holandesas", "neerlandes", "neerlandesa"),
    "Egipto": ("egipcio", "egipcia", "egipcios", "egipcias"),
    "Alemanha": ("alemao", "alema", "alemaes", "alemas"),
    "Península Ibérica": ("iberico", "iberica", "ibericos", "ibericas"),
    "Japão": ("japones", "japonesa", "japoneses", "japonesas", "namban"),
    "Pérsia": ("persa", "persas"),
    "Inglaterra": ("ingles", "inglesa", "ingleses", "inglesas", "britanico", "britanica"),
    "Serra Leoa": ("sapi portugues", "sapi portuguesa", "afro portugues", "afro portuguesa"),
    "Grécia": ("grego", "gregos", "gregas"),
}

# os tipos do vocabulário enriquecido que não são tipos de peça para um visitante
_NOT_KINDS = frozenset({"objeto", "fragmento", "vulto", "relevo", "sobre madeira", "sobre tela", "sobre cobre",
                        "sobre papel", "sobre pergaminho", "guarnicao", "adorno"})
# os materiais que também são cores ou outra coisa
_NOT_MATERIALS = frozenset({"castanho"})
# outras maneiras de dizer um material: «brincos sem pedras» são sem gemas; «pedra» (no singular) é a pedra
_MATERIAL_WORDS = {"gemas": ["pedras preciosas", "pedrarias", "pedras", "gema"], "pedra": ["pedra"]}

# «só de prata»: com este material e sem nenhum de fora do seu grupo. A prata dourada é prata; as madeiras são
# madeira. As gemas, os esmaltes e as pérolas são decoração: não contam.
MATERIAL_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"ouro"}),
    frozenset({"prata", "prata dourada"}),
    frozenset({"latao"}), frozenset({"cobre"}), frozenset({"ferro"}), frozenset({"bronze"}), frozenset({"aco"}),
    frozenset({"estanho"}), frozenset({"casquinha"}),
    frozenset({"madeira", "carvalho", "pau santo", "sisso", "teca", "ebano", "mogno", "choupo", "pinho", "nogueira",
               "vinhatico", "cedro"}),
    frozenset({"pedra", "marmore", "alabastro", "calcario"}), frozenset({"cristal", "cristal de rocha"}),
    frozenset({"ceramica", "porcelana", "faianca", "terracota", "gres"}),
    frozenset({"vidro"}),
    frozenset({"marfim"}), frozenset({"osso"}), frozenset({"tartaruga"}), frozenset({"coral"}), frozenset({"couro"}),
    frozenset({"seda", "cetim", "damasco", "tafeta", "brocado"}), frozenset({"veludo"}), frozenset({"linho"}),
    frozenset({"algodao"}), frozenset({"la"}),
    frozenset({"papel", "cartao"}), frozenset({"pergaminho", "velino"}),
)
DECORATION = frozenset({"gemas", "esmalte", "perolas", "madreperola", "fio metalico", "laca"})


def fold(text: object) -> str:
    """Sem acentos, em minúsculas, só letras, algarismos e vírgulas, com um espaço entre as palavras."""
    plain = unicodedata.normalize("NFKD", str(text or "").casefold())
    plain = "".join(ch for ch in plain if not unicodedata.combining(ch)).replace(",", " , ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9,]+", " ", plain)).strip()


def _plural(word: str) -> str:
    if word.endswith("ao"):
        return word[:-2] + "oes"
    for ending, plural in (("al", "ais"), ("el", "eis"), ("ol", "ois"), ("ul", "uis"), ("il", "is")):
        if word.endswith(ending):
            return word[: -len(ending)] + plural
    if word.endswith("m"):
        return word[:-1] + "ns"
    if word.endswith(("r", "z", "s")):
        return word if word.endswith("s") and len(word) > 4 else word + "es"
    return word + "s"


def forms(value: str) -> list[str]:
    """O valor e o plural dele, palavra a palavra («manuscrito iluminado» → «manuscritos iluminados»); um valor
    no plural («brincos») também no singular."""
    words = fold(value).split()
    if not words:
        return []
    # «pinturas a óleo» (só a primeira) e «manuscritos iluminados» (todas)
    out = [" ".join(words), " ".join([_plural(words[0])] + words[1:]), " ".join(_plural(word) for word in words)]
    if words[-1].endswith("s") and len(words[-1]) > 4:
        out.append(" ".join(words[:-1] + [words[-1][:-1]]))
    return list(dict.fromkeys(out))


@dataclass(frozen=True)
class Mention:
    field: str
    value: str          # o valor do vocabulário; na época, «inicio:fim» em anos
    start: int          # posições no texto dobrado (fold)
    end: int


@dataclass
class Group:
    """Valores do mesmo campo ligados entre si («ouro ou prata»); um valor sozinho é um grupo de um."""

    field: str
    values: list[str]
    op: str = "or"            # "or": um ou outro; "and": os dois na mesma peça
    negated: bool = False     # «sem…», «que não sejam…»
    only: bool = False        # «só…», «apenas…»
    start: int = 0
    end: int = 0


@dataclass
class Logic:
    groups: list[Group] = field(default_factory=list)
    only: bool = False        # o pedido tem «só» ou «apenas»

    @property
    def active(self) -> bool:
        """Há alguma ligação a aplicar: dois valores ligados, um «sem» ou um «só»."""
        return any(group.negated or group.only or len(group.values) > 1 for group in self.groups)

    def fields(self) -> set[str]:
        return {group.field for group in self.groups}

    def describe(self, names: dict[str, str] | None = None) -> str:
        """Para o registo: «material: ouro ou prata · origem: sem Portugal · tipo: só brincos». `names`: como se
        escreve cada valor (os autores, que no grupo são a chave do diretório)."""
        parts = []
        for group in self.groups:
            shown = [(names or {}).get(value, value) for value in group.values]
            joined = (" e " if group.op == "and" else " ou ").join(shown)
            mark = "sem " if group.negated else ("só " if group.only else "")
            parts.append(f"{group.field}: {mark}{joined}")
        return " · ".join(parts)


def vocabulary_patterns(vocabulary: dict[str, list[str]], categories: list[str]) -> list[tuple[str, str, re.Pattern]]:
    """(campo, valor, padrão) para os tipos, os materiais, as técnicas e as origens. Os tipos são os do
    vocabulário enriquecido e as categorias do catálogo («pintura», «escultura»)."""
    out: list[tuple[str, str, re.Pattern]] = []

    def add(field_name: str, value: str, alternatives: list[str]) -> None:
        alternatives = [re.escape(alt) for alt in alternatives if alt]
        if alternatives:
            out.append((field_name, value, re.compile(rf"(?<![a-z0-9])(?:{'|'.join(alternatives)})(?![a-z0-9])")))

    materials = {fold(value) for value in vocabulary.get("enr_materiais") or []}
    kinds = {fold(value) for value in vocabulary.get("enr_tipo") or []} | {fold(label) for label in categories}
    # «vidro», «cerâmica»: tipo e material; num pedido («copos de vidro») é o material
    for value in sorted(kinds - _NOT_KINDS - materials - {_plural(m) for m in materials}):
        add("tipo", value, forms(value))
    for value in vocabulary.get("enr_materiais") or []:
        if fold(value) not in _NOT_MATERIALS:
            add("material", fold(value), _MATERIAL_WORDS.get(fold(value), forms(value)) + (
                forms(value) if fold(value) == "gemas" else []))
    for value in vocabulary.get("enr_tecnicas") or []:
        # «pintura a óleo» também se diz «a óleo», «óleo» («pinturas a óleo ou têmpera»)
        short = re.sub(r"^pintura a ", "", fold(value))
        add("tecnica", fold(value), forms(value) + ([short] if short != fold(value) else []))
    for country, pattern in ORIGINS.items():
        out.append(("origem", country, re.compile(rf"(?<![a-z0-9])(?:{pattern})(?![a-z0-9])")))
    return out


_ROMAN = r"(?:(?=[ivx])x{0,2}(?:ix|iv|v?i{0,3}))"   # nunca vazio: «século 16» são algarismos
_CENTURY = re.compile(rf"\bsec(?:ulos?|s)?\s+((?:{_ROMAN})|\d{{1,2}})\b(\s+a\s+c\b)?")
_CENTURY_MORE = re.compile(rf"^\s*(?:,|e|ou|nem|a|ao|ate)\s+(?:(?:d?[oa]s?|ao)\s+)?(?:sec(?:ulos?|s)?\s+)?((?:{_ROMAN})|\d{{1,2}})\b(\s+a\s+c\b)?")
_ERA = re.compile(r"\b(?:antes|depois)\s+de\s+cristo\b")


def _century_number(token: str) -> int | None:
    if token.isdigit():
        value = int(token)
    else:
        roman = {"i": 1, "v": 5, "x": 10}
        digits = [roman[letter] for letter in token if letter in roman]
        if not digits or len(digits) != len(token):
            return None
        value = sum(-d if i + 1 < len(digits) and d < digits[i + 1] else d for i, d in enumerate(digits))
    return value if 1 <= value <= 21 else None


def _century_years(number: int, before_christ: bool) -> str:
    if before_christ:
        return f"{-number * 100}:{-(number - 1) * 100 - 1}"
    return f"{(number - 1) * 100 + 1}:{number * 100}"


def date_mentions(text: str) -> list[Mention]:
    """Os séculos («século XVI», «séculos XVI ou XVII», «do século XV ao XVII»), as épocas («barroco») e «antes
    / depois de Cristo», com os anos de cada um."""
    out: list[Mention] = []
    for match in _CENTURY.finditer(text):
        number = _century_number(match.group(1))
        if number is None:
            continue
        out.append(Mention("epoca", _century_years(number, bool(match.group(2))), match.start(), match.end()))
        end = match.end()
        while True:
            more = _CENTURY_MORE.match(text[end:])
            if not more:
                break
            number = _century_number(more.group(1))
            if number is None:
                break
            start = end + more.start(1)
            end = end + more.end()
            out.append(Mention("epoca", _century_years(number, bool(more.group(2))), start, end))
    for period in periods.PERIODS:
        for match in re.finditer(rf"\b(?:{period.words})\b", text):
            out.append(Mention("epoca", f"{period.start_year}:{period.end_year}", match.start(), match.end()))
    for match in _ERA.finditer(text):
        years = "-10000:-1" if match.group(0).startswith("antes") else "1:9999"
        out.append(Mention("epoca", years, match.start(), match.end()))
    return out


def mentions_in(text: str, patterns: list[tuple[str, str, re.Pattern]], extra: list[Mention] = ()) -> list[Mention]:
    """Os valores que o texto (já dobrado) nomeia, sem sobreposições: o mais comprido ganha («prata dourada» e não
    «prata»; «indo-portuguesas» e não «portuguesas»)."""
    found = list(extra) + date_mentions(text)
    for field_name, value, pattern in patterns:
        for match in pattern.finditer(text):
            found.append(Mention(field_name, value, match.start(), match.end()))
    found.sort(key=lambda m: (-(m.end - m.start), m.start))
    kept: list[Mention] = []
    for mention in found:
        if all(mention.end <= other.start or mention.start >= other.end for other in kept):
            kept.append(mention)
    return sorted(kept, key=lambda m: m.start)


def _link(text: str, left: Mention, right: Mention) -> str | None:
    """Como dois valores seguidos do mesmo campo se ligam: «or», «and», «range» (séculos «do XV ao XVII»), «nor»
    («nem»), «list» (só vírgulas), ou None se entre eles há outra coisa."""
    tokens = text[left.end:right.start].split()
    if len(tokens) > 5 or any(token not in _PASSING and token not in _CONNECTORS for token in tokens):
        return None
    if "nem" in tokens:
        return "nor"
    if "ou" in tokens:
        return "or"
    if left.field == "epoca" and ({"a", "ao", "ate"} & set(tokens)):
        return "range"
    if "e" in tokens or "com" in tokens:
        return "and"
    return "list" if "," in tokens else None


def parse(text: str, patterns: list[tuple[str, str, re.Pattern]], extra: list[Mention] = ()) -> Logic:
    """As ligações do pedido. `text` é o pedido dobrado (fold); `extra`, os autores que o serviço encontrou nele."""
    mentions = mentions_in(text, patterns, extra)
    groups: list[Group] = []
    links: list[str] = []
    for mention in mentions:
        last = groups[-1] if groups else None
        link = _link(text, mentions[mentions.index(mention) - 1], mention) if last and last.field == mention.field else None
        if last is not None and link is not None:
            if mention.value not in last.values:
                last.values.append(mention.value)
            last.end = mention.end
            links[-1] += "|" + link
        else:
            groups.append(Group(mention.field, [mention.value], start=mention.start, end=mention.end))
            links.append("")
    for group, joined in zip(groups, links):
        kinds = set(joined.split("|")) - {""}
        if "or" in kinds or "nor" in kinds or "list" in kinds and "and" not in kinds:
            group.op = "or"
        elif "range" in kinds and group.field == "epoca":
            starts = [int(value.split(":")[0]) for value in group.values]
            ends = [int(value.split(":")[1]) for value in group.values]
            group.values, group.op = [f"{min(starts)}:{max(ends)}"], "or"
        elif "and" in kinds:
            # «brincos e colares», «portuguesas e espanholas», «de Cranach e de Holbein», «séculos XVI e XVII»: um
            # ou outro. Só no material e na técnica «e» quer os dois na mesma peça («de ouro e prata»).
            group.op = "and" if group.field in ("material", "tecnica") else "or"
        if "nor" in kinds:
            group.negated = True
        before = text[max(0, group.start - 40):group.start]
        if _NEGATION_BEFORE.search(before):
            group.negated = True

    logic = Logic(groups=groups)
    for marker in _ONLY.finditer(text):
        logic.only = True
        after = [group for group in groups if group.start >= marker.end() and not group.negated]
        if after:
            for group in after:
                group.only = True
            continue
        before = [group for group in groups if group.end <= marker.start() and marker.start() - group.end <= 12 and not group.negated]
        if before:
            before[-1].only = True
    return logic


def overlay(request: Logic, message: Logic) -> Logic:
    """As ligações do pedido completado de um seguimento com as da mensagem do visitante por cima. Um grupo da
    mensagem com «só», «sem» ou dois valores ligados substitui o do mesmo campo no pedido (ou junta-se, se o pedido
    não tem esse campo): «e apenas de prata» depois de «Encontra cruzes de prata» fica «cruzes, só de prata», mesmo
    que o pedido completado venha sem o «apenas». Os grupos sem ligação da mensagem não mudam nada (o pedido já
    os tem)."""
    marked = [group for group in message.groups if group.only or group.negated or len(group.values) > 1]
    if not marked:
        return request
    fields = {group.field for group in marked}
    groups = [group for group in request.groups if group.field not in fields] + marked
    return Logic(groups=groups, only=request.only or message.only)
