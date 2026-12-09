import json
from typing import Any

from app.prompts.parts import SplitPrompt, split_at

# A forma dos pedidos de pré-processamento à AMÁLIA (docs/pre-processamento-na-amalia.md, 2026-12-05).
# A instrução vai na mensagem de sistema e a mensagem do visitante na do utilizador: com tudo junto na
# mensagem do utilizador, a AMÁLIA respondia ao visitante, ou escolhia a primeira opção em quase tudo.
# Antes da resposta diz, em poucas palavras, o que a mensagem pede: é isso que a faz ler a mensagem.
PREPROCESS_SYSTEM = (
    "És o pré-processador de um guia de museu. Lês a mensagem de um visitante e classificas o que ele pede. "
    "Não respondes ao visitante."
)


def _question(
    *, message: str, question: str, key: str, answers: str, in_system: bool, says: str | None = None, data: str | None = None,
) -> SplitPrompt:
    """Uma pergunta de escolha sobre a mensagem do visitante. `in_system`: a pergunta e as opções vão na
    mensagem de sistema (só a mensagem do visitante fica na do utilizador); senão vão com a mensagem.
    Qual das duas dá melhor muda de pergunta para pergunta: mede-se (scripts/medir_pre_processamento.py).
    `data`: o que muda de pedido para pedido além da mensagem (a peça à frente do visitante, o nome de um
    artista); vai na mensagem do utilizador, antes da mensagem do visitante."""
    first = says or '"o_que_pede": "em poucas palavras, o que a mensagem pede"'
    json_line = f'Responde só com JSON: {{{first}, "{key}": {answers}}}'
    visitor = f"Mensagem de um visitante do museu:\n«{message}»"
    if data:
        visitor = f"{data}\n\n{visitor}"
    if in_system:
        return SplitPrompt(system=f"{PREPROCESS_SYSTEM}\n\n{question}\n{json_line}", user=visitor)
    return SplitPrompt(system=PREPROCESS_SYSTEM, user=f"{visitor}\n\n{question}\n{json_line}")


FOLLOW_UP_RESOLUTION_SYSTEM_PROMPT = (
    "Resolves referências em follow-ups de pesquisa de um assistente de museu.\n"
    "A tua única tarefa é reescrever a mensagem atual como pesquisa autocontida,\n"
    "usando as mensagens anteriores do utilizador para resolver o que está implícito.\n"
    "Responde APENAS JSON válido.\n"
)


def build_request_reading_prompt(
    *,
    museum_name: str | None,
    history_lines: list[str],
    message: str,
) -> str:
    """Leitura do pedido. Redação medida a 2026-11-16 em
    120 casos × 3 execuções (tests/request_reading_cases.py): seguimento e
    língua 120/120, pedido 118/120. Qualquer alteração repete essa medição.

    Forma para a AMÁLIA, medida a 2026-12-05 (scripts/medir_pre_processamento.py
    leitura). Com a redação anterior, toda na mensagem do utilizador, a AMÁLIA
    respondia ao visitante no campo «pedido» e dizia seguimento em 48 das 100
    mensagens completas. Com a instrução na mensagem de sistema e o lembrete no
    fim da do utilizador: seguimento 120/120, língua 114/120, pedido 114/120
    (com a segunda pergunta, hoje build_follow_up_request_prompt). A redação é
    sensível: «true|false» em vez de «false|true», a língua explicada com «olha
    só para a mensagem», ou o pedido descrito antes do seguimento, e os
    seguimentos deixavam de se reconhecer (8/16) ou tudo passava a seguimento
    (76/100). No exemplo do JSON os valores ficam «...»: com uma descrição lá
    dentro («pt|en|es|outra»), a AMÁLIA devolvia a descrição.
    """
    history = "\n".join(line for line in history_lines if line.strip()) or "(nenhuma)"
    museum = (museum_name or "").strip() or "museu"
    return SplitPrompt(
        system=(
            f"És o pré-processador de um guia de museu (visita virtual 360° ao {museum}). "
            "Lês a mensagem de um visitante, tendo em conta a conversa anterior. "
            "Não respondes ao visitante nem à pergunta dele: só devolves a leitura da mensagem.\n\n"
            'Devolves só JSON: {"lingua": "...", "seguimento": false|true, "pedido": "..."}\n\n'
            'lingua: "pt" se a mensagem do visitante está escrita em português, "en" se está em inglês, "es" se está em espanhol, '
            '"outra" nos outros casos.\n'
            "seguimento: false quando a mensagem diz sozinha o que pede, que é o caso normal, mesmo havendo conversa anterior. "
            "true só quando a mensagem não se percebe sem a conversa anterior "
            "(pronomes como «o», «ela», «delas», «it»; «e…?», «só as…»).\n"
            "pedido: a mensagem do visitante, reescrita de forma completa, na língua em que está (nunca a traduzas), com as referências resolvidas "
            "pela conversa anterior («Quem o fez?» depois de se falar da Custódia de Belém → «Quem fez a Custódia de Belém?»). "
            "Se a mensagem já é completa, copia-a tal como está. Não acrescentes nada que não esteja na mensagem ou na conversa."
        ),
        user=(
            f"CONVERSA ANTERIOR:\n{history}\n\nMENSAGEM DO VISITANTE:\n«{message}»\n\n"
            "Devolve o JSON da leitura desta mensagem (não lhe respondas)."
        ),
    )


# O pedido completo de um seguimento. A AMÁLIA segue exemplos melhor do que regras: as regras vão na mensagem de
# sistema e os exemplos como conversa anterior (pedido → resposta), antes da mensagem do visitante. Parte do último
# pedido COMPLETO (guardado na sessão), não das mensagens cruas, para os seguimentos encadeados («e em ouro» →
# «e do século XIX?»). Medido a 2026-12-09 (scripts/medir_seguimentos.py, tests/follow_up_cases.py): pedidos mal
# completados 24 de 72 → 2 de 72 nos seguimentos de afinação; 12 de 34 → 3 de 34 nos de controlo; das 14
# mensagens que se percebem sozinhas, nenhuma alterada. docs/seguimentos.md.
_FOLLOW_UP_RULES = (
    "És o pré-processador de um guia de museu. Recebes o PEDIDO ANTERIOR do visitante, o que o guia mostrou e a MENSAGEM "
    "NOVA. Escreves o pedido que o visitante faz com a mensagem nova, completo, para se perceber sem a conversa. Não lhe "
    "respondes.\n"
    "Como fazer:\n"
    "1. Se a mensagem nova já se percebe sozinha (diz o que procura ou de que fala), é um pedido novo: copia-a tal como "
    "está, sem nada do pedido anterior.\n"
    "2. Se a mensagem nova só muda ou junta uma parte do pedido anterior, parte do PEDIDO ANTERIOR e muda só isso; o resto "
    "fica igual. Uma época, um material, um tipo de peça ou um autor novos ficam no lugar dos que havia; uma condição nova "
    "(«só as de…», «com…», «na visita») junta-se. As palavras «só», «apenas», «ou», «sem», «exceto» e «não» ficam no pedido.\n"
    "3. Se a mensagem fala de uma peça que o guia mostrou («a segunda», «essa», «o», «a»), escreve o título dessa peça; se "
    "fala do autor dela («desse autor», «do mesmo pintor»), escreve o nome do autor.\n"
    "4. Se a mensagem pergunta pelas peças mostradas («qual delas», «quais estão na visita»), diz de que peças se fala, com "
    "as palavras do pedido anterior.\n"
    "5. Escreve na língua da mensagem nova. Não acrescentes nada que não esteja no pedido anterior ou na mensagem.\n"
    'Devolves só JSON: {"pedido": "..."}'
)

# (pedido anterior, o que o guia mostrou, mensagem nova, pedido completo). Nenhum é das perguntas de medição; dois
# são mensagens que se percebem sozinhas e ficam como estão.
_FOLLOW_UP_EXAMPLES = (
    ("Mostra-me jarras do século XVIII", "mostrou 2 peças: Jarra; Jarra (par)", "e do século XVII?", "Mostra-me jarras do século XVII"),
    ("Mostra-me colares de ouro", "mostrou 2 peças: Colar; Colar com pendente", "Tens tapeçarias?", "Tens tapeçarias?"),
    ("Mostra-me colares de ouro", "mostrou 2 peças: Colar; Colar com pendente", "e de coral?", "Mostra-me colares de coral"),
    ("Mostra-me retratos de Columbano", "mostrou 3 peças: Retrato de Homem; Retrato de Senhora; Auto-retrato", "fala-me do terceiro",
     "Fala-me do Auto-retrato de Columbano"),
    ("Mostra-me moedas anteriores a 1500", "mostrou 2 peças: Moeda; Moeda", "e posteriores?", "Mostra-me moedas posteriores a 1500"),
    ("Mostra-me o Painel do Infante", "mostrou 1 peça: Painel do Infante (Nuno Gonçalves)", "O que é uma custódia?", "O que é uma custódia?"),
    ("Mostra-me tapetes", "mostrou 2 peças: Tapete; Tapete", "só os persas", "Mostra-me tapetes persas"),
    ("Mostra-me pratos de estanho", "mostrou 2 peças: Prato; Prato", "e apenas de cobre?", "Mostra-me pratos apenas de cobre"),
    ("Mostra-me o Painel do Infante", "mostrou 1 peça: Painel do Infante (Nuno Gonçalves)", "de que é feito?", "De que é feito o Painel do Infante?"),
    ("Mostra-me o Retrato de Mulher", "mostrou 1 peça: Retrato de Mulher (Columbano Bordalo Pinheiro)", "há mais desse pintor?",
     "Há mais obras de Columbano Bordalo Pinheiro?"),
    ("Mostra-me leques", "mostrou 2 peças: Leque; Leque", "quais são os mais antigos?", "Quais são os leques mais antigos?"),
    ("Faz-me um percurso sobre ourivesaria", "criou um percurso de 12 paragens sobre «ourivesaria»", "tira as três últimas",
     "Faz-me um percurso sobre ourivesaria sem as três últimas paragens"),
)


def _follow_up_input(previous_request: str, shown: str, message: str) -> str:
    return f"PEDIDO ANTERIOR: {previous_request}\nO GUIA: {shown}\nMENSAGEM NOVA: «{message}»"


def build_follow_up_request_prompt(*, previous_request: str, shown: str, message: str) -> SplitPrompt:
    """O pedido completo de um seguimento («e depois de Cristo?» depois de «Encontra estátuas religiosas antes de
    Cristo» → «Encontra estátuas religiosas depois de Cristo»). `previous_request` é o último pedido completo da
    conversa; `shown`, o que o guia mostrou nessa resposta («mostrou 2 peças: …»). Uma mensagem que se percebe
    sozinha volta como está."""
    return SplitPrompt(
        system=_FOLLOW_UP_RULES,
        user=_follow_up_input(previous_request, shown or "(nada)", message),
        turns=tuple(
            (_follow_up_input(previous, said, new), json.dumps({"pedido": complete}, ensure_ascii=False))
            for previous, said, new, complete in _FOLLOW_UP_EXAMPLES
        ),
    )


def build_author_name_prompt(*, message: str, words: str) -> str:
    """Ficha do autor: `words` são as palavras da mensagem que
    estão no nome de um autor das peças mostradas. São o nome de um artista?
    Só a resposta A junta a ficha.

    Redação medida a 2026-11-18 (tests/author_card_cases.py, seis museus): 71
    de 74 mensagens com o nome de um autor recebem A; 6 de 71 perguntas feitas
    para enganar também («Que autor tem mais obras?», «Onde fica a sala do
    Germain?»). Com a AMÁLIA (2026-12-05, scripts/medir_pre_processamento.py
    autor): 70 de 74 e 18 de 18 nomes que não são de artistas; esta pergunta é a
    única que mede melhor junto da mensagem do que na mensagem de sistema (46 de
    74 lá). O prompt não diz o nome do autor no catálogo: com ele, o modelo
    respondia A a quase tudo (13 de 71, e a 34 de 129 mensagens reais em vez de
    19). Pedir ao modelo para escolher o autor numa lista também não serviu:
    com «Gregório Lopes» em primeiro, escolhia o segundo. Pelo código do
    serviço, só com os autores dos cartões: 68 de 74 e 1 de 71
    (docs/ficha-do-autor.md). Qualquer alteração repete a medição.
    """
    return _question(
        message=message,
        question=(
            f"Na mensagem, «{words}» é o nome de quê?\n"
            "A) de um artista ou de uma oficina (quem fez obras)\n"
            "B) de um santo, de uma figura religiosa ou de quem está representado numa obra\n"
            "C) de um rei, de uma rainha ou de outra figura histórica\n"
            "D) de um lugar, de uma sala ou de um museu\n"
            "E) de uma peça\n"
            "F) não é um nome próprio"
        ),
        key="resposta", answers='"A" a "F"', in_system=False,
    )


IMPLICIT_ARTIFACT_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWYZ"  # sem o X, que é a peça aberta na visita
IMPLICIT_ARTIFACT_OPEN_LETTER = "X"


def build_implicit_artifact_prompt(*, entities: list[dict], open_piece: dict | None, message: str) -> str:
    """Peça implícita pelo modelo: de que peça do ecrã fala
    a mensagem? `entities` são as peças mostradas, pela ordem do ecrã (`title`,
    `inventory_number`, `set_name`); `open_piece` é a peça aberta na visita quando não é
    uma delas. O modelo responde com a letra, ou «nenhuma».

    Redação medida a 2026-11-19 (tests/implicit_artifact_cases.py): com a posição e o n.º
    de inventário resolvidos antes por procura exata e as regras como rede, 67 de 68 casos
    de afinação e 57 de 59 de validação (regras sozinhas: 61 e 52). O que a medição ensinou:
    - a lista vai por letras: com números, o modelo respondia com o n.º de inventário;
    - o campo «quantas» vem primeiro: sem ele, uma pesquisa no plural com as palavras de um
      cartão («Retratos de família») era lida como esse cartão;
    - a peça aberta na visita vai à parte, com a letra X: no fim da lista, era «o último»;
    - muitas condições na resposta «nenhuma» fazem o modelo recusar referências claras;
    - uma só pergunta para tudo (peça nomeada, peça em foco, pesquisa) dá 50 a 61 de 68: o
      modelo confunde pesquisas com perguntas sobre a peça em foco. Essa parte fica nas regras.

    Redação mudada a 2026-11-21. Em produção, com um só cartão no ecrã («Tentações de Santo
    Antão»), «E gregório Lopes?» foi lida como esse cartão: a mensagem fala de «uma» coisa e
    só havia uma letra para escolher. Em 36 seguimentos que mudam de assunto (o nome de uma
    pessoa, uma peça que não está no ecrã, outro tipo de peças) a redação anterior acertava
    26. Agora o modelo escreve primeiro o nome que a mensagem diz, e só depois a letra:
    36 de 36, e 149 dos 153 casos anteriores (antes, 150). O campo «uma ou várias» chama-se
    «fala_de»: com «quantas», «tem quantas figuras?» era lido como várias peças.
    Qualquer alteração repete a medição (docs/peca-implicita-pelo-modelo.md).

    Desde 2026-12-09 as perguntas vão na mensagem de sistema e as peças do ecrã e a mensagem do
    visitante na do utilizador (antes ia tudo na do utilizador): 185 dos 192 casos, antes 183
    (scripts/medir_peca_implicita.py, os seis grupos).
    """

    def line(letter: str, entity: dict) -> str:
        text = f"{letter}) " + (f"«{entity['title']}»" if entity.get("title") else "peça sem título")
        if entity.get("inventory_number"):
            text += f" (n.º {entity['inventory_number']})"
        if entity.get("set_name"):
            text += f" — do conjunto «{entity['set_name']}»"
        return text

    listed = "\n".join(line(letter, entity) for letter, entity in zip(IMPLICIT_ARTIFACT_LETTERS, entities))
    if open_piece is not None:
        listed += ("\n" if listed else "") + "Fora desta lista, o visitante tem aberta na visita a peça:\n"
        listed += line(IMPLICIT_ARTIFACT_OPEN_LETTER, open_piece)
    return SplitPrompt(
        system=(
            "Um visitante de um museu fala com um assistente. Recebes as peças que o ecrã lhe mostra, pela ordem em que "
            "aparecem, e a mensagem dele. Não respondes ao visitante: dizes de que peça do ecrã a mensagem fala.\n\n"
            "Primeiro: que nome diz a mensagem (de uma peça, de uma pessoa, de um tipo de peças)? Se não diz nenhum, «nenhum».\n"
            "Segundo: a mensagem fala de uma peça só, ou de várias peças (um tipo de peças)?\n"
            "Depois: se fala de uma só e esse nome, um número de inventário ou uma posição no ecrã aponta para uma destas peças, a letra dessa peça. "
            "Senão, «nenhuma»: fala de várias, o nome é de uma pessoa ou de uma peça que não é nenhuma destas, ou a mensagem não diz de que peça fala.\n"
            'Responde só com JSON: {"nome": "o nome que a mensagem diz, ou nenhum", "fala_de": "uma peça" ou "várias peças", "peca": "letra" ou "nenhuma"}'
        ),
        user=f"O ecrã mostra estas peças, por esta ordem:\n{listed}\n\nMensagem do visitante:\n«{message}»",
    )


def build_focused_author_prompt(*, message: str, title: str, author: str, previous: str | None = None) -> str:
    """Autor da peça em foco: o visitante tem uma
    peça à frente (a que o minichat mostra) e a mensagem não diz nome nenhum.
    Pede as outras obras de quem a fez? Só a resposta A troca o pedido por
    «obras de <autor da peça>».

    Redação medida a 2026-11-19 com o Qwen3-VL-8B (tests/focused_author_cases.py,
    50 mensagens × 3 peças × 3 execuções, scripts/medir_autor_da_peca.py): as 18
    que pedem as obras do autor recebem A; das 16 perguntas sobre a peça, uma
    recebe A («quem é o autor?»); dos 16 outros pedidos, um recebe A em duas das
    três peças («Há obras de Gregório Lopes?»), e é a lista de autores que o
    apanha no serviço (other_author_words). Com três respostas em vez de quatro,
    sem a B, quatro dos outros pedidos recebiam A.

    Mudada a 2026-11-21. Em produção, depois de «Encontra peças chinesas», «e
    japonesas?» recebeu A e passou a «obras de Jean-Baptiste Pillement», o autor
    do primeiro cartão. Em 20 seguimentos de uma pesquisa («e de prata?», «e do
    século XVI?», «e portuguesas?»), 15 estavam certos. Só mudar a resposta D não
    chegou (17 de 20): o modelo precisa de saber o que o visitante pediu antes.
    Com o pedido anterior (`previous`) dito numa frase depois da peça, e a
    continuação desse pedido na resposta D: 20 de 20, e as três listas como
    estavam, com e sem pedido anterior (com ele, «quem fez isto?» também recebe
    A, como «quem é o autor?»). Com o pedido anterior no cimo do prompt, quatro
    perguntas sobre a peça recebiam A. Qualquer alteração repete a medição.

    Com a AMÁLIA (2026-12-05, scripts/medir_autor_da_peca.py): com a redação
    anterior respondia A a quase tudo (45 certas em 120); com a pergunta na
    mensagem de sistema e «o que pede» antes da letra, 100 em 120 (o Qwen fazia
    115): falha sobretudo em reconhecer o pedido das obras do autor (27 de 36),
    e aí fica a pesquisa de sempre.
    """
    piece = f"«{title}»" if (title or "").strip() else "uma peça"
    before = f" O pedido anterior do visitante foi «{previous.strip()}»." if (previous or "").strip() else ""
    return _question(
        message=message,
        # A peça e o pedido anterior ficam na pergunta, na mensagem de sistema. Com eles na mensagem do
        # utilizador (medido a 2026-12-09, scripts/medir_autor_da_peca.py) os seguimentos de uma pesquisa
        # («e pinturas?», «e do século XVI?») passavam a ser lidos como «obras deste autor»: 11 de 20 certos,
        # contra 20 de 20 assim (docs/prompts-sistema-e-utilizador.md).
        question=(
            f"O visitante tem à frente {piece}, de {author}.{before} O que pede a mensagem?\n"
            "A) as outras obras de quem fez esta peça, ou saber quem ele foi, sem dizer o nome "
            "(«deste autor», «do mesmo autor», «dele», «o que mais fez?», «quem foi ele?»)\n"
            "B) obras ou informação de um artista que a própria mensagem nomeia "
            "(«obras de Zurbarán», «quem foi Josefa de Óbidos?»)\n"
            "C) alguma coisa sobre esta peça (o que é, o que representa, quem a fez, de quando é, de que é feita, onde está)\n"
            "D) peças parecidas com esta, peças que a mensagem descreve, a continuação do pedido anterior "
            "(«e em bronze?», «e medievais?»), uma sala, um percurso ou conversa"
        ),
        key="resposta", answers='"A", "B", "C" ou "D"', in_system=True,
    )


def build_author_only_prompt(*, message: str, words: str) -> str:
    """Só peças do autor: a mensagem diz o nome de um
    artista (`words`, já confirmado por build_author_name_prompt). O visitante
    quer só as obras dele? Só a resposta A restringe os cartões ao autor.

    Redação medida a 2026-11-19 (tests/author_card_cases.py, seis museus): as 74
    mensagens que pedem um autor recebem A; das 31 que dizem o nome de um autor
    mas querem também outros («obras de Cranach e de Holbein», «pintores
    parecidos com Silva Porto», «sem ser as da Josefa de Óbidos»), 2 recebem A.
    Outras redações deram pior: «Que obras quer o visitante?» e «O visitante
    quer ver só obras de X?» deixavam passar 13 e 16 das 31; sem o texto entre
    parênteses na resposta A, 3 «Quem foi X?» em 74 recebiam B. Qualquer
    alteração repete a medição (docs/ficha-do-autor.md).

    Com a AMÁLIA (2026-12-05): 74 de 74 e 5 de 5 com a pergunta na mensagem de
    sistema e «o que pede» antes da letra; com a redação anterior, 2 de 5.

    Desde 2026-12-09 a pergunta, na mensagem de sistema, é fixa, e o nome do artista
    vai na mensagem do utilizador, antes da mensagem do visitante: 73 de 74 e 5 de 5,
    o mesmo que com o nome dentro da pergunta (scripts/medir_pre_processamento.py autor).
    """
    return _question(
        message=message,
        data=f"Artista: «{words}»",
        question=(
            "Recebes o nome de um artista e a mensagem de um visitante. Para responder a esta mensagem, que peças do "
            "museu se devem mostrar?\n"
            "A) só peças feitas por esse artista (o visitante quer as obras dele ou saber quem foi)\n"
            "B) peças desse artista e de outro artista que a mensagem também nomeia\n"
            "C) peças de artistas parecidos com esse, do mesmo tempo ou do mesmo género\n"
            "D) peças de outros artistas, e não desse"
        ),
        key="resposta", answers='"A", "B", "C" ou "D"', in_system=True,
    )


def build_visual_request_prompt(*, message: str) -> str:
    """O visitante descreve as peças pelo aspeto?

    Só a resposta A liga o ramo visual da pesquisa (legendas das fotografias),
    e só é perguntado quando as regras de retrieval/visual_intent.py não viram
    sinal visual.

    Redação medida a 2026-11-19 com o Qwen3-VL-8B (tests/visual_intent_cases.py,
    85 mensagens do MNAA × 3 execuções, scripts/medir_intencao_visual.py): dos
    40 pedidos pelo aspeto, 38 recebem A (falham «esculturas em madeira» e «há
    alguma coisa com elefantes?», que recebem B); dos 45 que não são visuais,
    nenhum recebe A; as três execuções deram sempre a mesma letra; mediana de
    93 ms por chamada. As regras, sozinhas, só viam 1 dos 40. É a primeira
    redação e os casos não serviram para a afinar. Qualquer alteração repete a
    medição.

    Com a AMÁLIA (2026-12-05) a pergunta é «sim ou não», com o critério do
    pedido dito antes («sim» é a letra A de antes). Com as três letras na
    mensagem do utilizador respondia A a quase tudo (16 de 45 pedidos não
    visuais certos); com elas na mensagem de sistema nunca ligava o ramo visual
    a mais (45 de 45), mas só reconhecia 20 dos 40 pedidos pelo aspeto, e
    «Há pinturas com barcos?» ia para a pesquisa de texto e trazia desenhos.
    Em «sim ou não»: 39 de 40 e 40 de 45 nos casos (que serviram para a
    afinar). Nos pedidos reais liga o ramo visual em 15 de 43 em que o Qwen
    não ligava («Tens tapeçarias?», «Quem pintou as Tentações de Santo
    Antão?»), cada um com mais 2,5 s da escolha pelo aspeto. Entre perder
    metade dos pedidos pelo aspeto e ligar o ramo visual a mais nos pedidos
    simples, ficou o segundo (decisão de 2026-12-05).
    """
    return _question(
        message=message,
        question=(
            "A mensagem descreve o ASPETO das peças que o visitante quer ver, isto é, o que se vê nelas: a cor, a forma, o brilho, "
            "o material de que são feitas, ou o que nelas aparece (animais, flores, pessoas, objetos, uma cena, uma paisagem)?\n"
            "Responde «não» se pede peças só pelo nome, pelo autor, pela época, pela origem ou pelo tipo "
            "(como «pinturas», «Bosch», «século XVI», «arte japonesa»), e também se não pede peças "
            "(pergunta um facto, pede um percurso, uma sala, uma lista, ou é conversa)."
        ),
        key="resposta", answers='"sim" ou "não"', in_system=True,
        says='"o_que_pede": "em poucas palavras, por que critério o visitante pede as peças"',
    )


def build_follow_up_resolution_prompt(
    *,
    current_message: str,
    previous_user_messages: list[str],
) -> str:
    previous_lines = "\n".join(f"- {message}" for message in previous_user_messages) or "- (vazio)"
    return split_at(
        (
            "Reescreve a MENSAGEM_ATUAL como uma pesquisa autocontida, resolvendo referências\n"
            "com as MENSAGENS_ANTERIORES do utilizador.\n\n"
            "Regras obrigatórias:\n"
            "- Usa APENAS palavras da MENSAGEM_ATUAL e das MENSAGENS_ANTERIORES; nunca inventes termos novos.\n"
            "- Mantém a língua da MENSAGEM_ATUAL; nunca traduzas.\n"
            "- Nunca acrescentes nomes de museus, slugs ou códigos.\n"
            "- Se a MENSAGEM_ATUAL já for autocontida, ou não for uma pesquisa, copia-a tal e qual.\n\n"
            "Exemplos:\n"
            "MENSAGENS_ANTERIORES:\n- encontra brincos de ouro\nMENSAGEM_ATUAL: e de prata?\n"
            "output: {\"resolved_query\":\"brincos de prata\"}\n"
            "MENSAGENS_ANTERIORES:\n- painéis com pássaros\nMENSAGEM_ATUAL: e com flores?\n"
            "output: {\"resolved_query\":\"painéis com flores\"}\n"
            "MENSAGENS_ANTERIORES:\n- mostra vestidos de noiva\nMENSAGEM_ATUAL: há mais?\n"
            "output: {\"resolved_query\":\"vestidos de noiva\"}\n"
            "MENSAGENS_ANTERIORES:\n- azulejos azuis\nMENSAGEM_ATUAL: quero ver esculturas\n"
            "output: {\"resolved_query\":\"quero ver esculturas\"}\n\n"
            "Responde apenas JSON:\n"
            "{\"resolved_query\":\"...\"}\n\n"
            "MENSAGENS_ANTERIORES:\n"
            f"{previous_lines}\n"
            f"MENSAGEM_ATUAL: {current_message}\n"
        ),
        "MENSAGENS_ANTERIORES:\n",
    )


def build_retrieval_query_rewrite_prompt(
    *,
    user_query: str,
    filters: dict[str, Any],
    sort: dict[str, Any],
) -> str:
    return split_at(
        (
            "És um extrator de expressões de pesquisa para um índice de acervo museológico.\n\n"
            "A tua tarefa NÃO é responder ao utilizador.\n"
            "A tua tarefa NÃO é resumir a pergunta.\n"
            "A tua tarefa é extrair a expressão nominal concreta que deve ser pesquisada no índice.\n\n"
            "Regras obrigatórias:\n"
            "- Mantém a expressão do utilizador na mesma língua.\n"
            "- Nunca traduzas.\n"
            "- Nunca substituas por sinónimos.\n"
            "- Nunca mudes singular/plural.\n"
            "- Nunca removas palavras internas de expressões compostas: \"de\", \"do\", \"da\", \"dos\", \"das\" devem ficar quando fazem parte do nome.\n"
            "- Nao incluas anos, datas, seculos, decadas ou periodos historicos quando forem restricoes temporais; isso e filtro de metadata.\n"
            "- Nao incluas frases de scope como \"nesta visita virtual\", \"na visita 360\" ou \"no tour\"; isso e filtro de metadata.\n"
            "- A query extraida sera usada tanto para BM25 como para embeddings; deve ser curta, nominal e pesquisavel.\n"
            "- Remove intencoes de resposta, ranking ou planeamento: \"porque sao importantes\", \"para Portugal\", \"nao devo perder\", \"imperdivel\", \"recomendados\", \"15 minutos\", \"tempo limitado\".\n"
            "- Remove molduras interrogativas: \"quem sao\", \"quais sao\", \"se eu tiver\", \"o que\", \"porque\", \"explica\".\n"
            "- Remove apenas intenção/conversa: \"consegues\", \"podes\", \"encontra\", \"existem\", \"há\", \"quero\", \"procuro\".\n"
            "- Remove termos genéricos de enquadramento: \"museu\", \"acervo\", \"coleção\", \"peças\", \"objetos\", exceto se forem a única coisa pesquisável.\n"
            "- Se existir uma expressão específica de objeto, material, tema, autor ou título, usa essa expressão.\n"
            "- Prefere a expressão específica mais longa em vez de uma palavra isolada.\n"
            "- Se não tiveres certeza, copia a expressão mais literal da pergunta; não inventes uma query nova.\n"
            "- NUNCA acrescentes palavras que não estão na user_query — em particular nomes de museus, slugs ou códigos (mnt, mnaz, mnsr, mj, cmag, mnaa) e localidades.\n"
            "- Se a user_query não contém NADA pesquisável (saudação, agradecimento, conversa), devolve {\"lexical_query\":\"\"} — nunca inventes uma pesquisa.\n\n"
            "Exemplos:\n"
            "user_query: Encontra brincos\n"
            "output: {\"lexical_query\":\"brincos\"}\n"
            "user_query: Olá\n"
            "output: {\"lexical_query\":\"\"}\n"
            "user_query: obrigado, gostei muito\n"
            "output: {\"lexical_query\":\"\"}\n"
            "user_query: vestidos pretos\n"
            "output: {\"lexical_query\":\"vestidos pretos\"}\n"
            "user_query: Consegues encontrar vestidos de noiva?\n"
            "output: {\"lexical_query\":\"vestidos de noiva\"}\n"
            "user_query: existem fatos de banho no acervo do museu?\n"
            "output: {\"lexical_query\":\"fatos de banho\"}\n"
            "user_query: há túmulos de reis?\n"
            "output: {\"lexical_query\":\"túmulos de reis\"}\n"
            "user_query: e o túmulo de Fernando Pessoa\n"
            "output: {\"lexical_query\":\"túmulo de Fernando Pessoa\"}\n\n"
            "user_query: Quem são as personalidades sepultadas nos Jerónimos e porque são importantes para Portugal?\n"
            "output: {\"lexical_query\":\"personalidades sepultadas nos Jerónimos\"}\n"
            "user_query: Se eu tiver apenas 15 minutos para uma visita virtual, quais são os objetos que não devo perder?\n"
            "output: {\"lexical_query\":\"objetos\"}\n\n"
            "Contraexemplos proibidos:\n"
            "- \"fatos de banho\" nunca deve virar \"banhos\".\n"
            "- \"vestidos de noiva\" nunca deve virar \"vestidos\".\n"
            "- \"túmulo de Fernando Pessoa\" nunca deve virar \"Fernando Pessoa\" se o objeto \"túmulo\" foi pedido.\n"
            "- Nunca incluir \"museu\", \"acervo\" ou \"coleção\" quando há termos específicos.\n\n"
            "Responde apenas JSON:\n"
            "{\"lexical_query\":\"...\"}\n\n"
            f"user_query: {user_query}\n"
            f"active_filters_json: {json.dumps(filters, ensure_ascii=True)}\n"
            f"active_sort_json: {json.dumps(sort, ensure_ascii=True)}\n"
        ),
        "user_query: ",
    )
