# O pré-processamento passa a ser feito pela AMÁLIA (2026-12-05)

Entre 2026-11-16 e 2026-12-05 as chamadas antes da resposta (ler o pedido, reconhecer listagens e autores, escolher os
cartões, escrever o rascunho) iam a um segundo modelo, o Qwen3-VL-8B, e a AMÁLIA só escrevia o texto final. O
requisito é o chat usar só a AMÁLIA. O estado com o Qwen no chat ficou no ramo `com-qwen-2026-12-05`.

O Qwen3-VL-8B continua a ser o modelo de visão: confirma a peça no «apontar» (`POINT_VERIFY_*`) e serve o
varrimento offline de objetos (`tools/apontar`) e as outras ferramentas offline (`tools/percursos`,
`tools/enriquecimento`, `scripts/retratos_dos_autores`). Só saiu do chat.

Medido com a versão da AMÁLIA que está em produção, `carminho/AMALIA-9B-50-DPO`. A versão nova
(`amalia-llm/AMALIA-S-9B-1226-DPO`, com ferramentas) ainda não estava acessível; quando estiver, repete-se a medição
com os mesmos scripts. Ficou acessível e entrou em produção a 2026-12-07: a medição está em
`docs/modelo-novo-da-amalia.md`.

## O que saiu

- As definições `CHAT_PREPROCESS_LLM_*` e o serviço que as lia. `preprocess_llm_service` continua a existir no
  código, mas é o serviço da AMÁLIA.

Não mudam os embeddings (Qwen3-Embedding-8B e Qwen3-VL-Embedding-8B), os índices, nem os dados já feitos com o
modelo de visão (legendas, temas, «o que se vê na fotografia»).

O modelo de visão foi tirado por engano no PR #73 (o `deploy/vlm/amalia_vlm.sh`, o que o `amalia_online.sh` e o
`amalia_offline.sh` faziam com ele, e o modelo por omissão do «apontar») e a confirmação do apontar esteve
desligada em produção umas horas, a 2026-12-05. Voltou tudo como estava.

## Como se pergunta à AMÁLIA

Da documentação da equipa (o modelo usa o formato ChatML; sem mensagem de sistema recebe por omissão «O teu nome é
Amália, e és um modelo avançado de linguagem útil…»; o guia de RAG faz uma pergunta por decisão) e do que se mediu:

1. **A instrução vai na mensagem de sistema, os dados na do utilizador.** Com tudo junto na mensagem do utilizador, a
   AMÁLIA respondia ao visitante em vez de fazer o que a instrução pedia: na leitura do pedido devolvia a resposta à
   pergunta no campo «pedido» («Quantas cadeiras há?» → «Não há informação prévia sobre o número de cadeiras…»).
   `app/prompts/parts.py` tem `SplitPrompt`, um texto com as duas partes; o `LLMService` manda cada uma no seu sítio.
2. **Um lembrete no fim da mensagem do utilizador** («Devolve o JSON da leitura desta mensagem (não lhe respondas).»).
3. **Nas perguntas de escolha, dizer primeiro o que a mensagem pede.** Com três ou mais opções a AMÁLIA escolhia a
   primeira em quase tudo. Com um campo `"o_que_pede"` antes da letra, lê a mensagem.
4. **Sim ou não, quando dá.** A intenção visual e a salvaguarda das listagens passaram de letras a «sim ou não».
5. **No exemplo do JSON os valores ficam «...».** Com uma descrição lá dentro (`"lingua": "pt|en|es|outra"`), a
   AMÁLIA devolvia a descrição.
6. **Pedir menos do que se quer.** Com «no máximo 25 palavras» escrevia 25 de mediana e passava em 53 de 130; com
   «no máximo 20», 22 de mediana.
7. **Uma coisa por pedido.** A leitura do pedido reconhece um seguimento mas copia a mensagem em vez de a completar;
   uma segunda pergunta, só para completar, resolve.

Prender a resposta a um esquema JSON garante o formato mas não muda a decisão (medido na intenção visual: 15 de 45
com esquema, 14 sem ele).

Nada disto é universal: a mesma forma que acerta num passo falha noutro. O nome do autor mede melhor com a pergunta
junto da mensagem (70 de 74) do que na mensagem de sistema (46 de 74); as listagens ao contrário. Por isso cada
passo tem a sua forma, escolhida pela medição, e `_question(..., in_system=…)` em
`app/prompts/query_planner_prompts.py` diz qual.

## Medição, passo a passo

Casos anotados (`scripts/medir_pre_processamento.py`, `medir_autor_da_peca.py`, `medir_peca_implicita.py`), certos
em cada grupo:

| Passo | Casos | Qwen | AMÁLIA, prompts de antes | AMÁLIA, prompts novos |
|---|---|---|---|---|
| Leitura do pedido: seguimento | 120 | 120 | 72 | 120 |
| Leitura do pedido: língua | 120 | 119 | 107 | 114 |
| Leitura do pedido: pedido completado | 120 | 117 | 116 | 114 |
| Listagens: a letra certa | 70 | 68 | 56 | 70 |
| Listagens: a salvaguarda deixa passar | 70 | 64 | 40 | 53 |
| Listagens: pedidos normais que não são apanhados | 69 | 64 | 69 | 68 |
| Nome de um artista | 74 | 71 | 69 | 70 |
| Nome que não é de artista | 18 | 18 | 16 | 18 |
| Só peças do autor | 74 | 73 | 74 | 74 |
| Não quer só as do autor | 5 | 5 | 2 | 5 |
| Intenção visual: pedidos pelo aspeto | 40 | 38 | 40 | 39 |
| Intenção visual: pedidos que não são pelo aspeto | 45 | 45 | 16 | 40 |
| Autor da peça em foco (oito listas) | 120 | 115 | 45 | 100 |
| Peça implícita (prompt igual) | 77 | 74 | 74 | 74 |

Pedidos reais guardados no registo de produção desde 2026-11-24 (`scripts/medir_passos_com_pedidos_reais.py`), em
quantos a AMÁLIA diz o mesmo que o Qwen disse:

| Passo | Pedidos | Prompts de antes | Prompts novos |
|---|---|---|---|
| Leitura do pedido (seguimento e língua) | 113 | 4 | 103 |
| Listagens (as duas perguntas) | 64 | 59 | 59 |
| Reescrita da pesquisa | 62 | 56 | 57 |
| Intenção visual | 43 | 20 | 25 |
| Escolha dos cartões (a mesma escolha) | 60 | 5 | 20 |

A resposta do Qwen é a referência, não a verdade.

### Os passos em que a AMÁLIA fica atrás

- **Escolha dos cartões.** Foi o passo que levou ao Qwen em novembro, e continua a ser o mais fraco. Com a lista
  pedida de uma vez, a AMÁLIA deixava de fora cartões certos (246 dos que o Qwen escolhia, em 60 pedidos); com uma
  pergunta por cartão aceitava quase todos («Fala-me da Custódia de Belém.» ficava com 8 cartões em vez de 1). Ficou
  assim: diz primeiro se o pedido é por uma peça concreta ou por várias; se é por uma, vale a lista dela («Custódia
  de Belém» fica com 1, «painéis de são vicente» com os quatro painéis e mais um); se é por várias, ficam todos os
  cartões da pesquisa. Cartão a cartão, coincide com o Qwen em 74% (o Qwen deixava de fora 324 dos 900 cartões; a
  AMÁLIA deixa 190 desses à vista e tira 45 que o Qwen mostrava). Às vezes lê mal o pedido: «Mostra-me cadeiras.»
  como peça concreta, «painéis de são vicente» como várias. Por isso, quando ela diz «várias» e o pedido é o título
  de cartões («Tentações de Santo Antão»), ficam esses cartões e não todos (`_cards_titled_as_the_request`).
- **Intenção visual.** Em «sim ou não» reconhece 39 dos 40 pedidos pelo aspeto, mas liga o ramo visual a mais: em 5
  dos 45 casos não visuais e em 15 dos 43 pedidos reais em que o Qwen não ligava («Tens tapeçarias?», «Quem pintou
  as Tentações de Santo Antão?»). Cada um desses leva mais 2,5 s da escolha pelo aspeto e pode trazer peças pela
  legenda. A forma com as três letras na mensagem de sistema nunca o ligava a mais (45 de 45), mas só reconhecia 20
  dos 40 pedidos pelo aspeto: esteve em produção umas horas, e «Há pinturas com barcos?» trazia sobretudo desenhos.
  Entre as duas, ficou «sim ou não» (decisão de 2026-12-05).
- **Salvaguarda das listagens.** Deixa passar 53 das 70 listagens (o Qwen, 64). Uma listagem que não passa segue
  para a pesquisa de sempre.
- **Escolha pelo aspeto.** Em 20 pedidos aceita 182 peças onde o Qwen aceitava 152 (entram 71, saem 41). Não há
  resposta certa anotada.
- **Frases dos cartões.** Mais compridas (22 palavras de mediana contra 20; 27 de 130 passam das 25) e com mais
  palavras que a ficha não tem (101 de 130 frases contra 59): enfeita («um exemplo notável da arte da laca»). Não
  foram lidas uma a uma.
- **Língua.** Em 6 de 120 mensagens dá a língua errada, quase sempre «pt» numa mensagem em inglês.

### Tempo

A AMÁLIA demora cerca do dobro em cada chamada, e as perguntas de escolha levam agora uma linha a mais:

| Passo | Qwen | AMÁLIA |
|---|---|---|
| Leitura do pedido | 0,25 s | 0,45 s |
| Uma pergunta de escolha | 0,09 s | 0,4 s |
| Escolha dos cartões (15 cartões) | 0,6 s | 1,3 a 1,7 s |
| Escolha pelo aspeto (20 peças) | 1,5 s | 2,3 s (máximo 3,7 s; o limite é 4 s) |
| Frases dos cartões e abertura | 0,8 s | 2,0 s |

O tempo de uma resposta inteira só se mede em produção, depois da troca.

## Em produção (2026-12-05, 17:28)

As 50 perguntas de `docs/perguntas-teste-campos-enriquecidos.md` e as dez do teste das frases nos cartões, no
backend com o chat só na AMÁLIA:

- As 30 contagens e as 2 listagens respondem o mesmo, em 0,6 s.
- As pesquisas respondem em 3,5 a 6,7 s. Com o Qwen e as frases nos cartões eram 1,6 a 5,3 s.
- Duas falhas vistas e corrigidas a seguir: a escolha dos cartões saía cortada pelo limite de tokens quando havia
  muitos cartões com o aspeto (a resposta ia então pelo caminho antigo e demorava 16 s); e «Tentações de Santo
  Antão» mostrava oito peças em vez das duas, com um texto sobre Santo António.
- A abertura diz muitas vezes «no Museu Nacional de Arte Antiga», contra a instrução.

Com a intenção visual de volta a «sim ou não» (18:11), mais duas, do ramo visual ligado a mais ou de mais:

- «Há pinturas com barcos?» esgotava os 4 s da escolha dos cartões (os cartões levam o aspeto e a escolha pelo
  aspeto corre ao mesmo tempo) e a resposta ia pelo caminho antigo, em 12 a 16 s e sem frases nos cartões. O limite
  passou a 8 s.
- «Tentações de Santo Antão» ligava o ramo visual, a escolha pelo aspeto aceitava sete peças e o texto falava de
  Santo António. Quando o pedido nomeia a peça escolhida, as peças escolhidas pelo aspeto não entram
  (`_request_names_card`).

## O que não foi medido

- O efeito de ponta a ponta para lá dessas 60 perguntas: os números de cima são de cada passo, com cartões ou
  mensagens fixos.
- O tema dos percursos (`route_planning`), que também usa este serviço: o prompt ficou como estava.
- A resolução do seguimento pelas regras antigas e o router por LLM: quase não correm em produção (4 pedidos em 12
  dias, e nenhum).
- Inglês e espanhol, fora dos casos das listas.

## Para repetir com outro modelo

```
python scripts/medir_pre_processamento.py --ver
python scripts/medir_autor_da_peca.py x1
python scripts/medir_peca_implicita.py validar x1
python scripts/medir_escolha_visual.py
python scripts/medir_frases_dos_cartoes.py x1 --variantes=cartoes
python scripts/medir_passos_com_pedidos_reais.py extrair --modelo=Qwen --saida=pedidos.json
python scripts/medir_passos_com_pedidos_reais.py comparar pedidos.json --ver
```

Os pedidos extraídos têm mensagens de visitantes: ficam fora do repositório.

## Testes

`tests/test_card_summaries.py` (as duas partes do prompt e o que o serviço manda ao modelo),
`tests/test_request_reading.py` (a segunda pergunta), `tests/test_card_preselection.py` (peça concreta ou várias),
`tests/test_visual_card_facts.py` (sim ou não), `tests/test_catalogue_listings.py` (a salvaguarda).

## Para pôr em produção

No `.env`: tirar as linhas `CHAT_PREPROCESS_LLM_*` e reiniciar o backend. `POINT_VERIFY_ENABLED` fica como estava
(ligada), e o vLLM da porta 8005 continua a correr. Para voltar atrás: o ramo `com-qwen-2026-12-05` e a cópia do
`.env` desse dia.
