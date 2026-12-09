# Épocas e estilos na pesquisa

2026-12-09. «Mostra-me peças barrocas» respondia «Estas peças não são barrocas, mas sim de épocas anteriores,
como o século XVII e início do século XIX», com cartões de 1475 a 1812. «Fala-me do barroco» mostrava peças dos
séculos XIII a XVI. Os dois vêm dos testes das 245 perguntas (`docs/amalia-dev-testes-maus.pdf`).

## Porquê

As fichas não registam o estilo, e a pesquisa não tinha datas para um estilo: procurava a palavra. As poucas
fichas que a escrevem falam quase sempre de outra coisa (MNAA, 3658 peças):

| Palavra | Fichas | O que dizem |
|---|---|---|
| barroco | 11 | 7 pinturas de 1515 com «molduras barrocas», uma custódia de 1412 «alterada em período barroco», o historiador Mário Jorge Barroca |
| gótico | 1018 | 990 são pinturas de 1500–1550 |
| manuelino | 24 | das 4 que se leram, 2 só na bibliografia («Do românico ao manuelino») |
| renascimento | 35 | de 1485 a 1580; das 4 que se leram, uma só na bibliografia |

## O que mudou

`app/services/periods.py` tem uma tabela com as épocas e os estilos, as palavras por que o visitante os diz e os
anos de cada um. Quando o pedido nomeia um:

- **Pesquisa** (`search_artworks`, e os pedidos sem função): fica nas peças cujas datas tocam esses anos. A palavra
  continua no texto («barrocas»), para ordenar dentro delas.
- **Contagem** (`count_artworks`): conta as peças desses anos; a resposta diz os anos («entre 1600 e 1750»).
- **Explicação** (`explain_term`, «Fala-me do barroco»): as fichas que falam do termo e são desses anos; sem
  nenhuma, as peças desses anos. Quando há fichas que falam do termo («O que é o maneirismo?»), a
  abertura diz o que elas dizem dele e não recebe a época: com ela passava a dizer só os anos.
- **Abertura**: recebe a época e os anos («ÉPOCA DO PEDIDO: o barroco, de cerca de 1600 a 1750. As peças são
  dessas datas.») e a regra de falar da época, sem dizer de cada peça que é, ou que não é, desse estilo.
- `get_artwork`, `plan_route`, `museum_info` e `small_talk` não têm época: o título de uma peça («Presépio
  barroco») não é um filtro de datas.

Datas escritas mandam na época: «barroco do século XVII» é o século XVII. E «setecentista», «quinhentista» e
os outros passam a ser lidos como o século.

## A tabela

Os anos são os de uso corrente na história da arte, arredondados. São uma convenção: o museu pode revê-los em
`periods.py`.

| Época ou estilo | Anos | Como se diz |
|---|---|---|
| Idade Média | 476–1500 | medieval, medievais, Idade Média |
| Românico | 1000–1250 | românico, românica |
| Gótico | 1200–1500 | gótico, gótica |
| Descobrimentos | 1415–1580 | Descobrimentos |
| Manuelino | 1495–1521 | manuelino, manuelina, tempo de D. Manuel I |
| Renascimento | 1400–1600 | Renascimento, renascentista, Renascença |
| Maneirismo | 1520–1620 | maneirismo, maneirista |
| Barroco | 1600–1750 | barroco, barroca (uma «pérola barroca» não conta) |
| D. João V | 1706–1750 | joanino, joanina, tempo de D. João V |
| Luís XV | 1715–1774 | Luís XV |
| Rococó | 1730–1790 | rococó, rocaille |
| Pombalino | 1750–1777 | pombalino, época do Marquês de Pombal |
| Luís XVI | 1774–1792 | Luís XVI |
| D. Maria | 1777–1816 | estilo D. Maria |
| Neoclassicismo | 1760–1840 | neoclássico, neoclassicismo |
| Romantismo | 1800–1880 | romantismo, pintura romântica (não «cenas românticas») |
| Naturalismo | 1870–1920 | naturalismo, naturalista |
| Modernismo | 1900–1960 | modernismo, modernista |

O nome de um rei só é uma época depois de «tempo de», «reinado de», «época de» ou «estilo»: «retrato de D. João V»
não filtra por datas.

## O campo `period` nas funções não entrou

A proposta era o modelo dizer a época num campo `period` de `search_artworks` e `count_artworks`. Mediu-se
(`scripts/medir_funcoes.py funcoes`, duas voltas iguais):

| | Sem o campo | Com o campo |
|---|---|---|
| Casos antigos certos (165) | 151 | 146 |
| Pedidos com época: função certa (30) | 27 | 29 |
| Pedidos com época: a época certa no campo | — | 22 de 23 |
| Época inventada em pedidos sem época | — | 7 |

O modelo acerta a época quando o pedido a diz, mas inventa-a quando não diz («obras do século XIV» → medieval,
«mobiliário indo-português» → joanino, «mobiliário setecentista» → D. Maria), e com o campo nas funções 5 casos
antigos passam a sair mal («Obrigado pela ajuda» fica sem função, «quantas obras de Gregório Lopes há nesta
visita?» deixa de ser uma contagem). Cada valor tinha de ser conferido com as palavras da mensagem, que são as
mesmas da tabela: o campo não trazia nada que o código não lesse. Por isso a época lê-se da mensagem, como os
séculos. Os 3 pedidos com época em que o modelo escolhe `list_values` seguem para a pesquisa na mesma.

## Medições

Abertura, com os cartões que a pesquisa dá com as datas de cada época (15 pedidos, 3 aberturas cada, modelo real):

| | Sem a época no pedido | Com a época |
|---|---|---|
| Negam ou ressalvam («não são barrocas», «nem todas são maneiristas») | 14 de 45 | 0 de 45 |
| Dizem os anos da época | 0 | 40 de 45 |

Exemplos: «Estas peças são do tempo do barroco, entre 1600 e 1750.»; «Estas esculturas são da época gótica, entre
1200 e 1500.»; «Estas peças são do tempo de D. João V, entre 1706 e 1750.»

Pesquisa (em produção, com os anos escritos no pedido, que dá o mesmo filtro): «pinturas barrocas» passa a 144
pinturas de 1600–1750; «escultura gótica» de 299 resultados com peças do século XVIII para
146 de 1200–1500; «móveis Luís XV» dá cadeiras francesas de 1752–1787.

## O que fica por fazer

- Um estilo só pelas datas traz tudo o que é desses anos: «peças barrocas», sem tipo, mostra gravuras e brincos
  de 1600–1750. Porcelana chinesa não apareceu nos primeiros cartões; excluir as origens de fora da Europa
  (`enr_origem_pais`, preenchido em 1216 de 3658 peças) fica para quando aparecer.
- «esculturas românicas» não encontra nada: o MNAA não tem esculturas de 1000–1250.
- Os percursos (`plan_route`) não usam a tabela.
- A resposta a uma só peça (`resposta_final`) não recebe a época.

## Correções depois de publicar (2026-12-09)

Vistas ao repetir as 272 perguntas de teste em produção.

- **A abertura de um termo não recebe a época.** Em «O que é o maneirismo?» os cartões são as fichas que
  falam do termo; com a época à frente a abertura passava a dizer só os anos («desenvolveu-se entre cerca de
  1520 e 1620, período em que foram criadas as peças do museu»), em vez do que as fichas dizem («manifesta-se
  nesta pintura através da linha ondulante do desenho»).
- **As legendas das fotografias respeitam os anos do pedido.** A pesquisa de texto já vinha filtrada; a das
  legendas não, e «pratas barrocas nesta visita» mostrava pratos de 1756–1761. Vale para qualquer pedido com
  anos (uma época, um século, «entre 1800 e 1850»).
- **Uma abertura comprida fica com as frases que cabem.** Acima de 300 caracteres caía toda e ficava
  «Encontrei estas peças.» («O que é uma custódia?», «Quem foi Santa Catarina?»). Não vem das épocas: viu-se
  na mesma volta.
- **«antes de Cristo» filtra as datas.** O catálogo guarda esses anos negativos (o Efebo, «século V a.C.», é
  −500 a −401), mas o pedido não os lia: «Encontra estátuas antes de cristo de marmore» mostrava esculturas
  do Renascimento e de Rodin e a abertura dizia «não são anteriores a Cristo». Agora «antes de Cristo» e
  «a.C.» são os anos até −1, e «século V a.C.» é −500 a −401 (antes dava 401–500). O mesmo com «depois de Cristo» e «d.C.»: «século II d.C.» é 101 a 200,
  e «do século I a.C. ao século I d.C.» é −100 a 100. Valem também as siglas sem pontos e em inglês (aC, dC, BC, AD;
  as curtas só depois de um século ou de um ano) e os anos («590 a.C.», «entre 500 a.C. e 100 d.C.», «AD 79»).
- **«não são» é uma negação.** A abertura que diz «Estas peças não são relógios de mesa» é pedida outra
  vez, como as que dizem «não temos». Na volta de 2026-12-09 foram 8 aberturas, todas a negar ou a
  ressalvar o pedido.
- **A abertura recebe a era e os séculos das peças.** Com «antes de Cristo» ou «depois de Cristo» sozinhos, sem
  século nem ano, o modelo inventava as datas: «Encontra estátuas depois de Cristo de religiosas» abria com
  «estátuas de religiosas criadas após o ano 1000», ao lado de peças dos séculos XV a XIX. Agora a abertura
  leva a linha «ÉPOCA DO PEDIDO: depois de Cristo. As peças são dos séculos XV a XIX.», com os séculos tirados
  dos anos das fichas mostradas (`ChatService._era_for_opening`), e abre com «criadas depois de Cristo, entre
  os séculos XV e XIX». Vai só a linha: com uma regra a mais, o modelo nomeava peças e arredondava os séculos
  («dos séculos XV a XVIII»). Não vale quando o pedido diz um século ou um ano, que o modelo já repete.
