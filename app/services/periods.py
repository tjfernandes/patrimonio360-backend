"""As épocas e os estilos que um visitante pode nomear («peças barrocas», «pintura do Renascimento», «do
tempo de D. João V») e os anos de cada um.

As fichas não registam o estilo. As poucas que escrevem a palavra falam quase sempre de outra coisa: das 11
fichas do MNAA com «barroco», 7 são pinturas de 1515 com «molduras barrocas» e uma cita o historiador Mário
Jorge Barroca (2026-12-09, docs/periodos-e-estilos.md). Por isso um estilo lê-se pelas datas: a pesquisa fica
nas peças desses anos e a palavra continua no texto, para ordenar dentro delas.

Os anos são os de uso corrente na história da arte em Portugal e na Europa, arredondados: são uma
convenção, e o museu pode revê-los aqui. O filtro da pesquisa é por sobreposição: entra a peça cujas datas
tocam o intervalo.

A época lê-se da mensagem, pelas palavras de cada uma (`words`); não é um campo das funções. Mediu-se um
campo `period` em search_artworks e count_artworks (2026-12-09, scripts/medir_funcoes.py): o modelo acertava a
época em 22 de 23 pedidos que a diziam, mas inventava-a em 7 que não a diziam («obras do século XIV» → medieval,
«mobiliário indo-português» → joanino) e, com o campo nas funções, 5 de 165 casos antigos passaram a sair mal
(151 → 146 certos). Como cada valor tinha de ser conferido com estas mesmas palavras, o campo não trazia nada.
Um século («século XVII», «setecentista») não é daqui: é lido pelas regras dos séculos.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.services.catalogue_analytics import fold

# quem introduz o nome de um rei ou de um ministro como época: «do tempo de D. João V», «estilo D. Maria»
_TIME_OF = r"(?:tempo|reinado|epoca|periodo|era|estilo|reign|time|age|style)"


@dataclass(frozen=True, slots=True)
class Period:
    key: str          # o nome por que o código e o registo a conhecem
    label: str        # como se diz ao visitante, com o artigo: «o barroco», «a Idade Média»
    label_en: str
    start_year: int
    end_year: int
    words: str        # como o visitante a diz: expressão regular sobre a mensagem sem acentos (fold)


PERIODS: tuple[Period, ...] = (
    Period("medieval", "a Idade Média", "the Middle Ages", 476, 1500, r"medieva(?:l|is)|idade media|middle ages"),
    Period("romanico", "o românico", "the Romanesque", 1000, 1250, r"romanic[oa]s?|romanesque"),
    Period("gotico", "o gótico", "the Gothic", 1200, 1500, r"gotic[oa]s?|gothic"),
    Period("descobrimentos", "a época dos Descobrimentos", "the Age of Discoveries", 1415, 1580,
           r"descobrimentos|age of discover(?:y|ies)"),
    Period("manuelino", "o manuelino", "the Manueline", 1495, 1521,
           rf"manuelin[oa]s?|manueline|{_TIME_OF} (?:de )?d(?:om)? manuel(?! ii)(?: i)?\b"),
    Period("renascimento", "o Renascimento", "the Renaissance", 1400, 1600, r"renascimento|renascenca|renascentistas?|renaissance"),
    Period("maneirismo", "o maneirismo", "Mannerism", 1520, 1620, r"maneirismo|maneiristas?|mannerism|mannerist"),
    # uma «pérola barroca» é uma pérola irregular, de qualquer época
    Period("barroco", "o barroco", "the Baroque", 1600, 1750, r"(?<!perola )(?<!perolas )barroc[oa]s?|(?<!pearl )(?<!pearls )baroque"),
    # «joao v\b» não apanha «joao vi»
    Period("joanino", "o tempo de D. João V", "the reign of King João V", 1706, 1750,
           rf"joanin[oa]s?|{_TIME_OF} (?:de )?d(?:om)? joao v\b"),
    Period("luis_xv", "o estilo Luís XV", "the Louis XV style", 1715, 1774, r"lui[sz] xv\b|louis xv\b"),
    Period("rococo", "o rococó", "the Rococo", 1730, 1790, r"rococo|rocaille"),
    Period("pombalino", "o período pombalino", "the Pombaline period", 1750, 1777,
           rf"pombalin[oa]s?|pombaline|{_TIME_OF} (?:de |do )?(?:marques de )?pombal"),
    Period("luis_xvi", "o estilo Luís XVI", "the Louis XVI style", 1774, 1792, r"lui[sz] xvi\b|louis xvi\b"),
    Period("d_maria", "o estilo D. Maria", "the D. Maria style", 1777, 1816, rf"{_TIME_OF} (?:de )?d(?:ona)? maria(?! ii)(?: i)?\b"),
    Period("neoclassico", "o neoclassicismo", "Neoclassicism", 1760, 1840, r"neoclassic[oa]s?|neoclassicismo|neoclassical|neoclassicism"),
    # «cenas românticas» é um tema, não o romantismo: só com a palavra do estilo ou depois do nome de uma arte
    Period("romantismo", "o romantismo", "Romanticism", 1800, 1880,
           r"romantismo|romanticism|(?:pinturas?|esculturas?|arte|epoca|periodo|estilo|paintings?|art) romantic[oa]?s?"),
    Period("naturalismo", "o naturalismo", "Naturalism", 1870, 1920, r"naturalismo|naturalistas?|naturalism"),
    Period("modernismo", "o modernismo", "Modernism", 1900, 1960, r"modernismo|modernistas?|modernism|modernist"),
)
KEYS: tuple[str, ...] = tuple(period.key for period in PERIODS)
_BY_KEY = {period.key: period for period in PERIODS}
_PATTERNS = tuple((period, re.compile(rf"\b(?:{period.words})\b")) for period in PERIODS)


def by_key(key: str) -> Period | None:
    """A época com este nome («barroco», «Barroco», «luis xv»)."""
    return _BY_KEY.get(fold(key).replace(" ", "_"))


def found_in(text: str) -> list[tuple[Period, str]]:
    """As épocas que o texto nomeia, pela ordem em que aparecem, cada uma com as palavras que a disseram
    (sem acentos): «pinturas barrocas» → [(barroco, «barrocas»)]."""
    folded = fold(text)
    found: list[tuple[int, Period, str]] = []
    for period, pattern in _PATTERNS:
        match = pattern.search(folded)
        if match:
            found.append((match.start(), period, match.group(0)))
    return [(period, words) for _start, period, words in sorted(found, key=lambda item: item[0])]


def says(text: str, period: Period) -> bool:
    """O texto nomeia esta época."""
    return any(other is period for other, _words in found_in(text))


def years_text(period: Period, *, english: bool = False) -> str:
    """«o barroco, de cerca de 1600 a 1750»: a época e os anos, como se dizem ao modelo que escreve."""
    if english:
        return f"{period.label_en}, from about {period.start_year} to {period.end_year}"
    return f"{period.label}, de cerca de {period.start_year} a {period.end_year}"
