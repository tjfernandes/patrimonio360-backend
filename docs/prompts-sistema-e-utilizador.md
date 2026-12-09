# Prompts: o que vai na mensagem de sistema e o que vai na do utilizador

2026-12-09, com o `amalia-llm/AMALIA-S-9B-1226-DPO` (revisão 8fbece1c). Regra seguida: as regras, que são
fixas, vão na mensagem de sistema; o que muda de pedido para pedido (a mensagem do visitante, as fichas, o
nome de um artista) vai na do utilizador. Cada passo foi medido antes e depois; onde a regra piorou o
resultado, ficou como estava e diz-se porquê.

## O que mudou

| Passo | Antes | Agora | Medição |
|---|---|---|---|
| Abertura (`rascunho_abertura`) | «És o pré-processador…» e o pedido do visitante no meio das regras, na mensagem de sistema | «És a Amália, a guia virtual de um museu.» e regras fixas no sistema; fichas e, no fim, o pedido, no utilizador | 199 pedidos reais: negam à primeira 2 (antes 9); nenhuma nega no fim (a rede apanha-as) |
| Frase de cada cartão (`rascunho_frase`) | idem | regras fixas no sistema; no utilizador, o que o visitante procurava, a ficha e um lembrete no fim | 400 cartões de produção: refeitas pelo serviço 53 (antes 49); dizem uma coisa pedida que a ficha tem 315 (antes 310) |
| Abertura de «o que é / quem foi» | o termo e a pergunta dentro das regras | regras fixas no sistema; fichas, termo e pergunta no utilizador | 26 perguntas com os cartões de produção: sem abertura 2 (antes 2); mediana 31 palavras (antes 37) |
| Peça implícita (`peca_implicita`) | tudo na mensagem do utilizador | perguntas no sistema; peças do ecrã e mensagem no utilizador | 185 de 192 casos (antes 183) |
| Só peças do autor (`so_pecas_do_autor`) | o nome do artista dentro da pergunta, no sistema | pergunta fixa no sistema; «Artista: «…»» no utilizador | 73 de 74 e 5 de 5 (igual) |
| Interpretação temporal | regras na mensagem do utilizador | regras no sistema; só a pergunta no utilizador | 24 pedidos: 19 iguais; 3 períodos que ficavam por resolver passam a ter anos |
| Reescrita da pesquisa | as cinco primeiras linhas da instrução iam duas vezes no sistema | vão uma vez | 150 pedidos reais: 145 iguais |

## O que ficou como estava, e porquê

- **Resposta final** (uma só peça, peça selecionada, pesquisa por imagem): continua toda na mensagem do
  utilizador, na forma do guia da equipa da AMÁLIA (docs/resposta-final-na-forma-do-guia.md). Com as regras no
  sistema (`scripts/medir_prompt_final.py x3`, 150 respostas) já nenhuma fica sem parar, como acontecia com o
  modelo anterior, mas a uma pergunta direta («De quando é…?») a resposta passa a trazer a descrição da peça e
  a dizer se está na visita sem lho perguntarem: mediana de 98 para 196 letras, falam da visita 20 de 36
  (antes 6).
- **Autor da peça em foco**: a peça que o visitante tem à frente e o pedido anterior ficam na pergunta, no
  sistema. Com eles na mensagem do utilizador (`scripts/medir_autor_da_peca.py`), os seguimentos de uma
  pesquisa («e pinturas?», «e do século XVI?») eram lidos como «obras deste autor»: 11 de 20 certos, contra
  20 de 20.

## A abertura e a rede

O modelo só vê as fichas dos cartões e não sabe o que o museu não tem. Três redações, nos mesmos 199 pedidos
reais (`scripts/medir_abertura.py reais=200`):

| Redação | Negam à primeira |
|---|---|
| a de antes (o pedido no sistema) | 9 |
| «nunca digas que o museu não tem, que não há…» | 8 |
| «foram escolhidas para este pedido… diz sempre, pela positiva, o que elas são» | 2 |

Dizer ao modelo o que não deve escrever não mudou nada; dizer-lhe o que deve escrever, sim. «Tens biombos
japoneses?» abria com «Não temos biombos japoneses…» ao lado de biombos; agora abre com «Sim, temos vários
biombos japoneses…». As duas que ainda negam («nenhuma delas apresenta colares de pérolas») são apanhadas
pelo serviço, que pede a abertura sem o pedido (`build_plain_opening_prompt`): a rede fica, e usa-se em 1%
dos pedidos em vez de 4,5%.

## A frase do cartão: o pedido como contexto e um lembrete no fim

A primeira forma publicada (2026-12-09, #107) punha na mensagem do utilizador «PEDIDO DO VISITANTE: «…»» e
depois a ficha. Nos 244 cartões de `scripts/medir_frases_dos_cartoes.py` parecia igual à de antes (33 frases
refeitas pelo serviço, antes 26), mas em produção, nas 276 perguntas dos testes, o modelo respondia ao pedido
em vez de descrever a peça: «não representa D. Sebastião» num tecido, «um exemplo de arte namban» num
candelabro de Meissen. Medido em 400 cartões dessas respostas, com as mesmas fichas e pedidos:

| Redação | Frases que o serviço manda refazer | Dizem uma coisa pedida que a ficha tem |
|---|---|---|
| a de antes (o pedido no sistema, «És o pré-processador…») | 49 | 310 |
| a de antes, com «És a Amália…» | 54 | 306 |
| regras no sistema; «PEDIDO DO VISITANTE: «…»» e a ficha no utilizador (#107) | 115 | 326 |
| regras no sistema; «O que o visitante procurava: «…»» e a ficha | 110 | 321 |
| a anterior, com o lembrete no fim («só com o que esta ficha diz») | 53 | 315 |

Ficou a última. A lição: os 244 cartões do script não chegam para decidir a redação da frase; mede-se também
com os cartões de pedidos reais.

`scripts/medir_frases_dos_cartoes.py` foi acertado para a forma nova: lia como ficha tudo o que vinha depois
de «FICHA:».
