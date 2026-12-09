# Um seguimento que muda uma parte do pedido

**Substituído no mesmo dia por docs/seguimentos.md**: a segunda pergunta passou a partir do último pedido
completo e a ter exemplos como turnos de conversa.

2026-12-09.

## O problema

«Encontra estátuas antes de cristo de marmore» e depois «e depois de cristo apenas». A leitura do pedido viu que
era um seguimento, mas o passo que o completa (`pedido_completo`, `build_request_completion_prompt`) devolveu
«E depois de Cristo, apenas.», sem as estátuas nem o mármore. A pesquisa ficou só com «depois de Cristo» e
mostrou um desenho, uma cómoda com tampo de mármore, modelos em barro e uma escultura de marfim, e a abertura
dizia «Estas peças são estátuas de mármore criadas depois de Cristo».

(O Apolo aparecer nas duas respostas está certo: é do século I a.C. ao século I d.C., −100 a 100.)

## O que mudou

Uma frase no prompt de `pedido_completo`: quando a mensagem só muda ou junta uma parte do pedido anterior (uma
época, um material, um tipo, um autor), o pedido completo é o anterior com essa parte mudada ou junta, e o resto
fica. O exemplo é de outro pedido («e só as do século XVIII?» depois de «Mostra-me cómodas de pau-santo»).

## Medição

Modelo real, temperatura 0 (a de produção para JSON), os 16 seguimentos de `tests/request_reading_cases.py` e 8
seguimentos novos que mudam uma parte (época, material, autor, estilo). Um pedido conta como completo quando
tem as palavras do pedido anterior e as novas.

| | Pedidos que não ficam completos |
|---|---|
| Prompt anterior | 10 de 24 (dos 8 novos, 3) |
| Com a frase | 6 de 24 em três de quatro voltas, 7 numa (dos 8 novos, 0 em todas) |

Os 6 que ficam são os de antes: referências à visita («E onde estão na visita?»), a um autor dito por
«desse autor», e duas em que a língua do pedido muda. Nenhum dos 24 piorou.

Os 8 casos novos:

- «e depois de cristo apenas» depois de «Encontra estátuas antes de cristo de marmore»
- «e em bronze?» depois de «Mostra-me esculturas do século XVII»
- «agora só as anteriores a 1500» depois de «pinturas flamengas»
- «e as góticas?» depois de «Mostra-me esculturas de santos»
- «e em ouro, apenas» depois de «Mostra-me brincos de prata»
- «só as barrocas» depois de «Tens pratas portuguesas?»
- «e do século I d.C.?» depois de «Mostra-me cerâmica grega»
- «e de Josefa de Óbidos?» depois de «Quero ver naturezas-mortas»
