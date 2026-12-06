"""O rascunho da resposta.

Numa resposta com dois ou mais cartões, quem escreve é o pré-processamento: o
modelo escreve a abertura, que responde ao que foi perguntado, e uma frase
muito breve por peça (cada uma num pedido só com a ficha dessa peça). O texto
da resposta é a abertura e a frase de cada peça vai no cartão dela; o modelo
final não é chamado nessas respostas (docs/frases-nos-cartoes.md).
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class AnswerDraft:
    """O rascunho: a abertura e a frase de cada cartão, pela ordem dos cartões."""

    opening: str
    # a frase de cada cartão (None = sem frase)
    summaries: list[str | None]
    # a abertura é a dos números do catálogo, numa resposta por autor
    fixed_opening: bool = False
    info: dict[str, object] = field(default_factory=dict)
