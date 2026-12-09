# A resposta a uma pesquisa com uma só peça, a proveniência e os limites dos séculos

2026-12-09. Três regras do prompt da resposta final (`build_final_answer_prompt_v2`) e uma correção na pesquisa
por século. Vêm dos testes das 245 perguntas em português (`docs/amalia-dev-testes-maus.pdf`).

## O que mudou no prompt

| Regra | Antes | Agora |
|---|---|---|
| Pesquisa com um só cartão | «Numa pesquisa: … uma linha por peça, com o título e uma só frase curta», e a regra da lista numerada | «Há uma só peça: responde ao que o visitante perguntou num parágrafo curto, em texto corrido, sem listas e sem negrito.» |
| O que a ficha não tem | «se faltar, diz "a ficha não indica"» | «se o visitante perguntar por um dado que o cartão não tem, diz que não tens essa informação; do que falta e ninguém perguntou, não fales» |
| Proveniência | (nada) | «"Proveniência" é de onde a peça veio para o museu. A peça está neste museu: nunca digas que se encontra, está exposta ou está depositada no sítio da proveniência; se falares dele, diz "veio de…".» |

A primeira só entra numa pesquisa de texto com um cartão. Com vários cartões, numa peça selecionada, numa pesquisa
por imagem ou quando o modelo escolhe os cartões, as regras ficam como estavam. As outras duas entram sempre.

## Medições

Respostas reais dos testes (25 perguntas com um cartão, 3 respostas cada, com o prompt de produção e com o novo):

| | Antes | Agora |
|---|---|---|
| Negrito ou listas | 23 de 75 | 0 de 75 |
| Falam de «ficha» ou «cartão» | 5 de 75 | 0 de 75 |
| Respostas que não param | 0 | 0 |
| Tamanho (mediana) | 346 letras | 315 letras |

Nas 10 peças cuja proveniência é um sítio (palácio, academia, convento), 8 respostas cada: a proveniência dita como
o sítio onde a peça está («encontra-se no Palácio das Necessidades») em 9 de 80 antes e 0 de 80 agora.

`scripts/medir_prompt_final.py x3` (150 respostas com resposta conhecida nas fichas):

| | Antes | Agora |
|---|---|---|
| Certas | 145 de 150 | 148 de 150 |
| Negrito ou listas | 6 | 0 |
| Falam de «ficha» ou «cartão» | 11 | 0 |
| Falam da visita sem lhes perguntarem | 57 | 31 |
| «Quem é o autor de…?» (mediana) | 224 letras | 73 letras |
| «De quando é…?» (mediana) | 94 letras | 50 letras |

As «erradas» que sobram são respostas certas que a regra de contagem não reconhecia («não se conhece o nome do
autor»); a regra foi alargada depois desta medição.

A regra da proveniência reduz o erro, não o elimina: nesta segunda medição, 2 de 168 respostas ainda dizem que o
«Apolo» de Francisco Leal Garcia «encontra-se na Academia Nacional de Belas Artes».

## O que não se resolveu com o prompt

Medido nas 109 aberturas reais dos testes, com regras a mais na mensagem de sistema da abertura:

- a abertura que diz que as peças «não são» o que foi pedido: 11 antes, 11 depois;
- a abertura que diz «são do século XVII» com metade dos cartões de outro século: 5 antes, 5 depois (a causa era
  a pesquisa, ver abaixo);
- a pergunta por uma peça concreta que vem com outras parecidas: a regra acertou num caso e noutro respondeu
  «A Custódia de Belém é feita de prata» (é de ouro). Não entrou.

## Limites dos séculos

`_extract_century_temporal_query` dava ao século XVII o intervalo 1600–1699. O catálogo guarda «século XVI» como
1501–1600 e o filtro é por sobreposição, por isso o ano 1600 ficava nos dois séculos e a pesquisa trazia as peças
do século anterior: em «cerâmica do século XVII», 5 dos 8 cartões eram do XVI. O intervalo passa a 1601–1700, como
em `century_of`. A contagem («quantos vestidos do século XVIII…») diz agora «entre 1701 e 1800».

Os percursos (`route_planning`) usam os séculos do índice das paragens e não foram mexidos.

## Uma só peça encontrada pelo aspeto (2026-12-09)

A regra de uma só peça não valia quando a pesquisa era pelo aspeto (`visual_answer_rule`): aí o prompt mandava
«destaca até três pelo título» ou «uma linha por peça», e a resposta saía na forma do guia, com lista e negrito
(«pratas barrocas nesta visita»: «Encontrámos 1 peça… - **Bacia de barba**»). Agora, com um só cartão, a regra
de uma só peça vale também aí, e a regra do aspeto fica numa versão para uma peça («Diz que encontraste esta
peça, pelo título, e o que o cartão dela mostra…»). Continua sem o texto do pedido.

Medido com o modelo real nos dois casos reais do registo (o Prato 7581 Cer e a Bacia de barba 1798 Our), 5
respostas cada, temperatura 0,4: com lista ou negrito 9 de 10 → 0 de 10.
