# As funções do modelo no chat

2026-12-07. O chat passa a perguntar ao modelo de texto (AMALIA-S-9B-1226-DPO) que função serve a
mensagem do visitante, no formato de funções do próprio modelo, e a frase de cada cartão passa a
responder ao pedido quanto a essa peça.

## O que mudou

1. **Escolha da função** (`app/services/function_calls.py`, passo `escolha_da_funcao`). Um pedido ao
   modelo, com sete funções: `search_artworks`, `count_artworks`, `list_values`, `get_artwork`,
   `plan_route`, `museum_info`, `small_talk` (desde a ronda seguinte são oito, com `explain_term`:
   `docs/filtros-das-funcoes.md`). Substitui os dois pedidos que reconheciam as listagens do
   acervo. Faz-se depois das regras (onde estou, salas, contagens, saudações) e da leitura do pedido,
   e só em mensagens de texto sem peça selecionada.
2. **O modelo propõe, o backend confere.** Nada na geração obriga o modelo a respeitar os valores
   permitidos, e ele engana-se. Cada coisa que propõe só vale com apoio na mensagem:
   - `type` (o tipo de peça): tem de ser uma categoria do museu e a mensagem tem de ter a palavra
     («pinturas», «quadros»). Os tipos que o modelo pode escolher são as categorias de cada museu.
   - `list_values`: a mensagem tem de ter a palavra do que se lista («autores», «materiais»…) e não
     apontar para uma peça («este quadro»).
   - `count_artworks`: a mensagem tem de ter uma palavra de contagem.
   - `museum_info` e `small_talk`: a mensagem tem de ter a palavra (horário, bilhete, olá, obrigado…).
   Sem apoio, ou com o modelo em baixo, a mensagem segue para a pesquisa, como antes.
3. **O que cada função faz.**
   - `search_artworks` com `type`: a pesquisa filtra pela categoria do catálogo, também nas peças que
     vêm das legendas das fotografias. Se não houver nada desse tipo, procura outra vez sem o filtro.
   - `list_values`: a listagem do acervo de sempre.
   - `count_artworks`: a contagem de sempre, para as perguntas que as regras não apanhavam
     («Há quantas peças de prata?»).
   - `museum_info`: resposta fixa. Diz a morada quando o perfil do museu a tem; para horários, preços
     e contactos remete para o site oficial (o modelo inventava-os).
   - `small_talk`: as respostas fixas de saudação, agradecimento e despedida.
   - `get_artwork` e `plan_route`: a mensagem segue o caminho de hoje (a pesquisa trata as peças pelo
     nome; os percursos reconhecem-se por regras, antes).
4. **A frase de cada cartão** responde ao pedido do visitante quanto a essa peça, só com a ficha dela.
   O pedido vai sempre no prompt, também nas perguntas pelo aspeto. Uma frase que use uma palavra do
   pedido que a ficha não tem («com colar», quando a ficha diz «joia») é refeita sem o pedido e diz só
   o que a peça é.

## O que não se usa

- Os campos `century` e `in_tour_only` ficam no registo (`chat.function_choice`): a pesquisa continua a
  ler o século e «nesta visita» pelas regras que já tinha. O material, o autor, o título e o número de
  inventário passaram a filtrar a pesquisa na ronda seguinte (`docs/filtros-das-funcoes.md`).
- «Fora do tema» (`small_talk` com `off_topic`): com mensagens reais o modelo disse-o de «O que é um
  biombo?» e de «Quem foi D. Sebastião?». Não há palavra que o confirme; essas mensagens seguem para a
  pesquisa, como antes.

## Medições (MNAA, modelo real, 2026-12-07)

Escolha da função, com cada mensagem a passar pelo chat até à pesquisa (`scripts/medir_funcoes.py`):

| | antes | agora |
|---|---|---|
| Listagens reconhecidas (70) | 69 | 68 |
| Pedidos normais respondidos com uma listagem ou contagem do acervo (69) | 17 | 2 |
| Tempo até à pesquisa, mediana | 1,76 s | 1,5 s |

Os 2 que ficam: «Há pintores portugueses?» e «Are there any Flemish painters?» (respondem com a lista
dos autores). A listagem que se perdeu: «Who made the works in this museum?».

Com as últimas 250 mensagens diferentes dos registos de produção: o destino é o mesmo de então em
todas menos uma («Olá, tudo bm?», que passa a ter a resposta de saudação). O filtro por tipo entra em
53 das 192 pesquisas; em 18 o modelo propôs um tipo que a mensagem não diz («biombos» → mobiliário,
«cálices» → ourivesaria) e o tipo não se usou.

Frase dos cartões, 25 pedidos com os cartões fixos, duas execuções
(`scripts/medir_frases_dos_cartoes.py`):

| | antes | agora |
|---|---|---|
| Fichas que dizem uma coisa pedida: a frase diz-a (148) | 76 | 133 |
| Frases que dizem uma coisa pedida sem a ficha a dizer (316) | 0 | 0 |
| Frases refeitas sem o pedido (316) | – | 32 |
| Tempo da resposta, mediana | 1,9 s | 2,0 s |

Sem a conferência da frase com a ficha, 5 frases em 130 inventavam (um colar que a ficha não tem).
Uma instrução mais apertada no prompt duplicou as invenções; ficou a conferência no serviço.

## Limites

- A pesquisa completa (embeddings e reordenação) só corre dentro do backend: o filtro por tipo foi
  conferido no índice (as contagens por categoria batem certo) e nos testes, não numa pesquisa
  completa fora de produção.
- As funções levam cerca de 2700 tokens de pedido em cada mensagem.
- Em inglês a frase do cartão não se confere com a ficha (que está em português): numa pergunta pelo
  aspeto o pedido não vai, como antes.
