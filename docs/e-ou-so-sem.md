# «e», «ou», «só» e «sem» em todos os campos

2026-12-09. Os pedidos ligam valores: «brincos de ouro ou prata», «pinturas do século XVI ou XVII», «obras de
Cranach e de Holbein», «esculturas que não sejam de madeira», «cruzes apenas de prata». A função de pesquisa tem
um valor por campo e a pesquisa enchia os cartões com as peças mais parecidas: «e apenas de prata», depois de
cruzes de ouro, mostrava a Cruz Processional de 1214, de ouro.

O código: `app/services/request_logic.py` lê o texto (que valores o pedido nomeia, em que campo, como se ligam);
`ChatService._logic_scope` passa cada valor às peças que o têm no índice e junta-as. Testes:
`tests/test_request_logic.py` (o texto) e `tests/test_function_filters.py`, `TestLogic` (as peças, num museu
pequeno de teste).

## Os campos

| Campo | Os valores | As peças de cada valor |
|---|---|---|
| tipo | o tipo enriquecido (`enr_tipo`) e as categorias do catálogo, no singular e no plural | o tipo enriquecido, o título que começa por ele («Par de brincos»), a categoria |
| material | os materiais enriquecidos (`enr_materiais`); «pedras» são gemas | o material enriquecido, o material e a técnica da ficha, o texto da ficha (como o `material` da função) |
| técnica | as técnicas enriquecidas; «a óleo» é «pintura a óleo» | a técnica enriquecida e a da ficha |
| origem | 15 países e os adjetivos («portuguesas», «flamengo», «indo-português», «persas») | o país enriquecido e o centro de fabrico (o país, as cidades: Goa, Jingdezhen, Limoges…) |
| autor | o autor que a função leu e os nomes ligados a ele («de Bosch ou de Dürer») | as peças do autor; «Cranach» são o Velho e o Jovem |
| época | os séculos («XVI», «16», «V a.C.»), as épocas («barroco»), «antes/depois de Cristo» | as peças cujas datas tocam nesses anos |

## As ligações

Dois valores do mesmo campo ligam-se quando entre eles só há a ligação e palavras de passagem («de», «em», «as»,
vírgulas): «de ouro ou de prata», «portuguesas, espanholas ou italianas».

| Ligação | Fica | Exemplo |
|---|---|---|
| «ou», vírgulas | as peças de um valor e as do outro | «brincos de ouro ou prata» |
| «e» no tipo, origem, autor, época | também um ou outro | «brincos e colares de ouro», «séculos XVI e XVII» |
| «e» no material e na técnica | as que têm os dois; se nenhuma tem, as de um e as do outro | «brincos de ouro e prata»: os 2 que têm os dois |
| «do século XV ao XVII» | os anos todos, de 1401 a 1700 | |
| «sem», «exceto», «menos», «tirando», «que não sejam», «nem» | tira essas peças | «esculturas que não sejam de madeira» |
| «só», «apenas», «somente», «unicamente», «exclusivamente» | o valor que vem a seguir (ou antes, no fim: «em ouro, apenas») e nenhum outro do mesmo campo | ver abaixo |

«Só» em cada campo:

- **material**: com esse material e nenhum outro fora do grupo dele. A prata dourada é prata; as madeiras são
  madeira; as gemas, os esmaltes, as pérolas e a madrepérola são decoração e não contam. «Cruzes apenas de prata»
  tira as de prata e cobre e as de cristal de rocha com prata.
- **origem**: sem outra origem nos campos que a dizem.
- **época**: as datas cabem inteiras («só do século XIX» não leva uma peça de 1780–1820).
- **tipo, técnica**: só essas peças, sem as parecidas.

Os campos diferentes cruzam-se sempre (brincos E de ouro E do século XIX). O mesmo campo em sítios diferentes do
pedido junta-se («brincos de ouro e colares de prata»: os de ouro e os de prata).

## O que muda na pesquisa

Sem «ou», «sem», «só» nem dois valores ligados, nada muda. Com eles:

- as peças que ficam são o filtro da pesquisa, e não há outra pesquisa sem ele nem cartões de peças parecidas: sem
  peças, a resposta diz que não há;
- os campos que as ligações cobrem deixam de filtrar por si: a categoria da função (com «pinturas ou
  esculturas»), o autor (com dois autores ou «que não sejam de Bosch»), os anos que a pesquisa lia no pedido («que
  não sejam do século XVI» não pode filtrar pelo século XVI), o material da função;
- um autor sozinho («só as obras de Zurbarán») fica com o passo do autor, como antes (a ficha dele e «só as obras
  dele?»).

Sem função (o modelo escreveu `list_values · field=origins` para «Há esculturas que não sejam portuguesas?»),
contam «sem» e «só», que são sempre filtros; «ou» e «e» não, porque podem ser uma pergunta sobre as duas coisas
(«a diferença entre óleo e têmpera»).

## As fichas que não dizem

Muitas fichas não dizem o material nem a origem: só 64 das 299 esculturas dizem o material, e só 26 das 1465
pinturas dizem a origem (as outras dizem «arte portuguesa» na descrição ou «Pintura Portuguesa» na bibliografia,
mesmo as de Dürer e de Bosch; o texto não serve para a origem).

- **«Sem»** conta só com as peças cujas fichas dizem esse campo: «esculturas que não sejam de madeira» são as que
  as fichas dizem de outro material (44), não as 255 que não dizem nada e são quase todas de madeira. O autor é a
  exceção: uma pintura sem autor na ficha também não é de Bosch.
- **Uma origem pedida** só filtra quando pelo menos metade das peças candidatas a diz. «Pinturas portuguesas ou
  espanholas» fica com a pesquisa por palavras, como antes; o registo diz «origem: só 26 de 1465 peças a dizem nas
  fichas, não filtra».

## Os seguimentos

O modelo completa o seguimento («e apenas de prata» → «Encontra cruzes apenas de prata»), e a regra dele diz que
«só», «apenas», «ou», «sem», «exceto» e «não» ficam (docs/seguimentos.md). Às vezes não ficam: depois de «e de
prata?», «e apenas de prata» voltou como «Encontra cruzes de prata». Por isso as ligações da mensagem do
visitante valem por cima das do pedido completado (`request_logic.overlay`): um grupo dela com «só», «sem» ou dois
valores substitui o do mesmo campo.

## No índice do MNAA

| Pedido | Peças |
|---|---|
| «Mostra-me brincos de ouro ou prata» | 9 |
| «Mostra-me brincos de ouro e prata» | 2 (os que têm os dois) |
| «Mostra-me brincos e colares de ouro» | 5 |
| «Encontra cruzes apenas de prata» | 2 |
| «Mostra-me brincos apenas em ouro» | 1 |
| «Mostra-me brincos só de ouro do século XIX» | 0: a resposta diz que não há |
| «Mostra-me só brincos» | 9, sem pendentes nem colares |
| «leques do século XVIII ou XIX, só de marfim» | 1 |
| «obras de Cranach e de Holbein» | 3 (os dois Cranach e Holbein, o Velho) |
| «pinturas de Bosch ou de Dürer» | 2 |
| «pinturas que não sejam de Bosch» | 1464 |
| «pinturas do século XVI ou XVII» | 1086 |
| «Mostra-me pinturas ou esculturas do século XVII» | 157 (124 pinturas, 33 esculturas) |
| «Mostra-me pinturas que não sejam do século XVI» | 496 |
| «esculturas que não sejam de madeira» | 44 (pedra, barro, marfim) |
| «Há esculturas que não sejam portuguesas?» | 26 (Goa, Serra Leoa, Itália…) |
| «mobiliário indo-português ou chinês» | 50 |
| «Mostra-me pratos chineses ou japoneses» | 15 |
| «pinturas a óleo ou têmpera» | 1289 (com a categoria Pintura da função) |
| «Mostra-me pinturas portuguesas ou espanholas» | não filtra: a origem não está nas fichas |
| «Encontra cruzes de ouro» → «e de prata?» → «e apenas de prata» | 2 cruzes só de prata |
| «Mostra-me brincos de ouro ou prata» → «e só do século XVIII?» | 7 |

«brincos de prata sem pedras» dá 0: o único par de prata cuja ficha não fala de gemas tem gemas no material
enriquecido.

Demora: até 1 s por pedido (o passo tem 8 s).

## O que ficou de fora

- **«ou» no resto do pedido** («retratos de reis ou rainhas», «pinturas de igrejas ou cidades»): o que a peça
  mostra não é um campo; fica com a pesquisa por palavras.
- **As contagens** (`count_artworks`) não usam as ligações.
- **Uma verificação peça a peça pelo modelo** (sim/não por peça), experimentada com 9 listas reais de cartões:
  aceitava pendentes como «brincos», recusava uma cruz só de prata e aceitava um porta-paz como cruz.

## A língua da resposta

Na mesma conversa, «Encontra cruzes de ouro» foi lido como inglês («Find golden crosses») e a resposta saiu em
inglês. A língua da leitura só substitui a da interface quando a mensagem não tem palavras só dessa língua
(`ChatService._written_in`: «de», «encontra», «quem», «mostra»… contra «the», «of», «who», «show»…). Nas 120
mensagens de tests/request_reading_cases.py nenhuma pergunta em inglês fica presa ao português.
