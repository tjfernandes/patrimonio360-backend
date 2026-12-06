# As flags do backend: quais podem sair (2026-12-05)

O `app/core/config.py` tem 302 definições, das quais 103 são flags de ligar e desligar. Das 103, 87 nasceram
desligadas, para se poder medir cada alteração antes de a ligar, e 69 dessas estão hoje ligadas no `.env` de
produção. Ao todo estão ligadas 84 e desligadas 19.

Esta lista classifica as 103 pelo valor em produção e pelo que o código faz com cada uma. Não foi apagada nenhuma.
Tirar uma flag não é só mudar o valor por omissão: é apagar o `if` e o caminho que deixa de correr, e os testes
desse caminho. A classificação foi feita flag a flag, mas sem correr o backend com cada uma tirada.

| Grupo | Flags |
|---|---|
| Passar a comportamento fixo | 53 |
| Ligadas, mas com o caminho substituído nas respostas com lista | 7 |
| Sem uso no código | 7 |
| Desligadas em produção | 13 |
| Ligadas desde sempre | 7 |
| Ficam como configuração | 16 |

## Já feito

- **As 7 sem uso** saíram no PR #76.
- **Analítica e listagens** (4): `CHAT_CATALOGUE_ANALYTICS`, `CHAT_CATALOGUE_ANALYTICS_STRICT_SUBJECT`,
  `CHAT_CATALOGUE_ANALYTICS_CENTURY_FIELD` e `CHAT_CATALOGUE_LISTINGS` passaram a comportamento fixo. Com elas
  saíram o caminho da contagem por histograma de anos e o do assunto por 75% das palavras, e quatro testes do
  comportamento desligado. Como a pergunta das listagens passou a fazer-se em todas as pesquisas, os modelos falsos
  dos testes da pesquisa respondem-lhe à parte (`not_a_listing`, em `tests/test_tour_location.py`).

- **Pesquisa** (3): `CHAT_RETRIEVAL_QUERY_INSTRUCTION`, `CHAT_RETRIEVAL_LEXICAL_METADATA_FIELDS` e
  `CHAT_RETRIEVAL_KNN_PREFILTER` passaram a comportamento fixo: a pergunta embebe-se sempre como pergunta, o ramo
  lexical procura sempre no autor, na categoria, no material e no centro de fabrico, e os filtros vão sempre dentro
  do kNN. Os embedders bge-m3, que não têm instrução de pergunta, embebem-na como documento.

- **Sítio da visita** (3): `CHAT_TOUR_LOCATION_ANSWERS`, `CHAT_TOUR_CONTEXT_LLM_WORDING` e
  `CHAT_ROOM_BEFORE_ROUTE` passaram a comportamento fixo: «Onde estou?», as salas e as peças da visita respondem-se
  sempre pela posição na visita, a frase é sempre redigida pelo modelo (com o texto por template quando ele falha),
  e o nome completo de uma sala ganha sempre à regra dos percursos.

- **A peça de que se fala** (4): `CHAT_IMPLICIT_ARTIFACT_CONTEXT`, `CHAT_IMPLICIT_ARTIFACT_MODEL`,
  `CHAT_SELECTED_ARTIFACT_AUTO_RELEASE` e `CHAT_DESCRIBE_ARTIFACT_INTENT` passaram a comportamento fixo: sem peça
  selecionada, o modelo diz de que peça do ecrã fala a mensagem (com as regras como rede); com peça selecionada, um
  pedido que não é sobre ela liberta-a; e «Ver na tour» apresenta a peça sem pesquisa.

- **Ficha do autor** (9): `CHAT_AUTHOR_CARD`, `CHAT_AUTHOR_CARD_FOLLOW_UP`, `CHAT_FOCUSED_ARTIFACT_AUTHOR`,
  `CHAT_AUTHOR_PORTRAITS`, `CHAT_AUTHOR_ONLY_RESULTS`, `CHAT_AUTHOR_ONLY_NEW_ANSWER`, `CHAT_AUTHOR_ANSWER_COUNTS`,
  `CHAT_AUTHOR_BEFORE_ANSWER` e `CHAT_AUTHOR_ONLY_FILL_PAGE` passaram a comportamento fixo. O ficheiro dos retratos
  continua em `AUTHOR_PORTRAITS_PATH`. Os testes conferiam cada flag isolada; passaram a conferir o conjunto, como
  corre em produção (a página enche-se com peças do autor e o texto abre com os números do catálogo).

- **A lista da resposta** (7): `CHAT_ANSWER_ALL_CARDS`, `CHAT_UNTITLED_CARD_BY_INVENTORY`, `CHAT_ANSWER_LIST_PLAN`,
  `CHAT_MISSING_CARDS_IN_LIST`, `CHAT_ANSWER_BOLD_NAMES`, `CHAT_STREAM_COMMITTED_LIST` e
  `CHAT_TOUR_PRESENCE_ONLY_IF_ASKED` passaram a comportamento fixo. No prompt final a opção `list_plan` saiu e
  `all_cards` ficou, ligada por omissão: só a pesquisa por imagem ou modelo 3D a desliga, porque nunca teve a
  instrução de falar de todos os cartões (destaca até três). `scripts/medir_lista_da_resposta.py` ficou com as variantes `sobrio` e `rascunho`; as
  que mediam cada passo quando era flag só correm no ramo `com-qwen-2026-12-05`. Com esta família foi corrigido o
  negrito de um nome que acaba num parêntese («**Biombo (par)**» em vez de «**Biombo (par**)»).

- **A escolha dos cartões** (5): `CHAT_PRESELECT_CARDS`, `CHAT_PRESELECT_EMPTY_IS_NONE`, `CHAT_MODEL_SELECTS_CARDS`,
  `CHAT_NO_CARDS_ANSWER_PROMPT` e `CHAT_STRIP_CARD_LABELS` passaram a comportamento fixo: o pré-processamento escolhe
  os cartões antes da resposta, a lista vazia vale (zero cartões, e a AMÁLIA recebe a instrução curta de «não
  encontrei»), e quando a escolha falha é a AMÁLIA a escolher ao escrever, com o bloco «[[cartões: …]]». Os rótulos
  dos cartões copiados à letra saem sempre da resposta. `CHAT_PRESELECT_CARDS_TIMEOUT_SECONDS` e
  `CHAT_PRESELECT_CARDS_CANDIDATES` continuam a ser configuração. No prompt final saiu a opção
  `no_cards_instruction`.

- **As perguntas pelo aspeto** (3): `CHAT_VISUAL_CARD_FACTS`, `CHAT_VISUAL_INTENT_MODEL` e `CHAT_VISUAL_ANSWER_RULE`
  passaram a comportamento fixo: numa pesquisa em que o ramo das legendas trouxe peças, os cartões levam a linha
  «Aspeto na fotografia»; quando as regras não veem sinal visual, o modelo de pré-processamento diz se o pedido é
  pelo aspeto; e, com o aspeto nos cartões, a AMÁLIA não vê o texto do pedido. `CHAT_VISUAL_CARD_CANDIDATES`
  continua a ser configuração. `scripts/medir_resposta_visual.py` passou a medir só o comportamento atual; a
  comparação com e sem a regra está em `docs/perguntas-visuais.md`.

- **O que as fichas dizem** (3): `CHAT_READABLE_DATES`, `CHAT_IN_TOUR_FROM_NAVIGATION` e `CHAT_NATIONAL_TREASURES`
  passaram a comportamento fixo: a data das fichas vai por extenso («século XVI»), uma peça com alvo de navegação
  conta como estando na visita, e os Tesouros Nacionais têm a marca nos cartões do prompt, a regra na resposta e a
  pesquisa filtrada pela lista. No prompt final a opção `national_treasures` ficou: a pesquisa de texto liga-a
  sempre, e a pesquisa por imagem ou modelo 3D continua sem a regra, como estava.

- **As otimizações rápidas de setembro** (5): `CHAT_DETERMINISTIC_SMALLTALK`, `CHAT_TEMPLATE_RESULTS_PAGE_REPLY`,
  `CHAT_INVENTORY_GRAMMAR_V2`, `CHAT_IMAGE_THUMBNAILS` e `CHAT_LAY_VOCABULARY_EXPANSION` passaram a comportamento
  fixo: a saudação pura responde sem router nem LLM, o «ver mais» responde com a frase de template, os números de
  inventário reais («793 Mob MNSR») são reconhecidos, as imagens servem miniaturas com `?w=` e o vocabulário leigo
  entra no ramo lexical. Com o «ver mais» por template saiu o caminho que pedia a frase ao LLM (o prompt e os dois
  auxiliares que só ele usava).

- **Os percursos e o «Ver na tour»** (3): `CHAT_ROUTE_PLANNING`, `TOUR_OBJECT_TARGETS_ENABLED` e
  `ROUTE_THEME_STRICT_TIME_MENTION` passaram a comportamento fixo: os percursos temáticos estão sempre ativos (o
  chat e os endpoints `/chat/tour/routes/…`, que deixaram de responder 404 com a flag desligada), o «Ver na tour»
  vale também para as peças localizadas offline nos panoramas, e os séculos propostos pelo LLM do tema só entram
  quando o pedido fala de época. Sem ficheiro de objetos de um museu ficam só os hotspots, sem grafo o percurso
  segue a ordem da visita, e com poucas paragens a resposta é a de «não há percurso». Uma instalação sem o índice
  das paragens (`ROUTE_STOPS_INDEX`) não foi testada: já não há flag para desligar os percursos nela.

- **As legendas, a imagem com texto e os registos** (4): `CAPTION_TEXT_QUERY_INSTRUCTION`,
  `CAPTION_TEXT_UNCOVERED_MUSEUM_T2I`, `MULTIMODAL_JOINT_IMAGE_TEXT_ENABLED` e `QUERY_LOG_COMPACT_VECTORS` passaram a
  comportamento fixo: a pergunta vai às legendas com a instrução «query» do modelo de embeddings, um museu sem
  legendas no índice usa o texto→imagem, a pesquisa com imagem e texto corre o ramo conjunto, e os registos das
  perguntas guardam os vetores em forma compacta. Nenhum modelo, índice ou peso mudou.

- **Os campos enriquecidos** (2): `CHAT_ENRICHED_FIELDS` e `CHAT_ENRICHED_SEARCH_FILTER` passaram a comportamento
  fixo: as contagens e as listagens leem o assunto pelos campos enriquecidos («quantas cadeiras há?» conta as peças
  cujo tipo é cadeira), e um pedido de pesquisa que junta um tipo ao que se vê («pinturas com animais») fica limitado
  a essas peças. Sem o índice `OPENSEARCH_INDEX_ENRICHMENT`, ou num museu sem documentos nele, o vocabulário vem
  vazio e tudo segue pelo texto das fichas.

- **A leitura do pedido** (1): `CHAT_REQUEST_READING` passou a comportamento fixo: o modelo de pré-processamento lê
  cada mensagem de texto (língua, se é um seguimento, e o pedido reescrito por inteiro), menos com uma peça
  selecionada e nos percursos; quando a chamada falha decidem as expressões regulares. A leitura corre antes dos
  atalhos, por isso uma saudação pura também a paga (uma chamada ao modelo) antes de responder sem LLM.

- **O rascunho e as frases nos cartões** (2): `CHAT_DRAFT_THEN_REWRITE` e `CHAT_CARD_SUMMARIES` passaram a
  comportamento fixo: numa resposta com dois ou mais cartões já escolhidos, o pré-processamento escreve a abertura,
  que é o texto todo, e uma frase por peça, que vai no cartão dela. Saiu do código o rascunho com a lista no texto
  (a variante sem as frases nos cartões), com as duas redações dos prompts que só ele usava. Quando o rascunho
  falha, a AMÁLIA escreve a resposta com o prompt final e a lista fica no texto: é esse caminho de recurso que os
  testes da lista passaram a exercitar, com o rascunho em baixo, e que `scripts/medir_lista_da_resposta.py` mede.
  `CHAT_CARD_SUMMARIES_REWRITE_OPENING` (desligada em produção) continua a ser flag: com ela a AMÁLIA reescreve a
  abertura, e é só para isso que fica o código da reescrita (`DraftRewriteMerger`, `build_rewrite_prompt`).
- **As sete que estavam sempre ligadas** (2026-12-06): `CHAT_ENABLE_RAG`, `CHAT_USE_QUERY_EMBEDDINGS`,
  `CHAT_ENABLE_LLM_LEXICAL_QUERY`, `MULTIMODAL_USE_MSEARCH`, `MULTIVIEW_RENDER_ENSURE_TOP`, `ROUTE_THEME_LLM` e
  `TOUR_TARGETS_CLOSEST_VIEW`. Nasceram ligadas e nunca foram desligadas em produção: o chat pesquisa sempre no
  acervo, por significado, com as palavras-chave que o modelo tira do pedido; o tema dos percursos é completado
  pelo modelo; o «Ver na tour» leva à vista mais próxima da peça; as vistas 3D incluem a de cima. Só saiu o
  interruptor: a pesquisa, os modelos e os índices são os mesmos. Na pesquisa por imagem com texto, os dois ramos
  continuam a correr um a seguir ao outro sempre que o ramo documental pede o `search_pipeline` (é o caso em
  produção), porque o `_msearch` do OpenSearch não o aceita. `TOUR_TARGETS_CLOSEST_VIEW_HOPS` continua a existir.
- **Três experiências desligadas** (2026-12-06), apagadas com o código que só elas usavam:
  `CHAT_ROUTER_COMPACT_SCHEMA` (o router a pedir 5 campos em vez de 12; medido em setembro sem ganho, o modelo
  inventava filtros), `CHAT_CATALOGUE_ANALYTICS_LLM_WORDING` (a analítica do acervo redigida pelo modelo; nunca
  foi ligada, o texto sai por template) e `CHAT_INCLUDE_ORIGIN_HISTORY_IN_LLM_CONTEXT` (o historial da peça no
  contexto da resposta; era a única ligada por omissão e desligada em produção, e fica fixo que o historial não
  entra no contexto; a ficha da peça continua a mostrá-lo).
- **A reescrita da abertura** (2026-12-06): `CHAT_CARD_SUMMARIES_REWRITE_OPENING`, desligada em produção, em que a
  AMÁLIA reescrevia a abertura do rascunho; mediu pior (docs/frases-nos-cartoes.md). Com ela sai todo o código da
  reescrita: `DraftRewriteMerger`, `merge_rewrite`, `build_rewrite_prompt` e o streaming linha a linha
  (`_rewrite_stream`). Numa resposta com rascunho o texto é a abertura do pré-processamento e o modelo final não é
  chamado; o registo `chat.draft.rewritten` deixou de existir (o `chat.draft` já diz quantas frases foram para os
  cartões). O `scripts/medir_frases_dos_cartoes.py` ficou só com a variante `cartoes`.
- **A junção de fichas iguais do mesmo conjunto** (2026-12-06): `CHAT_COLLAPSE_SET_DUPLICATES`, desligada em
  produção desde que o frontend passou a juntá-las, e `CHAT_COLLAPSE_FETCH_FACTOR`, que só ela usava. Sai o código
  que juntava as fichas num cartão e pedia mais candidatos à pesquisa; cada ficha vem no seu cartão e as páginas
  seguintes pedem pelo `from` do OpenSearch, como já acontecia. Os campos `group_size`, `group_inventory_numbers`
  e `group_artifact_ids` continuam na resposta, sempre com o valor por omissão, para a forma da resposta não
  mudar: podem sair quando se confirmar que o frontend não os lê. O teste passou a chamar-se
  `tests/test_text_retrieval_pages.py`.
- **O streaming e o prompt final** (2026-12-06): `CHAT_STREAM_FINAL_ANSWER` e `CHAT_COMPACT_ANSWER_CONTEXT`, ambas
  ligadas em produção. Com um canal SSE e formato de texto, os tokens da resposta final seguem para o cliente; um
  pedido sem canal SSE continua a não os enviar. O contexto da resposta são sempre os cartões compactos e o prompt
  final é sempre o curto (`build_final_answer_prompt_v2`), também na pesquisa por imagem e por modelo 3D. Sai o
  prompt final antigo (`build_final_answer_prompt`, 158 linhas) e o JSON das correspondências de imagem que
  repetia os cartões. Os prompts e os contextos de produção saem iguais aos de `main` em 176 casos comparados.
  `_format_docs_for_prompt` (os cartões em JSON) continua a existir: é usado noutros pedidos ao modelo.
- **Os embeddings pelo OpenRouter** (2026-12-06): `USE_OPENROUTER_BGE_M3`, desligada em produção, com
  `OPENROUTER_API_KEY`, `OPENROUTER_BASE_URL` e `OPENROUTER_BGE_MODEL`, que só ela usava. Era do tempo em que o
  texto era embebido com o BGE-M3 por um serviço externo; a pesquisa usa os modelos Qwen, que são os dos índices.
  Sai o cliente do OpenRouter (`OpenRouterEmbeddingsClient`, `OpenRouterBGETextEmbedder`). Os modelos de
  embeddings, os índices e o caminho que corre em produção não mudam.

As contagens e as listas abaixo são as de 2026-12-05, antes destas saídas.

## 1. Passar a comportamento fixo (53)

Ligadas em produção e a fazer o que o chat faz hoje. São as que podem deixar de ser flag: o comportamento fica
sempre ligado e o caminho de «desligada» apaga-se.

- `QUERY_LOG_COMPACT_VECTORS`
- `CHAT_DETERMINISTIC_SMALLTALK`
- `CHAT_TEMPLATE_RESULTS_PAGE_REPLY`
- `CHAT_STREAM_FINAL_ANSWER`
- `CHAT_COMPACT_ANSWER_CONTEXT`
- `CHAT_INVENTORY_GRAMMAR_V2`
- `CHAT_TOUR_LOCATION_ANSWERS`
- `CHAT_SELECTED_ARTIFACT_AUTO_RELEASE`
- `CHAT_IMPLICIT_ARTIFACT_CONTEXT`
- `CHAT_IMPLICIT_ARTIFACT_MODEL`
- `CHAT_TOUR_CONTEXT_LLM_WORDING`
- `CHAT_DESCRIBE_ARTIFACT_INTENT`
- `CHAT_PRESELECT_CARDS`
- `CHAT_READABLE_DATES`
- `CHAT_PRESELECT_EMPTY_IS_NONE`
- `CHAT_NO_CARDS_ANSWER_PROMPT`
- `CHAT_IN_TOUR_FROM_NAVIGATION`
- `CHAT_ROOM_BEFORE_ROUTE`
- `CHAT_STRIP_CARD_LABELS`
- `CHAT_RETRIEVAL_QUERY_INSTRUCTION`
- `CHAT_RETRIEVAL_LEXICAL_METADATA_FIELDS`
- `CHAT_RETRIEVAL_KNN_PREFILTER`
- `CHAT_REQUEST_READING`
- `CHAT_CATALOGUE_ANALYTICS_STRICT_SUBJECT`
- `CHAT_CATALOGUE_LISTINGS`
- `CHAT_ENRICHED_FIELDS`
- `CHAT_ENRICHED_SEARCH_FILTER`
- `CHAT_AUTHOR_CARD`
- `CHAT_AUTHOR_CARD_FOLLOW_UP`
- `CHAT_FOCUSED_ARTIFACT_AUTHOR`
- `CHAT_AUTHOR_PORTRAITS`
- `CHAT_AUTHOR_ONLY_RESULTS`
- `CHAT_AUTHOR_ANSWER_COUNTS`
- `CHAT_AUTHOR_BEFORE_ANSWER`
- `CHAT_UNTITLED_CARD_BY_INVENTORY`
- `CHAT_AUTHOR_ONLY_FILL_PAGE`
- `CHAT_TOUR_PRESENCE_ONLY_IF_ASKED`
- `CHAT_DRAFT_THEN_REWRITE`
- `CHAT_CARD_SUMMARIES`
- `CHAT_CATALOGUE_ANALYTICS`
- `CHAT_CATALOGUE_ANALYTICS_CENTURY_FIELD`
- `CHAT_NATIONAL_TREASURES`
- `MULTIMODAL_JOINT_IMAGE_TEXT_ENABLED`
- `CAPTION_TEXT_UNCOVERED_MUSEUM_T2I`
- `CAPTION_TEXT_QUERY_INSTRUCTION`
- `CHAT_VISUAL_CARD_FACTS`
- `CHAT_VISUAL_INTENT_MODEL`
- `CHAT_VISUAL_ANSWER_RULE`
- `CHAT_LAY_VOCABULARY_EXPANSION`
- `CHAT_IMAGE_THUMBNAILS`
- `TOUR_OBJECT_TARGETS_ENABLED`
- `CHAT_ROUTE_PLANNING`
- `ROUTE_THEME_STRICT_TIME_MENTION`

Cinco delas dependem de dados que só alguns museus têm, e já se desligam sozinhas onde os dados faltam:
`CHAT_ENRICHED_FIELDS` e `CHAT_ENRICHED_SEARCH_FILTER` (só o MNAA tem o índice de enriquecimento),
`CHAT_NATIONAL_TREASURES` e `TOUR_OBJECT_TARGETS_ENABLED` (ficheiros de `poi_tours/`), `CHAT_AUTHOR_PORTRAITS`
(ficheiro dos retratos). `CHAT_ROUTE_PLANNING` é a funcionalidade dos percursos inteira.

## 2. Ligadas, mas com o caminho substituído nas respostas com lista (7)

Estão ligadas, mas desde o rascunho (`CHAT_DRAFT_THEN_REWRITE`) e das frases nos cartões (`CHAT_CARD_SUMMARIES`)
o que fazem já não corre numa resposta com dois ou mais cartões. Continuam a valer nas outras: um só cartão,
tesouros nacionais, semelhança com uma peça, e quando o rascunho falha. Podem ficar fixas como as do grupo 1; o
que se pode apagar delas é uma limpeza à parte, com medição.

| Flag | Por omissão | Em produção | Nota |
|---|---|---|---|
| `CHAT_MODEL_SELECTS_CARDS` | desligada | ligada | A AMÁLIA escolhe os cartões ao escrever («[[cartões: …]]»); hoje só entra quando a escolha antes da resposta falha. |
| `CHAT_AUTHOR_ONLY_NEW_ANSWER` | desligada | ligada | Segunda escrita da resposta quando os cartões passam a ser só do autor; só corre quando o autor não se decide antes da resposta. |
| `CHAT_ANSWER_ALL_CARDS` | desligada | ligada | O texto fala de todos os cartões. |
| `CHAT_ANSWER_LIST_PLAN` | desligada | ligada | A lista decidida no prompt e refeita depois. |
| `CHAT_MISSING_CARDS_IN_LIST` | desligada | ligada | Os cartões que o texto não disse entram na lista. |
| `CHAT_ANSWER_BOLD_NAMES` | desligada | ligada | O nome das peças a negrito. |
| `CHAT_STREAM_COMMITTED_LIST` | desligada | ligada | O streaming só envia o que fica na resposta. |

## 3. Sem uso no código (7)

Só existem no `config.py` (e no `.env.example`): nenhum código as lê. Podem apagar-se já.

- `CHAT_ENABLE_EFFICIENCY_GUARDS`
- `CHAT_ENABLE_STRUCTURED_QUERY_PLANNING`
- `LOG_JSON`
- `LOG_JSON_PRETTY`
- `LOG_CHAT_MESSAGES`
- `LOG_CHAT_STATE_HISTORY`
- `DEBUG_EMBEDDINGS`

No `.env` de produção há ainda uma chave que o backend deixou de conhecer: `CHAT_PREPROCESS_LLM_ENABLED`.

## 4. Desligadas em produção (13)

Experiências que não ficaram, ou interruptores que nunca foi preciso ligar. Apagar cada uma é apagar código que
hoje não corre. É uma decisão por flag: algumas guardam um recuo que pode voltar a fazer falta.

| Flag | Por omissão | Em produção | Nota |
|---|---|---|---|
| `CHAT_BOUNDED_GPU_EXECUTION` | desligada | desligada | Limite de trabalhos em simultâneo na GPU. |
| `CHAT_SERIALIZE_CONVERSATIONS` | desligada | desligada | Um pedido de cada vez por conversa. |
| `CHAT_COLLAPSE_SET_DUPLICATES` | desligada | desligada | Fichas iguais do mesmo conjunto num só cartão; o frontend passou a juntá-las ele próprio. |
| `CHAT_CARD_SUMMARIES_REWRITE_OPENING` | desligada | desligada | A AMÁLIA a reescrever a abertura: mediu pior (docs/frases-nos-cartoes.md). |
| `CHAT_CATALOGUE_ANALYTICS_LLM_WORDING` | desligada | desligada | A analítica redigida pelo modelo em vez do texto por regras. |
| `CHAT_ROUTER_COMPACT_SCHEMA` | desligada | desligada | Esquema curto do router por LLM, que já não corre (o router é por regras). |
| `USE_OPENROUTER_BGE_M3` | desligada | desligada | Embeddings bge-m3 por API externa, em vez dos locais. |
| `CHAT_PREWARM_INCLUDE_MULTIVIEW_WORKER` | desligada | desligada | Aquecer o processo das vistas 3D no arranque. |
| `CHAT_RETRIEVAL_EMBEDDING_ONLY` | desligada | desligada | Pesquisa só por embeddings, sem a parte por palavras. |
| `CHAT_INCLUDE_ORIGIN_HISTORY_IN_LLM_CONTEXT` | ligada | desligada | O historial da peça no contexto da resposta; é a única ligada por omissão e desligada em produção. |
| `MULTIMODAL_DEBUG` | desligada | desligada | Mais detalhe no registo da pesquisa por imagem. |
| `CHAT_ENABLE_RERANKING` | desligada | desligada | Reordenação com o Qwen3-Reranker; o modelo nem está descarregado. |
| `CHAT_ENABLE_VL_RERANKING` | desligada | desligada | Reordenação visual com o Qwen3-VL-Reranker. |

## 5. Ligadas desde sempre (7)

Ligadas por omissão e em produção: desligá-las tira uma parte central do chat. Podem ficar fixas.

| Flag | Por omissão | Em produção | Nota |
|---|---|---|---|
| `CHAT_ENABLE_RAG` | ligada | ligada | Desligada, o chat responde sem pesquisar. |
| `CHAT_ENABLE_LLM_LEXICAL_QUERY` | ligada | ligada | A reescrita da pesquisa pelo modelo. |
| `CHAT_USE_QUERY_EMBEDDINGS` | ligada | ligada | A pesquisa por embeddings. |
| `MULTIMODAL_USE_MSEARCH` | ligada | ligada | Os ramos da pesquisa visual num só pedido ao OpenSearch. |
| `MULTIVIEW_RENDER_ENSURE_TOP` | ligada | ligada | A vista de cima nas vistas 3D. |
| `TOUR_TARGETS_CLOSEST_VIEW` | ligada | ligada | «Ver na tour» aponta para a vista mais próxima. |
| `ROUTE_THEME_LLM` | ligada | ligada | O tema dos percursos lido pelo modelo. |

## 6. Ficam como configuração (16)

Dependem da máquina, de um serviço ou de se querer mais ou menos registo. Não são funcionalidades do chat.

| Flag | Por omissão | Em produção | Nota |
|---|---|---|---|
| `BACKEND_LOG_ENABLED` | ligada | ligada |  |
| `BACKEND_ACCESS_LOG_ENABLED` | ligada | ligada |  |
| `BACKEND_LOG_HEALTHCHECKS` | desligada | desligada |  |
| `BACKEND_RAG_DEBUG_ENABLED` | ligada | ligada |  |
| `BACKEND_RAG_DEBUG_LLM_IO` | desligada | ligada | O prompt e a resposta de cada passo no registo: é o que o `deploy/amalia_logs.sh` mostra, e de onde saem os pedidos reais das medições. |
| `OPENSEARCH_VERIFY_CERTS` | desligada | desligada | Depende do servidor. |
| `OPENSEARCH_SSL_SHOW_WARN` | desligada | desligada | Depende do servidor. |
| `EMBEDDING_PREFER_BF16` | ligada | ligada |  |
| `CHAT_PREWARM_ON_STARTUP` | desligada | ligada |  |
| `CHAT_PREWARM_INCLUDE_MULTIMODAL` | ligada | ligada |  |
| `MULTIVIEW_SAVE_LAST_VIEWS` | ligada | ligada |  |
| `QUERY_LOG_ENABLED` | ligada | ligada |  |
| `POINT_AND_ASK_ENABLED` | desligada | ligada | Precisa do SAM 3 na GPU. |
| `POINT_VERIFY_ENABLED` | desligada | ligada | Precisa do modelo de visão (vLLM na :8005, `deploy/vlm/amalia_vlm.sh`). |
| `SPEECH_STT_ENABLED` | desligada | ligada | Precisa do modelo de ditado. |
| `RERANKER_PREFER_BF16` | ligada | ligada |  |

## Por onde começar

1. O grupo 3 (sem risco) e a chave a mais no `.env`.
2. O grupo 1, por famílias que se testam juntas: a ficha do autor, a analítica e as listagens, a pesquisa, a peça
   implícita e o sítio da visita, a resposta e os cartões. Cada família é um PR, com os testes dessa família a
   deixarem de ligar a flag.
3. O grupo 4, flag a flag, depois de decidires quais são recuos que queres guardar.

O `.env` de produção fica mais curto na mesma medida: hoje tem 209 chaves.
