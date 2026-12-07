# A resposta final na forma do guia de RAG da AMÁLIA (2026-12-06)

O guia da equipa da AMÁLIA para aplicações RAG (<https://amalia-llm.github.io/rag.html>) descreve o fluxo em
seis passos e dá a forma do prompt final: primeiro os resultados da pesquisa, e no fim o pedido do utilizador,
com a instrução de responder com base neles.

```
Encontrámos <n> resultados para a pesquisa: {query}

Aqui estão os resultados:

<primeiro documento e fonte>
<...>

Com base nesta informação responde ao pedido do utilizador com os dados
relevantes, citando as fontes necessárias: {user_message}
```

O prompt final do backend (`build_final_answer_prompt_v2`) tinha a ordem contrária: as regras, a pergunta e, no
fim, os cartões. Passou a ter a do guia: as regras, depois «Encontrámos N resultados para a pesquisa: …», os
cartões, e no fim «Com base nesta informação responde ao pedido do visitante com os dados relevantes, citando as
peças pelo título: …». As regras e os cartões são os mesmos; mudou a ordem e a frase que fecha.

## O que o guia pede e o que o backend faz

| Passo do guia | No backend |
|---|---|
| 1. Filtro de segurança (modelo de salvaguardas AMALIA) | Não existe. É outro modelo a carregar numa GPU que já está cheia; não foi feito. |
| 2. O modelo decide se é preciso pesquisar e extrai os termos | A leitura do pedido e a reescrita da pesquisa, já refeitas para a AMÁLIA a 2026-12-05 (docs/pre-processamento-na-amalia.md). Não mudou. |
| 3 e 4. Pesquisa semântica no OpenSearch com um encoder | Pesquisa híbrida (palavras e significado) no OpenSearch, com o Qwen3-Embedding-8B. Não mudou. |
| 5 e 6. Os documentos no contexto e a resposta com as fontes | O prompt final, que passou à forma do guia (este documento). |

O prompt final é o que escreve a resposta quando a pesquisa traz um só cartão, quando há uma peça selecionada,
na pesquisa por imagem e por modelo 3D, e quando o rascunho falha (a lista no texto). Numa resposta com dois ou
mais cartões quem escreve é o rascunho (a abertura e a frase de cada cartão), que não mudou.

## O que ficou de fora da forma do guia

- **Pesquisa sem resultados.** O guia não diz nada para esse caso. Ficou a redação medida a 2026-11-16: com a
  forma do guia, mais duas respostas em 18 remetiam para o site do museu sem lhes perguntarem por horários.
- **As regras na mensagem de sistema.** No pré-processamento a instrução vai na mensagem de sistema. Aqui mediu
  pior: 5 de 132 respostas não paravam («A ficha não indica…» repetido até ao limite de tokens, 8,3 s cada). Fica
  tudo na mensagem do utilizador, como no exemplo do guia.
- **O pedido pelo aspeto.** O pedido continua a não ir no prompt (com ele à vista, a AMÁLIA dizia de cada peça o
  que o visitante pediu): fica «Encontrámos N resultados para a pesquisa do visitante.» e a frase final sem o pedido.

## Medição

`scripts/medir_prompt_final.py x3` e `scripts/medir_lista_da_resposta.py x2`, com a AMÁLIA real e fichas reais do
MNAA, corridos no `main` (o prompt de antes) e neste ramo. O primeiro não passa pela pesquisa nem pelo
pré-processamento: monta os cartões e o prompt como o serviço e pede a resposta. Três respostas por caso,
temperatura 0,4 (a de produção).

### Perguntas com resposta conhecida na ficha (uma ficha por pergunta)

| Grupo | Respostas | Certas, antes | Certas, forma do guia | Tempo mediano, antes | Tempo mediano, guia |
|---|---|---|---|---|---|
| Quem é o autor (a ficha tem autor) | 36 | 36 | 36 | 0,95 s | 0,30 s |
| De quando é | 36 | 36 | 36 | 1,19 s | 0,37 s |
| De que é feita | 12 | 12 | 12 | 0,85 s | 0,36 s |
| Quem é o autor (a ficha não tem autor) | 18 | 14 | 18 | 1,06 s | 0,77 s |
| Peça selecionada: «Quem a fez?» | 18 | 18 | 18 | 1,18 s | 0,28 s |
| Autor, em inglês | 12 | 12 | 12 | 1,52 s | 0,68 s |
| Pedido de pesquisa com um cartão («Mostra-me …») | 18 | 16 | 18 | 1,17 s | 1,12 s |
| **Total** | **150** | **144** | **150** | | |

«Certa» é contada por palavras: o apelido, o ano ou o material da ficha estão na resposta; numa ficha sem autor,
a resposta diz que não está indicado. As respostas assinaladas foram lidas:

- **Autores inventados.** Com o prompt de antes, 3 das 18 respostas sobre fichas sem autor davam um nome que a
  ficha não tem («Fuga para o Egipto» atribuída a Gregório Lopes, duas vezes; «Senhora com Rosário» a Cristóvão de
  Morais). Com a forma do guia, nenhuma. Nas duas formas, cerca de um terço dessas respostas (7 e 6 em 18)
  acrescenta uma atribuição vaga que a ficha não tem («um mestre anónimo do século XVI»).
- **Em inglês.** Com o prompt de antes, uma resposta negava o autor que a ficha tem («was not made by Claude
  Joseph Vernet»); contou como certa porque tem o apelido. Com a forma do guia, uma resposta acrescentou as
  datas de vida do pintor, que a ficha não tem.
- **Pedido com um cartão.** As duas erradas do prompt de antes diziam «não encontrei nenhum retrato da condessa
  de Burnay» e apresentavam-no a seguir.

Outras contagens nas mesmas 150 respostas:

| | Antes | Forma do guia |
|---|---|---|
| Falam da visita virtual sem lhes perguntarem | 61 | 18 |
| Com gerúndio que a ficha não tem | 32 | 13 |
| Cortadas pelo limite de tokens | 1 | 0 |
| Com marcadores internos ou anos que os cartões não têm | 0 | 1 (as datas de vida do pintor) |

As respostas a perguntas diretas ficam mais curtas (autor: 271 → 73 letras de mediana; data: 384 → 90): dizem o
que foi perguntado, sem a descrição da peça a seguir. Num pedido de pesquisa («Mostra-me o retrato do rei D.
Sebastião.») o tamanho é o mesmo (372 → 343). No serviço, o que a resposta diz da visita sem lhe perguntarem é
tirado depois (`_strip_tour_talk`); a medição conta-o antes disso.

### A lista no texto (o caminho de recurso, com o rascunho em baixo)

44 respostas, 288 cartões.

| | Antes | Forma do guia |
|---|---|---|
| Cartões que a AMÁLIA põe na sua linha da lista | 230 de 288 | 276 de 288 |
| Cartões que ela deixa por dizer | 12 | 1 |
| Respostas em que a rede teve de completar a lista | 10 | 2 |
| Respostas cortadas pelo limite de tokens | 3 | 0 |
| Resposta final com todos os cartões na lista | 43 de 44 | 44 de 44 |
| Tempo mediano (40 pedidos gerais) | 4,9 s | 4,7 s |
| Palavras por frase, mediana | 22 | 20 |

### Pesquisa sem resultados

O prompt é o mesmo. Em 18 respostas, nas duas medições: nenhuma nomeia peças, nenhuma dá horas ou preços, 6
remetem para o site (as 6 sobre horários e bilhetes).

## Limites da medição

- Duas ou três respostas por caso, com temperatura 0,4: diferenças de uma ou duas respostas são ruído.
- «Certa» é contada por palavras e as respostas assinaladas foram lidas; as outras não foram lidas uma a uma.
- A pesquisa por imagem e por modelo 3D usa o mesmo prompt e não foi medida.
- Não mede a pesquisa nem o pré-processamento, que não mudaram.
