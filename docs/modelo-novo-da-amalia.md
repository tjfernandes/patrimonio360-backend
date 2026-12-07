# O modelo novo da AMÁLIA no chat (2026-12-07)

Desde 2026-12-07, às 11:44, o chat usa o `amalia-llm/AMALIA-S-9B-1226-DPO` (revisão `8fbece1c`), servido por vLLM
em `127.0.0.1:8004`. Substitui o `carminho/AMALIA-9B-50-DPO`. Tem a mesma arquitetura e o mesmo tamanho (17 GB,
ChatML) e o template de conversa traz suporte para ferramentas (`tools`, `tool_call`), que o backend ainda não usa.

A API remota de reserva (`LLM_FALLBACK_*`) continua a pedir o `carminho/AMALIA-9B-50-DPO`: só entra quando o
servidor local não responde.

## Medição com os prompts de agora

Os prompts foram afinados para o modelo anterior. Os mesmos scripts e os mesmos casos, com cada modelo:

| Passo | Modelo anterior | Modelo novo |
|---|---|---|
| Leitura do pedido: seguimento | 120 de 120 | 88 de 120 |
| Leitura do pedido: língua | 114 de 120 | 117 de 120 |
| Leitura do pedido: pedido completado | 114 de 120 | 113 de 120 |
| Listagens: a letra certa | 70 de 70 | 70 de 70 |
| Listagens: a salvaguarda deixa passar | 53 de 70 | 70 de 70 |
| Listagens: pedidos normais que não são apanhados | 68 de 69 | 53 de 69 |
| Nome de um artista | 70 de 74 | 65 de 74 |
| Nome que não é de artista | 18 de 18 | 18 de 18 |
| Só peças do autor | 74 de 74 | 74 de 74 |
| Não quer só as do autor | 5 de 5 | 5 de 5 |
| Intenção visual: pedidos pelo aspeto | 39 de 40 | 39 de 40 |
| Intenção visual: pedidos que não são pelo aspeto | 40 de 45 | 45 de 45 |
| Resposta final: perguntas com resposta na ficha | 150 de 150 | 144 de 150 (lidas: cerca de 148) |
| Resposta final: autores inventados em fichas sem autor | 0 de 18 | 0 de 18 |
| Resposta final: falam da visita sem lhes perguntarem | 18 de 150 | 67 de 150 |
| Lista no texto: cartões que a AMÁLIA põe na lista | 276 de 288 | 101 de 288 |
| Lista no texto: resposta final com todos os cartões | 44 de 44 | 36 de 44 |

`scripts/medir_pre_processamento.py`, `scripts/medir_prompt_final.py x3` e `scripts/medir_lista_da_resposta.py x2`.
Os números do modelo anterior são os de `docs/pre-processamento-na-amalia.md` e de
`docs/resposta-final-na-forma-do-guia.md`.

O que piora:

- **Seguimentos.** O modelo novo diz que são seguimento 32 das 100 mensagens que se percebem sozinhas. Essas
  passam pela segunda pergunta, que as reescreve com a conversa anterior.
- **Listagens.** 16 dos 69 pedidos de peças («que peças de X há?») são lidos como listagem do acervo.
- **Lista no texto** (o caminho de recurso, quando o rascunho falha). Escreve em prosa em vez de seguir a lista
  decidida no prompt: a rede completou 30 das 40 respostas gerais, e 9 itens ficaram só com o nome.
- **Eco do prompt.** Em 2 das 150 respostas copiou para o texto a frase «Encontrámos 1 resultado para a
  pesquisa…».

O que melhora: a salvaguarda das listagens deixa passar todas, e a intenção visual não liga o ramo visual a mais.

Ficou em produção assim por decisão de 2026-12-07: a leitura do pedido e as escolhas vão passar a ser feitas com
as ferramentas do modelo novo, e nessa altura estes prompts mudam e a medição repete-se.

## Espaço na GPU

Com o backend (38 GB), o texto novo, o `amalia-llm/AMALIA-VL-DPO` e o `amalia-llm/amaliaguard-4b` carregados ao
mesmo tempo, em BF16 e com caches pequenas (2,7 GB, 4 GB e 1 GB), o pico foi de 95,9 GB em 97,9. Cabem, mas sem
folga para produção: para ficarem os três é preciso passar pelo menos dois a FP8.

| Modelo | Pesos | Com a cache e o resto |
|---|---|---|
| `AMALIA-S-9B-1226-DPO` (texto) | 17,1 GB | 21,2 GB com `AMALIA_LLM_GPU_UTIL=0.22` |
| `AMALIA-VL-DPO` (visão) | 17,9 GB | 23,8 GB com 4 GB de cache |
| `amaliaguard-4b` (salvaguardas) | 7,6 GB | 9,6 GB com 1 GB de cache e `--max-model-len 4096` |

- **Salvaguardas.** Respondem em cerca de 80 ms por mensagem («Safety: Safe/Unsafe» e a categoria). O backend
  ainda não as chama.
- **AMALIA-VL na confirmação do «apontar».** Com a pergunta de agora (o recorte e a fotografia da candidata, em
  duas imagens) respondeu «é a mesma peça» a quase todos os pares, também entre peças de tipos diferentes: em 4
  testes com fotografias do acervo escolheu a certa 1 vez. O «apontar» continua com o Qwen3-VL-8B.

## Para trocar de modelo

O nome do modelo está em dois sítios, que têm de mudar ao mesmo tempo: `LLM_MODEL` no `.env` do backend e o
modelo por omissão de `deploy/llm/amalia_llm.sh` (ou `AMALIA_LLM_MODEL` no ambiente do vigia). A API de reserva
só entra quando o porto local recusa a ligação: um vLLM local a servir outro nome responde 404 e o visitante
recebe «LLM indisponível» (aconteceu durante 9 minutos nesta troca).
