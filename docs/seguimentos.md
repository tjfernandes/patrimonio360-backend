# Seguimentos na conversa

2026-12-09. Substitui a frase acrescentada em docs/seguimento-que-muda-uma-parte.md (#113).

## O problema

Num seguimento («e depois de cristo?», «e em bronze?», «fala-me da segunda»), o pedido que segue para a escolha
da função e para a pesquisa tem de ser o pedido completo. Exemplo real:

- «Encontra estátuas antes de cristo de religiosas» → nada.
- «e depois de cristo?» → a leitura deu «Depois de Cristo?», a função escolhida foi `explain_term` e apareceram
  custódias, olhas da Baixela Germain e uma arca.

O que havia: a leitura do pedido (`leitura_do_pedido`) devolvia ao mesmo tempo a língua, se é seguimento e o
pedido reescrito; só quando esse pedido vinha igual à mensagem se fazia uma segunda pergunta (`pedido_completo`).
Medido pelo caminho do serviço (abaixo), o pedido completo saía mal em 47 de 132 seguimentos. E a leitura tomava
por seguimento mensagens que se percebem sozinhas: das 14 mensagens completas depois de uma conversa, a segunda
pergunta estragou 1 («Mostra-me a Custódia de Belém» → «Quem fez a Custódia de Belém?»).

## O que mudou

1. **O pedido completo vem sempre da segunda pergunta.** A leitura continua a dizer a língua e se é seguimento;
   num seguimento, o pedido é o da segunda pergunta (`build_follow_up_request_prompt`).
2. **A segunda pergunta parte do último pedido completo**, guardado na sessão (`ChatSessionState.last_request`),
   e do que o guia mostrou a seguir. Não da conversa crua: num seguimento de um seguimento («brincos de prata» →
   «e em ouro, apenas» → «e do século XIX?»), o pedido anterior já é «Mostra-me brincos de ouro».
3. **Regras na mensagem de sistema, exemplos como conversa anterior.** Doze pares (pedido anterior, o que o guia
   mostrou, mensagem nova → pedido completo) vão como turnos utilizador → assistente antes da mensagem do
   visitante (`SplitPrompt.turns`, que o `LLMService` manda como mensagens). Dois dos exemplos são mensagens que se
   percebem sozinhas e voltam como vieram. Nenhum exemplo é uma das perguntas de medição.
4. **Se a segunda pergunta devolve a mensagem como veio, a mensagem percebe-se sozinha**: deixa de ser seguimento
   (a conversa anterior não entra na pesquisa).

## Porquê exemplos como turnos

Com a primeira redação das regras novas (a final só lhes junta a regra 1 e a do autor), medido nos 36 seguimentos de afinação × 2 (temperatura 0, chamada direta):

| Forma | Pedidos maus |
|---|---|
| A segunda pergunta de antes (conversa crua, regras com dois exemplos) | 24 de 72 |
| Regras novas, sem exemplos | 20 de 72 |
| Regras novas, exemplos escritos na mensagem de sistema («… → …») | 6 de 72 |
| Regras novas, exemplos como turnos de conversa | 2 de 72 |

Sem exemplos, o modelo junta em vez de trocar («e do século XIX?» → «retratos do século XVIII e do século XIX»;
«e de ouro?» → «cálices de prata e de ouro»). Com os exemplos escritos nas regras ainda junta autores. Como turnos
de conversa, imita-os.

## Medição pelo caminho do serviço

`scripts/medir_seguimentos.py 2`: a leitura e a segunda pergunta como no serviço (`_read_request_with_llm`), com o
modelo real, duas voltas. Casos em `tests/follow_up_cases.py` e os 16 seguimentos de `tests/request_reading_cases.py`.

| Casos | Antes | Agora |
|---|---|---|
| Afinação (36 seguimentos: época, material, tipo, autor, condição, contagem, peça mostrada, conjunto, percurso, outra peça, encadeados) | 47/72 | 70/72 |
| Controlo (14 seguimentos escritos de outra maneira) | 18/28 | 28/28 |

(Depois de #116 o controlo tem 19 seguimentos, com dois de «só» e «apenas» e três de «ou», «também» e «sem»: 38/38.)
| Os 16 seguimentos antigos | 20/32 | 26/32 |
| Mensagens que se percebem sozinhas (14), têm de ficar como vêm | 25/28 | 28/28 |

O que fica mal:

- «e a terceira, de quando é?» → «Qual é a data da terceira obra de Zurbarán?» (não escreve o título).
- «Desse autor há mais?» depois de «Fala-me da Salomé do Cranach», quando o guia mostrou a peça sem o autor.
- As duas mensagens em inglês saem em português («And who made it?» → «Quem pintou as Tentações de Santo
  Antão?»). A referência fica bem resolvida e a língua da resposta vem da leitura, por isso a resposta continua em
  inglês.

## Custo

Uma chamada a mais em cada seguimento que antes não a tinha (a leitura já dava um pedido diferente da mensagem).
Medido: mediana de 263 ms (de 190 a 470 ms), com os exemplos na cache do vLLM.

## «só», «apenas», «ou», «sem» ficam no pedido (#116)

«e apenas de prata» depois de «Encontra cruzes de prata» dava «Encontra-me cruzes de prata»: o «apenas»
perdia-se, e com ele o pedido de só as peças de prata (docs/e-ou-so-sem.md). A regra 2 diz agora «As palavras
«só», «apenas», «ou», «sem», «exceto» e «não» ficam no pedido.», e há um exemplo a mais: «Mostra-me pratos de estanho» → «e apenas de
cobre?» → «Mostra-me pratos apenas de cobre». O exemplo dos tapetes («só os persas» → «Mostra-me tapetes
persas») ficou como estava: escrito com «só», «e do Gregório Lopes?» perdia o tipo de peça em 5 de 60
pedidos.

Medido em 6 voltas nos 10 seguimentos afetados: sem a regra, 48/60 («e em ouro, apenas» → «Mostra-me brincos
em ouro»); com a regra e o exemplo, 60/60. Nos casos todos, duas voltas: afinação 70/72, controlo 38/38 (com
«e apenas de prata», «e em ouro, apenas», «e também de prata?», «mas sem as portuguesas» e «ou de pedra»),
seguimentos antigos 26/32 (as mesmas 3 falhas que em produção), mensagens sozinhas 28/28, como antes.

Mesmo assim, numa conversa real «e apenas de prata» depois de «e de prata?» voltou sem o «apenas». As
ligações que a própria mensagem do visitante tem valem por cima do pedido completado (`request_logic.overlay`,
docs/e-ou-so-sem.md).
