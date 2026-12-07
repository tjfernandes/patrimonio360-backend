# Os campos das funções passam a filtrar a pesquisa

2026-12-07. Segue-se a `docs/funcoes-no-chat.md`. Até aqui, da função que o modelo escolhe só o tipo de
peça filtrava a pesquisa. Agora filtram também o material, o autor, o título, o número de inventário e
o termo de uma pergunta «o que é…?». E o texto de abertura deixa de negar o que os cartões mostram.

## O que mudou

1. **`get_artwork` tem o título e o número de inventário separados** (`title`, `inventory_number`).
   - Com o número («1086 Pint», «Quem fez o biombo 1638 Mov?»), o backend vai buscar a ficha com
     exatamente esse número. As regras que já havia não liam os números do MNAA: «1086 Pint» respondia
     «Não encontrei essa pintura».
   - Com o título («Quem pintou o Ecce Homo?»), a pesquisa fica só com as peças que têm esse título.
     Sem nenhuma peça com esse título («Custódia de Belém», que na ficha é só «Custódia»), a pesquisa
     corre como antes.
   - Um número que a mensagem não diz é inventado e sai. Um número sozinho que o modelo pôs no título
     passa para o campo certo.
2. **Uma função nova, `explain_term`**, para «O que é um biombo?», «Fala-me do barroco», «Quem foi
   D. Sebastião?». A pesquisa fica só com as peças cujas fichas falam do termo, e a abertura responde
   com o que essas fichas dizem, sem completar de memória. Se nenhuma ficha fala do termo, a mensagem
   segue como antes. Um termo que é um autor do museu («Quem foi Gregório Lopes?») trata-se como autor.
   «O que é isto?» não diz termo nenhum e segue como antes.
3. **O material de `search_artworks`** («esculturas em marfim») restringe a pesquisa às peças que o têm:
   o material normalizado dos campos enriquecidos, mais as fichas que o escrevem. Junta-se ao filtro do
   tipo. Vale também para as peças que vêm das legendas das fotografias.
4. **O autor de `search_artworks`** («pinturas de Bosch»). O nome confere-se com a lista de autores do
   museu; depois pergunta-se ao modelo se o visitante quer só as obras dele (a pergunta que já existia,
   agora feita antes da pesquisa). Com «sim», a pesquisa já filtra pelo autor. Depois da pesquisa não
   se pergunta mais nada: sai a ficha do autor e a abertura com os números do catálogo.
   - Um nome que dois autores partilham («Cranach», o Velho e o Jovem) não filtra; decide-se depois da
     pesquisa, como antes.
5. **Conjuntos fechados não passam pela escolha dos cartões.** As obras de um autor, as peças com um
   título e as fichas que falam de um termo são todas o que foi pedido. Em produção, a escolha dos
   cartões pelo modelo deixava «Quem foi Gregório Lopes?» e «Fala-me do estilo manuelino» sem cartão.
6. **A abertura que nega é pedida outra vez.** «Não temos biombos japoneses», com biombos japoneses nos
   cartões: o modelo só vê as fichas dos cartões, não o museu. Quando a abertura nega («não temos»,
   «não há», «não existem», «nenhuma»), pede-se outra sem o pedido do visitante, que diz só o que as
   peças são. Se também negar, fica «Encontrei estas peças.».

Em todos os casos, se o filtro não der nenhuma peça, a pesquisa repete-se sem os campos da função.

## Medições (MNAA salvo indicação, modelo real, 2026-12-07)

Escolha da função (`scripts/medir_funcoes.py funcoes`, `tests/function_choice_cases.py`, 166 mensagens):

- Função certa em 163 de 166, com oito funções (antes, com sete: os mesmos casos antigos).
- Os campos que agora filtram, depois de conferidos: material em 10 de 13, autor em 10 de 10, título em
  15 de 18, número de inventário em 9 de 9, termo em 14 de 14. Quando o campo falta, a pesquisa corre
  como antes.

Autor (`scripts/medir_funcoes.py autores`, `tests/author_card_cases.py`, seis museus):

- 74 pedidos com o nome de um autor: filtro pelo autor em 58, sempre o autor certo. Os outros 16
  decidem-se depois da pesquisa, como antes.
- 71 pedidos sem autor e 31 que não são só de um autor («parecidas com as de Zurbarán»): nenhum filtra.
- Chamadas ao modelo por causa do autor: uma em vez de três (a escolha dos cartões, «é um artista?» e
  «só as obras dele?»).

Abertura (`scripts/medir_abertura.py`, 199 pedidos reais com os cartões mostrados na altura):

- Aberturas que negam: 9 antes, 0 depois. As outras 190 não mudam de regra.

Listagens e pedidos normais (`scripts/medir_funcoes.py listagens normais reais=250`): iguais ao que
estava (listagem certa em 68 de 70; 2 de 69 pedidos normais respondidos com uma listagem).

Produção, antes desta alteração (41 pedidos de comparação, cartões conferidos com os dados):

| Pedidos | Hoje |
|---|---|
| Com material (10) | 60 de 80 cartões têm o material |
| Com número de inventário (6) | 3 mostram a peça certa; «1086 Pint» não encontra nada; «a 432 Pint» mostra a 530 Pint |
| Com título (3) | 10 de 17 cartões têm o título |
| «O que é…?» (6) | 19 de 40 cartões falam do termo; «Fala-me do barroco» 0 de 8; «estilo manuelino» recusado |
| Respostas que negam | 7 de 41 |

O «depois» destes 41 pedidos só se pode medir em produção (ver Limites).

## Limites

- A pesquisa completa só corre dentro do backend (os modelos de pesquisa ocupam a placa gráfica). Os
  filtros foram conferidos no índice e nos testes; o resultado de ponta a ponta mede-se depois de
  publicar, com os mesmos 41 pedidos.
- O modelo não preenche o material em «caixas de madeira», «objetos de cristal» e «peças de porcelana
  do século XVIII» (mexer na descrição do campo não mudou nada). Nesses pedidos a pesquisa é a de antes.
- A abertura de `explain_term` usa só as fichas. Não dá uma definição geral quando as fichas não a têm.
- O século e «nesta visita» continuam a ser lidos pelas regras que já havia.
- `plan_route` segue o caminho de antes.
