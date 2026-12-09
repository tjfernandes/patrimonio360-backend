"""Um prompt em duas partes: a instrução e os dados.

A AMÁLIA usa o formato ChatML e, sem mensagem de sistema, o modelo recebe por
omissão «O teu nome é Amália, e és um modelo avançado de linguagem útil…».
Com a instrução e os dados juntos na mensagem do utilizador, respondia ao
visitante em vez de fazer o que a instrução pedia (a leitura do pedido
devolvia a resposta à pergunta no campo «pedido»). Com a instrução na
mensagem de sistema e só os dados na do utilizador, faz o que se pede
(docs/pre-processamento-na-amalia.md, 2026-12-05).

`SplitPrompt` é um `str`: como texto é a instrução seguida dos dados, que é o
que os registos, os testes e os modelos falsos dos testes leem. O serviço do
modelo (`LLMService`) manda `system` como mensagem de sistema e `user` como
mensagem do utilizador. `turns` são pares (utilizador, assistente) que vão
entre a mensagem de sistema e a do utilizador, como conversa anterior: exemplos
que a AMÁLIA segue melhor do que regras escritas (docs/seguimentos.md).
"""
from __future__ import annotations


class SplitPrompt(str):
    system: str
    user: str
    turns: tuple[tuple[str, str], ...]

    def __new__(cls, *, system: str, user: str, turns: tuple[tuple[str, str], ...] = ()) -> "SplitPrompt":
        examples = "".join(f"{asked}\n{answered}\n\n" for asked, answered in turns)
        prompt = super().__new__(cls, f"{system}\n\n{examples}{user}")
        prompt.system = system
        prompt.user = user
        prompt.turns = tuple(turns)
        return prompt


def split_prompt(message: str, system_prompt: str | None) -> tuple[str, str | None]:
    """(mensagem do utilizador, mensagem de sistema) de um pedido ao modelo. Uma
    mensagem de sistema dada à parte fica à frente da instrução do prompt."""
    if not isinstance(message, SplitPrompt):
        return message, system_prompt
    given = (system_prompt or "").strip()
    return message.user, f"{given}\n\n{message.system}" if given else message.system


def split_at(text: str, marker: str) -> SplitPrompt | str:
    """Um prompt escrito de seguida, partido onde começam os dados (`marker`, a última vez que aparece):
    a instrução fica antes, os dados a partir daí. Como texto fica igual ao que era. Sem o marcador, fica como veio."""
    index = text.rfind("\n\n" + marker)
    if index < 0:
        return text
    return SplitPrompt(system=text[:index], user=text[index + 2:])
