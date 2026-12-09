from collections import Counter
from functools import lru_cache
import asyncio
from dataclasses import dataclass
import difflib
import json
import logging
from pathlib import Path
import re
import time
import unicodedata
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse
from uuid import uuid4

from app.core.config import Settings, get_settings
from app.core.logging import log_event, log_json_event
from app.prompts import (
    build_router_user_prompt,
    get_router_system_prompt,
)
from app.services.point_ask import PointRequest
from app.services.national_treasures import (
    LIST as TREASURE_LIST,
    NO_MATCH_ID as TREASURE_NO_MATCH_ID,
    QUESTION as TREASURE_QUESTION,
    TreasureIntent,
    fold as treasure_fold,
    get_registry as get_national_treasure_registry,
    parse_treasure_intent,
    strip_treasure_words,
    subject_matches,
)
from app.services import enriched_fields, request_logic
from app.services.catalogue_analytics import fold as fold_request
from app.services.catalogue_analytics import (
    CENTURIES,
    COUNT,
    NEWEST,
    OLDEST,
    TOP_CREATORS,
    LISTING_FACETS,
    AnalyticsQuery,
    ListingFacet,
    content_words,
    count_query,
    century_label,
    century_of,
    roman,
    mentions_tour_scope,
    parse_catalogue_analytics,
    readable_catalogue_date,
)
from app.prompts.parts import SplitPrompt
from app.prompts.chat_prompts import (
    build_draft_opening_prompt,
    build_plain_opening_prompt,
    build_term_opening_prompt,
    build_draft_sentence_prompt,
    build_describe_artifact_prompt,
    build_final_answer_prompt_v2,
    build_tour_context_prompt,
    card_selection_instruction,
    build_card_preselection_prompt,
    build_visual_pick_prompt,
    has_answer_list_plan,
)
from app.services.author_portraits import AuthorPortraitStore
from app.services.author_cards import (
    AuthorDirectory,
    AuthorGroup,
    author_candidates,
    author_named,
    build_author_directory,
    fold,
    is_unknown_author,
    life_year,
    merged_author_fields,
    other_author_words,
    words_in_message,
)
from app.prompts.query_planner_prompts import (
    build_author_name_prompt,
    build_author_only_prompt,
    build_focused_author_prompt,
    build_implicit_artifact_prompt,
    IMPLICIT_ARTIFACT_LETTERS,
    IMPLICIT_ARTIFACT_OPEN_LETTER,
    FOLLOW_UP_RESOLUTION_SYSTEM_PROMPT,
    build_follow_up_resolution_prompt,
    build_follow_up_request_prompt,
    build_request_reading_prompt,
    build_retrieval_query_rewrite_prompt,
    build_visual_request_prompt,
)
from app.schemas.chat import (
    ArtifactImageResult,
    ArtifactResult,
    ChatHealthResponse,
    ChatImageMessageRequest,
    ChatMessageRequest,
    ChatMessageResponse,
    ChatModelMessageRequest,
    ChatRegenerateRequest,
    ChatResultsPageRequest,
    ChatResultsPageResponse,
    ChatSearchScope,
    ImageMatchResult,
    ResponseFormatObject,
    TourNavigationTarget,
    ChatSubjectArtifact,
    TourRoomPiece,
    TourRoomTarget,
    ArtifactDetailContextResponse,
    AuthorEntity,
    ChatAuthorCard,
    SetEntityWithArtifacts,
    ExhibitionEntityWithArtifacts,
    RelatedArtifactItem,
    RelatedArtifactsPageResponse,
)
from app.services.embeddings import EmbeddingProvider, get_embedding_provider
from app.services.chat_session_store import (
    ChatSessionState,
    ChatSessionStore,
    get_chat_session_store,
)
from app.services import function_calls
from app.services import periods
from app.services.periods import Period
from app.services.chat_i18n import normalize_language, translate
from app.services.function_calls import FunctionCall
from app.services.draft_rewrite import AnswerDraft
from app.services.llm_service import LLMResponse, LLMService, LLMServiceError, get_llm_service, get_preprocess_llm_service
from app.services.opensearch_client import OpenSearchGateway, get_opensearch_gateway
from app.services.model_retrieval import ModelRetrievalService, get_model_retrieval_service
from app.services.query_logger import QueryLogger, get_query_logger, utc_timestamp
from app.services.tour_navigation import TourNavigationService, get_tour_navigation_service
from app.services.panorama_objects import (
    PanoramaObjectStore,
    get_panorama_object_store,
    normalize_inventory as normalize_object_inventory,
    object_navigation_target,
)
from app.services.route_planning.graph import TourGraphStore, get_tour_graph_store

StatusCallback = Callable[[dict[str, Any]], Awaitable[None]]
logger = logging.getLogger(__name__)

# Perguntas "fala-me do museu" (visao geral). Padroes aplicados ao texto
# folded (_fold_query_text: casefold, sem acentos, sem pontuacao), ancorados
# a frase completa para nunca capturar pesquisas de objetos ("vestidos no
# museu"). Uma cauda so e aceite se for parte do nome do museu atual.
# «Onde estou?» e variantes. Texto dobrado, sem
# pontuação; a cauda só admite palavras vazias de contexto («agora», «no
# museu»), para «onde estão os vestidos» ou «que sala tem chapéus» irem à
# pesquisa como sempre.
_TOUR_LOCATION_TAIL = r"(?:\s+(?:agora|neste\s+momento|exatamente|na\s+visita|no\s+museu|no\s+mosteiro|right\s+now|now|exactly|in\s+the\s+tour|in\s+the\s+museum))*"
_TOUR_LOCATION_PATTERNS: tuple[str, ...] = (
    r"^(?:e\s+)?onde\s+(?:e\s+que\s+)?(?:eu\s+)?(?:estou|me\s+encontro|me\s+situo|estamos|nos\s+encontramos)(?:\s+(?:localizad[oa]|situad[oa]|posicionad[oa]|localizados|situados))?" + _TOUR_LOCATION_TAIL + r"$",
    r"^(?:em\s+)?(?:que|qual)\s+(?:parte|zona|sitio|lugar|ponto)\s+(?:do\s+(?:museu|mosteiro)|da\s+visita)\s+(?:e\s+que\s+)?(?:eu\s+)?(?:estou|me\s+encontro|estamos)" + _TOUR_LOCATION_TAIL + r"$",
    r"^onde\s+(?:e\s+que\s+)?(?:fica|e)\s+(?:isto|isso|aqui|este\s+sitio|este\s+lugar)" + _TOUR_LOCATION_TAIL + r"$",
    r"^(?:em\s+)?(?:que|qual)\s+(?:sala|zona|espaco|parte|lugar|sitio|local)(?:\s+do\s+(?:museu|mosteiro))?\s+(?:e\s+que\s+)?(?:eu\s+)?(?:estou|me\s+encontro|estamos|e\s+esta|e\s+este)" + _TOUR_LOCATION_TAIL + r"$",
    r"^(?:que|qual)\s+(?:sala|zona|espaco|lugar|sitio|local)\s+e\s+(?:esta|este|aqui)" + _TOUR_LOCATION_TAIL + r"$",
    r"^qual\s+e\s+(?:a\s+sala|a\s+zona|o\s+espaco|o\s+lugar|o\s+sitio|o\s+local)\s+(?:em\s+que|onde)\s+(?:eu\s+)?(?:estou|me\s+encontro|estamos)" + _TOUR_LOCATION_TAIL + r"$",
    r"^(?:o\s+)?que\s+(?:e\s+que\s+)?(?:ha|existe|se\s+pode\s+ver|posso\s+ver|podemos\s+ver|tem|se\s+encontra)\s+(?:aqui|nesta\s+sala|neste\s+espaco|nesta\s+zona|neste\s+sitio|neste\s+local|por\s+aqui|a\s+minha\s+volta|nesta\s+parte(?:\s+do\s+(?:museu|mosteiro))?)" + _TOUR_LOCATION_TAIL + r"$",
    r"^(?:que|quais)\s+(?:pecas|objetos|obras|artefactos)\s+(?:e\s+que\s+)?(?:ha|existem|estao|posso\s+ver|se\s+podem\s+ver|tem)\s+(?:aqui|nesta\s+sala|neste\s+espaco|nesta\s+zona|por\s+aqui|a\s+minha\s+volta)" + _TOUR_LOCATION_TAIL + r"$",
    r"^(?:o\s+)?que\s+(?:e\s+que\s+)?(?:esta|se\s+ve|vejo)\s+(?:aqui|nesta\s+sala|a\s+minha\s+volta|neste\s+espaco)" + _TOUR_LOCATION_TAIL + r"$",
    r"^where\s+am\s+i" + _TOUR_LOCATION_TAIL + r"$",
    r"^(?:which|what)\s+(?:room|area|space|part(?:\s+of\s+the\s+(?:museum|monastery))?)\s+(?:am\s+i\s+in|is\s+this)" + _TOUR_LOCATION_TAIL + r"$",
    r"^what(?:\s+is|\s*'?s)\s+(?:in\s+)?(?:here|in\s+this\s+room|in\s+this\s+area|around\s+me|around\s+here)" + _TOUR_LOCATION_TAIL + r"$",
    r"^what\s+can\s+i\s+see\s+(?:here|in\s+this\s+room|in\s+this\s+area|around\s+me)" + _TOUR_LOCATION_TAIL + r"$",
    r"^(?:which|what)\s+(?:objects|pieces|works|artifacts)\s+are\s+(?:here|in\s+this\s+room|in\s+this\s+area)" + _TOUR_LOCATION_TAIL + r"$",
)
# Rótulos que `_format_docs_compact` escreve nos cartões e que o modelo às vezes
# copia para a resposta.
_CARD_LABEL = r"(?:Tesouro Nacional:\s*sim|Na visita virtual:\s*(?:sim|n[ãa]o))"
_CARD_LABEL_PARENS_RE = re.compile(
    rf"[ \t]*[*_]{{0,2}}[(\[]\s*{_CARD_LABEL}(?:\s*[|,;/]\s*{_CARD_LABEL})*\s*[)\]][*_]{{0,2}}", re.IGNORECASE
)
# O rótulo citado entre aspas: «…, conforme indicado no cartão "Na visita virtual: sim".»
_CARD_LABEL_QUOTED_RE = re.compile(rf"[«\"“”'‘]\s*{_CARD_LABEL}\s*[»\"“”'’]", re.IGNORECASE)
_CLAUSE_START_RE = re.compile(r"(?:[.!?…]|\n)[ \t\n]*|[,;][ \t]+|[ \t]+[–—-][ \t]+")
_CARD_LABEL_LINE_RE = re.compile(
    rf"(?<=\n)[ \t]*(?:[-*•–][ \t]*)?{_CARD_LABEL}(?:\s*[|,;]\s*{_CARD_LABEL})*[ \t]*\.?[ \t]*(?:\n|\Z)",
    re.IGNORECASE,
)
_CARD_LABEL_INLINE_RE = re.compile(
    rf"(?P<sep>[ \t]*[|,;–—-])?[ \t]*{_CARD_LABEL}(?P<dot>\.)?(?=[ \t]*(?:\n|\Z|[)\]])|(?<=\.)[ \t])", re.IGNORECASE
)

# Palavras que podem sobrar numa pergunta sobre uma zona da visita depois de
# retirar o nome da zona; qualquer outra («vestidos») faz dela uma pesquisa.
# Inclui os verbos de pedido («encontra a sala cantonal», «leva-me ao pátio»).
_TOUR_ROOM_QUESTION_WORDS = frozenset(
    "e a o as os ao aos à na no nas nos da do de das dos em que qual quais onde fica ficam é sao existe existem "
    "existir ha tem temos tens estao "
    "esta este essa esse isso isto aqui la leva leve levar levas me vai vamos ir irmos quero queria posso podemos "
    "ver visitar conhecer mostra mostrar mostre sobre fala fale conta conte diz diga um uma pouco mais pecas objetos "
    "obras artefactos encontro encontrar encontra encontre encontras procura procurar procure procuro pesquisa "
    "pesquisar pesquise abre abrir abra navega navegar navegue localiza localizar localize situa situada situado "
    "chegar chego como para ate museu mosteiro palacio visita virtual agora entao então por favor gostava gostaria "
    "de ir ver o que sala salas zona zonas piso lugar local sitio espaco ali quero "
    "what is in the there room area take go to show tell about where can i see are which objects pieces works "
    "lets let s and visit please me us how do get find search look for locate open navigate bring".split()
)
# Lista das zonas, por estrutura e não por lista fechada de frases (medido a
# 2026-09-17 em 33 formulações: a lista fechada apanhava 13, o LLM local 18–25
# conforme o prompt — falhava até «Lista as salas»). Regra: um nome de zona no
# PLURAL (ou «mapa») é o assunto do pedido — antes dele pode vir qualquer verbo
# («listas», «podes enumerar», «indica-me»), desde que não seja «X de salas»;
# depois dele só palavras de enquadramento («do museu», «posso visitar»). Pedir
# peças, ou qualquer outra palavra a seguir («salas com vestidos»), é pesquisa.
_TOUR_AREA_PLURALS = frozenset(
    "salas zonas espacos divisoes areas lugares sitios locais partes alas pisos andares recintos compartimentos "
    "rooms spaces places zones sections floors mapa map".split()
)
_TOUR_PIECES_WORDS = frozenset(
    "pecas peca objetos objeto obras obra artefactos artefacto itens colecao colecoes acervo "
    "objects object pieces piece works items collection".split()
)
_TOUR_LIST_TAIL_WORDS = _TOUR_ROOM_QUESTION_WORDS | frozenset(
    "outras outros todas todos restantes existentes disponiveis deste desta neste nesta destas destes diferentes "
    "varias varios palacio edificio convento igreja casa parque jardim exposicao percurso tour explorar percorrer "
    "passear andar entrar descobrir seguir a seguir depois dentro ca pode podes podem se da tenho "
    "lista listas listar listagem enumera enumerar indica indicar list quantas quantos how many "
    "other all available this museum building palace visit explore walk around next inside here of does do have has any".split()
)
# Todas as peças da visita («que peças posso ver nesta visita?»): tem de nomear
# a visita, pedir peças em geral (ou «o que posso ver»), e nada mais — qualquer
# outra palavra («vestidos», «azuis», «1850») faz dela uma pesquisa.
_TOUR_SCOPE_WORDS = frozenset("visita visitas tour percurso visit".split())
_TOUR_PIECES_LIST_WORDS = (
    _TOUR_ROOM_QUESTION_WORDS
    | _TOUR_PIECES_WORDS
    | _TOUR_LIST_TAIL_WORDS
    | _TOUR_SCOPE_WORDS
    | frozenset(
        "consigo conseguimos observar assinaladas assinalados destacadas destacados marcadas marcados incluidas "
        "incluidos fazem parte expostas expostos aparecem apresenta apresentadas apresentados ola bom dia boa tarde "
        "noite todas todos pecas peças pieces available included highlighted shown displayed featured can see".split()
    )
)
# Peça selecionada: o que faz de uma mensagem um pedido SOBRE ela. Tudo por
# regras (o LLM local não é fiável a decidir intenções — medição de 2026-09-17).
_SELECTED_REFERENCE_WORDS = frozenset(
    "este esta isto isso esse essa aquele aquela aquilo deste desta disto disso desse dessa daquele daquela "
    "neste nesta nisto nisso nesse nessa dele dela lhe "
    "this that it its".split()
)
_SELECTED_ATTRIBUTE_STEMS: tuple[str, ...] = (
    "materia", "feit", "fabric", "data", "datac", "ano", "anos", "secul", "epoca", "quando", "idade", "antig",
    "quem", "autor", "criador", "criou", "fez", "desenh", "pintou", "pintor", "artista", "assin", "usava", "usou",
    "usad", "usar", "pertenc", "dono", "dona", "propriet", "dimens", "tamanho", "mede", "medida", "altura",
    "largura", "compriment", "peso", "pesa", "tecnic", "origem", "origin", "provenien", "veio", "vem", "histor",
    "conta", "fala", "descrev", "descric", "explic", "resum", "serve", "servia", "func", "utilidade", "utiliz",
    "cor", "cores", "estado", "conserv", "restaur", "expost", "guardad", "reserva", "signific", "simbol",
    "represent", "inscri", "decora", "bordad", "motivo", "detalh", "pormenor", "inform", "curios", "valor",
    "vale", "rar", "importan", "famos", "doad", "doou", "adquir", "comprad", "inventar", "numero", "categoria",
    "tipo", "nome", "chama", "titulo", "designa", "estilo", "moda", "ocasi", "cerimon", "ler", "diz", "saber",
    "made", "date", "year", "century", "when", "old", "who", "maker", "artist", "wore", "worn", "owner",
    "size", "technique", "tell", "describ", "explain", "detail", "meaning", "color", "colour", "condition",
    "story", "purpose", "name", "style",
    # «isto é tesouro nacional?», «está classificada?»: é sobre a peça aberta
    "tesour", "classific", "treasur",
)
# «peça», «objeto», «obra»: nomes genéricos para a peça em foco. Não são um
# assunto próprio («O que é esta peça?» é sobre a peça aberta, não uma pesquisa
# por «peça»). Só no singular: «peças de 1850» é uma pesquisa.
_SELECTED_GENERIC_NOUNS = frozenset(
    "peca objeto objecto obra artefacto artefato item "
    "piece object artifact artefact artwork".split()
)
_SELECTED_SEARCH_VERBS = frozenset(
    "encontra encontrar encontre encontras procura procurar procure procuro pesquisa pesquisar pesquise mostra "
    "mostrar mostre lista listar listas liste quero queria gostava gostaria ver apresenta sugere recomenda "
    "ha existe existem tem tens temos find search show list look want see recommend suggest are is there any".split()
)
_SELECTED_INTERROGATIVES = frozenset(
    "que qual quais quem quando onde como porque porquê quanto quanta quantos quantas e era foi sera pode podes "
    "what which who when where how why is was does did can could".split()
)
_SELECTED_FILLER_WORDS = frozenset(
    "a o as os um uma uns umas de da do das dos em na no nas nos por para com sem e ou mas se me te nos lhe "
    "mais muito pouco bem so tambem ainda ja agora entao por favor pf ola sim nao sobre acerca algo alguma algum "
    "coisa coisas me diz diga dizer dá da podes pode poderia consegues sabes sabe "
    "the an of in on for with and or but to me please some something anything about more tell".split()
)

# Conversa sem pedido: saudações, cortesia, vocativos e enchimento. Uma
# mensagem só com estas palavras não vai à pesquisa.
_SMALLTALK_WORDS = frozenset(
    "ola oi hey hello hi hej alo viva ei ola bom boa dia tarde noite bons dias tardes noites tudo bem bom otimo "
    "fixe porreiro top boas bemvindo bem vindo vinda "
    "obrigado obrigada obrigadinho obrigadinha agradecido agradecida valeu brigado thanks thank you thx ty cheers "
    "adeus tchau xau ate logo breve amanha ja depois bye goodbye see later "
    "como estas esta estao vai vais anda andas sentes te sente vao correm as coisas isso por ai contigo consigo "
    "voces tu voce a o e um uma e que quem sou es sim nao ok okay okey certo claro pois entao enfim ah oh eh uau "
    "wow hmm hum hm ha ha haha lol xd kk desculpa desculpe perdao lamento sorry please favor "
    "irmao irma mano mana amigo amiga amigos parceiro parceira colega chefe pessoal malta gente bro sis mate "
    "dude man buddy friend folks amalia there very much "
    "muito mesmo bastante tambem ainda hoje agora aqui la ca eu me mim meu minha nos nosso nossa "
    "good morning afternoon evening night how are doing everything all fine great nice cool yes yep nope "
    "i am im its it is this that so well right".split()
)
# Referências a um cartão visível, sem clicar em nada.
_ORDINAL_WORDS: dict[str, int] = {
    "primeiro": 0, "primeira": 0, "segundo": 1, "segunda": 1, "terceiro": 2, "terceira": 2,
    "quarto": 3, "quarta": 3, "quinto": 4, "quinta": 4, "sexto": 5, "sexta": 5, "setimo": 6, "setima": 6,
    "oitavo": 7, "oitava": 7, "nono": 8, "nona": 8, "decimo": 9, "decima": 9,
    "ultimo": -1, "ultima": -1, "penultimo": -2, "penultima": -2,
    "first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "sixth": 5, "seventh": 6, "eighth": 7,
    "ninth": 8, "tenth": 9, "last": -1,
}
_REFERENCE_DETERMINERS = frozenset(
    "o a os as esse essa este esta aquele aquela do da desse dessa deste desta daquele daquela no na nesse nessa "
    "neste nesta naquele naquela pelo pela ao the that this".split()
)
# pedir peças com estes verbos é pesquisa, mesmo com «o vestido»
_REFERENCE_SEARCH_VERBS = frozenset(
    "encontra encontrar encontre procura procurar procure procuro pesquisa pesquisar pesquise lista listar liste "
    "mostra mostrar mostre ha existe existem find search show list any".split()
)

# O modelo escolhe os cartões: bloco final
# «[[cartões: doc_1, doc_3]]» / «[[cards: …]]», fechado ou cortado no fim.
_CARD_SELECTION_BLOCK = re.compile(r"\[\[\s*(?:cart[oõ]es|cards)\s*:\s*([^\[\]]*?)\s*\]\]", re.IGNORECASE)
_CARD_SELECTION_OPEN_TAIL = re.compile(r"\[\[\s*(?:cart[oõ]es|cards)\s*:\s*([^\[\]]*)$", re.IGNORECASE)
# Pedido de uma peça pelo nome: «encontra a fuga para o egito nesta visita» →
# o nome é o que sobra depois dos verbos de pesquisa, do âmbito da visita e
# das palavras de ligação; começa por um determinante no singular.
_NAME_QUERY_STOPWORDS = (
    _SELECTED_SEARCH_VERBS
    | _SELECTED_FILLER_WORDS
    | _SELECTED_INTERROGATIVES
    | _REFERENCE_DETERMINERS
    | frozenset("visita virtual tour museu museum aqui here amalia".split())
)
_NAME_QUERY_SINGULAR_DETERMINERS = frozenset(
    "o a este esta esse essa aquele aquela the this that".split()
)
_TITLE_STOPWORDS = _SELECTED_FILLER_WORDS | _REFERENCE_DETERMINERS

_SMALLTALK_THANKS_WORDS = frozenset("obrigado obrigada obrigadinho obrigadinha agradecido agradecida valeu brigado thanks thank thx ty cheers".split())
_SMALLTALK_BYE_WORDS = frozenset("adeus tchau xau bye goodbye".split())
_SMALLTALK_PREFIX = re.compile(r"^(?:(?:ola|oi|hey|hello|hi|boas|bom dia|boa tarde|boa noite|amalia|obrigado|obrigada|ok|entao|e|por favor)\s+)*")
_SMALLTALK_PATTERNS: tuple[str, ...] = (
    r"quem (?:es|e) (?:tu|voce|voces|a amalia|amalia|o assistente)(?: afinal)?",
    r"(?:o )?que (?:podes|pode|sabes|sabe|consegues|consegue|e que podes|e que sabes)(?: tu)? fazer(?: por mim)?",
    r"(?:o que|que|como|em que) (?:e que )?(?:me )?(?:podes|pode|posso|consegues|consegue) (?:te )?(?:ajudar|perguntar|pedir)(?: me)?",
    r"(?:podes|pode|consegues|conseguem) (?:me )?ajudar(?: me)?",
    r"(?:preciso|precisava|precisamos) de ajuda",
    r"ajuda(?: me)?",
    r"who are you",
    r"what can you do(?: for me)?",
    r"(?:can|could) you help(?: me)?",
    r"i need help",
)

_TOUR_WHERE_TO_GO_PATTERN = re.compile(
    r"^(?:e\s+)?(?:(?:por|para|a|ate)\s+)?(?:a?onde|where)\s+(?:e\s+que\s+|mais\s+|else\s+)?"
    r"(?:eu\s+)?(?:posso|podemos|pode|se\s+pode|da\s+para|devo|can\s+i|can\s+we|could\s+i|should\s+i)\s+"
    r"(?:ir|andar|passear|visitar|explorar|entrar|circular|go|walk|visit|explore)\b"
)

_MUSEUM_OVERVIEW_PATTERNS: tuple[str, ...] = (
    r"^(?:por favor\s+)?(?:fala|conta|diz)(?:\s+me)?(?:\s+mais)?(?:\s+um\s+(?:pouco|bocado))?\s+(?:sobre|do|da|acerca\s+de)\s+(?:o\s+|este\s+|esta\s+)?(?:museu|mosteiro)(?P<tail>.*)$",
    r"^o\s+que\s+e\s+(?:este|o)\s+(?:museu|mosteiro)(?P<tail>.*)$",
    r"^(?:qual\s+e\s+a\s+)?historia\s+(?:deste|do)\s+(?:museu|mosteiro)(?P<tail>.*)$",
    r"^apresenta(?:\s+me)?\s+(?:o|este)\s+(?:museu|mosteiro)(?P<tail>.*)$",
    r"^sobre\s+(?:o|este)\s+(?:museu|mosteiro)(?P<tail>.*)$",
    r"^que\s+(?:museu|mosteiro)\s+e\s+este(?P<tail>.*)$",
    r"^informacoes?\s+sobre\s+(?:o|este)\s+(?:museu|mosteiro)(?P<tail>.*)$",
    r"^(?:please\s+)?tell\s+me(?:\s+more)?\s+about\s+(?:this|the)\s+(?:museum|monastery)(?P<tail>.*)$",
    r"^what\s+is\s+this\s+(?:museum|monastery)(?:\s+about)?(?P<tail>.*)$",
    r"^(?:what\s+is\s+the\s+)?history\s+of\s+(?:this|the)\s+(?:museum|monastery)(?P<tail>.*)$",
    r"^about\s+(?:this|the)\s+(?:museum|monastery)(?P<tail>.*)$",
)


@lru_cache(maxsize=1)
def _load_museum_profiles() -> dict[str, dict[str, object]]:
    path = Path(__file__).resolve().parents[1] / "data" / "museum_profiles.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # pragma: no cover - ficheiro ausente/corrompido
        return {}
    return payload if isinstance(payload, dict) else {}


@dataclass(frozen=True, slots=True)
class TemporalQuery:
    start_year: int | None
    end_year: int | None
    expression: str | None = None
    confidence: float | None = None
    # a época ou o estilo de que os anos vieram (app/services/periods.py): a palavra fica no texto da pesquisa
    period: str | None = None


@dataclass(frozen=True, slots=True)
class SearchMuseum:
    museum_id: str
    museum_slug: str
    museum_name: str | None
    aliases: tuple[str, ...]


_SEARCH_MUSEUMS_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "search_museums.json"


@lru_cache(maxsize=1)
def _load_search_museums() -> tuple[SearchMuseum, ...]:
    fallback = [
        {
            "museum_id": "mnt",
            "museum_slug": "mnt",
            "museum_name": "Museu Nacional do Traje",
            "aliases": ["museu nacional do traje", "museu do traje", "nacional do traje", "mnt"],
        },
        {
            "museum_id": "mnaz",
            "museum_slug": "mnaz",
            "museum_name": "Museu Nacional do Azulejo",
            "aliases": ["museu nacional do azulejo", "museu do azulejo", "nacional do azulejo", "mnaz"],
        },
        {
            "museum_id": "mj",
            "museum_slug": "mj",
            "museum_name": "Mosteiro dos Jeronimos",
            "aliases": ["mosteiro dos jeronimos", "jeronimos", "mj"],
        },
        {
            "museum_id": "mnsr",
            "museum_slug": "mnsr",
            "museum_name": "Museu Nacional Soares dos Reis",
            "aliases": ["museu nacional soares dos reis", "museu soares dos reis", "soares dos reis", "soares dos resi", "mnsr"],
        },
        {
            "museum_id": "cmag",
            "museum_slug": "cmag",
            "museum_name": "Casa-Museu Dr. Anastácio Gonçalves",
            "aliases": ["casa museu dr anastacio goncalves", "casa museu anastacio goncalves", "anastacio goncalves", "cmag"],
        },
        {
            "museum_id": "mnaa",
            "museum_slug": "mnaa",
            "museum_name": "Museu Nacional de Arte Antiga",
            "aliases": ["museu nacional de arte antiga", "museu de arte antiga", "arte antiga", "janelas verdes", "mnaa"],
        },
    ]
    try:
        raw = json.loads(_SEARCH_MUSEUMS_CONFIG_PATH.read_text(encoding="utf-8"))
        entries = raw if isinstance(raw, list) else fallback
    except Exception:
        entries = fallback

    museums: list[SearchMuseum] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        museum_id = str(entry.get("museum_id") or "").strip()
        museum_slug = str(entry.get("museum_slug") or museum_id).strip()
        if not museum_id or not museum_slug:
            continue
        raw_aliases = entry.get("aliases")
        aliases = tuple(
            str(alias or "").strip()
            for alias in (raw_aliases if isinstance(raw_aliases, list) else [])
            if str(alias or "").strip()
        )
        museums.append(
            SearchMuseum(
                museum_id=museum_id,
                museum_slug=museum_slug,
                museum_name=str(entry.get("museum_name") or "").strip() or None,
                aliases=aliases or (museum_slug, museum_id),
            )
        )
    return tuple(museums)


_TOUR_SCOPE_PATTERNS: tuple[str, ...] = (
    r"\b(?:nesta|neste|nessa|nesse|na|no|desta|deste|da|do)\s+(?:visita|tour|percurso)(?:\s+(?:virtual|360|digital|guiada|guiado))?\b",
    r"\b(?:visita|tour|percurso)\s+(?:virtual|360|digital)\b",
    r"\b(?:in\s+)?this\s+(?:virtual\s+|360\s+|digital\s+)?(?:tour|visit)\b",
    r"\b(?:in\s+the\s+)?(?:virtual|360|digital)\s+(?:tour|visit)\b",
)

# Palavras que, sozinhas, não fazem assunto: «E apenas nesta visita?», «quais
# estão nesta visita?», «e só os desta visita?» são seguimentos (o assunto vem
# da conversa); «o que há nesta visita?» («que») e «encontra retratos nesta
# visita» («retratos») são autónomas.
_TOUR_SCOPE_ELLIPSIS_TOKENS = frozenset(
    "e entao agora apenas so os as o a um uma uns umas quais qual estao esta estas este estes esse essa esses essas "
    "existem existe ha tem tambem mesmo mesma mesmos mesmas de do da dos das deste desta destes destas desse dessa "
    "desses dessas deles delas algum alguns alguma algumas ver mostra mostrar encontra encontrar consegues podes me "
    "and only just ones the those these which in this".split()
)

_INVENTORY_PREFIXES: tuple[str, ...] = (
    "cmag",
    "mj",
    "mnaa",
    "mnac",
    "mnaj",
    "mnar",
    "mnap",
    "mnaz",
    "mnmc",
    "mnsr",
    "mnt",
)

# Quick win SRCH-04/LLM-01: gramática dos números
# de inventário reais, levantada do export congelado (benchmark_dataset/data/
# corpus/artifacts.jsonl, 2026-09-15):
#   MNSR  «793 Mob MNSR», «255 Cer CMP/ MNSR», «1 Pin CMP (DHL)/ MNSR», «91/ 51 Pin MNSR»
#   MNAz  «MNAz 1 Az», «MNAz 1151 Proj», «MNAz 706 Cer», «MNAz 12/3 Az»
#   MJ    «MJ_ES032/1», «MJ_SN_10», «MJ_IM01/2»
#   MNT   «1234», «1234/5», «MNT CF 4» (só via marcadores; um número solto é ambíguo)
# Os padrões correm sobre o texto folded (minúsculas, sem acentos, qualquer
# pontuação vira um espaço), pelo que «CMP/ MNSR» surge como «cmp mnsr».
_INVENTORY_TYPE_CODES_MNSR: tuple[str, ...] = (
    "cer", "pin", "vid", "esc", "our", "grav", "div", "mob", "lap", "obj",
    "lit", "des", "tex", "leq", "min",
)
_INVENTORY_TYPE_CODES_MNAZ: tuple[str, ...] = ("az", "proj", "cer", "tec", "esc")
_INVENTORY_V2_MNSR_NUMBER_FIRST = re.compile(
    r"\b(?P<num>\d{1,6}(?: \d{1,6})?) (?P<type>" + "|".join(_INVENTORY_TYPE_CODES_MNSR) + r")"
    r"(?: (?P<coll>cmp|cmfc)(?: dhl)?)? mnsr\b"
)
_INVENTORY_V2_MNSR_PREFIX_FIRST = re.compile(
    r"\bmnsr (?P<num>\d{1,6}) (?P<type>" + "|".join(_INVENTORY_TYPE_CODES_MNSR) + r")\b"
)
_INVENTORY_V2_MNAZ = re.compile(
    r"\bmnaz (?P<num>\d{1,6}(?: \d{1,6})?) (?P<type>" + "|".join(_INVENTORY_TYPE_CODES_MNAZ) + r")\b"
)
_INVENTORY_V2_MJ = re.compile(
    r"\bmj (?P<kind>es|im)(?P<num>\d{1,4})(?: (?P<sub>\d{1,3}))?\b|\bmj sn (?P<sn>\d{1,4})\b"
)

_EXPLICIT_INVENTORY_MARKERS: tuple[tuple[str, ...], ...] = (
    ("numero", "de", "inventario"),
    ("n", "de", "inventario"),
    ("inventario",),
    ("referencia",),
    ("ref",),
)

_ARTIFACT_REFERENCE_MARKERS: set[str] = {
    "artefacto",
    "artefactos",
    "artefato",
    "artefatos",
    "item",
    "itens",
    "objeto",
    "objetos",
    "peca",
    "pecas",
}

_ARTIFACT_REFERENCE_NUMBER_CONNECTORS: set[str] = {
    "n",
    "no",
    "nr",
    "num",
    "numero",
}


_HARDCODED_HISTORICAL_PERIODS: tuple[tuple[tuple[str, ...], TemporalQuery], ...] = (
    (
        (
            "periodo pombalino",
            "epoca pombalina",
            "era pombalina",
        ),
        TemporalQuery(1750, 1777, "periodo pombalino", 1.0),
    ),
    (
        (
            "periodo joanino",
            "periodo joanino de d joao v",
        ),
        TemporalQuery(1706, 1750, "periodo joanino", 1.0),
    ),
    (
        (
            "periodo manuelino",
            "epoca manuelina",
        ),
        TemporalQuery(1495, 1521, "periodo manuelino", 1.0),
    ),
    (
        (
            "periodo sebastianista",
            "periodo sebastianistas",
            "sebastianista",
            "sebastianistas",
            "crise de sucessao",
        ),
        TemporalQuery(1578, 1580, "periodo sebastianista", 1.0),
    ),
    (
        ("periodo miguelista", "miguelista", "miguelistas"),
        TemporalQuery(1828, 1834, "periodo miguelista", 1.0),
    ),
)

# «quinhentista» é do século XVI (os anos de 1500)
_CENTURY_WORDS: dict[str, int] = {
    "duzentista": 13, "trecentista": 14, "quatrocentista": 15, "quinhentista": 16, "seiscentista": 17,
    "setecentista": 18, "oitocentista": 19, "novecentista": 20,
}

_ROMAN_CENTURY_NUMERALS: dict[str, int] = {
    "xv": 15,
    "xvi": 16,
    "xvii": 17,
    "xviii": 18,
    "xix": 19,
    "xx": 20,
    "xxi": 21,
    "xxii": 22,
    "xxiii": 23,
    "xxiv": 24,
    "xxv": 25,
    "xxvi": 26,
    "xxvii": 27,
    "xxviii": 28,
    "xxix": 29,
    "xxx": 30,
}



_PT_QUERY_LANGUAGE_HINTS: set[str] = {
    "de",
    "do",
    "da",
    "dos",
    "das",
    "em",
    "no",
    "na",
    "nos",
    "nas",
    "ao",
    "aos",
    "para",
    "por",
    "com",
    "sem",
    "sobre",
    "que",
    "o",
    "a",
    "os",
    "as",
    "um",
    "uma",
    "encontra",
    "encontrar",
    "procura",
    "procurar",
    "mostra",
    "museu",
    "peca",
    "pecas",
    "quero",
    "ver",
    "crianca",
    "criancas",
    "infantil",
    "infantis",
    "traje",
    "trajes",
    "vestuario",
    "vestuarios",
    "roupa",
    "roupas",
    "vestido",
    "vestidos",
    "chapeu",
    "chapeus",
    "cabeca",
    "arte",
    "retrato",
    "retratos",
    "azulejo",
    "azulejos",
}

_EN_QUERY_LANGUAGE_HINTS: set[str] = {
    "the",
    "a",
    "an",
    "of",
    "in",
    "on",
    "for",
    "with",
    "without",
    "about",
    "find",
    "search",
    "show",
    "museum",
    "piece",
    "pieces",
    "child",
    "children",
    "dress",
    "dresses",
    "hat",
    "hats",
    "headgear",
    "headwear",
    "tile",
    "tiles",
}

class ChatService:
    """Chat service.

    Route-facing service layer.
    Uses a hybrid chat pipeline with optional RAG retrieval.
    """

    def __init__(
        self,
        settings: Settings,
        opensearch_gateway: OpenSearchGateway,
        embedding_provider: EmbeddingProvider,
        model_retrieval_service: ModelRetrievalService,
        tour_navigation_service: TourNavigationService,
        llm_service: LLMService,
        session_store: ChatSessionStore,
        query_logger: QueryLogger | None = None,
        reranker_service: Any | None = None,
        vl_reranker_service: Any | None = None,
        preprocess_llm_service: LLMService | None = None,
    ) -> None:
        self.settings = settings
        self.opensearch_gateway = opensearch_gateway
        self.embedding_provider = embedding_provider
        self.model_retrieval_service = model_retrieval_service
        self.tour_navigation_service = tour_navigation_service
        self.llm_service = llm_service
        self._preprocess_llm_service = preprocess_llm_service
        self.session_store = session_store
        self.query_logger = query_logger or get_query_logger()
        self._reranker_service = reranker_service
        self._vl_reranker_service = vl_reranker_service
        self._panorama_object_store: PanoramaObjectStore | None = None

    def _get_reranker_service(self) -> Any:
        if self._reranker_service is None:
            from app.services.reranker import get_reranker_service

            self._reranker_service = get_reranker_service()
        return self._reranker_service

    def _get_vl_reranker_service(self) -> Any:
        if self._vl_reranker_service is None:
            from app.services.reranker import get_vl_reranker_service

            self._vl_reranker_service = get_vl_reranker_service()
        return self._vl_reranker_service

    async def _maybe_rerank_text_docs(
        self,
        *,
        query_text: str,
        docs: list[dict[str, object]],
        top_k: int,
    ) -> list[dict[str, object]]:
        """Second-stage rerank of the text retrieval pool (graceful fallback).

        Returns ``docs`` untouched when reranking is disabled or fails; the
        first-stage (hybrid search) order is always a valid answer.
        """
        effective_top_k = max(int(top_k), 1)
        if not self.settings.CHAT_ENABLE_RERANKING or not docs:
            return docs[:effective_top_k]
        started_at = time.monotonic()
        try:
            reranked = await self._get_reranker_service().rerank(
                query_text=query_text,
                documents=docs,
                top_k=effective_top_k,
            )
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "chat.retrieval.rerank.error",
                doc_count=len(docs),
                duration_ms=round((time.monotonic() - started_at) * 1000, 1),
                error=exc,
            )
            # First-stage order stays valid; truncate the widened pool back
            # to the requested page size so downstream shape is unchanged.
            return docs[:effective_top_k]
        log_event(
            logger,
            logging.INFO,
            "chat.retrieval.rerank.finish",
            doc_count=len(docs),
            kept=len(reranked),
            duration_ms=round((time.monotonic() - started_at) * 1000, 1),
        )
        return reranked

    def _resolve_vl_rerank_stage(self) -> str:
        """Posição do rerank VL (local/global/both/off) na rota de imagem.

        CHAT_ENABLE_VL_RERANKING continua a ser o master switch: desligado,
        o stage é sempre "off" (nenhum modelo VL de rerank é tocado)."""
        if not self.settings.CHAT_ENABLE_VL_RERANKING:
            return "off"
        stage = str(
            getattr(self.settings, "MULTIMODAL_VL_RERANK_STAGE", "local") or "local"
        ).strip().lower()
        return stage if stage in {"off", "local", "global", "both"} else "local"

    @staticmethod
    def _local_vl_rerank_pass_enabled(stage: str, *, has_query_text: bool) -> bool:
        """O passe local (pool i2i pré-fusão) corre em local/both. Em global
        com pedido SÓ-imagem também corre: sem fusão, o pool i2i É o pool
        global, e este passe único preserva o comportamento imagem-only."""
        if stage in {"local", "both"}:
            return True
        return stage == "global" and not has_query_text

    async def _maybe_rerank_image_hits(
        self,
        *,
        query_text: str,
        query_image_bytes: bytes | None,
        image_hits: list[dict[str, Any]],
        top_k: int,
        enabled: bool | None = None,
    ) -> list[dict[str, Any]]:
        """Second-stage visual rerank of i2i candidates (graceful fallback).

        ``enabled`` sobrepõe o gate por flag quando o chamador já resolveu o
        stage (ex.: stage=global adia o rerank para o pool fundido); None
        mantém o comportamento histórico guiado por CHAT_ENABLE_VL_RERANKING.
        Desativado, devolve o pool truncado ao page size (shape inalterado).
        """
        effective_top_k = max(int(top_k), 1)
        if enabled is None:
            enabled = bool(self.settings.CHAT_ENABLE_VL_RERANKING)
        if not enabled or not image_hits:
            return image_hits[:effective_top_k]
        started_at = time.monotonic()
        try:
            reranked = await self._get_vl_reranker_service().rerank_image_hits(
                query_text=query_text,
                query_image_bytes=query_image_bytes,
                image_hits=image_hits,
                top_k=effective_top_k,
            )
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "chat.image.rerank.error",
                hit_count=len(image_hits),
                duration_ms=round((time.monotonic() - started_at) * 1000, 1),
                error=exc,
            )
            return image_hits[:effective_top_k]
        log_event(
            logger,
            logging.INFO,
            "chat.image.rerank.finish",
            hit_count=len(image_hits),
            kept=len(reranked),
            duration_ms=round((time.monotonic() - started_at) * 1000, 1),
        )
        return reranked

    async def _maybe_global_vl_rerank_outcome(
        self,
        *,
        outcome: Any,
        query_text: str,
        query_image_bytes: bytes | None,
        conversation_id: str,
        query_id: str,
    ) -> Any:
        """Rerank VL GLOBAL do pool fundido (todas as origens), pós-RRF.

        Avalia a query multimodal completa (imagem carregada + texto) contra o
        top-N fundido — candidatos vindos de i2i, joint, t2i e artifact_search.
        Em qualquer falha a ordem RRF fica intacta (fallback já dentro de
        apply_global_vl_rerank); aqui apenas isolamos exceções de wiring."""
        from app.services.retrieval.multimodal_retrieval import apply_global_vl_rerank

        top_n = max(
            int(getattr(self.settings, "MULTIMODAL_GLOBAL_VL_RERANK_TOP_N", 16)), 1
        )
        started_at = time.monotonic()
        try:
            return await apply_global_vl_rerank(
                outcome,
                vl_reranker=self._get_vl_reranker_service(),
                query_text=query_text,
                query_image_bytes=query_image_bytes,
                top_n=top_n,
                trace_id=query_id,
            )
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "chat.image.global_rerank.error",
                conversation_id=conversation_id,
                query_id=query_id,
                duration_ms=round((time.monotonic() - started_at) * 1000, 1),
                error=exc,
            )
            return outcome

    def health(self) -> ChatHealthResponse:
        return ChatHealthResponse(
            llm_provider=self.settings.LLM_PROVIDER,
            llm_base_url=self.settings.llm_base_url_resolved,
            llm_text_model=self.settings.llm_model_resolved,
            llm_json_model=self.settings.llm_model_resolved,
            text_embedding_model=self.settings.text_embedding_model_resolved,
            multimodal_embedding_model=self.settings.multimodal_embedding_model_resolved,
        )

    async def _emit_status(
        self,
        status_cb: StatusCallback | None,
        key: str,
        *,
        language: str | None = None,
        **fields: object,
    ) -> None:
        if status_cb is None:
            return
        payload: dict[str, Any] = {
            "type": "status",
            "key": key,
            "message": translate(key, language, **fields),
            **fields,
        }
        try:
            await status_cb(payload)
        except Exception:
            pass

    def _sync_state_language(
        self,
        state: ChatSessionState,
        requested_language: str | None,
    ) -> str:
        language = normalize_language(requested_language or state.language)
        state.language = language
        return language

    def _final_system_prompt(self, system_prompt: str | None, language: str | None) -> str:
        language_guard = translate("llm.final_language_guard", language)
        base_prompt = (system_prompt or "").strip()
        if not base_prompt:
            return language_guard
        return f"{base_prompt}\n\n{language_guard}"

    def _resolve_results_page_size(self, requested_page_size: int | None, *, default_size: int) -> int:
        base = max(int(default_size), 1)
        if requested_page_size is None:
            return base
        return max(1, min(int(requested_page_size), 50))

    def _text_results_default_page_size(self) -> int:
        return max(int(self.settings.CHAT_RETRIEVAL_RESULTS_PAGE_SIZE), 1)

    def _text_retrieval_window_size(self, *, minimum: int = 1) -> int:
        configured = int(getattr(self.settings, "CHAT_RETRIEVAL_PAGINATION_WINDOW", 0) or 0)
        return max(configured, int(minimum), 1)

    def _image_retrieval_window_size(self, *, minimum: int = 1) -> int:
        configured = int(
            getattr(self.settings, "CHAT_IMAGE_RETRIEVAL_PAGINATION_WINDOW", 0) or 0
        )
        return max(configured, int(minimum), 1)

    def _retrieval_window_from_request(self, request: dict[str, Any]) -> int | None:
        try:
            value = int(request.get("retrieval_window_size") or 0)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def _bounded_retrieval_total(self, total: int, retrieval_window_size: int | None) -> int:
        resolved_total = max(int(total), 0)
        if retrieval_window_size is None:
            return resolved_total
        return min(resolved_total, max(int(retrieval_window_size), 1))

    def _paginate_retrieval_results(
        self,
        *,
        artifact_results: list[ArtifactResult],
        image_matches: list[ImageMatchResult],
        navigation_targets: list[TourNavigationTarget],
        page: int,
        page_size: int | None,
        default_page_size: int,
        total_override: int | None = None,
    ) -> tuple[
        list[ArtifactResult],
        list[ImageMatchResult],
        list[TourNavigationTarget],
        int,
        int,
        int,
        bool,
    ]:
        resolved_page = max(int(page), 1)
        resolved_page_size = self._resolve_results_page_size(
            page_size,
            default_size=default_page_size,
        )
        available_total = len(artifact_results) if artifact_results else len(image_matches)
        reported_total = (
            max(int(total_override), available_total, 0)
            if total_override is not None
            else available_total
        )
        if available_total <= 0:
            start = (resolved_page - 1) * resolved_page_size
            return (
                [],
                [],
                [],
                resolved_page,
                resolved_page_size,
                reported_total,
                start < reported_total,
            )

        start = (resolved_page - 1) * resolved_page_size
        if start >= available_total:
            return [], [], [], resolved_page, resolved_page_size, reported_total, start < reported_total

        end = min(start + resolved_page_size, available_total)
        has_more = end < reported_total

        artifact_slice: list[ArtifactResult] = []
        if artifact_results:
            artifact_slice = artifact_results[start:end]

        def _norm(value: str | None) -> str:
            return str(value or "").strip().casefold()

        if artifact_slice:
            artifact_ids = {
                str(artifact.artifact_id or "").strip()
                for artifact in artifact_slice
                if str(artifact.artifact_id or "").strip()
            }
            inventories = {
                _norm(artifact.inventory_number)
                for artifact in artifact_slice
                if _norm(artifact.inventory_number)
            }
            image_slice = [
                match
                for match in image_matches
                if (
                    str(match.artifact_id or "").strip() in artifact_ids
                    or _norm(match.inventory) in inventories
                )
            ]
            if not image_slice and image_matches:
                image_slice = image_matches[start:end]
            navigation_slice = [
                target
                for target in navigation_targets
                if _norm(target.inventory_id) in inventories
            ]
        else:
            image_slice = image_matches[start:end]
            image_inventories = {
                _norm(match.inventory)
                for match in image_slice
                if _norm(match.inventory)
            }
            if image_inventories:
                navigation_slice = [
                    target
                    for target in navigation_targets
                    if _norm(target.inventory_id) in image_inventories
                ]
            else:
                navigation_slice = navigation_targets[start:end]

        return (
            artifact_slice,
            image_slice,
            navigation_slice,
            resolved_page,
            resolved_page_size,
            reported_total,
            has_more,
        )

    def _reported_results_total(self, request: dict[str, Any], page_total: int) -> int:
        try:
            stored_total = int(request.get("results_total") or 0)
        except (TypeError, ValueError):
            stored_total = 0
        reported_total = max(stored_total, int(page_total), 0)
        retrieval_window_size = self._retrieval_window_from_request(request)
        reported_total = self._bounded_retrieval_total(
            reported_total,
            retrieval_window_size,
        )
        request["results_total"] = reported_total
        return reported_total

    def _cache_last_retrieval_results(
        self,
        *,
        state: ChatSessionState,
        artifact_results: list[ArtifactResult],
        image_matches: list[ImageMatchResult],
        navigation_targets: list[TourNavigationTarget],
        default_page_size: int,
        retrieval_request: dict[str, Any] | None = None,
    ) -> str:
        results_request = dict(retrieval_request or {})
        results_request_id = str(results_request.get("results_request_id") or "").strip()
        if not results_request_id:
            results_request_id = str(uuid4())
        results_request["results_request_id"] = results_request_id

        artifact_payload = [
            artifact.model_dump(mode="json")
            for artifact in artifact_results
        ]
        image_payload = [
            match.model_dump(mode="json")
            for match in image_matches
        ]
        navigation_payload = [
            target.model_dump(mode="json")
            for target in navigation_targets
        ]
        resolved_default_page_size = max(int(default_page_size), 1)

        state.last_paged_artifact_results = artifact_payload
        state.last_paged_image_matches = image_payload
        state.last_paged_navigation_targets = navigation_payload
        state.last_paged_results_default_page_size = resolved_default_page_size
        state.last_paged_retrieval_request = results_request

        paged_results_by_request_id = getattr(state, "paged_results_by_request_id", None)
        if not isinstance(paged_results_by_request_id, dict):
            paged_results_by_request_id = {}
            state.paged_results_by_request_id = paged_results_by_request_id

        if results_request_id in paged_results_by_request_id:
            paged_results_by_request_id.pop(results_request_id, None)
        paged_results_by_request_id[results_request_id] = {
            "artifact_results": artifact_payload,
            "image_matches": image_payload,
            "navigation_targets": navigation_payload,
            "default_page_size": resolved_default_page_size,
            "retrieval_request": results_request,
        }
        while len(paged_results_by_request_id) > 20:
            oldest_key = next(iter(paged_results_by_request_id))
            paged_results_by_request_id.pop(oldest_key, None)

        return results_request_id

    def _build_paged_results(
        self,
        *,
        state: ChatSessionState,
        artifact_results: list[ArtifactResult],
        image_matches: list[ImageMatchResult],
        navigation_targets: list[TourNavigationTarget],
        page: int,
        page_size: int | None,
        default_page_size: int,
        total_override: int | None = None,
        retrieval_request: dict[str, Any] | None = None,
    ) -> tuple[
        list[ArtifactResult],
        list[ImageMatchResult],
        list[TourNavigationTarget],
        int,
        int,
        int,
        bool,
    ]:
        self._cache_last_retrieval_results(
            state=state,
            artifact_results=artifact_results,
            image_matches=image_matches,
            navigation_targets=navigation_targets,
            default_page_size=default_page_size,
            retrieval_request=retrieval_request,
        )
        return self._paginate_retrieval_results(
            artifact_results=artifact_results,
            image_matches=image_matches,
            navigation_targets=navigation_targets,
            page=page,
            page_size=page_size,
            default_page_size=default_page_size,
            total_override=total_override,
        )

    async def _fetch_artifact_docs_for_image_hits(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        artifact_museum_id: str | None,
        image_hits: list[dict[str, object]],
        top_k: int,
    ) -> list[dict[str, object]]:
        if not image_hits:
            return []

        # Join artifact_id-first: os image hits trazem sempre artifact_id, e o
        # fetch por ids é exato (terms em filtro) e preserva a ordem dos hits.
        # O join por inventário perde artefactos quando os inventários partilham
        # tokens ("260 Cer MNSR" vs "260 Cer CMP/ MNSR"): a query de inventários
        # pontua por multi_match e corta em size, deixando artefactos pedidos de
        # fora. Inventário fica apenas como fallback para hits sem artifact_id.
        artifact_ids = [
            str(hit.get("artifact_id") or "").strip()
            for hit in image_hits
            if str(hit.get("artifact_id") or "").strip()
        ]
        if artifact_ids:
            artifact_docs = await self.opensearch_gateway.fetch_artifacts_by_ids(
                museum_slug=museum_slug,
                museum_id=museum_id,
                artifact_ids=artifact_ids,
                top_k=max(top_k, 1),
            )
            if artifact_docs:
                return artifact_docs

        inventory_numbers = [
            self._image_hit_inventory(hit)
            for hit in image_hits
            if self._image_hit_inventory(hit)
        ]
        if not inventory_numbers:
            return []
        return await self.opensearch_gateway.fetch_artifacts_by_inventory_numbers(
            museum_slug=museum_slug,
            museum_id=artifact_museum_id,
            inventory_numbers=inventory_numbers,
            top_k=max(top_k, 1),
        )

    def _museum_profile_for(self, museum_id: str | None) -> dict[str, object] | None:
        key = (museum_id or "").strip().lower()
        if not key:
            return None
        profile = _load_museum_profiles().get(key)
        return profile if isinstance(profile, dict) else None

    def _is_museum_overview_query(self, text: str, *, museum_name: str | None) -> bool:
        folded = self._fold_query_text(text)
        if not folded:
            return False
        museum_tokens = set(self._fold_query_text(museum_name or "").split())
        for pattern in _MUSEUM_OVERVIEW_PATTERNS:
            match = re.match(pattern, folded)
            if not match:
                continue
            tail_tokens = (match.group("tail") or "").split()
            if not tail_tokens:
                return True
            # "fala-me sobre o museu nacional do traje": a cauda so pode
            # conter palavras do nome do proprio museu.
            if museum_tokens and all(token in museum_tokens for token in tail_tokens):
                return True
        return False

    def _maybe_override_for_museum_overview(
        self,
        *,
        router_decision: dict[str, object],
        query_text: str,
        museum_id: str | None,
    ) -> dict[str, object]:
        """Pergunta geral sobre o museu -> forca o caminho rag para que o
        fast-path de overview (em _retrieve_context) responda com o perfil
        do museu, mesmo que o router LLM tenha dito llm_only."""
        profile = self._museum_profile_for(museum_id)
        if profile is None:
            return router_decision
        if not self._is_museum_overview_query(
            query_text,
            museum_name=str(profile.get("name") or ""),
        ):
            return router_decision
        updated = dict(router_decision)
        updated["mode"] = "rag"
        updated["needs_retrieval"] = True
        updated["intent"] = "overview"
        updated["reason"] = self._append_reason_tag(
            str(updated.get("reason", "")),
            "deterministic_museum_overview",
        )
        return updated

    def _maybe_override_llm_only_for_visual(
        self,
        *,
        router_decision: dict[str, object],
        query_text: str,
    ) -> dict[str, object]:
        """E7B: o router LLM pode classificar pesquisas visuais ("objetos com
        flores") como llm_only, saltando o retrieval por completo. Com o
        multimodal ligado, um probe determinístico de intenção visual (regras
        de modo intent, MESMO quando MULTIMODAL_RETRIEVAL_MODE=always — para
        não converter conversa em pesquisa) promove a rota a rag, onde o fluxo
        normal artifact_search + t2i[-only] decide os ramos. Em off devolve a
        decisão intacta."""
        mode = str(self.settings.MULTIMODAL_RETRIEVAL_MODE or "off").strip().lower()
        if mode == "off" or router_decision.get("mode") != "llm_only":
            return router_decision
        from app.services.retrieval.visual_intent import decide_visual_intent

        probe = decide_visual_intent(query_text, mode="intent")
        if not probe.use_visual:
            return router_decision
        log_event(
            logger,
            logging.INFO,
            "multimodal.router.override",
            original_mode="llm_only",
            new_mode="rag",
            rule=probe.rule,
            reason=probe.reason,
        )
        return {
            **router_decision,
            "mode": "rag",
            "intent": "visual_search",
            "needs_retrieval": True,
            "reason": f"visual override: {probe.rule}",
        }

    async def _maybe_fuse_text_to_image(
        self,
        *,
        query_text: str,
        museum_slug: str,
        museum_id: str | None,
        artifact_docs: list[dict[str, object]],
        conversation_id: str,
        query_id: str,
        message_text: str | None = None,
    ):
        """Ramo texto→imagem da Fase 3, atrás de MULTIMODAL_RETRIEVAL_MODE.

        Devolve None sempre que o ramo visual não deva/consiga correr — o
        chamador mantém a baseline intacta (artifact_search nunca é
        substituído). Em ``off`` sai antes de importar/instanciar o que quer
        que seja (equivalência funcional e nenhum load do modelo VL).
        """
        mode = str(self.settings.MULTIMODAL_RETRIEVAL_MODE or "off").strip().lower()
        if mode == "off":
            return None

        from app.services.retrieval.visual_intent import decide_visual_intent

        decision = decide_visual_intent(query_text, mode=mode)
        log_event(
            logger,
            logging.INFO,
            "multimodal.router.decision",
            conversation_id=conversation_id,
            query_id=query_id,
            mode=mode,
            **decision.as_dict(),
        )
        if not decision.use_visual:
            decision = await self._visual_intent_from_model(
                message=(message_text or "").strip() or query_text,
                conversation_id=conversation_id,
                query_id=query_id,
            )
            if decision is None:
                return None

        service = getattr(self, "_multimodal_text_retrieval", None)
        if service is None:
            from app.services.retrieval.multimodal_retrieval import MultimodalTextRetrieval

            service = MultimodalTextRetrieval(
                settings=self.settings,
                opensearch_gateway=self.opensearch_gateway,
                embedding_provider=self.embedding_provider,
            )
            self._multimodal_text_retrieval = service
        try:
            return await service.fuse_text_search(
                query_text=query_text,
                museum_slug=museum_slug,
                museum_id=museum_id,
                artifact_docs=artifact_docs,
                router_decision=decision,
                trace_id=query_id,
            )
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "multimodal.fusion.error",
                conversation_id=conversation_id,
                query_id=query_id,
                error=exc,
            )
            return None

    async def _visual_intent_from_model(self, *, message: str, conversation_id: str, query_id: str):
        """As regras não viram sinal visual; o modelo de pré-processamento diz
        se o visitante descreve as peças pelo aspeto. Só a resposta A liga o
        ramo visual. Sem resposta utilizável devolve None e a pesquisa segue só
        com o texto.
        """
        if not message:
            return None
        from app.services.retrieval.visual_intent import TEXT_AND_VISUAL, VisualIntentDecision

        started_at = time.monotonic()
        try:
            llm_response = await asyncio.wait_for(
                self.preprocess_llm_service.generate(
                    step="intencao_visual",
                    message=build_visual_request_prompt(message=message),
                    response_format=ResponseFormatObject(type="json_object"),
                    system_prompt=None,
                    model_override=None,
                    max_tokens=120,  # a resposta leva, antes do sim ou não, o que a mensagem pede
                ),
                timeout=3.0,
            )
            data = llm_response.parsed_json
        except Exception as exc:  # noqa: BLE001 — sem resposta fica a pesquisa de texto
            log_event(logger, logging.WARNING, "multimodal.router.model_error", query_id=query_id, error=exc)
            return None
        said = fold(str(data.get("resposta") or "")) if isinstance(data, dict) else ""
        # «sim» é o pedido pelo aspeto (a letra A da redação anterior); qualquer outra resposta não liga o ramo visual
        answer = "A" if said in {"sim", "a"} else ("B" if said else "")
        log_event(
            logger, logging.INFO, "multimodal.router.model_decision",
            conversation_id=conversation_id, query_id=query_id, answer=answer,
            elapsed_ms=round((time.monotonic() - started_at) * 1000, 1),
        )
        if answer != "A":
            return None
        return VisualIntentDecision(
            decision=TEXT_AND_VISUAL,
            use_visual=True,
            reason="o modelo de pré-processamento leu o pedido como descrição do aspeto",
            rule="model_visual",
            confidence=0.7,
        )

    @staticmethod
    def _caption_branch_ranks(multimodal_outcome: Any) -> dict[str, int]:
        """artifact_id → posição no ramo das legendas, das peças que ele trouxe."""
        ranks: dict[str, int] = {}
        for result in getattr(multimodal_outcome, "fused", None) or []:
            provenance = (getattr(result, "sources", None) or {}).get("text_to_caption")
            rank = getattr(provenance, "rank", None)
            if isinstance(rank, int) and result.artifact_id:
                ranks[result.artifact_id] = rank
        return ranks

    @staticmethod
    def _visual_facts_from_caption(struct: dict[str, Any]) -> str:
        """Uma linha com o que a legenda da fotografia diz da peça."""

        def items(key: str, limit: int) -> list[str]:
            value = struct.get(key)
            values = value if isinstance(value, list) else [value]
            cleaned: list[str] = []
            for item in values:
                item_text = re.sub(r"\s+", " ", str(item or "")).strip(" .;")
                if item_text and item_text.casefold() not in {c.casefold() for c in cleaned}:
                    cleaned.append(item_text)
            return cleaned[:limit]

        parts: list[str] = []
        kind = items("tipo_objeto", 1)
        if kind:
            parts.append(f"objeto: {kind[0]}")
        materials = items("materiais", 5)
        if materials:
            parts.append("materiais: " + ", ".join(materials))
        main_colors = items("cores_principais", 3)
        if main_colors:
            parts.append("cores principais: " + ", ".join(main_colors))
        seen = {color.casefold() for color in main_colors}
        other_colors = [color for color in items("cores", 8) if color.casefold() not in seen]
        if other_colors:
            parts.append("outras cores: " + ", ".join(other_colors))
        motifs = items("motivos", 6)
        if motifs:
            parts.append("motivos: " + ", ".join(motifs))
        shape = items("forma", 1)
        if shape:
            parts.append("forma: " + (shape[0] if len(shape[0]) <= 90 else shape[0][:90].rsplit(" ", 1)[0] + "…"))
        return "; ".join(parts)

    async def _fetch_visual_card_facts(self, artifact_ids: list[str]) -> dict[str, str]:
        """artifact_id → linha «Aspeto na fotografia». Vazio em caso de falha."""
        index = str(getattr(self.settings, "CAPTION_TEXT_INDEX", "") or "").strip()
        ids = [artifact_id for artifact_id in dict.fromkeys(artifact_ids) if artifact_id]
        if not index or not ids:
            return {}
        try:
            structs = await self.opensearch_gateway.fetch_caption_structs(index=index, artifact_ids=ids)
        except Exception as exc:  # noqa: BLE001 — sem legendas os cartões ficam como sempre
            log_event(logger, logging.WARNING, "chat.visual_card_facts.error", error=exc)
            return {}
        facts: dict[str, str] = {}
        for artifact_id, struct in structs.items():
            line = self._visual_facts_from_caption(struct)
            if line:
                facts[artifact_id] = line
        return facts

    async def _maybe_fuse_image_text(
        self,
        *,
        message_text: str,
        museum_slug: str,
        museum_id: str | None,
        i2i_hits: list[dict[str, object]],
        conversation_id: str,
        query_id: str,
        query_image_bytes: bytes | None = None,
    ):
        """Etapa 8 — imagem+texto atrás de MULTIMODAL_RETRIEVAL_MODE.

        Só corre quando o utilizador forneceu texto real com a imagem e o modo
        multimodal está ligado. Em off (ou falha), devolve None e o endpoint
        mantém o fluxo imagem-only atual, byte-idêntico."""
        mode = str(self.settings.MULTIMODAL_RETRIEVAL_MODE or "off").strip().lower()
        if mode == "off" or not (message_text or "").strip():
            return None

        from app.services.retrieval.visual_intent import decide_visual_intent

        # O probe decide o ramo t2i; a componente documental corre sempre que
        # há texto (o texto refina a imagem, nunca é ignorado).
        probe = decide_visual_intent(message_text, mode="intent")
        temporal_query = await self._interpret_temporal_query(message_text)
        temporal_filter = self._merge_temporal_filter({}, temporal_query)
        log_event(
            logger,
            logging.INFO,
            "multimodal.image_text.plan",
            conversation_id=conversation_id,
            query_id=query_id,
            run_t2i=probe.use_visual,
            probe_rule=probe.rule,
            temporal="_temporal_interval" in temporal_filter,
        )

        service = getattr(self, "_multimodal_text_retrieval", None)
        if service is None:
            from app.services.retrieval.multimodal_retrieval import MultimodalTextRetrieval

            service = MultimodalTextRetrieval(
                settings=self.settings,
                opensearch_gateway=self.opensearch_gateway,
                embedding_provider=self.embedding_provider,
            )
            self._multimodal_text_retrieval = service
        try:
            return await service.fuse_image_text_search(
                message_text=message_text,
                museum_slug=museum_slug,
                museum_id=museum_id,
                i2i_hits=list(i2i_hits),
                run_t2i=probe.use_visual,
                temporal_filter=temporal_filter or None,
                router_decision=probe,
                trace_id=query_id,
                query_image_bytes=query_image_bytes,
            )
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "multimodal.image_text.error",
                conversation_id=conversation_id,
                query_id=query_id,
                error=exc,
            )
            return None

    def _artifact_results_as_prompt_docs(
        self,
        artifact_results: list[ArtifactResult],
        navigation_targets: list[TourNavigationTarget] | None = None,
        visual_facts: dict[str, str] | None = None,
        tour_presence: bool = True,
    ) -> list[dict[str, object]]:
        """Fichas dos cartões para os prompts.

        `tour_presence=False` (o visitante não perguntou pela visita) tira o campo
        in_tour: o cartão do prompt não leva a linha «Na visita virtual».

        `visual_facts` dá a cada peça o que a legenda
        da fotografia diz dela; vai para a linha «Aspeto na fotografia».

        Com os alvos de navegação da resposta, uma
        peça com alvo («Ver na tour») fica com in_tour verdadeiro no prompt: o
        campo do índice está desatualizado e o cartão dizia «Na visita virtual:
        não» a peças para onde a visita sabe navegar. Nunca passa de sim a não.
        """
        navigable: set[str] = set()
        if navigation_targets:
            navigable = {
                str(target.inventory_id or "").strip().casefold()
                for target in navigation_targets
                if str(target.inventory_id or "").strip()
            }
        docs: list[dict[str, object]] = []
        # o historial da peça não vai no contexto da resposta
        excluded_fields = {"images", "origin_history"}
        for artifact in artifact_results:
            payload = artifact.model_dump(
                mode="json",
                exclude_none=True,
                exclude=excluded_fields,
            )
            if payload:
                if navigable and str(payload.get("inventory_number") or "").strip().casefold() in navigable:
                    payload["in_tour"] = True
                if not tour_presence:
                    payload.pop("in_tour", None)
                facts = (visual_facts or {}).get(artifact.artifact_id)
                if facts:
                    payload["visual_facts"] = facts
                docs.append(payload)
        return docs

    def _image_matches_as_visible_prompt_docs(
        self,
        image_matches: list[ImageMatchResult],
    ) -> list[dict[str, object]]:
        docs: list[dict[str, object]] = []
        artifact_fields = (
            "inventory_number",
            "title",
            "museum",
            "category",
            "super_category",
            "creator",
            "creators",
            "date_or_period",
            "support_or_material",
            "technique",
            "production_center",
            "description",
            "detail_type",
            "sets",
            "exhibitions",
            "image_count",
        )
        for match in image_matches:
            artifact = match.artifact if isinstance(match.artifact, dict) else {}
            inventory = (
                str(match.inventory or "").strip()
                or str(artifact.get("inventory_number") or artifact.get("inventory") or "").strip()
            )
            title = str(match.title or "").strip() or str(artifact.get("title") or "").strip()
            payload: dict[str, object] = {"result_card_type": "image_match"}
            if title:
                payload["title"] = title
            if inventory:
                payload["inventory"] = inventory
            for field in artifact_fields:
                value = artifact.get(field)
                if value in (None, "", [], {}):
                    continue
                if field == "inventory_number" and inventory:
                    continue
                if field == "title" and title:
                    continue
                payload[field] = value
            docs.append(payload)
        return docs

    def _build_visible_results_retrieval_context(
        self,
        *,
        artifact_results: list[ArtifactResult],
        image_matches: list[ImageMatchResult],
        page: int,
        page_size: int,
        total: int,
        match_section_label: str = "visible_image_matches",
        prefer_artifact_results: bool = False,
        include_image_matches_section: bool = True,
        navigation_targets: list[TourNavigationTarget] | None = None,
        visual_facts: dict[str, str] | None = None,
        tour_presence: bool = True,
    ) -> str:
        artifact_docs = self._artifact_results_as_prompt_docs(
            artifact_results, navigation_targets=navigation_targets, visual_facts=visual_facts, tour_presence=tour_presence
        )
        image_docs = (
            self._image_matches_as_visible_prompt_docs(image_matches)
            if image_matches
            else []
        )
        if prefer_artifact_results and artifact_docs:
            docs_for_prompt = artifact_docs
        else:
            docs_for_prompt = image_docs or artifact_docs
        visible_count = len(docs_for_prompt)
        if visible_count <= 0:
            return ""

        sections = [
            f"visible_results_page: {max(int(page), 1)}",
            f"visible_results_page_size: {max(int(page_size), 1)}",
            f"visible_results_count: {visible_count}",
            f"visible_results_total: {max(int(total), 0)}",
            "The frontend displays exactly visible_results_count result cards from current_visible_results for this answer.",
        ]

        # Cartões compactos legíveis em vez de JSON cru com todos os campos
        # (menos tokens, menos campos internos a «não mencionar»). Mesma ordem
        # e mesmos rótulos [doc_N], pelo que a sanitização por índice continua
        # alinhada.
        docs_context = self._format_docs_compact(docs=docs_for_prompt)
        if docs_context:
            sections.append("current_visible_results:")
            sections.append(docs_context)

        # Com cartões, o dump JSON das correspondências repetia a mesma
        # informação (prompt de imagem de ~9,8 mil caracteres): só entra
        # quando não há cartões.
        if image_matches and include_image_matches_section and not docs_context:
            image_match_payload = [
                match.model_dump(
                    exclude_none=True,
                    exclude={"artifact", "navigation_target"},
                )
                for match in image_matches
            ]
            sections.append("current_visible_results:")
            sections.append(json.dumps(image_match_payload, ensure_ascii=True))
            sections.append(f"{match_section_label}:")
            sections.append(json.dumps(image_match_payload, ensure_ascii=True))

        return "\n".join(sections).strip()

    def _is_llm_token_limit_error(self, exc: Exception) -> bool:
        message = f"{exc} {getattr(exc, '__cause__', '')}".casefold()
        # Limite de SAÍDA (max_tokens atingido) não é contexto a mais: repetir
        # com menos cartões não resolve e custava uma geração completa por
        # tentativa.
        if "length limit was reached" in message or "lengthfinishreason" in message:
            return False
        return any(
            marker in message
            for marker in (
                "length limit",
                "context length",
                "maximum context",
                "max context",
                "token limit",
                "too many tokens",
                "prompt is too long",
                "input tokens",
                "prompt_tokens",
                "completionusage",
                "maximum number of tokens",
                "exceeded the model",
                "request too large",
            )
        )

    def _final_answer_stream_factory(
        self,
        status_cb: StatusCallback | None,
        requested_format: ResponseFormatObject,
        *,
        query_id: str,
    ) -> Callable[[], Callable[[str], Awaitable[None]]] | None:
        if status_cb is not None and requested_format.type == "text":
            return self._make_token_emitter(status_cb, query_id=query_id)
        return None

    def _media_final_prompt(
        self,
        *,
        modality: str,
        museum_name: str | None,
        filters_state: dict[str, Any],
        user_message: str,
        retrieval_context: str,
        language: str | None,
    ) -> str:
        """Prompt final das rotas de imagem e de modelo 3D: o prompt curto, em
        PT acentuado, com a nota de que semelhança não prova identidade."""
        return build_final_answer_prompt_v2(
            museum_name=museum_name,
            intent=f"{modality}_search",
            mode="rag",
            rolling_summary="",
            filters_state=filters_state,
            user_message=user_message,
            rewritten_query=user_message,
            retrieval_context=retrieval_context,
            use_history_for_answer=False,
            language=language,
            input_modality=modality,
            # a pesquisa por imagem ou modelo 3D destaca até três das peças parecidas, como sempre fez
            all_cards=False,
        )

    def _make_token_emitter(
        self,
        status_cb: StatusCallback | None,
        *,
        query_id: str,
    ) -> Callable[[], Callable[[str], Awaitable[None]]]:
        """Fábrica de callbacks de tokens (quick win LLM-03).

        Cada tentativa de geração recebe um emissor novo com `seq` a começar
        em 0, para o cliente poder descartar texto parcial de uma tentativa
        anterior. Falhas do canal nunca interrompem a geração.
        """

        def factory() -> Callable[[str], Awaitable[None]]:
            seq = 0

            async def emit(delta: str) -> None:
                nonlocal seq
                if status_cb is None:
                    return
                event = {"type": "token", "query_id": query_id, "seq": seq, "delta": delta}
                seq += 1
                try:
                    await status_cb(event)
                except Exception:  # noqa: BLE001 — o canal SSE nunca pode travar a resposta
                    pass

            return emit

        return factory

    async def _generate_final_answer_with_context_retries(
        self,
        *,
        initial_message: str,
        response_format: ResponseFormatObject,
        system_prompt: str | None,
        model_override: str | None,
        visible_result_count: int,
        build_message_for_result_count: Callable[[int], str],
        stream_cb_factory: Callable[[], Callable[[str], Awaitable[None]]] | None = None,
    ):
        async def _call(message: str):
            if stream_cb_factory is not None:
                return await self.llm_service.generate_stream(
                    step="resposta_final",
                    message=message,
                    response_format=response_format,
                    system_prompt=system_prompt,
                    model_override=model_override,
                    on_delta=stream_cb_factory(),
                )
            return await self.llm_service.generate(
                step="resposta_final",
                message=message,
                response_format=response_format,
                system_prompt=system_prompt,
                model_override=model_override,
            )

        try:
            return await _call(initial_message)
        except LLMServiceError as exc:
            if not self._is_llm_token_limit_error(exc) or visible_result_count <= 0:
                raise
            last_error: LLMServiceError = exc

        for result_count in range(visible_result_count - 1, -1, -1):
            retry_message = build_message_for_result_count(result_count)
            if not retry_message.strip():
                continue
            try:
                return await _call(retry_message)
            except LLMServiceError as exc:
                if not self._is_llm_token_limit_error(exc):
                    raise
                last_error = exc

        raise last_error

    async def _generate_results_page_reply(
        self,
        *,
        payload: ChatResultsPageRequest,
        request: dict[str, Any],
        docs: list[dict[str, object]],
        artifact_results: list[ArtifactResult],
        image_matches: list[ImageMatchResult] | None = None,
        page: int,
        total: int,
    ) -> str:
        language = normalize_language(payload.language)
        docs_for_prompt = (
            self._image_matches_as_visible_prompt_docs(image_matches or [])
            if image_matches
            else docs or self._artifact_results_as_prompt_docs(artifact_results)
        )
        docs_context = self._format_docs_for_prompt(
            docs=docs_for_prompt,
            top_k=max(len(docs_for_prompt), 1),
        )
        if not docs_context:
            return translate("message.results_page_fallback", language)

        # «Ver mais resultados» é um clique de UI: uma frase de template, sem
        # chamada ao LLM (os cartões carregam a informação).
        return translate(
            "message.results_page_template",
            language,
            page=max(int(page), 1),
            count=len(docs_for_prompt),
            total=max(int(total), len(docs_for_prompt)),
        )

    async def _materialize_text_results_page(
        self,
        *,
        state: ChatSessionState,
        payload: ChatResultsPageRequest,
        request: dict[str, Any],
        page: int,
        page_size: int,
    ) -> ChatResultsPageResponse:
        from_offset = (page - 1) * page_size
        request_museum_slug = self._request_museum_slug(payload, request)
        request_museum_id = self._request_museum_id(payload, request)
        search_scope = self._search_scope_from_request(
            request,
            fallback_museum_slug=request_museum_slug,
            fallback_museum_id=request_museum_id,
        )
        fetch_from = from_offset
        fetch_size = page_size
        # Só peças do autor: a primeira página foi escolhida com a resposta
        # (não é a primeira fatia da pesquisa), por isso pede-se desde o início.
        author_shown = [str(value) for value in (request.get("author_only_shown_ids") or []) if str(value)]
        if author_shown:
            fetch_from = 0
            fetch_size = max(len(author_shown) + max(page - 1, 1) * page_size, 1)
        window = self._retrieval_window_from_request(request)
        page_result = await self.opensearch_gateway.search_relevant_context_page(
            museum_slug=request_museum_slug,
            museum_id=request_museum_id,
            query_text=str(request.get("query_text") or ""),
            lexical_query=str(request.get("lexical_query") or "") or None,
            query_embedding=list(request.get("query_embedding") or []),
            from_offset=fetch_from,
            page_size=fetch_size,
            filters=dict(request.get("filters") or {}),
            sort=dict(request.get("sort") or {}),
            retrieval_window_size=max(window, fetch_size) if window is not None else None,
        )
        docs = list(page_result.results)
        author_has_more: bool | None = None
        if author_shown:
            docs, author_has_more = self._author_only_page_docs(
                docs=docs, shown_ids=author_shown, page=page, page_size=page_size, total=page_result.total
            )
        # CHAT_PRESELECT_CARDS_CANDIDATES: fichas que a primeira página já mostrou,
        # escolhidas para lá do seu fim
        already_shown = {str(value) for value in (request.get("preselected_beyond_page_ids") or [])}
        if already_shown:
            docs = [doc for doc in docs if str(doc.get("artifact_id") or "").strip() not in already_shown]
        artifact_results, image_matches, navigation_targets = await self._cards_for_docs(
            museum_slug=request_museum_slug,
            museum_id=request_museum_id,
            docs=docs,
            conversation_id=payload.conversation_id,
        )
        artifact_results = await self._results_page_card_summaries(
            request=request, cards=artifact_results, language=payload.language
        )
        reported_total = self._reported_results_total(request, page_result.total)
        reply = await self._generate_results_page_reply(
            payload=payload,
            request=request,
            docs=docs,
            artifact_results=artifact_results,
            image_matches=image_matches,
            page=page,
            total=reported_total,
        )
        results_request_id = self._cache_last_retrieval_results(
            state=state,
            artifact_results=artifact_results,
            image_matches=image_matches,
            navigation_targets=navigation_targets,
            default_page_size=page_size,
            retrieval_request=request,
        )
        return ChatResultsPageResponse(
            conversation_id=payload.conversation_id,
            reply=reply,
            artifact_results=artifact_results,
            image_matches=image_matches,
            navigation_targets=navigation_targets,
            results_page=page,
            results_page_size=page_size,
            results_total=reported_total,
            results_has_more=(
                author_has_more if author_has_more is not None else (from_offset + page_size) < reported_total
            ),
            results_request_id=results_request_id,
            search_scope=search_scope,
        )

    async def _materialize_media_results_page(
        self,
        *,
        state: ChatSessionState,
        payload: ChatResultsPageRequest,
        request: dict[str, Any],
        page: int,
        page_size: int,
    ) -> ChatResultsPageResponse:
        from_offset = (page - 1) * page_size
        kind = str(request.get("kind") or "")
        request_museum_slug = self._request_museum_slug(payload, request)
        museum_id = self._request_museum_id(payload, request)
        search_scope = self._search_scope_from_request(
            request,
            fallback_museum_slug=request_museum_slug,
            fallback_museum_id=museum_id,
        )
        fetch_from = from_offset
        fetch_size = page_size
        window = self._retrieval_window_from_request(request)
        window = max(window, fetch_size) if window is not None else None
        if kind == "model":
            page_result = await self.opensearch_gateway.search_similar_images_multi_page(
                museum_slug=request_museum_slug,
                museum_id=museum_id,
                image_embeddings=list(request.get("image_embeddings") or []),
                from_offset=fetch_from,
                page_size=fetch_size,
                retrieval_window_size=window,
            )
        else:
            page_result = await self.opensearch_gateway.search_similar_images_page(
                museum_slug=request_museum_slug,
                museum_id=museum_id,
                image_embedding=list(request.get("image_embedding") or []),
                from_offset=fetch_from,
                page_size=fetch_size,
                retrieval_window_size=window,
            )

        image_hits = list(page_result.results)
        artifact_docs = await self._fetch_artifact_docs_for_image_hits(
            museum_slug=request_museum_slug,
            museum_id=museum_id,
            artifact_museum_id=str(request.get("artifact_museum_id") or "").strip() or None,
            image_hits=image_hits,
            top_k=fetch_size,
        )
        image_matches = self._build_image_matches(
            image_hits=image_hits,
            artifact_docs=artifact_docs,
        )
        artifact_results = await self._build_artifact_results(
            museum_slug=request_museum_slug,
            museum_id=museum_id,
            artifact_docs=artifact_docs,
        )
        navigation_targets = self._resolve_navigation_targets(
            museum_slug=request_museum_slug,
            museum_id=museum_id,
            docs=artifact_docs,
        )
        image_matches = self._enrich_image_matches(
            context=f"{kind}_page",
            conversation_id=payload.conversation_id,
            museum_slug=request_museum_slug,
            image_matches=image_matches,
            artifact_results=artifact_results,
            navigation_targets=navigation_targets,
        )
        reported_total = self._reported_results_total(request, page_result.total)
        reply = await self._generate_results_page_reply(
            payload=payload,
            request=request,
            docs=artifact_docs,
            artifact_results=artifact_results,
            image_matches=image_matches,
            page=page,
            total=reported_total,
        )
        results_request_id = self._cache_last_retrieval_results(
            state=state,
            artifact_results=artifact_results,
            image_matches=image_matches,
            navigation_targets=navigation_targets,
            default_page_size=page_size,
            retrieval_request=request,
        )
        return ChatResultsPageResponse(
            conversation_id=payload.conversation_id,
            reply=reply,
            artifact_results=artifact_results,
            image_matches=image_matches,
            navigation_targets=navigation_targets,
            results_page=page,
            results_page_size=page_size,
            results_total=reported_total,
            results_has_more=(from_offset + page_size) < reported_total,
            results_request_id=results_request_id,
            search_scope=search_scope,
        )

    async def get_results_page(self, payload: ChatResultsPageRequest) -> ChatResultsPageResponse:
        state = self.session_store.get(payload.conversation_id)
        if state is None or state.museum_slug != payload.museum_slug:
            return ChatResultsPageResponse(
                conversation_id=payload.conversation_id,
                results_page=max(payload.results_page, 1),
                results_page_size=self._resolve_results_page_size(
                    payload.results_page_size,
                    default_size=self._text_results_default_page_size(),
                ),
                results_total=0,
                results_has_more=False,
                results_request_id=payload.results_request_id,
            )
        self._sync_state_language(state, payload.language)

        requested_results_request_id = str(payload.results_request_id or "").strip()
        paged_results_by_request_id = getattr(state, "paged_results_by_request_id", None)
        if not isinstance(paged_results_by_request_id, dict):
            paged_results_by_request_id = {}
            state.paged_results_by_request_id = paged_results_by_request_id
        snapshot = (
            paged_results_by_request_id.get(requested_results_request_id)
            if requested_results_request_id
            else None
        )
        latest_results_request_id = str(
            (state.last_paged_retrieval_request or {}).get("results_request_id") or ""
        ).strip()
        if (
            requested_results_request_id
            and snapshot is None
            and requested_results_request_id != latest_results_request_id
        ):
            return ChatResultsPageResponse(
                conversation_id=payload.conversation_id,
                results_page=max(payload.results_page, 1),
                results_page_size=self._resolve_results_page_size(
                    payload.results_page_size,
                    default_size=self._text_results_default_page_size(),
                ),
                results_total=0,
                results_has_more=False,
                results_request_id=requested_results_request_id,
            )
        retrieval_request = dict(
            (snapshot or {}).get("retrieval_request")
            or state.last_paged_retrieval_request
            or {}
        )
        retrieval_kind = str(retrieval_request.get("kind") or "")
        default_page_size_floor = (
            self._text_results_default_page_size()
            if retrieval_kind == "text"
            else max(self.settings.CHAT_RETRIEVAL_TOP_K, 1)
        )
        default_page_size = max(
            int((snapshot or {}).get("default_page_size") or state.last_paged_results_default_page_size or 0),
            default_page_size_floor,
        )
        results_page = max(payload.results_page, 1)
        results_page_size = self._resolve_results_page_size(
            payload.results_page_size,
            default_size=default_page_size,
        )
        if retrieval_kind == "text":
            response = await self._materialize_text_results_page(
                state=state,
                payload=payload,
                request=retrieval_request,
                page=results_page,
                page_size=results_page_size,
            )
            self.session_store.save(state)
            return response
        if retrieval_kind in {"image", "model"}:
            response = await self._materialize_media_results_page(
                state=state,
                payload=payload,
                request=retrieval_request,
                page=results_page,
                page_size=results_page_size,
            )
            self.session_store.save(state)
            return response
        artifact_results = [
            ArtifactResult(**item)
            for item in (
                (snapshot or {}).get("artifact_results")
                or state.last_paged_artifact_results
            )
        ]
        image_matches = [
            ImageMatchResult(**item)
            for item in (
                (snapshot or {}).get("image_matches")
                or state.last_paged_image_matches
            )
        ]
        navigation_targets = [
            TourNavigationTarget(**item)
            for item in (
                (snapshot or {}).get("navigation_targets")
                or state.last_paged_navigation_targets
            )
        ]
        (
            paged_artifacts,
            paged_image_matches,
            paged_navigation_targets,
            results_page,
            results_page_size,
            results_total,
            results_has_more,
        ) = self._paginate_retrieval_results(
            artifact_results=artifact_results,
            image_matches=image_matches,
            navigation_targets=navigation_targets,
            page=payload.results_page,
            page_size=payload.results_page_size,
            default_page_size=default_page_size,
        )
        # as pesquisas que paginam pelos resultados guardados (pelo aspeto, por n.º de inventário) também
        paged_artifacts = await self._results_page_card_summaries(
            request=retrieval_request, cards=paged_artifacts, language=payload.language
        )
        reply = await self._generate_results_page_reply(
            payload=payload,
            request=retrieval_request,
            docs=[],
            artifact_results=paged_artifacts,
            image_matches=paged_image_matches,
            page=results_page,
            total=results_total,
        )
        search_scope = self._search_scope_from_request(
            retrieval_request,
            fallback_museum_slug=self._request_museum_slug(payload, retrieval_request),
            fallback_museum_id=self._request_museum_id(payload, retrieval_request),
        )
        return ChatResultsPageResponse(
            conversation_id=payload.conversation_id,
            reply=reply,
            artifact_results=paged_artifacts,
            image_matches=paged_image_matches,
            navigation_targets=paged_navigation_targets,
            results_page=results_page,
            results_page_size=results_page_size,
            results_total=results_total,
            results_has_more=results_has_more,
            results_request_id=(
                str(retrieval_request.get("results_request_id") or requested_results_request_id).strip()
                or None
            ),
            search_scope=search_scope,
        )

    def _log_correlation_ids(
        self,
        *,
        metadata: dict[str, Any] | None,
        museum_slug: str | None,
    ) -> dict[str, str | None]:
        """Resolve the IDs required by the backend_query log event.

        `session_id`, `participant_id` and `task_id` have no first-class field
        on the chat request schemas today; they are read from the optional
        `metadata` payload (`ChatMessageRequest.metadata` and friends) so a
        future frontend/evaluation harness can populate them without a schema
        change. `tour_id` falls back to `museum_slug`, which is the identifier
        actually used to resolve a virtual tour in this codebase (see
        `poi_tours/panorama-overlays-inventory-<museum_slug>.json`).
        """
        meta = metadata or {}

        def _meta_str(key: str) -> str | None:
            value = meta.get(key)
            text = str(value).strip() if value is not None else ""
            return text or None

        resolved_tour_id = _meta_str("tour_id") or (str(museum_slug).strip() or None if museum_slug else None)
        return {
            "session_id": _meta_str("session_id"),
            "participant_id": _meta_str("participant_id"),
            "task_id": _meta_str("task_id"),
            "tour_id": resolved_tour_id,
        }

    def _selected_artifact_from_metadata(
        self,
        metadata: dict[str, Any] | None,
    ) -> dict[str, str | None] | None:
        if not isinstance(metadata, dict):
            return None

        selected = metadata.get("selected_artifact")
        selected_payload = selected if isinstance(selected, dict) else {}

        def _meta_str(*keys: str) -> str | None:
            for key in keys:
                value = selected_payload.get(key)
                if value is None:
                    value = metadata.get(key)
                text = str(value).strip() if value is not None else ""
                if text:
                    return text
            return None

        artifact_id = _meta_str("artifact_id", "selected_artifact_id")
        if not artifact_id:
            return None

        return {
            "artifact_id": artifact_id,
            "inventory_number": _meta_str("inventory_number", "selected_inventory_number"),
            "title": _meta_str("title", "selected_artifact_title"),
            "source_query_id": _meta_str("source_query_id", "selected_artifact_query_id"),
            "source": _meta_str("source", "selected_artifact_source"),
            "museum_id": _meta_str("museum_id", "selected_museum_id"),
            "museum_slug": _meta_str("museum_slug", "selected_museum_slug"),
            "museum_name": _meta_str("museum_name", "selected_museum_name"),
        }

    def _selected_artifact_context_mode(self, message: str) -> str:
        folded = f" {self._fold_query_text(message)} "
        anchored_patterns = (
            r"\b(outro|outros|outra|outras)\b",
            r"\bparecid[oa]s?\b",
            r"\bsemelhantes?\b",
            r"\bsimilares?\b",
            r"\brelacionad[oa]s?\b",
            r"\bmais como (este|esta|isto|isso)\b",
            r"\bmore like (this|it)\b",
            r"\bother\b",
            r"\bsimilar\b",
            r"\blike this\b",
            r"\brelated\b",
        )
        if any(re.search(pattern, folded) for pattern in anchored_patterns):
            return "anchored_similarity"
        return "selected_artifact"

    def _is_targeted_artifact_search_request(self, message: str) -> bool:
        folded = f" {self._fold_query_text(message)} "
        targeted_patterns = (
            r"\b(encontra|encontrar|procura|procurar|pesquisa|pesquisar)\b",
            r"\b(existe|existem|ha|haver|tem|tens)\b",
            r"\b(find|search|look for|are there|is there|exists?)\b",
        )
        return any(re.search(pattern, folded) for pattern in targeted_patterns)

    def _resolve_requested_search_museum(self, query: str) -> SearchMuseum | None:
        folded_query = f" {self._fold_query_text(query)} "
        if not folded_query.strip():
            return None

        candidates: list[tuple[int, SearchMuseum]] = []
        for museum in _load_search_museums():
            alias_matches = False
            for alias in museum.aliases:
                folded_alias = self._fold_query_text(alias)
                if not folded_alias:
                    continue
                phrase = r"\s+".join(re.escape(token) for token in folded_alias.split())
                if re.search(rf"\b{phrase}\b", folded_query):
                    alias_matches = True
                    candidates.append((len(folded_alias), museum))
                    break
            if alias_matches:
                continue

        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    def _strip_search_museum_expression_from_query(
        self,
        text: str,
        target_museum: SearchMuseum | None,
    ) -> str:
        raw_text = (text or "").strip()
        if not raw_text or target_museum is None:
            return raw_text

        folded_text, source_indices = self._fold_query_text_with_index(raw_text)
        if not folded_text or not source_indices:
            return raw_text

        remove_mask = [False] * len(raw_text)
        patterns: list[str] = []
        aliases = sorted(
            {self._fold_query_text(alias) for alias in target_museum.aliases},
            key=len,
            reverse=True,
        )
        for folded_alias in aliases:
            tokens = folded_alias.split()
            if not tokens:
                continue
            phrase = r"\s+".join(re.escape(token) for token in tokens)
            patterns.append(
                rf"\b(?:(?:no|na|nos|nas|em|do|da|dos|das|de|in|at|the)\s+)?"
                rf"(?:(?:museu|museu\s+nacional|mosteiro)\s+)?{phrase}\b"
            )

        for pattern in patterns:
            for match in re.finditer(pattern, folded_text):
                start, end = match.span()
                if start >= len(source_indices) or end <= 0:
                    continue
                source_start = source_indices[max(start, 0)]
                source_end = source_indices[min(end - 1, len(source_indices) - 1)] + 1
                for index in range(max(source_start, 0), min(source_end, len(remove_mask))):
                    remove_mask[index] = True

        cleaned = "".join(
            char for index, char in enumerate(raw_text) if not remove_mask[index]
        )
        cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned)
        return cleaned.strip(" ,.;:!?") or raw_text

    def _build_search_scope(
        self,
        *,
        current_museum_slug: str,
        current_museum_id: str | None,
        current_museum_name: str | None,
        search_museum_slug: str,
        search_museum_id: str | None,
        search_museum_name: str | None,
    ) -> ChatSearchScope:
        current_key = (current_museum_id or current_museum_slug or "").strip()
        search_key = (search_museum_id or search_museum_slug or "").strip()
        return ChatSearchScope(
            museum_id=search_museum_id,
            museum_slug=search_museum_slug,
            museum_name=search_museum_name or current_museum_name,
            is_cross_museum=bool(current_key and search_key and current_key != search_key),
        )

    def _search_scope_from_request(
        self,
        request: dict[str, Any],
        *,
        fallback_museum_slug: str,
        fallback_museum_id: str | None,
    ) -> ChatSearchScope | None:
        raw_scope = request.get("search_scope")
        if isinstance(raw_scope, ChatSearchScope):
            return raw_scope
        if isinstance(raw_scope, dict):
            museum_slug = str(raw_scope.get("museum_slug") or "").strip()
            if museum_slug:
                return ChatSearchScope(
                    museum_id=str(raw_scope.get("museum_id") or "").strip() or None,
                    museum_slug=museum_slug,
                    museum_name=str(raw_scope.get("museum_name") or "").strip() or None,
                    is_cross_museum=bool(raw_scope.get("is_cross_museum")),
                )
        if not fallback_museum_slug:
            return None
        return ChatSearchScope(
            museum_id=fallback_museum_id,
            museum_slug=fallback_museum_slug,
            museum_name=None,
            is_cross_museum=False,
        )

    def _request_museum_slug(self, payload: Any, request: dict[str, Any]) -> str:
        return str(request.get("museum_slug") or getattr(payload, "museum_slug", "") or "").strip()

    def _request_museum_id(self, payload: Any, request: dict[str, Any]) -> str | None:
        return str(request.get("museum_id") or getattr(payload, "museum_id", "") or "").strip() or None

    def _selected_artifact_reference_terms(
        self,
        doc: dict[str, object],
        selected_artifact: dict[str, str | None],
    ) -> list[str]:
        terms: list[str] = []
        seen: set[str] = set()

        def _append(value: object) -> None:
            if isinstance(value, list):
                for item in value:
                    _append(item)
                return
            text = str(value or "").strip()
            if not text:
                return
            folded = self._fold_query_text(text)
            if not folded or folded in seen:
                return
            seen.add(folded)
            terms.append(text)

        for key in (
            "title",
            "category",
            "super_category",
            "support_or_material",
            "technique",
            "date_or_period",
            "creator",
            "creators",
        ):
            _append(doc.get(key))
        _append(selected_artifact.get("title"))
        return terms[:12]

    def _build_anchored_similarity_query(
        self,
        *,
        query: str,
        reference_doc: dict[str, object],
        selected_artifact: dict[str, str | None],
    ) -> str:
        reference_terms = self._selected_artifact_reference_terms(
            reference_doc,
            selected_artifact,
        )
        parts = [str(query or "").strip(), *reference_terms]
        return " ".join(part for part in parts if part).strip() or "objetos semelhantes"

    async def _retrieve_selected_artifact_context(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        selected_artifact: dict[str, str | None],
        query: str,
    ) -> tuple[str, int, list[dict[str, object]], dict[str, Any]]:
        artifact_id = str(selected_artifact.get("artifact_id") or "").strip()
        retrieval_request: dict[str, Any] = {
            "kind": "selected_artifact",
            "museum_id": museum_id,
            "museum_slug": museum_slug,
            "original_query": query,
            "search_query": query,
            "query_text": query,
            "lexical_query": query,
            "selected_artifact": dict(selected_artifact),
            "selected_context_mode": "selected_artifact",
            "filters": {"artifact_id": artifact_id} if artifact_id else {},
            "sort": {},
            "results_total": 0,
        }
        if not artifact_id:
            return "", 0, [], retrieval_request

        try:
            docs = await self.opensearch_gateway.fetch_artifacts_by_ids(
                museum_slug=museum_slug,
                museum_id=museum_id,
                artifact_ids=[artifact_id],
                top_k=1,
            )
        except Exception:
            docs = []

        retrieval_request["results_total"] = len(docs)
        if not docs:
            context = "\n".join(
                [
                    "selected_result_mode: true",
                    "selected_artifact_found: false",
                    f"selected_artifact_id: {artifact_id}",
                    "Instruction: The user selected one result card, but the artifact was not found in retrieval. Do not answer from unrelated collection results.",
                ]
            )
            return context, 0, [], retrieval_request

        docs_context = self._format_docs_for_prompt(docs=docs, top_k=1)
        context = "\n".join(
            [
                "selected_result_mode: true",
                "selected_artifact_found: true",
                "Instruction: The user selected exactly one result card in the UI. Answer ONLY about selected_artifact. If the requested fact is not present in selected_artifact, say that the available record does not contain that information. Do not use other search results as factual context.",
                "selected_artifact:",
                docs_context,
            ]
        ).strip()
        return context, len(docs), docs, retrieval_request

    async def _retrieve_anchored_similarity_context(
        self,
        *,
        selected_artifact: dict[str, str | None],
        query: str,
        filters: dict[str, object],
        sort: dict[str, object],
        result_window_size: int | None,
        reference_museum_slug: str | None = None,
        reference_museum_id: str | None = None,
        search_museum_slug: str | None = None,
        search_museum_id: str | None = None,
        museum_slug: str | None = None,
        museum_id: str | None = None,
    ) -> tuple[str, int, list[dict[str, object]], dict[str, Any]]:
        reference_museum_slug = (reference_museum_slug or museum_slug or "").strip()
        reference_museum_id = (reference_museum_id or museum_id or "").strip() or None
        search_museum_slug = (search_museum_slug or museum_slug or reference_museum_slug).strip()
        search_museum_id = (search_museum_id or museum_id or reference_museum_id or "").strip() or None
        artifact_id = str(selected_artifact.get("artifact_id") or "").strip()
        retrieval_request: dict[str, Any] = {
            "kind": "anchored_similarity",
            "museum_id": search_museum_id,
            "museum_slug": search_museum_slug,
            "reference_museum_id": reference_museum_id,
            "reference_museum_slug": reference_museum_slug,
            "original_query": query,
            "search_query": query,
            "query_text": query,
            "lexical_query": query,
            "selected_artifact": dict(selected_artifact),
            "selected_context_mode": "anchored_similarity",
            "filters": dict(filters),
            "sort": dict(sort),
            "results_total": 0,
        }
        if not artifact_id:
            return "", 0, [], retrieval_request

        try:
            reference_docs = await self.opensearch_gateway.fetch_artifacts_by_ids(
                museum_slug=reference_museum_slug,
                museum_id=reference_museum_id,
                artifact_ids=[artifact_id],
                top_k=1,
            )
        except Exception:
            reference_docs = []

        if not reference_docs:
            context = "\n".join(
                [
                    "selected_result_mode: true",
                    "selected_context_mode: anchored_similarity",
                    "reference_artifact_found: false",
                    f"selected_artifact_id: {artifact_id}",
                    "Instruction: The user selected one result card as a reference for finding similar objects, but the reference artifact was not found. Do not answer from unrelated collection results.",
                ]
            )
            return context, 0, [], retrieval_request

        reference_doc = reference_docs[0]
        anchored_query = self._build_anchored_similarity_query(
            query=query,
            reference_doc=reference_doc,
            selected_artifact=selected_artifact,
        )
        retrieval_window = (
            max(int(result_window_size), 1) + 1
            if result_window_size is not None
            else None
        )
        (
            _candidate_context,
            _candidate_total,
            candidate_docs,
            candidate_request,
        ) = await self._retrieve_context(
            museum_slug=search_museum_slug,
            museum_id=search_museum_id,
            query=anchored_query,
            filters=filters,
            sort=sort,
            result_window_size=retrieval_window,
        )

        filtered_docs = [
            doc
            for doc in candidate_docs
            if str(doc.get("artifact_id") or "").strip() != artifact_id
        ]
        if result_window_size is not None:
            filtered_docs = filtered_docs[: max(int(result_window_size), 1)]
        retrieval_request = {
            **candidate_request,
            "kind": "anchored_similarity",
            "original_query": query,
            "anchor_query": anchored_query,
            "selected_artifact": dict(selected_artifact),
            "selected_context_mode": "anchored_similarity",
            "reference_artifact_found": True,
            "reference_artifact_id": artifact_id,
            "results_total": len(filtered_docs),
        }

        reference_context = self._format_docs_for_prompt(
            docs=reference_docs,
            top_k=1,
        )
        candidate_context = self._format_docs_for_prompt(
            docs=filtered_docs,
            top_k=max(len(filtered_docs), 1),
        )
        context_parts = [
            "selected_result_mode: true",
            "selected_context_mode: anchored_similarity",
            "Instruction: The user selected reference_artifact in the UI and is asking for other/similar objects. Use reference_artifact only as the comparison anchor. Answer about similar_candidate_results only, and do not include the reference artifact as a candidate.",
            "reference_artifact:",
            reference_context,
            "similar_candidate_results:",
            candidate_context or "No similar candidate results were found.",
        ]
        return "\n".join(context_parts).strip(), len(filtered_docs), filtered_docs, retrieval_request

    def _log_retrieved_artifact_entries(
        self,
        docs: list[dict[str, Any]],
        *,
        source: str,
    ) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for doc in docs:
            artifact_id = str(doc.get("artifact_id") or "").strip()
            if not artifact_id:
                continue
            entry = {
                "artifact_id": artifact_id,
                "inventory_number": doc.get("inventory_number") or None,
                "title": doc.get("title") or None,
                "score": doc.get("score"),
                "source": source,
            }
            entries.append(entry)
        return entries

    def _log_shown_artifact_entries(
        self,
        artifact_results: list[ArtifactResult],
    ) -> list[dict[str, Any]]:
        return [
            {
                "artifact_id": artifact.artifact_id,
                "inventory_number": artifact.inventory_number,
                "title": artifact.title,
            }
            for artifact in artifact_results
        ]

    def _log_navigation_target_entries(
        self,
        *,
        navigation_targets: list[TourNavigationTarget],
        artifact_results: list[ArtifactResult],
    ) -> list[dict[str, Any]]:
        artifact_id_by_inventory = {
            str(artifact.inventory_number or "").strip().casefold(): artifact.artifact_id
            for artifact in artifact_results
            if str(artifact.inventory_number or "").strip()
        }
        entries: list[dict[str, Any]] = []
        for target in navigation_targets:
            inventory_key = str(target.inventory_id or "").strip().casefold()
            entries.append(
                {
                    "artifact_id": artifact_id_by_inventory.get(inventory_key),
                    "inventory_number": target.inventory_id,
                    "has_navigation_target": True,
                    "panorama_id": target.panorama_key,
                    "overlay_id": target.overlay_id,
                    "source": target.source,
                }
            )
        return entries

    async def _emit_query_log(
        self,
        *,
        payload: Any,
        conversation_id: str,
        query_id: str,
        language: str | None,
        raw_query: str | None,
        resolved_query: str | None,
        lexical_query: str | None,
        embedding_query: str | None,
        route: str | None,
        retrieval_mode: str,
        filters_applied: dict[str, Any] | None,
        boosts_applied: dict[str, Any] | None,
        retrieved_artifacts: list[dict[str, Any]],
        shown_artifacts: list[dict[str, Any]],
        navigation_targets: list[dict[str, Any]],
        latency_retrieval_ms: float | None,
        latency_llm_ms: float | None,
        latency_total_ms: float | None,
        status: str,
        error: str | None,
        opensearch_query: dict[str, Any] | None = None,
        system_config: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        metadata = getattr(payload, "metadata", None)
        museum_slug = getattr(payload, "museum_slug", None)
        correlation = self._log_correlation_ids(metadata=metadata, museum_slug=museum_slug)
        event: dict[str, Any] = {
            "event_type": "backend_query",
            "timestamp": utc_timestamp(),
            "session_id": correlation["session_id"],
            "conversation_id": conversation_id,
            "query_id": query_id,
            "participant_id": correlation["participant_id"],
            "task_id": correlation["task_id"],
            "tour_id": correlation["tour_id"],
            "museum_slug": museum_slug,
            "language": language,
            "raw_query": raw_query,
            "resolved_query": resolved_query,
            "lexical_query": lexical_query,
            "embedding_query": embedding_query,
            "route": route,
            "retrieval_mode": retrieval_mode,
            "filters_applied": filters_applied or {},
            "boosts_applied": boosts_applied or {},
            "retrieved_artifacts": retrieved_artifacts,
            "shown_artifacts": shown_artifacts,
            "navigation_targets": navigation_targets,
            "latency_retrieval_ms": latency_retrieval_ms,
            "latency_llm_ms": latency_llm_ms,
            "latency_total_ms": latency_total_ms,
            "status": status,
            "error": error,
            "opensearch_query": opensearch_query,
        }
        if system_config:
            # Reprodutibilidade por linha (exigido pelo estudo de utilizador):
            # modelos+revisões, configuração de fusão/rerank e índices usados.
            event["system_config"] = system_config
        if extra:
            # Quick wins: campos adicionais (fast_path, llm_finish_reason,
            # llm_usage, grounding). Só aparecem quando há algo a registar,
            # pelo que os eventos históricos mantêm exatamente o mesmo esquema.
            for key, value in extra.items():
                if value is not None and key not in event:
                    event[key] = value
        await self.query_logger.log_event(event)

    def _image_system_config(self, *, modality: str,
                             image_bytes: bytes | None = None,
                             outcome: Any = None) -> dict[str, Any]:
        """Configuração efetiva da rota de imagem para o registo estruturado.

        Nunca inclui a imagem nem caminhos locais — apenas um hash não
        identificativo dos bytes carregados."""
        import hashlib

        config: dict[str, Any] = {
            "modality": modality,
            "visual_embedding_model": self.settings.multimodal_embedding_model_resolved,
            "visual_embedding_revision": getattr(
                self.settings, "QWEN_MULTIMODAL_EMBEDDING_MODEL_REVISION", "") or None,
            "index_image": self.settings.OPENSEARCH_INDEX_IMAGE,
            "index_artifact": self.settings.OPENSEARCH_INDEX_ARTIFACT,
            "vl_rerank_stage": self._resolve_vl_rerank_stage(),
            "vl_reranker_model": self.settings.vl_reranker_model_resolved,
            "vl_reranker_revision": self.settings.vl_reranker_model_revision_resolved,
        }
        if image_bytes:
            config["source_image_sha256"] = hashlib.sha256(image_bytes).hexdigest()
        if modality == "image_text":
            config.update({
                "joint_branch_enabled": True,
                "joint_top_k": int(getattr(
                    self.settings, "MULTIMODAL_JOINT_IMAGE_TEXT_TOP_K", 0)),
                "fusion": {
                    "rrf_k": int(self.settings.MULTIMODAL_RRF_K),
                    "w_i2i": float(self.settings.MULTIMODAL_I2I_WEIGHT),
                    "w_joint": float(getattr(
                        self.settings, "MULTIMODAL_JOINT_IMAGE_TEXT_WEIGHT", 0.0)),
                    "w_t2i": float(self.settings.MULTIMODAL_IMAGE_WEIGHT),
                    "w_artifact": float(
                        self.settings.MULTIMODAL_IMAGE_TEXT_ARTIFACT_WEIGHT),
                },
                "global_rerank_top_n": int(getattr(
                    self.settings, "MULTIMODAL_GLOBAL_VL_RERANK_TOP_N", 0)),
            })
            diagnostics = getattr(outcome, "diagnostics", None) or {}
            fusion_diag = diagnostics.get("fusion") or {}
            config["branch_sizes"] = fusion_diag.get("branch_sizes")
            config["structured_filters"] = diagnostics.get("constraints")
            grr = diagnostics.get("global_vl_rerank") or {}
            if grr:
                config["global_rerank"] = {
                    "candidates": grr.get("candidates"),
                    "positions_changed": grr.get("positions_changed"),
                    "fallback": grr.get("fallback"),
                }
        return config

    def _matched_retrieval_boosts_for_log(
        self,
        *,
        query_text: str | None,
        lexical_query: str | None,
    ) -> list[dict[str, Any]]:
        if self.settings.CHAT_RETRIEVAL_EMBEDDING_ONLY:
            return []
        boost_resolver = getattr(self.opensearch_gateway, "matched_retrieval_boosts", None)
        if not callable(boost_resolver):
            return []
        try:
            boosts = boost_resolver(
                query_text=str(query_text or ""),
                lexical_query=lexical_query,
            )
        except Exception:
            return []
        return boosts if isinstance(boosts, list) else []

    def _matched_lay_vocabulary_for_log(
        self,
        *,
        museum_slug: str | None,
        museum_id: str | None,
        query_text: str | None,
        lexical_query: str | None,
    ) -> list[dict[str, Any]]:
        """Regras de vocabulário leigo aplicadas (mesma decisão do query body)."""
        if self.settings.CHAT_RETRIEVAL_EMBEDDING_ONLY:
            return []
        resolver = getattr(self.opensearch_gateway, "matched_lay_vocabulary", None)
        if not callable(resolver):
            return []
        try:
            matches = resolver(
                museum_slug=museum_slug,
                museum_id=museum_id,
                query_text=str(query_text or ""),
                lexical_query=(lexical_query or query_text or "").strip(),
            )
        except Exception:
            return []
        return matches if isinstance(matches, list) else []

    def _text_boosts_applied_for_log(
        self,
        *,
        router_decision: dict[str, object],
        retrieval_request: dict[str, Any],
    ) -> dict[str, Any]:
        if router_decision.get("mode") != "rag":
            return {}
        if retrieval_request.get("kind") == "selected_artifact":
            return {}

        boosts: dict[str, Any] = {"in_tour_boost": self.settings.CHAT_IN_TOUR_BOOST}
        retrieval_boosts = retrieval_request.get("retrieval_boosts")
        if isinstance(retrieval_boosts, list) and retrieval_boosts:
            boosts["retrieval_boosts"] = retrieval_boosts
        return boosts

    def _rag_debug_json(self, event: str, payload: dict[str, Any]) -> None:
        if not self.settings.BACKEND_RAG_DEBUG_ENABLED:
            return
        log_json_event(
            logger,
            logging.INFO,
            event,
            payload,
            max_chars=max(int(self.settings.BACKEND_RAG_DEBUG_MAX_CHARS), 1000),
        )

    def _rag_debug_docs(self, docs: list[dict[str, object]], *, limit: int = 8) -> list[dict[str, object]]:
        entries: list[dict[str, object]] = []
        for index, doc in enumerate(docs[: max(limit, 0)], start=1):
            entries.append(
                {
                    "rank": index,
                    "artifact_id": doc.get("artifact_id"),
                    "inventory_number": doc.get("inventory_number") or doc.get("inventory"),
                    "title": doc.get("title"),
                    "score": doc.get("score"),
                    "rerank_score": doc.get("rerank_score"),
                    "museum_id": doc.get("museum_id"),
                    "category": doc.get("category"),
                    "in_tour": doc.get("in_tour"),
                    "snippet": doc.get("snippet"),
                }
            )
        return entries

    async def handle_message(
        self,
        payload: ChatMessageRequest,
        *,
        status_cb: StatusCallback | None = None,
    ) -> ChatMessageResponse:
        """Responde à mensagem e junta a ficha do autor de quem ela fala. A ficha é
        um extra: se falhar ou demorar, a resposta sai como estava."""
        try:
            # autor da peça em foco: «Que mais obras existem deste autor?» passa a dizer o nome
            payload = await asyncio.wait_for(self._focused_author_request(payload), timeout=5.0)
        except Exception as exc:  # noqa: BLE001 — sem resposta, o pedido segue como veio
            log_event(logger, logging.WARNING, "chat.focused_author.error", error=exc)
        response = await self._handle_message_routed(payload, status_cb=status_cb)
        if self._author_was_decided_before_answer(response.query_id):
            # a ficha e os cartões do autor já vêm na resposta (decididos antes de ela ser escrita)
            return response
        details: dict[str, Any] = {}
        try:
            author = await asyncio.wait_for(
                self._author_card_for_response(payload, response, details=details), timeout=6.0
            )
        except Exception as exc:  # noqa: BLE001
            log_event(logger, logging.WARNING, "chat.author_card.error", error=exc)
            return response
        if author is None:
            return response
        response = response.model_copy(update={"author": author})
        try:
            return await asyncio.wait_for(
                self._author_only_results(
                    payload, response, words=str(details.get("words") or ""), message=details.get("message")
                ),
                timeout=8.0,
            )
        except Exception as exc:  # noqa: BLE001
            log_event(logger, logging.WARNING, "chat.author_only.error", error=exc)
            return response

    # ----- Autor da peça em foco ----- #

    @staticmethod
    def _author_name_for_request(name: str) -> str:
        """O nome do catálogo como se diz num pedido: sem o que vem entre parênteses
        e com «Apelido, Nome» por ordem («Machado de Castro, Joaquim» → «Joaquim
        Machado de Castro»)."""
        cleaned = re.sub(r"\s+", " ", re.sub(r"[(\[][^)\]]*[)\]]?", " ", str(name or ""))).strip(" ,;")
        if cleaned.count(",") == 1:
            last, first = (part.strip() for part in cleaned.split(","))
            if last and first:
                return f"{first} {last}"
        return cleaned

    async def _focused_author_request(self, payload: ChatMessageRequest) -> ChatMessageRequest:
        """«Que mais obras existem deste autor?» com uma peça em foco no minichat:
        o pedido passa a ser «obras de <autor dessa peça>».

        A peça em foco vem em `metadata.context_artifact`; o autor lê-se da ficha
        dela. Quem diz se a mensagem pede as outras obras desse autor é o modelo
        de pré-processamento (build_focused_author_prompt): só com a resposta A
        o pedido muda. Daí em diante é uma pesquisa pelo autor como outra
        qualquer, com a ficha do autor. Uma peça selecionada (pergunta sobre ela
        ou «Ver na tour») não passa por aqui."""
        metadata = payload.metadata if isinstance(payload.metadata, dict) else {}
        message = (payload.message or "").strip()
        contexts = self._artifact_refs(metadata.get("context_artifact"), limit=1)
        if not message or not contexts or metadata.get("selected_artifact") or self._metadata_intent(metadata):
            return payload
        if payload.response_format is not None and payload.response_format.type != "text":
            return payload
        piece = contexts[0]
        docs = await self.opensearch_gateway.fetch_artifacts_by_ids(
            museum_slug=payload.museum_slug, museum_id=self._resolve_museum_id(payload),
            artifact_ids=[str(piece["artifact_id"])], top_k=1,
        )
        doc = docs[0] if docs else {}
        creators = doc.get("creators") or doc.get("creator") or []
        if isinstance(creators, str):
            creators = [creators]
        names = [self._author_name_for_request(name) for name in creators if str(name or "").strip()]
        names = [name for name in names if name and not is_unknown_author(name)]
        if not names:
            return payload
        author = names[0]
        # Uma mensagem que diz o nome de outro autor («Há obras de Gregório Lopes?»)
        # é uma pesquisa por esse autor: o modelo, sozinho, lia-a em 2 de 3 peças
        # como «deste autor». Procura-se o nome na lista de autores do museu.
        directory = await self._author_directory(museum_slug=payload.museum_slug, museum_id=self._resolve_museum_id(payload))
        named = other_author_words(message, directory, except_name=author)
        if named:
            log_event(
                logger, logging.INFO, "chat.focused_author.decision",
                conversation_id=payload.conversation_id, artifact_id=piece["artifact_id"], author=author,
                answer="-", named=" ".join(named), message=message[:120],
            )
            return payload
        title = str(doc.get("title") or piece.get("title") or "").strip()
        # O pedido anterior do visitante: «e japonesas?» depois de «Encontra peças chinesas»
        # continua essa pesquisa, e o modelo só o sabe se o vir.
        state = self.session_store.get(payload.conversation_id) if payload.conversation_id else None
        previous = next(
            (
                re.sub(r"\s+", " ", str(getattr(turn, "text", "") or "")).strip()[:200]
                for turn in reversed(list(getattr(state, "history", None) or []))
                if str(getattr(turn, "role", "")) == "user" and str(getattr(turn, "text", "") or "").strip()
            ),
            None,
        )
        llm_response = await self.preprocess_llm_service.generate(
            step="autor_da_peca_em_foco",
            message=build_focused_author_prompt(message=message, title=title, author=author, previous=previous),
            response_format=ResponseFormatObject(type="json_object"),
            system_prompt=None,
            model_override=None,
            max_tokens=120,  # com a linha «o que pede» antes da letra
        )
        data = llm_response.parsed_json
        answer = str(data.get("resposta") or "").strip().upper()[:1] if isinstance(data, dict) else ""
        log_event(
            logger, logging.INFO, "chat.focused_author.decision",
            conversation_id=payload.conversation_id, artifact_id=piece["artifact_id"], author=author, answer=answer,
            message=message[:120], previous=(previous or "")[:120],
        )
        if answer != "A":
            return payload
        english = normalize_language(payload.language) == "en"
        request = f"works by {author}" if english else f"obras de {author}"
        # a peça em foco sai do pedido: já não é uma pergunta sobre ela
        new_metadata = {key: value for key, value in metadata.items() if key not in {"context_artifact", "visible_artifacts"}}
        new_metadata["focused_author_request"] = {"artifact_id": piece["artifact_id"], "author": author, "message": message}
        return payload.model_copy(update={"message": request, "metadata": new_metadata})

    # ----- Ficha do autor ----- #

    async def _author_directory(self, *, museum_slug: str, museum_id: str | None) -> AuthorDirectory:
        """Os autores do museu, pelas fichas das peças. Guardado uma hora."""
        cache = getattr(self, "_author_directory_cache", None)
        if cache is None:
            cache = self._author_directory_cache = {}
        key = (museum_slug, museum_id)
        entry = cache.get(key)
        if entry is None or time.monotonic() - entry[0] > 3600:
            rows = await self.opensearch_gateway.aggregate_creators(museum_slug=museum_slug, museum_id=museum_id)
            entry = cache[key] = (time.monotonic(), build_author_directory(rows))
        return entry[1]

    def _resolved_request_of(self, response: ChatMessageResponse) -> str:
        """O pedido que a pesquisa desta resposta fez, com as referências já
        resolvidas («deste autor» → o nome); vazio quando não houve pesquisa."""
        request_id = str(response.results_request_id or "").strip()
        state = self.session_store.get(response.conversation_id) if request_id else None
        snapshots = getattr(state, "paged_results_by_request_id", None) if state is not None else None
        request = ((snapshots or {}).get(request_id) or {}).get("retrieval_request") if isinstance(snapshots, dict) else None
        return str(request.get("resolved_query") or "").strip() if isinstance(request, dict) else ""

    async def _author_card_for_response(
        self, payload: ChatMessageRequest, response: ChatMessageResponse, *, details: dict[str, Any] | None = None,
        group: AuthorGroup | None = None, group_message: str | None = None,
    ) -> ChatAuthorCard | None:
        """A ficha do autor de quem a mensagem fala, ou None.

        O autor sai dos dados: entre os autores dos cartões da resposta, o que
        tem no nome mais palavras da mensagem. Sem cartões ou sem palavras em
        comum não há ficha nem pergunta ao modelo. Depois o modelo de
        pré-processamento diz o que essas palavras são na mensagem («Porto»
        em «paisagens do Porto» é um lugar; em «quadros de Silva Porto» é um
        artista): só com a resposta A a ficha é junta. Os dados são os do
        índice de autores; artifact_count, o das fichas das peças;
        in_tour_count, o dos alvos de navegação (_author_in_tour_count).

        `group`: o autor já está decidido (veio no campo `author` da função e a pesquisa filtrou por ele);
        não se procura nem se pergunta, só se junta a ficha. `group_message` é a mensagem que a função leu."""
        if response.status != "ok" or not response.artifact_results:
            return None
        if response.response_format is not None and response.response_format.type != "text":
            return None
        message = (payload.message or "").strip()
        if not message:
            return None
        scope = response.search_scope
        museum_slug = (scope.museum_slug if scope is not None else None) or payload.museum_slug
        museum_id = (scope.museum_id if scope is not None else None) or self._resolve_museum_id(payload)
        if group is not None:
            if not {author_id for card in response.artifact_results for author_id in (card.creator_ids or [])}.intersection(group.ids):
                return None  # nenhum cartão é dele: sem ficha, como sempre
            message = (group_message or message).strip()
            if details is not None:
                details["words"] = words_in_message(message, group) or group.name
                details["message"] = message
            log_event(
                logger, logging.INFO, "chat.author_card.decision",
                conversation_id=response.conversation_id, query_id=response.query_id,
                author=group.name, words=details["words"] if details is not None else None, answer="função",
            )
            return await self._author_card_of(group, museum_slug=museum_slug, museum_id=museum_id, response=response)
        directory = await self._author_directory(museum_slug=museum_slug, museum_id=museum_id)
        shown_ids = {author_id for card in response.artifact_results for author_id in (card.creator_ids or [])}
        shown = [group for group in directory.groups if shown_ids.intersection(group.ids)]
        candidates = author_candidates(message, directory, among=shown, limit=1)
        if not candidates:
            # «Que mais obras existem deste autor?»: o nome não está na mensagem,
            # está no pedido que a leitura do seguimento resolveu («obras do
            # Machado de Castro»). Só quando a mensagem não diz nome nenhum.
            resolved = self._resolved_request_of(response)
            if resolved and fold(resolved) != fold(message):
                candidates = author_candidates(resolved, directory, among=shown, limit=1)
                if candidates:
                    message = resolved
        if not candidates:
            return None
        group = candidates[0]
        words = words_in_message(message, group)
        if not words:
            return None
        answer = await self._what_the_words_name(message=message, words=words)
        if answer is None:
            return None
        log_event(
            logger, logging.INFO, "chat.author_card.decision",
            conversation_id=response.conversation_id, query_id=response.query_id,
            author=group.name, words=words, answer=answer,
        )
        if answer != "A":
            return None
        if details is not None:
            details["words"] = words  # as palavras do visitante, para «só peças do autor»
            details["message"] = message  # a mensagem, ou o pedido resolvido de um seguimento
        return await self._author_card_of(group, museum_slug=museum_slug, museum_id=museum_id, response=response)

    async def _what_the_words_name(self, *, message: str, words: str) -> str | None:
        """O que «words» é na mensagem: a letra que o modelo de pré-processamento responde
        (build_author_name_prompt; «A» é um artista), ou None se a pergunta falhou."""
        try:
            llm_response = await self.preprocess_llm_service.generate(
                step="ficha_do_autor",
                message=build_author_name_prompt(message=message, words=words),
                response_format=ResponseFormatObject(type="json_object"),
                system_prompt=None,
                model_override=None,
                max_tokens=120,  # com a linha «o que pede» antes da letra
            )
            data = llm_response.parsed_json
        except Exception as exc:  # noqa: BLE001
            log_event(logger, logging.WARNING, "chat.author_card.llm_error", error=exc)
            return None
        return str(data.get("resposta") or "").strip().upper()[:1] if isinstance(data, dict) else ""

    async def _author_card_of(
        self, group: AuthorGroup, *, museum_slug: str, museum_id: str | None, response: ChatMessageResponse
    ) -> ChatAuthorCard:
        """A ficha de um autor do museu, com os dados do índice de autores."""
        try:
            docs = await self.opensearch_gateway.fetch_authors_by_ids(author_ids=list(group.ids))
        except Exception as exc:  # noqa: BLE001
            log_event(logger, logging.WARNING, "chat.author_card.fetch_error", error=exc)
            docs = []
        fields = merged_author_fields(docs)
        in_tour_count = await self._author_in_tour_count(
            museum_slug=museum_slug, museum_id=museum_id, group=group, response=response
        )
        portrait = self._author_portrait(group) or {}
        return ChatAuthorCard(
            entity_ids=list(group.ids),
            name=group.name,
            activity=fields["activity"],
            birth_date=fields["birth_date"],
            death_date=fields["death_date"],
            birth_year=life_year(fields["birth_date"]),
            death_year=life_year(fields["death_date"]),
            birth_place=fields["birth_place"],
            death_place=fields["death_place"],
            biography=fields["biography"],
            url=fields["url"],
            image_url=portrait.get("image_url"),
            image_credit=portrait.get("image_credit"),
            image_license=portrait.get("image_license"),
            image_source_url=portrait.get("image_source_url"),
            artifact_count=group.count,
            in_tour_count=in_tour_count,
        )

    # ----- Só peças do autor ----- #

    @staticmethod
    def _card_artifact_ids(item: Any) -> set[str]:
        """O id de um cartão ou de uma ficha."""
        read = item.get if isinstance(item, dict) else (lambda key: getattr(item, key, None))
        ids = {str(read("artifact_id") or "").strip()}
        ids.discard("")
        return ids

    async def _cards_for_docs(
        self, *, museum_slug: str, museum_id: str | None, docs: list[dict[str, Any]], conversation_id: str
    ) -> tuple[list[ArtifactResult], list[ImageMatchResult], list[TourNavigationTarget]]:
        """Os cartões, as miniaturas e os alvos de navegação destas fichas, como
        numa página de resultados de texto."""
        image_matches: list[ImageMatchResult] = []
        image_hits: list[dict[str, Any]] = []
        artifact_ids = [
            str(doc.get("artifact_id") or "").strip()
            for doc in docs
            if str(doc.get("artifact_id") or "").strip()
        ]
        if artifact_ids:
            try:
                image_hits = await self.opensearch_gateway.fetch_images_by_artifact_ids(
                    museum_slug=museum_slug,
                    museum_id=museum_id,
                    artifact_ids=artifact_ids,
                    per_artifact=1,
                    max_total=max(len(artifact_ids), 1),
                )
            except Exception:  # noqa: BLE001
                image_hits = []
            image_matches = self._build_image_matches(
                image_hits=image_hits,
                artifact_docs=docs,
            )
        navigation_targets = self._resolve_navigation_targets(
            museum_slug=museum_slug,
            museum_id=museum_id,
            docs=docs,
        )
        # Build the full artifact records (all images) so the detail modal matches
        # the image/model search behaviour. The 1-image `image_hits` above only feed
        # the result-card thumbnails, not the modal gallery.
        artifact_results = await self._build_artifact_results(
            museum_slug=museum_slug,
            museum_id=museum_id,
            artifact_docs=docs,
        )
        image_matches = self._enrich_image_matches(
            context="text_page",
            conversation_id=conversation_id,
            museum_slug=museum_slug,
            image_matches=image_matches,
            artifact_results=artifact_results,
            navigation_targets=navigation_targets,
        )
        return artifact_results, image_matches, navigation_targets

    def _author_only_page_docs(
        self, *, docs: list[dict[str, Any]], shown_ids: list[str], page: int, page_size: int, total: int
    ) -> tuple[list[dict[str, Any]], bool | None]:
        """As fichas da página pedida de uma pesquisa restrita ao autor
        (`docs` vem desde o início). A primeira página foi mostrada com a
        resposta (`shown_ids`); a página N ≥ 2 é a fatia N-1 do que sobra.
        Devolve também se há mais, quando se sabe (a pesquisa trouxe tudo)."""
        fetched_all = len(docs) >= max(int(total), 0)
        shown = set(shown_ids)
        if page <= 1:
            position = {artifact_id: index for index, artifact_id in enumerate(shown_ids)}
            first = [doc for doc in docs if self._card_artifact_ids(doc) & shown]
            first.sort(key=lambda doc: min(position[i] for i in self._card_artifact_ids(doc) & shown))
            rest_count = len(docs) - len(first)
            return first, (rest_count > 0 if fetched_all else None)
        rest = [doc for doc in docs if not self._card_artifact_ids(doc) & shown]
        skip = (page - 2) * page_size
        return rest[skip: skip + page_size], (len(rest) > skip + page_size if fetched_all else None)

    def _mention_every_card(
        self, text: str, cards: list[ArtifactResult], *, language: str | None, list_planned: bool = False,
        report: dict[str, Any] | None = None,
    ) -> str:
        """A garantia de que o texto fala de todos os cartões
        mostrados. A instrução pede-o à AMÁLIA, que em cerca de um décimo dos
        cartões não a cumpre; os que ficarem por dizer (nem o título nem o n.º de
        inventário aparecem no texto) são nomeados numa última linha. Cartões com
        o mesmo título contam pelas vezes que o título aparece. Com um só cartão
        não se acrescenta nada: a resposta é sobre ele."""
        if len(cards) < 2 or not (text or "").strip():
            return text
        if list_planned:
            return self._answer_list_as_planned(text, cards, english=normalize_language(language) == "en", report=report)
        folded = fold(text)
        by_title: dict[str, list[ArtifactResult]] = {}
        for card in cards:
            by_title.setdefault(fold(card.title or ""), []).append(card)
        missing: list[ArtifactResult] = []
        for title, group in by_title.items():
            by_inventory = [card for card in group if fold(card.inventory_number or "") and fold(card.inventory_number or "") in folded]
            # o título como palavras inteiras: «Fé» conta em «1. Fé – modelo…» e não em «conferência»
            times = len(re.findall(rf"(?<![a-z0-9]){re.escape(title)}(?![a-z0-9])", folded)) if len(title) >= 2 else 0
            unnamed = [card for card in group if card not in by_inventory]
            # o título dito n vezes cobre n cartões com esse título (primeiro os que não foram ditos pelo n.º)
            missing.extend(unnamed[max(times - len(by_inventory), 0):])
        if not missing:
            return text
        english = normalize_language(language) == "en"

        def label(card: ArtifactResult) -> str:
            # um cartão sem título chama-se pelo n.º de inventário
            title, inventory = str(card.title or "").strip(), str(card.inventory_number or "").strip()
            if title and inventory:
                return f"**{title}** ({inventory})"
            if title or inventory:
                return f"**{title or inventory}**"
            return f"object {inventory}" if english else f"a peça {inventory}"

        order = {card.artifact_id: index for index, card in enumerate(cards)}
        missing.sort(key=lambda card: order[card.artifact_id])
        # os que faltam entram na lista que a resposta já traz; sem lista no texto, vão numa última linha
        listed = self._missing_cards_as_list_items(text, missing, english=english)
        if listed is not None:
            return listed
        names = ", ".join(label(card) for card in missing)
        tail = f"The cards also show: {names}." if english else f"Nos cartões estão também: {names}."
        return f"{text.rstrip()}\n\n{tail}"

    def _answer_list_names(self, cards: list[ArtifactResult]) -> list[str]:
        """O nome de cada cartão na lista da resposta, como no prompt
        (chat_prompts.answer_list_plan): o título, o n.º de inventário quando a
        ficha não tem título, e o n.º entre parênteses nos títulos repetidos."""
        pairs = []
        for card in cards:
            title, inventory = str(card.title or "").strip(), str(card.inventory_number or "").strip()
            pairs.append((title or inventory or "sem título", inventory))
        seen: dict[str, int] = {}
        for title, _ in pairs:
            seen[title.casefold()] = seen.get(title.casefold(), 0) + 1
        return [
            f"{title} ({inventory})" if seen[title.casefold()] > 1 and inventory and inventory.casefold() != title.casefold() else title
            for title, inventory in pairs
        ]

    def _answer_list_as_planned(
        self, text: str, cards: list[ArtifactResult], *, english: bool, report: dict[str, Any] | None = None
    ) -> str:
        """A lista decidida no prompt: a resposta fica como o prompt a pediu, mesmo
        que a AMÁLIA não o tenha cumprido: a abertura dela e uma linha por
        cartão, pela ordem dos cartões, «N. nome – frase». Cada linha é a que
        ela escreveu para esse nome; se não a escreveu (saltou a peça, juntou
        duas, falou dela num parágrafo à parte), a frase é a primeira da
        descrição da ficha (em inglês só o nome: a ficha está em português).
        O que vier depois da lista sai: era aí que apareciam peças «à toa» e
        frases como «todas estão na visita virtual»."""
        names = self._answer_list_names(cards)
        lines = text.strip().split("\n")
        item_at = [index for index, line in enumerate(lines) if self._LIST_ITEM.match(line)]
        if item_at:
            opening = " ".join(line.strip() for line in lines[: item_at[0]] if line.strip())
        else:
            # resposta em prosa: fica a primeira frase como abertura
            flat = re.sub(r"\s+", " ", text).strip()
            opening = re.split(r"(?<=[.!?:])\s+(?=[A-ZÁÉÍÓÚÂÊÔÃÕ])", flat, maxsplit=1)[0]
        if item_at:
            bodies = [self._LIST_ITEM.match(lines[index])["body"].strip() for index in item_at]
        else:
            # sem marcadores: as linhas a seguir à primeira, se ela escreveu uma por peça
            bodies = [line.strip() for line in lines[1:] if line.strip()]
            if bodies:
                opening = lines[0].strip()
        # o nome pode vir com artigo («A Caixa, do século XVII…») e com negrito
        folded_bodies = [re.sub(r"^(?:o|a|os|as|the) ", "", fold(body.lstrip("*_ –—-"))) for body in bodies]
        repeated = {fold(c.title or "") for c in cards if sum(fold(o.title or "") == fold(c.title or "") for o in cards) > 1}
        inventories = {position: fold(card.inventory_number or "") for position, card in enumerate(cards)}
        used: set[int] = set()
        line_of: dict[int, int] = {}

        def claim(position: int, key: str, *, title_only: bool = False) -> None:
            if position in line_of or len(key) < 2:
                return
            for index, body in enumerate(folded_bodies):
                if index in used or not re.match(rf"{re.escape(key)}(?![a-z0-9])", body):
                    continue
                if title_only and key in repeated and any(
                    other != position and inventory and inventory in body for other, inventory in inventories.items()
                ):
                    continue  # a linha é de outra peça com o mesmo título
                used.add(index)
                line_of[position] = index
                return

        # primeiro o nome inteiro («São Jerónimo (2 Pint)»), depois só o título
        for position, name in enumerate(names):
            claim(position, fold(name))
        for position, card in enumerate(cards):
            claim(position, fold(card.title or ""), title_only=True)
        if report is not None:
            # quantos cartões seguidos, desde o primeiro, têm linha escrita por ela (para o streaming)
            leading = 0
            while leading in line_of:
                leading += 1
            report.update(cards=len(cards), leading=leading)
        out: list[str] = []
        for position, (card, name) in enumerate(zip(cards, names)):
            number = position + 1
            # uma linha dela que ficou só com o nome (a frase era sobre a visita, ou um rótulo do cartão
            # que a sanitização tirou) leva a frase da ficha, como as que faltam
            if position in line_of and not self._item_is_only_the_name(bodies[line_of[position]], card):
                body = bodies[line_of[position]]
                out.append(f"{number}. {self._bold_item_name(body, [card])}")
                continue
            inventory = str(card.inventory_number or "").strip()
            sentence = "" if english else self._first_sentence(card.description)
            shown = self._bold_list_name(card, name)
            if sentence:
                out.append(f"{number}. {shown} – {sentence}")
            else:
                out.append(f"{number}. {shown}" + (f" ({inventory})" if inventory and inventory.casefold() not in name.casefold() else ""))
        return "\n".join(([opening] if opening else []) + out)

    # ----- Nomes das peças a negrito ----- #

    def _card_list_title(self, card: ArtifactResult) -> str:
        """Como a peça se chama na lista: o título, ou o n.º de inventário quando a ficha não tem título."""
        return str(card.title or "").strip() or str(card.inventory_number or "").strip()

    def _bold_list_name(self, card: ArtifactResult, name: str) -> str:
        """`name` (de _answer_list_names) com o título a negrito: «**São Jerónimo** (2 Pint)»."""
        title = self._card_list_title(card)
        if title and name.startswith(title):
            return f"**{title}**{name[len(title):]}"
        return f"**{name}**"

    def _item_is_only_the_name(self, body: str, card: ArtifactResult) -> bool:
        """O texto de um item é só o nome da peça (com ou sem negrito e n.º de inventário), sem frase."""
        plain = body.replace("*", "").replace("_", " ")
        rest = fold(plain)
        for part in (self._card_list_title(card), str(card.inventory_number or "")):
            key = fold(part)
            if key and rest.startswith(key):
                rest = rest[len(key):].strip()
        return not rest

    # falar de estar (ou não) na visita virtual
    _TOUR_TALK = re.compile(
        r"(?i)\bvisita\s+virtual\b|\b(?:n|d)esta\s+visita\b|\b(?:n|d)a\s+visita\b|\bvirtual\s+tour\b|\b(?:this|the)\s+tour\b"
    )
    _YES_NO_ONLY = frozenset({"sim", "nao", "yes", "no", ""})
    # a abertura de sempre: «Encontrei 4 peças de Gregório Lopes nesta visita virtual:»
    _OPENING_TOUR_TAIL = re.compile(
        r"(?i)^(?P<head>\s*(?:encontrei|encontr[áa]mos|h[áa]|existem|foram encontrad[ao]s|aqui est[ãa]o|i found|there (?:is|are)|here (?:is|are))\b.*?)"
        r"\s+(?:presentes?\s+|dispon[ií]ve(?:l|is)\s+|available\s+)?(?:(?:n|d)esta\s+visita(?:\s+virtual)?|na\s+visita\s+virtual|in\s+this\s+(?:virtual\s+)?tour)"
        r"(?P<end>\s*[:.!]?\s*)$"
    )

    def _asks_about_tour(self, *messages: str | None, retrieval_request: dict[str, Any] | None = None) -> bool:
        """O visitante pergunta pela visita virtual («nesta visita», «na visita virtual», «in this tour»)."""
        if isinstance(retrieval_request, dict) and retrieval_request.get("tour_scope"):
            return True
        return any(self._extract_tour_scope_expression(message or "") for message in messages)

    def _without_tour_talk(self, sentence: str) -> str:
        """Uma frase sem as orações que falam da visita virtual («Modelo em barro,
        não está presente na visita virtual.» → «Modelo em barro.»). Vazia se
        não sobrar nada que descreva a peça."""
        kept_sentences: list[str] = []
        for part in re.split(r"(?<=[.!?])\s+", sentence.strip()):
            if not part or not self._TOUR_TALK.search(part):
                if part:
                    kept_sentences.append(part)
                continue
            clauses = re.split(r"(,\s+|;\s+|\s[–—-]\s|\s+(?:mas|e|but|and)\s+(?=n[ãa]o\b|est[áa]\b|not\b|is\b))", part)
            kept: list[str] = []
            for index in range(0, len(clauses), 2):
                clause = clauses[index]
                if self._TOUR_TALK.search(clause) or fold(clause) in self._YES_NO_ONLY:
                    continue
                if kept:
                    kept.append(clauses[index - 1])
                kept.append(clause)
            rest = "".join(kept).strip(" ,;:–—-")
            if fold(rest):
                kept_sentences.append(rest if rest[-1] in ".!?…»\"" else rest + ".")
        return " ".join(kept_sentences).strip()

    def _strip_tour_talk(self, text: str, cards: list[ArtifactResult]) -> str:
        """Quando o visitante não perguntou pela
        visita: nos itens da lista sai o que se diz sobre estar ou não na visita
        virtual (fica o nome e a descrição; um item que fique sem frase leva
        depois a da ficha), e a abertura de sempre perde o «nesta visita
        virtual». O resto do texto não muda."""
        if not (text or "").strip() or not self._TOUR_TALK.search(text):
            return text
        keys = self._card_name_keys(cards)
        lines = text.split("\n")
        first_item = next((index for index, line in enumerate(lines) if self._LIST_ITEM.match(line)), None)
        for index, line in enumerate(lines):
            if not self._TOUR_TALK.search(line):
                continue
            match = self._LIST_ITEM.match(line)
            if match is None:
                if first_item is None or index < first_item:
                    opening = self._OPENING_TOUR_TAIL.match(line)
                    if opening is not None:
                        lines[index] = f"{opening['head']}{opening['end']}"
                continue
            body = match["body"]
            # onde acaba o nome: o negrito dela, o nome de um cartão, ou o separador
            bold = re.match(r"\s*(\*\*|__).+?\1", body)
            span = None if bold else self._item_name_span(body, keys)
            if bold is not None:
                cut = bold.end()
            elif span is not None:
                cut = span[1]
            else:
                separator = self._LIST_ITEM_SEPARATOR.search(body)
                cut = separator.start() if separator else 0
            inventory = re.match(r"\s*\([^()]{1,40}\)", body[cut:])
            if inventory is not None and not self._TOUR_TALK.search(inventory.group()):
                cut += inventory.end()
            name, rest = body[:cut], body[cut:]
            if self._TOUR_TALK.search(name):
                continue  # o nome da peça fala de uma visita: não se mexe
            separator = re.match(r"\s*(?:[–—-]|:|,)?\s*", rest)
            sentence = self._without_tour_talk(rest[separator.end():])
            joiner = separator.group() if (separator.group().strip() or not name) else " – "
            new_body = f"{name}{joiner}{sentence}" if sentence else name.rstrip()
            lines[index] = f"{match['indent']}{match['marker']}{match['gap']}{new_body}" if new_body.strip() else line
        return "\n".join(lines)

    def _card_name_keys(self, cards: list[ArtifactResult]) -> list[str]:
        """Os nomes das peças dobrados (author_cards.fold), os mais compridos primeiro."""
        return sorted({fold(self._card_list_title(card)) for card in cards} - {""}, key=len, reverse=True)

    _ITEM_ARTICLE = re.compile(r"(?i)(?:o|a|os|as|the)\s+")

    def _item_name_span(self, body: str, keys: list[str]) -> tuple[int, int] | None:
        """Onde está o nome de uma peça no princípio do texto de um item da
        lista (com ou sem artigo: «A Caixa, do século XVII…»), ou None."""
        lead = len(body) - len(body.lstrip(" –—-"))
        article = self._ITEM_ARTICLE.match(body[lead:])
        starts = [lead] + ([lead + article.end()] if article else [])
        for key in keys:
            if len(key) < 2:
                continue
            for start in starts:
                # o nome no texto pode ter mais letras do que dobrado (pontuação, espaços): o fim é a
                # primeira posição em que o texto dobrado é o nome e a palavra acabou
                for end in range(start + 1, min(start + 2 * len(key) + 8, len(body)) + 1):
                    if fold(body[start:end]) == key and not (end < len(body) and body[end].isalnum()):
                        # um nome que acaba num parêntese («Biombo (par)»): o parêntese que o fecha é do nome
                        while end < len(body) and body[end] in ")]" and (
                            body[start:end].count("(" if body[end] == ")" else "[") > body[start:end].count(body[end])
                        ):
                            end += 1
                        return start, end
        return None

    def _bold_item_name(self, body: str, cards: list[ArtifactResult], *, keys: list[str] | None = None) -> str:
        """O texto de um item da lista com o nome da peça a negrito, quando o
        item abre com o nome de um dos `cards`. Um item que já abre a negrito,
        ou que não abre com nenhum nome, fica como está."""
        if body.lstrip().startswith(("**", "__")):
            return body
        span = self._item_name_span(body, self._card_name_keys(cards) if keys is None else keys)
        if span is None:
            return body
        return f"{body[:span[0]]}**{body[span[0]:span[1]]}**{body[span[1]:]}"

    def _bold_item_line(self, line: str, keys: list[str]) -> str:
        """Uma linha do texto: se for um item da lista que abre com o nome de uma peça, com ele a negrito."""
        match = self._LIST_ITEM.match(line)
        if match is None:
            return line
        return f"{match['indent']}{match['marker']}{match['gap']}{self._bold_item_name(match['body'], [], keys=keys)}"

    def _bold_names_in_list(self, text: str, cards: list[ArtifactResult]) -> str:
        """Nos itens da lista que abrem com o nome de uma
        peça dos cartões, o nome passa a negrito. O resto do texto não muda."""
        if not cards or not (text or "").strip():
            return text
        keys = self._card_name_keys(cards)
        return "\n".join(self._bold_item_line(line, keys) for line in text.split("\n"))

    # o princípio de uma linha que ainda pode vir a ser um item da lista («», «1», «12.», «- »)
    _LIST_MARKER_SO_FAR = re.compile(r"^[ \t]*(?:\d+[.)]?|[-•*])?[ \t]*$")
    _LIST_ITEM_SO_FAR = re.compile(r"^(?P<head>[ \t]*(?:\d+[.)]|[-•*])[ \t]+)(?P<body>.*)$", re.DOTALL)
    _BOLD_STREAM_HOLD = 240

    def _bold_item_so_far(self, held: str, keys: list[str]) -> str | None:
        """O princípio de uma linha, ainda a chegar: o texto a enviar quando já
        se sabe como a linha abre (com o nome a negrito, se for um item que abre
        com o nome de uma peça), ou None enquanto não se sabe."""
        match = self._LIST_ITEM_SO_FAR.match(held)
        if match is None:
            return None if self._LIST_MARKER_SO_FAR.match(held) else held
        head, body = match["head"], match["body"]
        if not body or body in ("*", "_"):
            return None
        if body.startswith(("**", "__")):
            return held
        lead = len(body) - len(body.lstrip(" –—-"))
        article = self._ITEM_ARTICLE.match(body[lead:])
        if re.fullmatch(r"(?i)(?:o|a|os|as|t|th|the)", body[lead:].strip()):
            return None  # pode ser o artigo antes do nome
        so_far = [fold(body[lead:])] + ([fold(body[lead + article.end():])] if article else [])
        span = self._item_name_span(body, keys)
        matched = len(fold(body[span[0]:span[1]])) if span else 0
        # um nome mais comprido ainda pode estar a chegar («São Jerónimo» de «São Jerónimo Penitente»)
        if any(key.startswith(text) and len(key) > max(matched, len(text) - 1) for key in keys for text in so_far):
            return None
        if span is None:
            return held
        if span[1] >= len(body):
            return None  # a palavra pode não ter acabado («Fé» de «Féria»)
        return f"{head}{body[:span[0]]}**{body[span[0]:span[1]]}**{body[span[1]:]}"

    def _bold_names_stream(
        self, factory: Callable[[], Callable[[str], Awaitable[None]]], cards: list[ArtifactResult]
    ) -> tuple[Callable[[], Callable[[str], Awaitable[None]]], Callable[[], Awaitable[None]]]:
        """O negrito no streaming: o nome da peça que abre um item
        da lista sai logo a negrito, como vai estar no texto final
        (_bold_names_in_list). O princípio de cada linha fica retido as poucas
        letras que leva a saber se abre com o nome de uma peça; o resto passa.
        Devolve a fábrica dos emissores e um `flush` para o fim da geração."""
        keys = self._card_name_keys(cards)
        last: dict[str, Any] = {}

        def wrapped() -> Callable[[str], Awaitable[None]]:
            emit = factory()
            stream = {"held": "", "passing": False}
            last["emit"], last["stream"] = emit, stream

            async def filtered(delta: str) -> None:
                text, stream["held"] = stream["held"] + (delta or ""), ""
                out: list[str] = []
                while text:
                    newline = text.find("\n")
                    if stream["passing"]:
                        # a linha já está decidida: passa até ao fim dela
                        cut = len(text) if newline == -1 else newline + 1
                        out.append(text[:cut])
                        text, stream["passing"] = text[cut:], newline == -1
                        continue
                    if newline != -1:
                        out.append(self._bold_item_line(text[:newline], keys) + "\n")
                        text = text[newline + 1:]
                        continue
                    decided = self._bold_item_so_far(text, keys)
                    if decided is None and len(text) <= self._BOLD_STREAM_HOLD:
                        stream["held"] = text
                    else:
                        out.append(text if decided is None else decided)
                        stream["passing"] = True
                    text = ""
                if out:
                    await emit("".join(out))

            return filtered

        async def flush() -> None:
            stream = last.get("stream")
            if not stream or not stream["held"]:
                return
            held, stream["held"] = stream["held"], ""
            await last["emit"](self._bold_item_line(held, keys))

        return wrapped, flush

    # um item de lista: «1. …», «2) …», «- …», «• …», «* …»
    _LIST_ITEM = re.compile(r"^(?P<indent>[ \t]*)(?P<marker>\d+[.)]|[-•*])(?P<gap>[ \t]+)(?P<body>\S.*)$")
    # o que separa o título da frase num item: « – », « — », « - » ou «: »
    _LIST_ITEM_SEPARATOR = re.compile(r"\s[–—-]\s|:\*{0,2}\s")
    _MISSING_ITEM_SENTENCE_CHARS = 160

    def _missing_cards_as_list_items(self, text: str, missing: list[ArtifactResult], *, english: bool) -> str | None:
        """Os cartões por dizer como itens da lista que
        a resposta já traz, a seguir ao último, com o marcador, o negrito e o
        separador desse item. A frase é a primeira da descrição da ficha (em
        inglês não: a ficha está em português, fica o título e o n.º). None se
        o texto não tem lista."""
        lines = text.split("\n")
        items = [index for index, line in enumerate(lines) if self._LIST_ITEM.match(line)]
        if not items:
            return None
        last = items[-1]
        match = self._LIST_ITEM.match(lines[last])
        indent, marker, gap, body = match["indent"], match["marker"], match["gap"], match["body"]
        separator = self._LIST_ITEM_SEPARATOR.search(body)
        separator_text = ": " if (separator and separator.group().lstrip().startswith(":")) else (separator.group() if separator else " – ")
        # lista com uma linha em branco entre os itens: os novos também a levam
        loose = len(items) >= 2 and items[-1] - items[-2] >= 2 and not lines[last - 1].strip()
        # linhas de continuação do último item (indentadas) ficam com ele
        while last + 1 < len(lines) and lines[last + 1].strip() and lines[last + 1][:1] in (" ", "\t") and not self._LIST_ITEM.match(lines[last + 1]):
            last += 1
        number = int(marker[:-1]) if marker[:-1].isdigit() else None
        new_lines: list[str] = []
        for card in missing:
            title, inventory = str(card.title or "").strip(), str(card.inventory_number or "").strip()
            name = title or inventory
            if not name:
                continue
            if number is not None:
                number += 1
                bullet = f"{number}{marker[-1]}"
            else:
                bullet = marker
            shown = f"**{name}**"
            sentence = "" if english else self._first_sentence(card.description)
            if sentence:
                line = f"{indent}{bullet}{gap}{shown}{separator_text}{sentence}"
            else:
                line = f"{indent}{bullet}{gap}{shown}" + (f" ({inventory})" if title and inventory else "")
            if loose:
                new_lines.append("")
            new_lines.append(line)
        if not new_lines:
            return None
        return "\n".join(lines[: last + 1] + new_lines + lines[last + 1:])

    # abreviaturas depois das quais um ponto não acaba a frase («D. Maria», «séc. XVI», «Inv. 12»)
    _SENTENCE_ABBREVIATIONS = frozenset({
        "d", "s", "sr", "sra", "dr", "dra", "fr", "st", "sto", "sta", "séc", "sec", "c", "ca", "cf", "n", "p", "pp", "inv", "fig", "ob",
    })

    def _first_sentence(self, description: str | None) -> str:
        """A primeira frase da descrição da ficha, numa linha e com ponto final."""
        flat = re.sub(r"\s+", " ", str(description or "")).strip()
        if not flat:
            return ""
        first = flat
        for match in re.finditer(r"[.!?]\s+(?=[A-ZÁÉÍÓÚÂÊÔÃÕ\"«])", flat):
            before = flat[: match.start()].rsplit(" ", 1)[-1].strip("(«\"").casefold()
            if flat[match.start()] == "." and before in self._SENTENCE_ABBREVIATIONS:
                continue
            first = flat[: match.start() + 1]
            break
        limit = self._MISSING_ITEM_SENTENCE_CHARS
        if len(first) > limit:
            cut = first[: limit + 1]
            comma = max(cut.rfind(", "), cut.rfind("; "))
            if comma >= limit // 3:
                # acaba numa vírgula: lê-se como frase e não como texto cortado
                return cut[:comma].rstrip(" ,;:") + "."
            first = (cut[: cut.rfind(" ")] if " " in cut else cut[:limit]).rstrip(" ,;:") + "…"
        return first if first[-1] in ".!?…" else first + "."

    # onde começa a lista das peças numa resposta: «1. …», «- …», «* …» ou uma linha a abrir com «**Título**»
    _ANSWER_LIST_START = re.compile(r"(?m)^[ \t]*(?:\d+[.)][ \t]+|[-•][ \t]+|\*[ \t]+|\*\*)")
    # uma abertura que conta peças: «Encontrei 2 peças…», «Há três obras…», «I found 4 works…»
    _ANSWER_COUNT_CLAIM = re.compile(
        r"(?i)\b(?:\d+|uma?|duas|dois|tr[eê]s|quatro|cinco|seis|sete|oito|nove|dez|one|two|three|four|five|six|seven|eight|nine|ten)\b"
        r"[^.!?\n]{0,40}?\b(?:pe[cç]as?|obras?|works?|objects?|pieces?)\b"
    )

    def _author_counts_opening(
        self, *, author: ChatAuthorCard | None, total: int, shown: int, language: str | None, tour_presence: bool = True
    ) -> str | None:
        """A frase de abertura com os números do catálogo, ou None quando não se
        aplica: sem autor ou uma só peça.
        `tour_presence=False` (o visitante não perguntou pela visita): sem «N delas nesta visita»."""
        if author is None or total < 2 or shown < 1:
            return None
        english = normalize_language(language) == "en"
        name = self._author_name_for_request(author.name)
        count = max(int(author.artifact_count or 0), total)
        in_tour = max(int(author.in_tour_count or 0), 0) if tour_presence else 0
        if english:
            opening = (
                f"The museum has {count} objects by {name}" if total >= count
                else f"I found {total} objects by {name} for this request (the museum has {count} in all)"
            )
            if in_tour and total >= count:
                opening += f", {in_tour} of them in this tour" if in_tour < count else ", all in this tour"
            opening += (
                f". The cards show the first {shown} (use the button below the cards to see the rest):" if shown < total
                else ". They are:"
            )
        else:
            opening = (
                f"O museu tem {count} peças de {name}" if total >= count
                else f"Encontrei {total} peças de {name} para este pedido (o museu tem {count} no total)"
            )
            if in_tour and total >= count:
                opening += f", {in_tour} delas nesta visita" if in_tour < count else ", todas nesta visita"
            opening += (
                f". Os cartões mostram as primeiras {shown} (as restantes estão em «Ver mais resultados»):" if shown < total
                else ". São estas:"
            )
        return opening

    # até onde se espera pela lista das peças numa resposta («1. …» costuma vir nos primeiros 100 caracteres)
    _ANSWER_LIST_WITHIN = 400

    def _author_answer_body(self, body: str, *, final: bool) -> str | None:
        """O que fica do texto da AMÁLIA depois da abertura com os números: a
        lista das peças, a partir de onde começa; numa resposta corrida, o
        texto sem a primeira frase se for ela a contar as peças.

        `final=False` é o texto ainda a chegar (streaming): None enquanto não
        se sabe onde começa a lista, e o que se devolve não perde o fim."""
        start = self._ANSWER_LIST_START.search(body)
        if start is not None and start.start() <= self._ANSWER_LIST_WITHIN:
            return body[start.start():].lstrip()
        if not final and len(body) <= self._ANSWER_LIST_WITHIN + 20:
            return None  # a lista ainda pode vir
        first, separator, rest = body.partition(". ")
        if not final and not rest.strip():
            return None  # a primeira frase ainda não acabou: não se sabe se é ela a contar as peças
        if separator and rest.strip() and self._ANSWER_COUNT_CLAIM.search(first):
            return rest.strip() if final else rest.lstrip()
        return body

    def _author_answer_with_counts(
        self, text: str, *, author: ChatAuthorCard | None, total: int, shown: int, language: str | None,
        tour_presence: bool = True,
    ) -> str:
        """Numa resposta só com peças de um autor, a
        abertura diz os números do catálogo e não os que a AMÁLIA escrever.

        A AMÁLIA abria com «Encontrei 2 peças de Domingos António de Sequeira»
        ao lado de 8 cartões de um autor com 109 peças: o número era o das peças
        que ela tinha escolhido descrever. A frase antes da lista sai e entra
        uma feita com os dados («O museu tem 109 peças de …, 9 delas nesta
        visita. Os cartões mostram as primeiras 8 (as restantes estão em «Ver
        mais resultados»):»); numa resposta sem lista,
        a abertura junta-se à frente e sai a primeira frase se contar peças. Com
        uma só peça não se mexe: a resposta é sobre ela."""
        opening = self._author_counts_opening(
            author=author, total=total, shown=shown, language=language, tour_presence=tour_presence
        )
        if opening is None or not (text or "").strip():
            return text
        return f"{opening}\n\n{self._author_answer_body(text.strip(), final=True)}"

    # ----- O pré-processamento escreve o rascunho, a AMÁLIA reescreve ----- #

    @staticmethod
    def _draft_sentence(value: Any, limit: int = 240) -> str:
        """Uma frase do modelo de pré-processamento, numa linha, sem marcas e com ponto final."""
        text = re.sub(r"\s+", " ", str(value or "")).replace("*", "").strip(" \"«»“”'–—-")
        if not text or len(text) > limit:
            return ""
        return text if text[-1] in ".!?…" else text + "."

    # o fim de uma frase: pontuação depois de uma palavra (não de «D.», «S.», «séc.») e maiúscula a seguir
    _SENTENCE_END = re.compile(r"(?<=[a-zà-ü0-9)»”]{4}[.!?…])\s+(?=[A-ZÀ-Ü«“])")

    @classmethod
    def _whole_sentences_within(cls, value: Any, limit: int) -> str:
        """As frases inteiras do texto que cabem no limite. Uma abertura de duas frases que o passava caía
        toda e ficava «Encontrei estas peças.» («O que é uma custódia?», 304 caracteres, 2026-12-09): agora
        fica a primeira frase. Se nem essa cabe, o texto segue como veio e quem chama recusa-o."""
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        if len(text) <= limit:
            return text
        kept = ""
        for sentence in cls._SENTENCE_END.split(text):
            longer = f"{kept} {sentence}".strip()
            if len(longer) > limit:
                break
            kept = longer
        return kept or text

    # o cartão do frontend corta ao fim de três linhas
    _CARD_SUMMARY_MAX_CHARS = 220
    # um gerúndio em minúsculas, com ou sem «-se»; nomes próprios e o início da frase ficam de fora
    _GERUND = re.compile(r"(?<![\w-])(?P<stem>[a-zà-ü]{2,}?)(?P<vowel>[aei])ndo(?P<se>-se)?(?![\w-])")
    # acabam em -ando, -endo, -indo e ficam como estão: não são gerúndio, ou são-no num uso que em Portugal
    # também se escreve assim («tendo», «incluindo», «datando do século XVI»)
    _GERUND_KEPT = frozenset("""quando bando comando contrabando brando mando desmando memorando nefando venerando
        educando ordenando graduando examinando doutorando mestrando formando normando lindo infindo vindo provindo
        advindo tamarindo reverendo tremendo horrendo estupendo dividendo adendo remendo crescendo sendo tendo estando
        havendo podendo devendo incluindo excluindo seguindo usando utilizando empregando recorrendo combinando
        partindo dependendo considerando tratando datando variando medindo pesando totalizando perfazendo
        constituindo resultando permitindo destacando""".split())

    @classmethod
    def _without_gerund(cls, text: str) -> str:
        """O gerúndio à brasileira que escapa às instruções («um anjo segurando uma coroa») passa a «a» com
        o infinitivo («um anjo a segurar uma coroa»), que é o que os prompts pedem."""
        def infinitive(match: re.Match[str]) -> str:
            if match[0].removesuffix("-se") in cls._GERUND_KEPT:
                return match[0]
            return f"a {match['stem']}{match['vowel']}r{match['se'] or ''}"

        return cls._GERUND.sub(infinitive, text)

    def _card_summary_text(self, value: Any) -> str:
        """O texto de um cartão: como `_draft_sentence`, sem gerúndio e com 220
        caracteres no máximo. Do que passar disso ficam as frases inteiras que couberem; se nem a primeira
        couber, não há texto do modelo (entra a primeira frase da descrição da ficha)."""
        text = self._without_gerund(self._draft_sentence(value, limit=600))
        limit = self._CARD_SUMMARY_MAX_CHARS
        if len(text) <= limit:
            return text
        end = 0
        for match in re.finditer(r"[.!?]\s+(?=[A-ZÁÉÍÓÚÂÊÔÃÕ\"«])", text):
            before = text[: match.start()].rsplit(" ", 1)[-1].strip("(«\"").casefold()
            if text[match.start()] == "." and before in self._SENTENCE_ABBREVIATIONS:
                continue
            if match.start() + 1 > limit:
                break
            end = match.start() + 1
        return text[:end]

    async def _draft_ask(self, prompt: str, key: str, max_tokens: int, *, clean: Callable[[Any], str] | None = None) -> str:
        """Um pedido do rascunho ao modelo de pré-processamento: o valor de `key` no JSON, limpo; vazio se falhar ou demorar."""
        timeout = float(getattr(self.settings, "CHAT_DRAFT_TIMEOUT_SECONDS", 6.0) or 6.0)
        try:
            response = await asyncio.wait_for(
                self.preprocess_llm_service.generate(
                    step=f"rascunho_{key}",
                    message=prompt, response_format=ResponseFormatObject(type="json_object"),
                    system_prompt=None, model_override=None, max_tokens=max_tokens,
                ),
                timeout=timeout,
            )
            data = response.parsed_json
            return (clean or self._draft_sentence)(data.get(key)) if isinstance(data, dict) else ""
        except Exception as exc:  # noqa: BLE001 — sem frase do modelo fica a da ficha
            log_event(logger, logging.WARNING, "chat.draft.llm_error", key=key, error=exc)
            return ""

    def _draft_cards_text(self, cards: list[ArtifactResult], visual_facts: dict[str, str] | None) -> str:
        """As fichas como vão nos pedidos do rascunho: compactas e sem a linha da visita virtual."""
        return self._format_docs_compact(
            docs=self._artifact_results_as_prompt_docs(cards, visual_facts=visual_facts, tour_presence=False)
        )

    @staticmethod
    def _asked_words_without_record(sentence: str, request: str, record: str) -> list[str]:
        """As palavras do pedido que a frase de um cartão usa e a ficha dessa peça não tem (pelo princípio
        da palavra, sem acentos). É assim que a frase diz de uma peça o que o visitante pediu sem a ficha
        o dizer («com colar», quando a ficha diz «joia»). Mede-se em scripts/medir_frases_dos_cartoes.py."""
        in_sentence = fold_request(sentence).split()
        in_record = fold_request(record).split()
        return [
            word for word in content_words(request)
            if any(other.startswith(word[:5]) for other in in_sentence)
            and not any(other.startswith(word[:5]) for other in in_record)
        ]

    async def _draft_card_sentence(
        self,
        card: ArtifactResult,
        *,
        user_message: str,
        language: str | None,
        visual_facts: dict[str, str] | None,
    ) -> str:
        """O texto do cartão de uma peça, num pedido só com a ficha dela: responde ao pedido do visitante
        quanto a essa peça. Vazio se o modelo falhar.

        O modelo, com o pedido à frente, diz às vezes de uma peça o que o visitante pediu sem a ficha o dizer
        (5 cartões em 130, a 2026-12-07). Uma frase com uma palavra do pedido que a ficha não tem não serve:
        pede-se outra, sem o pedido, que diz só o que a peça é. Em inglês não há como conferir (a ficha está em
        português): numa pergunta pelo aspeto o pedido não vai, como antes."""
        text = self._draft_cards_text([card], visual_facts)
        asked = (user_message or "").strip() or None
        english = normalize_language(language) == "en"
        if english and "    Aspeto na fotografia: " in text:
            asked = None
        written = await self._draft_ask(
            build_draft_sentence_prompt(user_message=asked, card=text, language=language),
            "frase", 130, clean=self._card_summary_text,
        )
        if not asked or not written or english:
            return written
        unsupported = self._asked_words_without_record(written, asked, text)
        if not unsupported:
            return written
        log_event(logger, logging.INFO, "chat.card_summary.rewritten", artifact_id=card.artifact_id, words=unsupported)
        return await self._draft_ask(
            build_draft_sentence_prompt(user_message=None, card=text, language=language),
            "frase", 130, clean=self._card_summary_text,
        )

    def _card_summary_or_record(self, card: ArtifactResult, written: str, *, language: str | None) -> str | None:
        """O texto do cartão: a frase do modelo ou, sem ela, a primeira frase da descrição da ficha."""
        if written:
            return written
        if normalize_language(language) == "en":
            return None   # a descrição da ficha está em português
        return self._first_sentence(card.description) or None

    async def _draft_answer(
        self,
        *,
        user_message: str,
        cards: list[ArtifactResult],
        language: str | None,
        visual_facts: dict[str, str] | None = None,
        fixed_opening: str | None = None,
        term: str | None = None,
        period: Period | None = None,
    ) -> AnswerDraft:
        """O rascunho de uma resposta com vários cartões: a abertura e uma frase
        muito breve por cartão, escritas pelo modelo de pré-processamento.

        A frase de cada peça é um pedido só com a ficha dela (com todas as
        fichas juntas o modelo misturava peças vizinhas); os pedidos correm em
        paralelo, com a abertura. As fichas não levam a linha da visita
        virtual. Uma frase que falhe, demore ou venha vazia dá lugar à
        primeira frase da descrição da ficha; a abertura, a uma frase feita.
        `fixed_opening` é a abertura das respostas por autor (os números do
        catálogo): não se pede outra. `term` é o termo de uma pergunta «o que é…?»
        (explain_term), quando os cartões são as peças cujas fichas falam dele. `period` é a época ou o
        estilo do pedido, quando os cartões foram escolhidos pelas datas dela.

        As frases vão nos cartões (`summaries`) e o rascunho não tem lista: a
        abertura responde ao que foi perguntado e é o texto todo."""
        started = time.monotonic()
        english = normalize_language(language) == "en"

        opening_info: dict[str, object] = {}

        async def opening() -> str:
            if fixed_opening:
                return fixed_opening
            written, info = await self._draft_opening(
                user_message=user_message, cards_text=self._draft_cards_text(cards, visual_facts), language=language, term=term,
                period=period, era=None if period is not None or term else self._era_for_opening(user_message, cards, english=english),
            )
            opening_info.update(info)
            return written

        written_opening, *sentences = await asyncio.gather(
            opening(),
            *(
                self._draft_card_sentence(
                    card, user_message=user_message, language=language, visual_facts=visual_facts
                )
                for card in cards
            ),
        )
        from_model = sum(1 for written in sentences if written)
        info: dict[str, object] = {
            "cards": len(cards), "sentences_from_model": from_model, "opening": "fixed" if fixed_opening else "model",
        }
        summaries = [
            self._card_summary_or_record(card, written, language=language) for card, written in zip(cards, sentences)
        ]
        info.update(opening_info)
        if not written_opening:
            info["opening"] = "fallback"
            written_opening = "Here is what I found." if english else "Encontrei estas peças."
        info.update(card_summaries=sum(1 for summary in summaries if summary),
                    elapsed_ms=round((time.monotonic() - started) * 1000, 1))
        return AnswerDraft(
            opening=written_opening, summaries=summaries, fixed_opening=bool(fixed_opening), info=info
        )

    # uma abertura que diz que não há o que foi pedido («Não temos…», «Não existem…», «nenhuma das peças…»)
    _OPENING_DENIES = re.compile(
        # «não são» é a negação que mais escapava («Estas peças não são relógios de mesa», «… não são anteriores
        # a Cristo», «Estas pinturas não são flamengas»): 4 das aberturas más da volta de 2026-12-09
        r"\b(?:n[aã]o (?:temos|h[aá]|tem|encontr\w+|existem?|disp\w+|possu\w+|s[aã]o)|nenhum\w*|sem (?:pe[cç]as|resultados)"
        r"|(?:we|i) (?:do not|don't|did not|didn't|could not|couldn't) (?:have|find)|there (?:are|is) no|none of|no such)\b",
        re.IGNORECASE,
    )

    async def _draft_opening(
        self, *, user_message: str, cards_text: str, language: str | None, term: str | None = None,
        period: Period | None = None, era: tuple[str, str] | None = None,
    ) -> tuple[str, dict[str, object]]:
        """A abertura de uma resposta com cartões, e o que se passou ao escrevê-la.

        O modelo propõe e o backend confere: uma abertura que nega («Não temos biombos japoneses») vai ao
        lado de cartões que a pesquisa encontrou, e o modelo só viu essas fichas, não o museu. Essa não
        segue: pede-se outra, sem o pedido, que diga só o que as peças são. Vazio: fica a frase feita."""
        clean = lambda value: self._without_gerund(self._draft_sentence(self._whole_sentences_within(value, 300), limit=300))  # noqa: E731
        info: dict[str, object] = {}
        if term:
            info["opening_term"] = term
            # os cartões são as fichas que falam do termo: a abertura diz o que elas dizem dele. Com a época
            # à frente passava a dizer só os anos («O maneirismo desenvolveu-se entre cerca de 1520 e 1620»,
            # em vez de «manifesta-se nesta pintura através da linha ondulante do desenho», 2026-12-09).
            prompt = build_term_opening_prompt(user_message=user_message, term=term, cards=cards_text, language=language)
        else:
            prompt = build_draft_opening_prompt(user_message=user_message, cards=cards_text, language=language, period=period, era=era)
            if period is not None:
                info["opening_period"] = period.key
            if era is not None:
                info["opening_era"] = era[0]
        written = await self._draft_ask(prompt, "abertura", 150, clean=clean)
        if written and self._OPENING_DENIES.search(written):
            log_event(logger, logging.INFO, "chat.opening.asked_again", request=user_message[:120], denied=written)
            info["asked_again"] = written
            written = await self._draft_ask(
                build_plain_opening_prompt(cards=cards_text, language=language), "abertura", 150, clean=clean
            )
            if written and self._OPENING_DENIES.search(written):
                written = ""
        return written or "", info

    def _era_for_opening(self, request: str, cards: list[ArtifactResult], *, english: bool = False) -> tuple[str, str] | None:
        """(a era, os séculos das peças) quando o pedido diz só «antes de Cristo» ou «depois de Cristo», sem um
        século nem um ano. Sem isto a abertura inventava as datas: «Encontra estátuas depois de Cristo de
        religiosas» abria com «estátuas de religiosas criadas após o ano 1000», ao lado de peças dos séculos XV
        a XIX (2026-12-09). Com a era e os séculos das fichas: «criadas depois de Cristo, entre os séculos XV e
        XIX». Os séculos saem dos anos das fichas, não de um modelo."""
        temporal = self._extract_before_christ_temporal_query(request)
        if temporal.start_year == -10000:
            said = "BC" if english else "antes de Cristo"
        elif temporal.end_year == 9999:
            said = "AD" if english else "depois de Cristo"
        else:
            return None
        return said, self._cards_centuries_text(cards, english=english)

    @staticmethod
    def _cards_centuries_text(cards: list[ArtifactResult], *, english: bool = False) -> str:
        """Os séculos que as datas destas peças cobrem: «dos séculos XV a XIX», «do século V a.C. ao século I
        d.C.»; vazio sem datas."""
        years = [year for card in cards for year in (card.start_year, card.end_year) if isinstance(year, int)]
        if not years:
            return ""
        first, last = century_of(min(years)), century_of(max(years))
        if english:
            def ordinal(century: int) -> str:
                n = abs(century)
                suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
                return f"{n}{suffix}"

            if first == last:
                return f"from the {ordinal(first)} century{' BC' if first < 0 else ''}"
            if first < 0 < last:
                return f"from the {ordinal(first)} century BC to the {ordinal(last)} century AD"
            return f"from the {ordinal(first)} to the {ordinal(last)} century{' BC' if last < 0 else ''}"
        if first == last:
            return f"do século {century_label(first)}"
        if first < 0 < last:
            return f"do século {roman(first)} a.C. ao século {roman(last)} d.C."
        return f"dos séculos {roman(first)} a {roman(last)}{' a.C.' if last < 0 else ''}"

    async def _results_page_card_summaries(
        self, *, request: dict[str, Any], cards: list[ArtifactResult], language: str | None
    ) -> list[ArtifactResult]:
        """As frases dos cartões em «Ver mais resultados»: os cartões desta página com a sua frase, quando os
        da primeira página a levaram (senão a primeira ficava em lista e as seguintes em grelha). O pedido e
        se era pelo aspeto vêm guardados da primeira página. Sem frase do modelo fica a da ficha."""
        marker = request.get("card_summaries")
        if not (isinstance(marker, dict) and cards):
            return cards
        started = time.monotonic()
        try:
            visual_facts = (
                await self._fetch_visual_card_facts([card.artifact_id for card in cards]) if marker.get("visual") else {}
            )
            sentences = await asyncio.gather(*(
                self._draft_card_sentence(
                    card, user_message=str(marker.get("question") or ""), language=language, visual_facts=visual_facts,
                )
                for card in cards
            ))
        except Exception as exc:  # noqa: BLE001 — sem as frases do modelo ficam as das fichas
            log_event(logger, logging.WARNING, "chat.card_summaries.error", error=exc)
            sentences = ["" for _ in cards]
        log_event(
            logger, logging.INFO, "chat.card_summaries", where="results_page", cards=len(cards),
            sentences_from_model=sum(1 for written in sentences if written),
            elapsed_ms=round((time.monotonic() - started) * 1000, 1),
        )
        return [
            card.model_copy(update={"card_summary": self._card_summary_or_record(card, written, language=language)})
            for card, written in zip(cards, sentences)
        ]

    def _committed_list_stream(
        self,
        factory: Callable[[], Callable[[str], Awaitable[None]]],
        finish_text: Callable[[str, dict[str, Any] | None], str],
        *,
        opening: str | None,
    ) -> tuple[Callable[[], Callable[[str], Awaitable[None]]], Callable[[str], Awaitable[None]]]:
        """O streaming de uma resposta com a lista
        decidida no prompt só envia texto que vai estar na resposta final.

        A cada linha que a AMÁLIA acaba, o texto escrito até aí passa pelo
        mesmo tratamento da resposta final (`finish_text`: sanitização,
        garantia da lista, negrito, abertura do autor) e envia-se o que já é
        certo: a abertura e as linhas da lista dos primeiros cartões seguidos
        que ela já escreveu. O que ela escrever fora disso (o fecho depois da
        lista, uma resposta em prosa) não é enviado; no fim, `finish(texto
        final)` envia o que faltar. `opening` é a abertura do autor, certa
        desde o primeiro token. Devolve a fábrica dos emissores e o `finish`."""
        last: dict[str, Any] = {}

        def wrapped() -> Callable[[str], Awaitable[None]]:
            emit = factory()
            stream = {"raw": "", "sent": "", "dead": False}
            last["emit"], last["stream"] = emit, stream

            async def send(committed: str) -> None:
                if not committed.startswith(stream["sent"]):
                    stream["dead"] = True  # o que já foi enviado deixou de ser o princípio do texto: pára aqui
                    return
                more = committed[len(stream["sent"]):]
                if more:
                    stream["sent"] = committed
                    await emit(more)

            async def filtered(delta: str) -> None:
                stream["raw"] += delta or ""
                if stream["dead"]:
                    return
                if opening and not stream["sent"]:
                    await send(f"{opening}\n\n")
                if "\n" not in (delta or ""):
                    return
                complete = stream["raw"][: stream["raw"].rfind("\n") + 1]
                if not complete.strip():
                    return
                report: dict[str, Any] = {}
                try:
                    text = finish_text(complete, report)
                except Exception:  # noqa: BLE001 — o streaming nunca trava a resposta
                    return
                cards, leading = int(report.get("cards") or 0), int(report.get("leading") or 0)
                lines = text.split("\n")
                if cards < 1 or len(lines) < cards or (leading < 1 and not opening):
                    return
                head, items = lines[:-cards], lines[-cards:]
                committed = "\n".join(head + items[:leading])
                await send(committed if leading >= cards else committed + "\n")

            return filtered

        async def finish(final_text: str) -> None:
            stream = last.get("stream")
            if not stream or stream["dead"]:
                return
            if not final_text.startswith(stream["sent"]):
                log_event(logger, logging.INFO, "chat.stream.committed_mismatch", sent_chars=len(stream["sent"]))
                return
            more = final_text[len(stream["sent"]):]
            if more:
                stream["sent"] = final_text
                await last["emit"](more)

        return wrapped, finish

    def _author_opening_stream(
        self, factory: Callable[[], Callable[[str], Awaitable[None]]], opening: str
    ) -> tuple[Callable[[], Callable[[str], Awaitable[None]]], Callable[[], Awaitable[None]]]:
        """Autor decidido antes da resposta: o streaming escreve o que o texto final vai
        ter (_author_answer_with_counts). A abertura com os números sai ao
        primeiro token; o que a AMÁLIA escrever antes da lista fica retido e
        não chega ao visitante; da lista em diante passa tudo. Devolve a
        fábrica dos emissores e um `flush` para o fim da geração (uma resposta
        curta e sem lista só se decide aí)."""
        last: dict[str, Any] = {}

        def wrapped() -> Callable[[str], Awaitable[None]]:
            emit = factory()
            stream = {"held": "", "started": False, "open": False}
            last["emit"], last["stream"] = emit, stream

            async def filtered(delta: str) -> None:
                if not stream["started"]:
                    stream["started"] = True
                    await emit(f"{opening}\n\n")
                if stream["open"]:
                    if delta:
                        await emit(delta)
                    return
                stream["held"] += delta or ""
                out = self._author_answer_body(stream["held"].lstrip(), final=False)
                if out is None:
                    return
                stream["open"], stream["held"] = True, ""
                if out:
                    await emit(out)

            return filtered

        async def flush() -> None:
            stream = last.get("stream")
            if not stream or stream["open"] or not stream["started"]:
                return
            out = self._author_answer_body(stream["held"].strip(), final=True)
            stream["open"], stream["held"] = True, ""
            if out:
                await last["emit"](out)

        return wrapped, flush

    async def _author_only_new_answer(
        self,
        payload: ChatMessageRequest,
        response: ChatMessageResponse,
        *,
        message: str,
        cards: list[ArtifactResult],
        targets: list[TourNavigationTarget],
        total: int,
        page_size: int,
        state: ChatSessionState | None,
        tour_presence: bool = True,
    ) -> str:
        """A resposta foi escrita para os cartões da
        pesquisa geral, e os cartões passaram a ser só do autor (saíram os de
        outros, entraram mais dele). Escreve-se a resposta outra vez, com o
        mesmo prompt final, sobre os cartões que ficam. Qualquer falha deixa o
        texto que já estava."""
        if not cards:
            return response.reply
        language = normalize_language(payload.language or (state.language if state is not None else None))
        scope = response.search_scope
        try:
            context = self._build_visible_results_retrieval_context(
                artifact_results=cards, image_matches=[], page=1, page_size=page_size, total=total,
                prefer_artifact_results=True, include_image_matches_section=False,
                navigation_targets=None if (scope is not None and scope.is_cross_museum) else targets,
                tour_presence=tour_presence,
            )
            prompt = build_final_answer_prompt_v2(
                museum_name=(scope.museum_name if scope is not None else None) or payload.museum_name,
                intent="search", mode="rag", rolling_summary="", filters_state={},
                user_message=message, rewritten_query=message, retrieval_context=context, language=language,
                national_treasures=True,
            )
            llm_response = await self.llm_service.generate(
                step="resposta_so_do_autor",
                message=prompt,
                response_format=ResponseFormatObject(type="text"),
                system_prompt=self._final_system_prompt(payload.system_prompt, language),
                model_override=None,
            )
            raw = str(getattr(llm_response, "text", "") or "")
            text = self._sanitize_assistant_reply(
                raw if tour_presence else self._strip_tour_talk(raw, cards),
                docs=self._artifact_results_as_prompt_docs(cards, navigation_targets=targets),
                language=language,
            )
        except Exception as exc:  # noqa: BLE001
            log_event(logger, logging.WARNING, "chat.author_only.new_answer_error", error=exc)
            return response.reply
        if not text:
            return response.reply
        text = self._mention_every_card(text, cards, language=language, list_planned=has_answer_list_plan(prompt))
        text = self._bold_names_in_list(text, cards)
        # a conversa guardada fica com o texto que o visitante vê
        history = getattr(state, "history", None) if state is not None else None
        if history and str(getattr(history[-1], "role", "")) != "user":
            history[-1].text = text
            self.session_store.save(state)
        log_event(
            logger, logging.INFO, "chat.author_only.new_answer",
            conversation_id=response.conversation_id, query_id=response.query_id, cards=len(cards), chars=len(text),
        )
        return text

    async def _asks_only_for_author(self, *, message: str, words: str) -> str | None:
        """O visitante quer só as obras do autor que «words» nomeia? A letra que o modelo de pré-processamento
        responde (build_author_only_prompt; «A» é sim), ou None se a pergunta falhou."""
        try:
            llm_response = await self.preprocess_llm_service.generate(
                step="so_pecas_do_autor",
                message=build_author_only_prompt(message=message, words=words),
                response_format=ResponseFormatObject(type="json_object"),
                system_prompt=None,
                model_override=None,
                max_tokens=120,  # com a linha «o que pede» antes da letra
            )
            data = llm_response.parsed_json
        except Exception as exc:  # noqa: BLE001
            log_event(logger, logging.WARNING, "chat.author_only.llm_error", error=exc)
            return None
        return str(data.get("resposta") or "").strip().upper()[:1] if isinstance(data, dict) else ""

    async def _author_only_results(
        self,
        payload: ChatMessageRequest,
        response: ChatMessageResponse,
        *,
        words: str,
        message: str | None = None,
        write_reply: bool = True,
        outcome: dict[str, Any] | None = None,
        decided: bool = False,
    ) -> ChatMessageResponse:
        """Com a ficha do autor na resposta: se o visitante quer as obras desse
        autor, os cartões passam a ser só de peças dele.

        `decided`: já se sabe que quer (o autor veio no campo `author` da função e a pesquisa filtrou por
        ele); a pergunta ao modelo não se faz e o resto é igual.

        Quem decide é o modelo de pré-processamento (build_author_only_prompt):
        «obras de Cranach e de Holbein» ou «pintores parecidos com Silva Porto»
        dizem o nome de um autor e não são só dele. Com a resposta A, a pesquisa
        que a resposta fez repete-se com o filtro dos ids do autor: saem os
        cartões de outros autores, os lugares deles são para mais peças dele, e o
        pedido guardado para «ver mais resultados» fica com o mesmo filtro. O
        texto da resposta não muda. Qualquer falha deixa a resposta como estava.

        `write_reply=False` é a chamada de antes da resposta
        (o autor decide-se antes da resposta): só os cartões mudam, o texto escreve-se
        depois, sobre eles. `outcome["applied"]` diz se os cartões ficaram só
        do autor."""
        author = response.author
        author_ids = [str(value).strip() for value in (author.entity_ids if author is not None else []) if str(value).strip()]
        request_id = str(response.results_request_id or "").strip()
        state = self.session_store.get(response.conversation_id) if request_id else None
        snapshots = getattr(state, "paged_results_by_request_id", None) if state is not None else None
        request = ((snapshots or {}).get(request_id) or {}).get("retrieval_request") if isinstance(snapshots, dict) else None
        # num seguimento, o pedido resolvido em que a ficha do autor encontrou o nome
        message = (message or payload.message or "").strip()
        # «multimodal_text» é a pesquisa de texto junta com a das legendas das imagens: o pedido guardado
        # tem os mesmos campos, mas as páginas seguintes saem de uma lista fixa.
        kind = str(request.get("kind") or "") if isinstance(request, dict) else ""
        if not author_ids or not words or not message or kind not in {"text", "multimodal_text"}:
            return response
        wanted = set(author_ids)
        kept = [card for card in response.artifact_results if wanted.intersection(card.creator_ids or [])]
        if not kept:
            return response
        answer = "A" if decided else await self._asks_only_for_author(message=message, words=words)
        if answer is None:
            return response
        log_event(
            logger, logging.INFO, "chat.author_only.decision",
            conversation_id=response.conversation_id, query_id=response.query_id,
            author=author.name, words=words, answer=answer,
        )
        if answer != "A":
            return response

        page_size = max(int(response.results_page_size or 0), 0) or self._text_results_default_page_size()
        shown_ids: list[str] = []
        for card in kept:
            if card.artifact_id and card.artifact_id not in shown_ids:
                shown_ids.append(card.artifact_id)
        museum_slug = self._request_museum_slug(payload, request)
        museum_id = self._request_museum_id(payload, request)
        filters = {**dict(request.get("filters") or {}), "creator_ids": author_ids}
        fetch_size = max(len(shown_ids) + page_size, 1)
        window = self._retrieval_window_from_request(request)
        page_result = await self.opensearch_gateway.search_relevant_context_page(
            museum_slug=museum_slug,
            museum_id=museum_id,
            query_text=str(request.get("query_text") or ""),
            lexical_query=str(request.get("lexical_query") or "") or None,
            query_embedding=list(request.get("query_embedding") or []),
            from_offset=0,
            page_size=fetch_size,
            filters=filters,
            sort=dict(request.get("sort") or {}),
            retrieval_window_size=max(window, fetch_size) if window is not None else None,
        )
        fetched = list(page_result.results)
        fetched_all = len(fetched) >= max(int(page_result.total), 0)
        shown = set(shown_ids)
        rest = [doc for doc in fetched if not self._card_artifact_ids(doc) & shown]
        # a página enche-se com peças do autor até ao tamanho dela, mesmo que o modelo a tenha deixado mais curta:
        # a escolha foi feita entre as candidatas da pesquisa geral, e num pedido pelas obras de um autor as
        # outras peças dele também contam
        fill_to = page_size
        fill_docs = rest[: max(fill_to - len(kept), 0)]
        fill_cards: list[ArtifactResult] = []
        fill_images: list[ImageMatchResult] = []
        fill_targets: list[TourNavigationTarget] = []
        if fill_docs:
            fill_cards, fill_images, fill_targets = await self._cards_for_docs(
                museum_slug=museum_slug, museum_id=museum_id, docs=fill_docs, conversation_id=response.conversation_id
            )
        kept_inventories = {str(card.inventory_number or "").strip().casefold() for card in kept} - {""}
        cards = [*kept, *fill_cards]
        images = [
            match for match in response.image_matches
            if str(match.artifact_id or "").strip() in shown or str(match.inventory or "").strip().casefold() in kept_inventories
        ] + fill_images
        targets = [
            target for target in response.navigation_targets
            if str(target.inventory_id or "").strip().casefold() in kept_inventories
        ] + fill_targets
        total = max(self._bounded_retrieval_total(page_result.total, window), len(cards))
        has_more = len(rest) > len(fill_docs) if fetched_all else len(cards) < total

        # Só agora se mexe no que está guardado: daqui para a frente não há esperas.
        for card in fill_cards:
            if card.artifact_id and card.artifact_id not in shown_ids:
                shown_ids.append(card.artifact_id)
        # daqui em diante as páginas vêm da pesquisa de texto com o filtro do autor, também quando a
        # primeira veio da lista junta com as legendas (que tem peças de outros autores)
        request["kind"] = "text"
        request["filters"] = filters
        request["results_total"] = total
        request["author_only_shown_ids"] = shown_ids
        request.pop("preselected_beyond_page_ids", None)
        self._cache_last_retrieval_results(
            state=state,
            artifact_results=cards,
            image_matches=images,
            navigation_targets=targets,
            default_page_size=page_size,
            retrieval_request=request,
        )
        self.session_store.save(state)
        log_event(
            logger, logging.INFO, "chat.author_only.applied",
            conversation_id=response.conversation_id, query_id=response.query_id, author=author.name,
            kept=len(kept), removed=len(response.artifact_results) - len(kept), filled=len(fill_cards), total=total, kind=kind,
        )
        if outcome is not None:
            outcome["applied"] = True
        reply = response.reply
        if write_reply:
            # só se fala da visita se o visitante a perguntou
            tour_presence = self._asks_about_tour(message, payload.message, retrieval_request=request)
            if len(kept) != len(response.artifact_results) or fill_cards:
                # os cartões já não são os que a resposta descreveu: escreve-se outra, sobre estes
                reply = await self._author_only_new_answer(
                    payload, response, message=message, cards=cards, targets=targets, total=total, page_size=page_size, state=state,
                    tour_presence=tour_presence,
                )
            reply = self._author_answer_with_counts(
                reply, author=author, total=total, shown=len(cards), language=payload.language or (state.language if state else None),
                tour_presence=tour_presence,
            )
        return response.model_copy(update={
            "reply": reply,
            "artifact_results": cards,
            "image_matches": images,
            "navigation_targets": targets,
            "results_total": total,
            "results_has_more": has_more,
        })

    # ----- Autor decidido antes da resposta ----- #

    def _author_was_decided_before_answer(self, query_id: str | None) -> bool:
        """Se a pesquisa desta resposta já tratou da ficha e dos cartões do
        autor (e esquece-o: pergunta-se uma vez por resposta)."""
        decided = getattr(self, "_author_decided_query_ids", None)
        if not decided or not query_id or query_id not in decided:
            return False
        decided.discard(query_id)
        return True

    async def _author_before_answer(
        self, payload: ChatMessageRequest, provisional: ChatMessageResponse, *,
        group: AuthorGroup | None = None, group_only: bool = False, group_message: str | None = None,
    ) -> dict[str, Any]:
        """A ficha do autor e «só peças do autor», com os cartões que a pesquisa
        vai mostrar e antes de a resposta ser escrita.

        São os dois passos que handle_message dava depois da resposta
        (_author_card_for_response, _author_only_results), sobre uma resposta
        provisória sem texto. Devolve {"author", "applied", "response"}:
        a ficha (ou None), se os cartões ficaram só do autor, e a resposta
        provisória com os cartões que ficam. Uma falha é «sem ficha» ou
        «cartões como estavam»: o passo de depois já não corre, para o texto
        nunca ser escrito duas vezes.

        `group` é o autor que a função trouxe (_function_scope): o modelo já disse que é um artista e, antes
        da pesquisa, se o visitante quer só as obras dele (`group_only`; a pesquisa já filtrou por ele). As
        duas perguntas não se repetem."""
        decided = getattr(self, "_author_decided_query_ids", None)
        if decided is None:
            decided = self._author_decided_query_ids = set()
        if len(decided) > 1000:  # respostas que falharam depois deste passo
            decided.clear()
        if provisional.query_id:
            decided.add(provisional.query_id)
        details: dict[str, Any] = {}
        try:
            author = await asyncio.wait_for(
                self._author_card_for_response(payload, provisional, details=details, group=group, group_message=group_message),
                timeout=6.0,
            )
        except Exception as exc:  # noqa: BLE001
            log_event(logger, logging.WARNING, "chat.author_card.error", error=exc)
            author = None
        if author is None or (group is not None and not group_only):
            return {"author": author, "applied": False, "response": provisional}
        response = provisional.model_copy(update={"author": author})
        outcome: dict[str, Any] = {}
        try:
            response = await asyncio.wait_for(
                self._author_only_results(
                    payload, response, words=str(details.get("words") or ""), message=details.get("message"),
                    write_reply=False, outcome=outcome, decided=group is not None,
                ),
                timeout=8.0,
            )
        except Exception as exc:  # noqa: BLE001
            log_event(logger, logging.WARNING, "chat.author_only.error", error=exc)
        log_event(
            logger, logging.INFO, "chat.author_before_answer",
            conversation_id=provisional.conversation_id, query_id=provisional.query_id, author=author.name,
            only_author=bool(outcome.get("applied")), cards=len(response.artifact_results),
        )
        return {"author": author, "applied": bool(outcome.get("applied")), "response": response}

    def _author_portrait(self, group: AuthorGroup) -> dict[str, str | None] | None:
        """O retrato do autor, do ficheiro dos retratos (AUTHOR_PORTRAITS_PATH); None
        sem ficheiro ou sem retrato para este autor."""
        store = getattr(self, "_author_portrait_store", None)
        if store is None:
            store = self._author_portrait_store = AuthorPortraitStore(self.settings.author_portraits_path_resolved)
        try:
            return store.portrait_for(list(group.ids))
        except Exception as exc:  # noqa: BLE001
            log_event(logger, logging.WARNING, "chat.author_card.portrait_error", error=exc)
            return None

    async def _author_in_tour_count(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        group: AuthorGroup,
        response: ChatMessageResponse,
    ) -> int:
        """Quantas peças do autor a visita sabe mostrar: as que têm alvo de «Ver
        na tour», com o critério dos cartões (_resolve_navigation_targets:
        hotspots do mapa dos POIs e peças localizadas offline no panorama).

        O campo in_tour do índice não entra: está desatualizado
        e a ficha dizia «1 nesta visita» por cima
        de quatro cartões com «Ver na tour».

        Nunca é menor do que o número de cartões do autor que a própria
        resposta traz com alvo: esses contam sempre, mesmo que a leitura das
        peças do autor falhe ou venha incompleta."""

        def norm(value: Any) -> str:
            return str(value or "").strip().casefold()

        ids = set(group.ids)
        own_cards = [norm(card.inventory_number) for card in response.artifact_results if ids.intersection(card.creator_ids or [])]
        with_target = {norm(target.inventory_id) for target in response.navigation_targets}
        navigable = {inventory for inventory in own_cards if inventory and inventory in with_target}
        try:
            inventories = await self.opensearch_gateway.fetch_inventories_by_creator_ids(
                museum_slug=museum_slug, museum_id=museum_id, creator_ids=list(group.ids)
            )
        except Exception as exc:  # noqa: BLE001
            log_event(logger, logging.WARNING, "chat.author_card.inventories_error", error=exc)
            inventories = []
        # Uma peça de cada vez: num pedido com várias, o limite de alvos de
        # resolve_targets pode deixar de fora as últimas.
        for inventory in [*inventories, *own_cards]:
            key = norm(inventory)
            if not key or key in navigable:
                continue
            if self._resolve_navigation_targets(
                museum_slug=museum_slug, museum_id=museum_id, docs=[{"inventory_number": inventory}]
            ):
                navigable.add(key)
        return len(navigable)

    async def _handle_message_routed(
        self,
        payload: ChatMessageRequest,
        *,
        status_cb: StatusCallback | None = None,
    ) -> ChatMessageResponse:
        """Decide primeiro o destino da peça selecionada (se o pedido a traz):
        um pedido independente segue sem ela e a resposta avisa o widget."""
        metadata = payload.metadata if isinstance(payload.metadata, dict) else None
        selected = self._selected_artifact_from_metadata(metadata)
        # «Apontar e perguntar»: o toque no panorama traz metadata.point; a peça
        # decide-se pela imagem, nunca pelo texto («O que é isto?»). Qualquer
        # outra intenção (por exemplo a de um frontend antigo em cache) segue
        # como uma mensagem normal.
        if bool(getattr(self.settings, "POINT_AND_ASK_ENABLED", False)):
            intent = self._metadata_intent(metadata)
            if intent == "point_and_ask":
                point_request = PointRequest.parse((metadata or {}).get("point"))
                if point_request is not None:
                    from app.services.point_flow import answer_point_and_ask

                    return await answer_point_and_ask(self, payload, point_request, status_cb=status_cb)
                log_event(logger, logging.WARNING, "chat.point.invalid_metadata", intent=intent)
        # «Ver na tour»: o frontend diz a intenção e a peça; não há nada a
        # decidir nem a pesquisar. Antes da libertação automática, que veria
        # «Sapatos (par)/Feminino (4270)» como uma pesquisa nova.
        if isinstance((metadata or {}).get("route_stop"), dict) and (
            not selected or self._metadata_intent(metadata) != "describe_artifact"
        ):
            # Paragem de um percurso sem selected_artifact/intent (o frontend chegou só com
            # route_stop e o texto do pedido original): a peça vem do percurso guardado.
            from app.services.route_planning.service import selected_from_route_stop

            resolved = selected_from_route_stop(self, metadata)
            if resolved is not None:
                selected = resolved
                metadata = {**(metadata or {}), "intent": "describe_artifact"}
        if selected and self._metadata_intent(metadata) == "describe_artifact":
            prompt_builder = None
            if isinstance((metadata or {}).get("route_stop"), dict):
                # Narração de uma paragem do percurso: o mesmo fluxo, com o prompt
                # da paragem (tema, posição, transição, observações do VLM).
                from app.services.route_planning.service import log_route_stop_narrated, route_stop_prompt_builder

                prompt_builder = route_stop_prompt_builder(
                    self, metadata=metadata, selected=selected, language=payload.language, museum_name=payload.museum_name
                )
                await log_route_stop_narrated(self, metadata=metadata, conversation_id=payload.conversation_id)
            return await self._answer_describe_artifact(
                payload, selected=selected, status_cb=status_cb, prompt_builder=prompt_builder
            )
        # Percursos temáticos: intenção explícita do widget
        # ou por regras («faz-me um percurso sobre…»). Antes da peça selecionada
        # e do router: o pedido não é uma pesquisa.
        if (
            (payload.response_format is None or payload.response_format.type == "text")
            and not self._room_request_precedes_route(payload, metadata)
        ):
            from app.services.route_planning.service import maybe_answer_route

            route_response = await maybe_answer_route(self, payload, status_cb=status_cb)
            if route_response is not None:
                return route_response
        status: str | None = None
        subject: dict[str, Any] | None = None
        if not selected:
            # peça implícita: o modelo diz de que peça do ecrã fala a mensagem; as regras ficam como rede
            subject = await self._resolve_implicit_artifact_with_model(
                payload.message, metadata, museum_slug=payload.museum_slug, museum_id=payload.museum_id,
                conversation_id=payload.conversation_id,
            )
            log_event(
                logger, logging.INFO, "chat.implicit_artifact.decision",
                resolved_by=(subject or {}).get("resolved_by"),
                artifact_id=(subject or {}).get("artifact_id"),
                visible=len((metadata or {}).get("visible_artifacts") or []),
                has_context=bool((metadata or {}).get("context_artifact")),
            )
            if subject:
                kept = dict(metadata or {})
                kept["selected_artifact_id"] = subject["artifact_id"]
                kept["selected_artifact"] = {
                    "artifact_id": subject["artifact_id"],
                    "inventory_number": subject.get("inventory_number"),
                    "title": subject.get("title"),
                    "source": f"implicit_{subject['resolved_by']}",
                }
                update: dict[str, Any] = {"metadata": kept}
                if subject["resolved_by"] in {"ordinal", "inventory", "title", "model"}:
                    # «E o segundo?» chega ao LLM à letra e ele não sabe que «o
                    # segundo» é esta peça: diz-se qual é, na própria pergunta.
                    label = " ".join(
                        part for part in (
                            f"«{subject['title']}»" if subject.get("title") else None,
                            f"({subject['inventory_number']})" if subject.get("inventory_number") else None,
                        ) if part
                    )
                    if label:
                        english = normalize_language(payload.language) == "en"
                        note = f"(I mean the object {label})" if english else f"(refiro-me à peça {label})"
                        update["message"] = f"{(payload.message or '').rstrip()} {note}"
                payload = payload.model_copy(update=update)
        else:
            # peça selecionada: um pedido que não é sobre ela liberta-a
            decision = self._selected_artifact_decision(
                payload.message, museum_slug=payload.museum_slug, museum_id=payload.museum_id
            )
            status = "released" if decision == "release" else "used"
            log_event(
                logger, logging.INFO, "chat.selected_artifact.decision",
                decision=decision, selected_artifact_id=selected.get("artifact_id"),
            )
            if decision == "release":
                kept = {
                    k: v for k, v in (metadata or {}).items()
                    if k not in {"selected_artifact", "selected_artifact_id", "selected_context_mode"}
                }
                kept["released_selected_artifact_id"] = selected.get("artifact_id")
                payload = payload.model_copy(update={"metadata": kept})
        response = await self._handle_message_with_selection(payload, status_cb=status_cb)
        if status is not None:
            response.selected_artifact_status = status  # type: ignore[assignment]
        if subject:
            response.subject_artifact = ChatSubjectArtifact(
                artifact_id=subject["artifact_id"],
                inventory_number=subject.get("inventory_number"),
                title=subject.get("title"),
                resolved_by=subject["resolved_by"],
                context_source=subject.get("context_source"),
            )
        return response

    _OPENING_GREETING = re.compile(
        r"^\s*(?:ol[áa]|boas|bom dia|boa tarde|boa noite|hello|hi)"
        r"(?:[,!.:]\s*(?:(?:veja|repare|observe|olhe|look at|look|see)\s+)?|\s+(?:veja|repare|observe|olhe|look at|look|see)\s+)",
        re.IGNORECASE,
    )

    @classmethod
    def _strip_opening_greeting(cls, text: str) -> str:
        """«Olá, veja a Fuga…» → «A Fuga…»: a apresentação de uma peça começa
        pela peça, mesmo quando o modelo cumprimenta por hábito."""
        stripped = cls._OPENING_GREETING.sub("", text or "", count=1)
        if stripped == (text or "") or not stripped:
            return text or ""
        return stripped[0].upper() + stripped[1:]

    def _room_request_precedes_route(self, payload: ChatMessageRequest, metadata: dict[str, Any] | None) -> bool:
        """O pedido é o nome completo de uma sala da visita e mais nada («Leva-me à
        Capela das Albertas»), por isso segue para a resposta das salas em vez de
        criar um percurso. Qualquer palavra a mais («faz um percurso pela Capela
        das Albertas»), um nome só meio dito ou a intenção explícita do widget
        deixam o pedido com os percursos.
        """
        if self._metadata_intent(metadata) == "plan_route":
            return False
        room_query = self._match_tour_room_query(
            payload.message, museum_slug=payload.museum_slug, museum_id=self._resolve_museum_id(payload)
        )
        return bool(
            room_query and room_query.get("kind") in {"room", "choices"} and room_query.get("full_match")
        )

    @staticmethod
    def _metadata_intent(metadata: dict[str, Any] | None) -> str | None:
        """Intenção explícita enviada pelo frontend (metadata.intent), se houver."""
        if not isinstance(metadata, dict):
            return None
        intent = str(metadata.get("intent") or "").strip().lower()
        return intent or None

    async def _answer_describe_artifact(
        self,
        payload: ChatMessageRequest,
        *,
        selected: dict[str, str | None],
        status_cb: StatusCallback | None = None,
        fast_path: str = "describe_artifact",
        log_extra: dict[str, Any] | None = None,
        prompt_subject: str | None = None,
        uncertain_percent: int | None = None,
        prompt_builder: Callable[[str], str] | None = None,
    ) -> ChatMessageResponse:
        """Intenção «describe_artifact».

        O visitante carregou em «Ver na tour» e está a olhar para a peça: a
        ficha vai buscar-se pelo artifact_id (pelo n.º de inventário se o id
        já não existir) e o LLM apresenta-a com um prompt próprio. Só essa
        peça sai nos cartões; nunca há pesquisa. O «Apontar e perguntar»
        reutiliza-o com `fast_path="point_and_ask"` e o seu `log_extra`.
        """
        conversation_id = payload.conversation_id or str(uuid4())
        requested_format = payload.response_format or ResponseFormatObject(type="text")
        query_id = str(uuid4())
        request_started_at = time.monotonic()
        state = self.session_store.load_or_create(
            conversation_id=conversation_id,
            museum_slug=payload.museum_slug,
        )
        language = self._sync_state_language(state, payload.language)
        self.session_store.append_turn(state, role="user", text=payload.message)
        await self._emit_status(status_cb, "status.analyzing_request", language=language)

        artifact_id = str(selected.get("artifact_id") or "").strip()
        inventory_number = str(selected.get("inventory_number") or "").strip()
        museum_slug = str(selected.get("museum_slug") or payload.museum_slug).strip() or payload.museum_slug
        museum_id = str(selected.get("museum_id") or self._resolve_museum_id(payload) or "").strip() or None
        museum_name = str(selected.get("museum_name") or payload.museum_name or "").strip() or payload.museum_name
        log_event(
            logger,
            logging.INFO,
            "chat.message.route",
            conversation_id=conversation_id,
            query_id=query_id,
            mode="rag",
            intent="describe_artifact",
            fast_path=fast_path,
            selected_artifact_id=artifact_id,
        )

        retrieval_started_at = time.monotonic()
        docs: list[dict[str, object]] = []
        try:
            docs = await self.opensearch_gateway.fetch_artifacts_by_ids(
                museum_slug=museum_slug,
                museum_id=museum_id,
                artifact_ids=[artifact_id],
                top_k=1,
            )
        except Exception as exc:
            log_event(logger, logging.WARNING, "chat.describe_artifact.fetch.error", error=exc)
        if not docs and inventory_number:
            try:
                docs = await self.opensearch_gateway.fetch_artifacts_by_inventory_numbers(
                    museum_slug=museum_slug,
                    museum_id=museum_id,
                    inventory_numbers=[inventory_number],
                    top_k=1,
                )
            except Exception as exc:
                log_event(logger, logging.WARNING, "chat.describe_artifact.fetch.error", error=exc)
        docs = docs[:1]
        retrieval_latency_ms = (time.monotonic() - retrieval_started_at) * 1000

        reply = ""
        status = "ok"
        error: str | None = None
        llm_response = None
        llm_latency_ms: float | None = None
        grounding_report = None
        if not docs:
            reply = translate("message.describe_artifact_not_found", language)
        else:
            card_context = self._format_docs_compact(docs=docs, description_chars=900)
            if prompt_builder is not None:
                # paragem de um percurso temático: prompt próprio, mesmas regras do cartão
                prompt = prompt_builder(card_context)
            else:
                prompt = build_describe_artifact_prompt(
                    museum_name=museum_name,
                    user_message=prompt_subject or payload.message,
                    card_context=card_context,
                    language=language,
                    uncertain_percent=uncertain_percent,
                )
            self._rag_debug_json(
                "rag.final_prompt",
                {
                    "conversation_id": conversation_id,
                    "query_id": query_id,
                    "intent": "describe_artifact",
                    "final_prompt_chars": len(prompt),
                },
            )
            await self._emit_status(status_cb, "status.generating_final_answer", language=language)
            llm_started_at = time.monotonic()
            try:
                llm_response = await self._generate_final_answer_with_context_retries(
                    initial_message=prompt,
                    response_format=requested_format,
                    system_prompt=self._final_system_prompt(payload.system_prompt, language),
                    model_override=payload.model_override,
                    visible_result_count=0,
                    build_message_for_result_count=lambda _n: prompt,
                    stream_cb_factory=self._final_answer_stream_factory(
                        status_cb, requested_format, query_id=query_id
                    ),
                )
                reply = self._strip_opening_greeting(
                    self._sanitize_assistant_reply(llm_response.text, docs=docs, language=language)
                )
            except LLMServiceError as exc:
                log_event(
                    logger, logging.ERROR, "chat.message.llm.error",
                    conversation_id=conversation_id, query_id=query_id, error=exc,
                )
                reply = translate("error.llm_unavailable", language, error=str(exc))
                status, error = "error", str(exc)
            llm_latency_ms = (time.monotonic() - llm_started_at) * 1000
            if llm_response is not None:
                grounding_report = self._grounding_report(
                    reply=reply, docs=docs, conversation_id=conversation_id, query_id=query_id,
                    user_message=payload.message,
                )

        artifact_results = await self._build_artifact_results(
            museum_slug=museum_slug, museum_id=museum_id, artifact_docs=docs,
        ) if docs else []
        image_matches: list[ImageMatchResult] = []
        navigation_targets: list[TourNavigationTarget] = []
        if docs:
            try:
                image_hits = await self.opensearch_gateway.fetch_images_by_artifact_ids(
                    museum_slug=museum_slug,
                    museum_id=museum_id,
                    artifact_ids=[str(docs[0].get("artifact_id") or artifact_id)],
                    per_artifact=1,
                    max_total=1,
                )
            except Exception as exc:
                log_event(logger, logging.WARNING, "chat.message.thumbnail_fetch.error", error=exc)
                image_hits = []
            image_matches = self._build_image_matches(image_hits=image_hits, artifact_docs=docs)
            navigation_targets = self._resolve_navigation_targets(
                museum_slug=museum_slug, museum_id=museum_id, docs=docs,
            )
            image_matches = self._enrich_image_matches(
                context="text",
                conversation_id=conversation_id,
                museum_slug=museum_slug,
                image_matches=image_matches,
                artifact_results=artifact_results,
                navigation_targets=navigation_targets,
            )

        router_decision: dict[str, object] = {
            "mode": "rag",
            "intent": "describe_artifact",
            "rewritten_query": payload.message,
            "needs_retrieval": False,
            "reason": "frontend_intent_describe_artifact",
            "is_follow_up": False,
            "use_history_for_query": False,
            "use_history_for_answer": False,
            "carry_filters": False,
            "carry_sort": False,
            "filters_delta": {},
            "sort_delta": {},
        }
        state.filters = {}
        state.sort = {}
        self._apply_router_decision_to_state(state=state, router_decision=router_decision)
        self._update_last_result_ids(state=state, artifact_docs=docs, preserve_existing_when_empty=False)
        self.session_store.append_turn(state, role="assistant", text=reply)
        self._update_rolling_summary(
            state=state,
            latest_user_message=payload.message,
            latest_assistant_message=reply,
            router_decision=router_decision,
        )
        self.session_store.save(state)
        await self._emit_status(status_cb, "status.answer_ready", language=language)

        total_ms = (time.monotonic() - request_started_at) * 1000
        search_scope = self._build_search_scope(
            current_museum_slug=payload.museum_slug,
            current_museum_id=self._resolve_museum_id(payload),
            current_museum_name=payload.museum_name,
            search_museum_slug=museum_slug,
            search_museum_id=museum_id,
            search_museum_name=museum_name,
        )
        await self._emit_query_log(
            payload=payload,
            conversation_id=conversation_id,
            query_id=query_id,
            language=language,
            raw_query=(payload.message or "").strip(),
            resolved_query=(payload.message or "").strip(),
            lexical_query=None,
            embedding_query=None,
            route="rag",
            retrieval_mode=fast_path,
            filters_applied={
                "filters": {"artifact_id": artifact_id} if artifact_id else {},
                "sort": {},
                "selected_artifact": dict(selected),
                "selected_context_mode": "describe_artifact",
                "target_museum": search_scope.model_dump(mode="json"),
            },
            boosts_applied={},
            retrieved_artifacts=self._log_retrieved_artifact_entries(docs, source="describe_artifact"),
            shown_artifacts=self._log_shown_artifact_entries(artifact_results),
            navigation_targets=self._log_navigation_target_entries(
                navigation_targets=navigation_targets,
                artifact_results=artifact_results,
            ),
            latency_retrieval_ms=retrieval_latency_ms,
            latency_llm_ms=llm_latency_ms,
            latency_total_ms=total_ms,
            status=status,
            error=error,
            opensearch_query=None,
            extra={
                "fast_path": fast_path,
                "artifact_found": bool(docs),
                "llm_finish_reason": getattr(llm_response, "finish_reason", None),
                "llm_usage": getattr(llm_response, "usage", None),
                "llm_endpoint": getattr(llm_response, "endpoint", None),
                "grounding": grounding_report,
                **(log_extra or {}),
            },
        )
        log_event(
            logger,
            logging.INFO,
            "chat.message.finish",
            conversation_id=conversation_id,
            query_id=query_id,
            status=status,
            fast_path=fast_path,
            shown_artifacts=len(artifact_results),
            duration_ms=round(total_ms, 1),
        )
        return ChatMessageResponse(
            conversation_id=conversation_id,
            query_id=query_id,
            response_format=requested_format,
            reply=reply,
            model_hint=(
                getattr(llm_response, "model", None) or "deterministic:describe_artifact"
            ),
            image_matches=image_matches,
            artifact_results=artifact_results,
            navigation_targets=navigation_targets,
            selected_artifact_status="used",
            results_page=1,
            results_page_size=max(len(artifact_results), 1),
            results_total=len(artifact_results),
            results_has_more=False,
            results_request_id=None,
            search_scope=search_scope,
        )

    @staticmethod
    def _artifact_refs(raw: Any, limit: int = 60) -> list[dict[str, str | None]]:
        refs: list[dict[str, str | None]] = []
        for item in (raw if isinstance(raw, list) else [raw])[:limit]:
            if not isinstance(item, dict):
                continue
            artifact_id = str(item.get("artifact_id") or "").strip()
            if not artifact_id:
                continue
            refs.append({
                "artifact_id": artifact_id,
                "inventory_number": str(item.get("inventory_number") or "").strip() or None,
                "title": str(item.get("title") or "").strip() or None,
                "source": str(item.get("source") or "").strip() or None,
            })
        return refs

    def _implicit_request_is_independent(
        self, message: str, tokens: list[str], *, museum_slug: str, museum_id: str | None
    ) -> bool:
        """Pedidos que não são sobre peça nenhuma do ecrã: «onde estou?», uma sala da
        visita, uma saudação. Têm resposta própria noutro sítio."""
        try:
            return bool(
                self._is_tour_location_query(message)
                or self._match_tour_room_query(message, museum_slug=museum_slug, museum_id=museum_id) is not None
                or (self._is_obvious_greeting_or_smalltalk(message)
                    and not any(t in _SELECTED_INTERROGATIVES for t in tokens))
            )
        except Exception:  # pragma: no cover - deteção auxiliar; nunca bloqueia
            return True

    _IMPLICIT_STEPS = frozenset({"ordinal", "inventory", "title", "context"})

    def _resolve_implicit_artifact(
        self,
        message: str,
        metadata: dict[str, Any] | None,
        *,
        museum_slug: str,
        museum_id: str | None,
        steps: frozenset[str] = _IMPLICIT_STEPS,
    ) -> dict[str, Any] | None:
        """A peça de que a mensagem fala, sem o visitante a ter escolhido.

        1. referência explícita a um cartão visível: ordinal («o segundo»), n.º
           de inventário («e o 5622?») ou nome com determinante («o retrato de
           família é de quando?»);
        2. sem referência, uma pergunta sem assunto próprio («de que é feito?»,
           «quem o usava?», «peças parecidas») vai para o contexto que o widget
           manda: o hotspot aberto na visita ou o primeiro resultado;
        3. tudo o resto (nova pesquisa, «onde estou?», zonas, saudação) segue
           sem peça. Tudo por regras.
        """
        metadata = metadata if isinstance(metadata, dict) else {}
        visible = self._artifact_refs(metadata.get("visible_artifacts"))
        contexts = self._artifact_refs(metadata.get("context_artifact"), limit=1)
        context = contexts[0] if contexts else None
        if not visible and not context:
            return None
        folded = self._fold_query_text(message)
        tokens = folded.split()
        if not tokens:
            return None
        if self._implicit_request_is_independent(message, tokens, museum_slug=museum_slug, museum_id=museum_id):
            return None

        def pick(ref: dict[str, str | None], how: str) -> dict[str, Any]:
            return {**ref, "resolved_by": how, "context_source": ref.get("source") if how == "context" else None}

        if visible:
            # 1a. ordinal
            for index, token in enumerate(tokens if "ordinal" in steps else []):
                position = _ORDINAL_WORDS.get(token)
                if position is None and token.isdigit() and 0 < int(token) <= 20 and index + 1 < len(tokens) and tokens[index + 1] in {"o", "a"} and index > 0 and tokens[index - 1] in _REFERENCE_DETERMINERS:
                    position = int(token) - 1  # «o 2.º» -> «o 2 o»
                if position is None:
                    continue
                if -len(visible) <= position < len(visible):
                    return pick(visible[position], "ordinal")
            # 1b. n.º de inventário de um cartão visível
            for ref in (visible if "inventory" in steps else []):
                inventory = self._fold_query_text(ref.get("inventory_number") or "")
                if not inventory:
                    continue
                inv_tokens = inventory.split()
                for start in range(len(tokens) - len(inv_tokens) + 1):
                    if tokens[start:start + len(inv_tokens)] != inv_tokens:
                        continue
                    before = tokens[start - 1] if start > 0 else ""
                    alone = len(tokens) <= len(inv_tokens) + 1
                    if alone or before in _REFERENCE_DETERMINERS or before in {"inventario", "numero", "n", "peca", "objeto", "e"}:
                        return pick(ref, "inventory")
            # 1c. nome do cartão a seguir a um determinante («o retrato de família»)
            if "title" in steps and not any(t in _REFERENCE_SEARCH_VERBS for t in tokens):
                # o nome principal tem de vir a seguir a um determinante; entre os
                # cartões que batem, ganha o que partilha mais palavras do título
                # («o vestido de criança» -> Vestido/Criança, não o primeiro vestido)
                message_tokens = set(tokens)
                best: tuple[int, int] | None = None
                for position, ref in enumerate(visible):
                    title_tokens = self._fold_query_text(ref.get("title") or "").split()
                    if not title_tokens:
                        continue
                    head = title_tokens[0]
                    if not any(tokens[i] == head and tokens[i - 1] in _REFERENCE_DETERMINERS for i in range(1, len(tokens))):
                        continue
                    score = len({t for t in title_tokens if len(t) > 2} & message_tokens)
                    if best is None or score > best[0]:
                        best = (score, position)
                if best is not None:
                    return pick(visible[best[1]], "title")

        # 2. pergunta sem assunto próprio -> contexto (hotspot aberto / primeiro resultado).
        # Mais exigente do que com uma peça escolhida à mão: qualquer palavra de
        # conteúdo que não seja do título dessa peça faz dela uma pergunta com
        # assunto próprio («quem foi o marquês de Angeja?»). Exceção: sim/não
        # sobre a peça («é de seda?», «foi usado por homens?»).
        if not context or "context" not in steps:
            return None
        decision = self._selected_artifact_decision(message, museum_slug=museum_slug, museum_id=museum_id)
        if decision == "similar":
            return pick(context, "context")
        if decision != "about":
            return None
        # Hotspot aberto na visita: o visitante está a olhar para a peça, e ela
        # tem prioridade. Vale a regra da peça escolhida à mão: só um pedido
        # independente (nova pesquisa, «onde estou?», zonas, saudação) a larga.
        if (context.get("source") or "") == "tour_hotspot":
            return pick(context, "context")
        first_raw = (message or "").strip().split(" ", 1)[0].strip("¿¡\"'«").casefold()
        if first_raw in {"é", "era", "foi", "será", "está", "estava", "is", "was", "does", "did"}:
            return pick(context, "context")
        context_title = set(self._fold_query_text(context.get("title") or "").split())
        is_attribute = lambda t: any(t.startswith(stem) for stem in _SELECTED_ATTRIBUTE_STEMS)  # noqa: E731
        content = [
            t for t in tokens
            if t not in _SELECTED_FILLER_WORDS and t not in _SELECTED_SEARCH_VERBS
            and t not in _SELECTED_INTERROGATIVES and t not in _SELECTED_REFERENCE_WORDS
            and t not in _REFERENCE_DETERMINERS and t not in context_title and not is_attribute(t)
            and t not in _SELECTED_GENERIC_NOUNS
        ]
        return None if content else pick(context, "context")

    # ----- Peça implícita pelo modelo ----- #

    _IMPLICIT_MODEL_MAX_ENTITIES = 22
    _IMPLICIT_MODEL_MAX_SETS = 3
    _IMPLICIT_MODEL_SET_MEMBERS = 12

    async def _implicit_entities(
        self,
        visible: list[dict[str, str | None]],
        *,
        museum_slug: str,
        museum_id: str | None,
        conversation_id: str | None,
    ) -> list[dict[str, Any]]:
        """As peças que o ecrã mostra, pela ordem: os cartões visíveis e, a seguir ao
        primeiro cartão de cada conjunto, as outras peças desse conjunto (o frontend
        mostra-as por baixo do cartão mas só envia o cartão). Os conjuntos saem dos
        cartões que a conversa guardou; as peças de cada conjunto leem-se uma vez por
        conversa. Sem conversa guardada, ficam só os cartões."""
        state = self.session_store.get(conversation_id) if conversation_id else None
        stored: dict[str, dict[str, Any]] = {}
        cache: dict[str, list[dict[str, str | None]]] = {}
        if state is not None:
            snapshots = getattr(state, "paged_results_by_request_id", None)
            cards = [card for snapshot in (snapshots.values() if isinstance(snapshots, dict) else []) for card in (snapshot.get("artifact_results") or [])]
            for card in [*cards, *(getattr(state, "last_paged_artifact_results", None) or [])]:
                if isinstance(card, dict) and card.get("artifact_id"):
                    stored[str(card["artifact_id"])] = card
            cache = getattr(state, "implicit_set_members", None)
            if not isinstance(cache, dict):
                cache = {}
                state.implicit_set_members = cache  # type: ignore[attr-defined]
        entities: list[dict[str, Any]] = []
        listed = {str(ref.get("artifact_id") or "") for ref in visible}
        seen_sets: set[str] = set()
        for ref in visible:
            card = stored.get(str(ref.get("artifact_id") or "")) or {}
            set_ids = [str(value).strip() for value in (card.get("set_ids") or []) if str(value or "").strip()]
            set_names = [str(value or "").strip() for value in (card.get("sets") or [])]
            set_name = (set_names[0] or None) if set_ids and set_names else None
            entities.append({**ref, "set_name": set_name})
            if not set_ids or set_ids[0] in seen_sets or len(seen_sets) >= self._IMPLICIT_MODEL_MAX_SETS:
                continue
            set_id = set_ids[0]
            seen_sets.add(set_id)
            members = cache.get(set_id)
            if members is None:
                docs, _total = await self.opensearch_gateway.fetch_artifacts_by_entity(
                    tipo="conjunto", entity_id=set_id, museum_slug=museum_slug, museum_id=museum_id,
                    top_k=self._IMPLICIT_MODEL_SET_MEMBERS,
                )
                members = [
                    {
                        "artifact_id": str(doc.get("artifact_id") or "").strip(),
                        "inventory_number": self._doc_inventory(doc) or None,
                        "title": str(doc.get("title") or "").strip() or None,
                        "source": None,
                    }
                    for doc in docs
                    if str(doc.get("artifact_id") or "").strip()
                ]
                cache[set_id] = members
            for member in members:
                if member["artifact_id"] in listed:
                    continue
                listed.add(member["artifact_id"])
                entities.append({**member, "set_name": set_name, "set_member": True})
        if state is not None:
            self.session_store.save(state)
        return entities

    def _implicit_entity_from_answer(
        self, answer: Any, entities: list[dict[str, Any]], open_piece: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """A peça que o modelo apontou: pela letra ou, se respondeu com ele, pelo n.º de inventário."""
        text = str(answer or "").strip().strip(")").strip()
        if not text:
            return None
        if open_piece is not None and text.upper() == IMPLICIT_ARTIFACT_OPEN_LETTER:
            return open_piece
        if len(text) == 1 and text.upper() in IMPLICIT_ARTIFACT_LETTERS[: len(entities)]:
            return entities[IMPLICIT_ARTIFACT_LETTERS.index(text.upper())]
        folded = self._fold_query_text(text)
        if folded:
            same = [
                entity for entity in [*entities, *([open_piece] if open_piece is not None else [])]
                if self._fold_query_text(entity.get("inventory_number") or "") == folded
            ]
            if len(same) == 1:
                return same[0]
        return None

    async def _resolve_implicit_artifact_with_model(
        self,
        message: str,
        metadata: dict[str, Any] | None,
        *,
        museum_slug: str,
        museum_id: str | None,
        conversation_id: str | None,
    ) -> dict[str, Any] | None:
        """A peça de que a mensagem fala, com o modelo a dizer qual é quando a mensagem a nomeia.

        1. A posição no ecrã («o segundo», só entre os cartões) e o n.º de inventário
           (também das peças dos conjuntos) são procuras exatas: ficam nas regras.
        2. Senão, o modelo de pré-processamento vê a lista das peças mostradas, com as
           dos conjuntos, e diz de qual fala a mensagem, ou de nenhuma
           (build_implicit_artifact_prompt). Uma mensagem com verbo de pesquisa
           («procura…», «mostra…») não lhe chega: é uma pesquisa.
        3. Se o modelo não aponta nenhuma, ou falha, valem as regras de hoje: nome a
           seguir a um determinante e pergunta sem assunto próprio (peça em foco).

        A parte «é uma pergunta sobre a peça em foco ou uma pesquisa?» fica nas regras
        porque, medida, o modelo decide-a pior (docs/peca-implicita-pelo-modelo.md)."""
        metadata = metadata if isinstance(metadata, dict) else {}
        visible = self._artifact_refs(metadata.get("visible_artifacts"))
        contexts = self._artifact_refs(metadata.get("context_artifact"), limit=1)
        context = contexts[0] if contexts else None
        if not visible and not context:
            return None
        tokens = self._fold_query_text(message).split()
        if not tokens or self._implicit_request_is_independent(message, tokens, museum_slug=museum_slug, museum_id=museum_id):
            return None

        def by_rules(refs: list[dict[str, Any]], steps: frozenset[str], with_context: bool = False) -> dict[str, Any] | None:
            return self._resolve_implicit_artifact(
                message,
                {"visible_artifacts": refs, "context_artifact": metadata.get("context_artifact") if with_context else None},
                museum_slug=museum_slug, museum_id=museum_id, steps=steps,
            )

        try:
            entities = await self._implicit_entities(
                visible, museum_slug=museum_slug, museum_id=museum_id, conversation_id=conversation_id
            )
        except Exception as exc:  # noqa: BLE001
            log_event(logger, logging.WARNING, "chat.implicit_artifact.sets_error", error=exc)
            entities = [{**ref, "set_name": None} for ref in visible]
        refs = [{key: entity.get(key) for key in ("artifact_id", "inventory_number", "title", "source")} for entity in entities]
        exact = by_rules(visible, frozenset({"ordinal"})) or by_rules(refs, frozenset({"inventory"}))
        if exact:
            return exact

        listed_ids = {entity["artifact_id"] for entity in entities}
        open_piece = context if context is not None and context["artifact_id"] not in listed_ids else None
        if (
            (entities or open_piece is not None)
            and len(entities) <= self._IMPLICIT_MODEL_MAX_ENTITIES
            and not any(token in _REFERENCE_SEARCH_VERBS for token in tokens)
        ):
            answer: Any = None
            how_many: Any = None
            named: Any = None
            try:
                llm_response = await asyncio.wait_for(
                    self.preprocess_llm_service.generate(
                        step="peca_implicita",
                        message=build_implicit_artifact_prompt(entities=entities, open_piece=open_piece, message=(message or "").strip()),
                        response_format=ResponseFormatObject(type="json_object"),
                        system_prompt=None,
                        model_override=None,
                        max_tokens=90,  # a resposta leva o nome que a mensagem diz
                    ),
                    timeout=4.0,
                )
                data = llm_response.parsed_json
                if isinstance(data, dict):
                    answer, how_many, named = data.get("peca"), data.get("fala_de"), data.get("nome")
            except Exception as exc:  # noqa: BLE001
                log_event(logger, logging.WARNING, "chat.implicit_artifact.model_error", error=exc)
            chosen = self._implicit_entity_from_answer(answer, entities, open_piece)
            log_event(
                logger, logging.INFO, "chat.implicit_artifact.model",
                conversation_id=conversation_id, answer=answer, how_many=how_many, named=str(named or "")[:80], listed=len(entities),
                set_members=sum(1 for entity in entities if entity.get("set_member")),
                artifact_id=(chosen or {}).get("artifact_id"),
            )
            if chosen is not None:
                return {
                    "artifact_id": chosen["artifact_id"],
                    "inventory_number": chosen.get("inventory_number"),
                    "title": chosen.get("title"),
                    "source": chosen.get("source"),
                    "resolved_by": "model",
                    "context_source": chosen.get("source") if chosen is open_piece else None,
                }
        return by_rules(refs, self._IMPLICIT_STEPS, with_context=True)

    def _selected_artifact_decision(self, message: str, *, museum_slug: str, museum_id: str | None) -> str:
        """"about" (pergunta sobre a peça), "similar" (parte dela: «outras
        parecidas») ou "release" (pedido independente: nova pesquisa, «onde
        estou?», zonas da visita, saudação)."""
        folded = self._fold_query_text(message)
        tokens = folded.split()
        if not tokens:
            return "about"
        if self._selected_artifact_context_mode(message) == "anchored_similarity":
            return "similar"
        if any(t in _SELECTED_REFERENCE_WORDS for t in tokens):
            return "about"
        try:
            if (
                self._is_tour_location_query(message)
                # «O que é?» com uma peça em foco é sobre ela, não small talk:
                # só conta como conversa se não houver interrogativo
                or (self._is_obvious_greeting_or_smalltalk(message)
                    and not any(t in _SELECTED_INTERROGATIVES for t in tokens))
                or any(re.fullmatch(p, _SMALLTALK_PREFIX.sub("", folded)) for p in _SMALLTALK_PATTERNS)
                or self._match_tour_room_query(message, museum_slug=museum_slug, museum_id=museum_id) is not None
            ):
                return "release"
        except Exception:  # pragma: no cover - deteção auxiliar; nunca bloqueia
            pass
        is_attribute = lambda t: any(t.startswith(stem) for stem in _SELECTED_ATTRIBUTE_STEMS)  # noqa: E731
        content = [
            t for t in tokens
            if t not in _SELECTED_FILLER_WORDS and t not in _SELECTED_SEARCH_VERBS
            and t not in _SELECTED_INTERROGATIVES and not is_attribute(t)
            and t not in _SELECTED_GENERIC_NOUNS
        ]
        has_attribute = any(is_attribute(t) for t in tokens)
        has_search_verb = any(t in _SELECTED_SEARCH_VERBS for t in tokens)
        if has_search_verb:
            # «mostra-me mais detalhes» é sobre a peça; «encontra chapéus» não
            return "release" if content else "about"
        # «É de seda?», «era usado por homens?»: pergunta de sim/não sobre a peça
        # (o «é» perde o acento ao normalizar e confunde-se com «e chapéus?»)
        first_raw = (message or "").strip().split(" ", 1)[0].strip("¿¡\"'«").casefold()
        if first_raw in {"é", "era", "foi", "será", "está", "estava", "is", "was", "does", "did", "has"}:
            return "about"
        if tokens[0] in _SELECTED_INTERROGATIVES or (len(tokens) > 1 and tokens[1] in _SELECTED_INTERROGATIVES):
            # «de que é feito?», «quem o usava?»; «que vestidos de noiva?» traz assunto próprio
            return "release" if (content and not has_attribute) else "about"
        # frase solta: «conta-me a história» é da peça; «peças do século XIX» é pesquisa
        return "release" if content else "about"

    async def _handle_message_with_selection(
        self,
        payload: ChatMessageRequest,
        *,
        status_cb: StatusCallback | None = None,
    ) -> ChatMessageResponse:
        conversation_id = payload.conversation_id or str(uuid4())
        requested_format = payload.response_format or ResponseFormatObject(type="text")
        query_id = str(uuid4())
        request_started_at = time.monotonic()
        retrieval_latency_ms: float | None = None
        llm_latency_ms: float | None = None

        state = self.session_store.load_or_create(
            conversation_id=conversation_id,
            museum_slug=payload.museum_slug,
        )
        language = self._sync_state_language(state, payload.language)
        self.session_store.append_turn(state, role="user", text=payload.message)
        log_event(
            logger,
            logging.INFO,
            "chat.message.start",
            conversation_id=conversation_id,
            query_id=query_id,
            museum_slug=payload.museum_slug,
            museum_id=payload.museum_id,
            language=language,
            response_format=requested_format.type,
            message_chars=len((payload.message or "").strip()),
            has_metadata=bool(payload.metadata),
        )
        await self._emit_status(status_cb, "status.analyzing_request", language=language)

        # As salvaguardas veem a mensagem antes de tudo o resto: um pedido inseguro tem uma
        # resposta fixa e não chega à pesquisa nem ao modelo de texto.
        if requested_format.type == "text":
            verdict = await self._guard_verdict(payload.message, conversation_id=conversation_id, query_id=query_id)
            if verdict is not None and not verdict.safe:
                return await self._answer_smalltalk_fast_path(
                    payload=payload,
                    state=state,
                    conversation_id=conversation_id,
                    query_id=query_id,
                    language=language,
                    requested_format=requested_format,
                    request_started_at=request_started_at,
                    status_cb=status_cb,
                    reply=translate("message.guard_refusal", language),
                    fast_path="guardrails",
                )

        context_policy = self._derive_context_policy(
            message=payload.message,
            state=state,
        )
        # A leitura do pedido: o modelo de pré-processamento diz se a mensagem é
        # um seguimento e reescreve-a por inteiro. Substitui a decisão das
        # expressões regulares acima; o pedido reescrito entra mais abaixo como
        # reescrita e passa pelo guarda-corpo de _resolve_contextual_retrieval_query.
        reading_request = ""
        if (
            requested_format.type == "text"
            and not self._selected_artifact_from_metadata(payload.metadata if isinstance(payload.metadata, dict) else None)
        ):
            reading = await self._read_request_with_llm(message=payload.message, state=state, museum_name=payload.museum_name)
            if reading is not None:
                context_policy, reading_request = self._apply_request_reading(
                    reading=reading, context_policy=context_policy, message=payload.message, state=state
                )
                if (
                    reading["language"] in {"pt", "en"} and reading["language"] != language
                    and not self._written_in(payload.message, language, rather_than=reading["language"])
                ):
                    # só esta resposta: a língua da interface fica como estava
                    language = reading["language"]
                log_event(
                    logger,
                    logging.INFO,
                    "chat.request_reading",
                    conversation_id=conversation_id,
                    query_id=query_id,
                    follow_up=reading["follow_up"],
                    language=reading["language"],
                    request=reading["request"][:200],
                    used_request=bool(reading_request),
                    policy_reason=context_policy.get("reason"),
                )

        # o pedido completo desta mensagem, de que parte um seguimento na mensagem seguinte
        state.last_request = reading_request or payload.message

        # Quick win LLM-01: saudação/small talk pura não precisa de router nem
        # de LLM (custava 2 chamadas remotas e inventava peças). A deteção é a
        # mesma do fallback do router: igualdade exata após fold, pelo que
        # «Olá, encontra vestidos» continua a ir ao router.
        if requested_format.type == "text":
            tour_kwargs = dict(
                payload=payload,
                state=state,
                conversation_id=conversation_id,
                query_id=query_id,
                language=language,
                requested_format=requested_format,
                request_started_at=request_started_at,
                status_cb=status_cb,
            )
            if self._is_tour_location_query(payload.message):
                return await self._answer_tour_location_fast_path(**tour_kwargs)
            room_query = self._match_tour_room_query(
                payload.message,
                museum_slug=payload.museum_slug,
                museum_id=self._resolve_museum_id(payload),
            )
            if room_query is not None:
                return await self._answer_tour_room_fast_path(room_query=room_query, **tour_kwargs)
            if self._is_tour_pieces_list_query(payload.message):
                return await self._answer_tour_pieces_fast_path(**tour_kwargs)
            # Analítica do acervo. «Qual delas é a mais antiga?»: com o pedido
            # reescrito, a estatística sabe de que peças se fala
            analytics = parse_catalogue_analytics(reading_request or payload.message)
            if analytics is not None:
                return await self._answer_catalogue_analytics_fast_path(analytics=analytics, **tour_kwargs)

        if requested_format.type == "text" and self._is_obvious_greeting_or_smalltalk(payload.message):
            return await self._answer_smalltalk_fast_path(
                payload=payload,
                state=state,
                conversation_id=conversation_id,
                query_id=query_id,
                language=language,
                requested_format=requested_format,
                request_started_at=request_started_at,
                status_cb=status_cb,
            )

        # A escolha da função: o modelo diz o que o visitante quer (uma pesquisa, uma listagem do que existe,
        # uma contagem, uma informação prática, conversa) e o backend executa. A mensagem vai já completa
        # (num seguimento, o pedido reescrito). Sem uma chamada que sirva, segue como uma pesquisa.
        function_call: FunctionCall | None = None
        function_message = reading_request or payload.message
        if (
            requested_format.type == "text"
            and not self._selected_artifact_from_metadata(payload.metadata if isinstance(payload.metadata, dict) else None)
        ):
            function_seen: dict[str, str] = {}
            function_call = await self._choose_function(
                message=function_message, museum_name=payload.museum_name,
                museum_slug=payload.museum_slug, museum_id=self._resolve_museum_id(payload), seen=function_seen,
            )
            # Por extenso, para se ler no registo (deploy/amalia_logs.sh): a função e os campos que ficaram, os
            # que a conferência tirou e, quando a chamada não se aproveitou toda, o que o modelo escreveu.
            log_event(
                logger, logging.INFO, "chat.function_choice", conversation_id=conversation_id, query_id=query_id,
                function=function_call.name if function_call else "none",
                fields=(function_calls.fields_text(function_call.args) or None) if function_call else None,
                dropped="; ".join(function_call.dropped) if function_call and function_call.dropped else None,
                written=function_seen.get("written") if function_call is None or function_call.dropped else None,
            )
            fast_kwargs = dict(
                payload=payload, state=state, conversation_id=conversation_id, query_id=query_id, language=language,
                requested_format=requested_format, request_started_at=request_started_at, status_cb=status_cb,
            )
            chosen = function_call.name if function_call is not None else ""
            # Uma listagem do que existe só para mensagens novas: um seguimento («De que é feita?») fala de
            # peças já mostradas. Não é uma pesquisa: responde-se com o que existe em todas as fichas.
            fresh_message = not reading_request and not bool(context_policy.get("use_history_for_query", False))
            if chosen == function_calls.LIST and fresh_message:
                listing_facet = LISTING_FACETS.get(function_calls.LISTING_LETTERS[function_call.args["field"]])
                if listing_facet is not None:
                    listing_response = await self._answer_catalogue_listing_fast_path(facet=listing_facet, **fast_kwargs)
                    if listing_response is not None:
                        return listing_response
            elif chosen == function_calls.COUNT:
                # as regras da analítica já passaram; isto é o que elas não apanham («Há quantas peças…?»)
                counting = count_query(function_message)
                if counting is not None:
                    return await self._answer_catalogue_analytics_fast_path(analytics=counting, **fast_kwargs)
            elif chosen == function_calls.INFO:
                return await self._answer_smalltalk_fast_path(
                    reply=self._museum_info_reply(
                        topic=str(function_call.args.get("topic") or ""), language=language, museum_id=self._resolve_museum_id(payload),
                    ),
                    fast_path="museum_info", **fast_kwargs,
                )
            elif chosen == function_calls.SMALL_TALK and len(self._fold_query_text(payload.message).split()) <= 12:
                kind = str(function_call.args.get("kind") or "")
                return await self._answer_smalltalk_fast_path(reply=translate(self._SMALL_TALK_REPLIES[kind], language), **fast_kwargs)

        # A época ou o estilo do pedido («peças barrocas»): os anos vêm da tabela e filtram a pesquisa.
        request_period = self._request_period(function_call, function_message)

        try:
            router_decision = await self._route_message(
                payload=payload,
                state=state,
                context_policy=context_policy,
            )
        except LLMServiceError:
            router_decision = self._fallback_router_decision(
                payload.message,
                context_policy=context_policy,
            )
        router_decision = self._apply_context_policy_guardrails(
            router_decision=router_decision,
            context_policy=context_policy,
            user_message=payload.message,
        )
        if reading_request:
            router_decision["rewritten_query"] = reading_request
        router_decision = self._maybe_override_llm_only_for_visual(
            router_decision=router_decision,
            query_text=payload.message,
        )
        router_decision = self._maybe_override_for_museum_overview(
            router_decision=router_decision,
            query_text=payload.message,
            museum_id=self._resolve_museum_id(payload),
        )
        if (
            bool(getattr(self.settings, "CHAT_ROUTER_MODE", "llm") != "deterministic")
            and str(router_decision.get("intent") or "") == "plan_route"
        ):
            # o router LLM reconheceu um pedido de percurso que as regras não apanharam
            from app.services.route_planning.service import answer_route

            return await answer_route(self, payload, status_cb=status_cb, reason="router")
        rewritten_query = str(router_decision.get("rewritten_query", payload.message)).strip()
        original_message = (payload.message or "").strip()
        current_museum_id = self._resolve_museum_id(payload)
        requested_museum = self._resolve_requested_search_museum(original_message)
        search_museum_slug = requested_museum.museum_slug if requested_museum else payload.museum_slug
        search_museum_id = requested_museum.museum_id if requested_museum else current_museum_id
        search_museum_name = (
            requested_museum.museum_name
            if requested_museum
            else payload.museum_name
        )
        search_query_message = self._strip_search_museum_expression_from_query(
            original_message,
            requested_museum,
        )
        search_scope = self._build_search_scope(
            current_museum_slug=payload.museum_slug,
            current_museum_id=current_museum_id,
            current_museum_name=payload.museum_name,
            search_museum_slug=search_museum_slug,
            search_museum_id=search_museum_id,
            search_museum_name=search_museum_name,
        )
        selected_artifact = self._selected_artifact_from_metadata(
            payload.metadata if isinstance(payload.metadata, dict) else None
        )
        selected_context_mode = (
            self._selected_artifact_context_mode(payload.message)
            if selected_artifact
            else None
        )
        reference_museum_slug = payload.museum_slug
        reference_museum_id = current_museum_id
        reference_museum_name = payload.museum_name
        if selected_artifact:
            reference_museum_slug = str(selected_artifact.get("museum_slug") or payload.museum_slug).strip() or payload.museum_slug
            reference_museum_id = str(selected_artifact.get("museum_id") or current_museum_id or "").strip() or None
            reference_museum_name = str(selected_artifact.get("museum_name") or payload.museum_name or "").strip() or payload.museum_name
        if (
            selected_artifact
            and requested_museum is not None
            and selected_context_mode == "selected_artifact"
            and self._is_targeted_artifact_search_request(payload.message)
        ):
            selected_context_mode = "anchored_similarity"
        if selected_artifact and selected_context_mode == "selected_artifact":
            search_museum_slug = reference_museum_slug
            search_museum_id = reference_museum_id
            search_museum_name = reference_museum_name
        elif (
            selected_artifact
            and selected_context_mode == "anchored_similarity"
            and requested_museum is None
        ):
            search_museum_slug = reference_museum_slug
            search_museum_id = reference_museum_id
            search_museum_name = reference_museum_name
        if selected_artifact:
            search_scope = self._build_search_scope(
                current_museum_slug=payload.museum_slug,
                current_museum_id=current_museum_id,
                current_museum_name=payload.museum_name,
                search_museum_slug=search_museum_slug,
                search_museum_id=search_museum_id,
                search_museum_name=search_museum_name,
            )
        if selected_artifact:
            router_decision = {
                **router_decision,
                "mode": "rag",
                "intent": (
                    "anchored_similarity_search"
                    if selected_context_mode == "anchored_similarity"
                    else "selected_artifact_question"
                ),
                "use_history_for_query": False,
                "use_history_for_answer": False,
                "carry_filters": False,
                "carry_sort": False,
            }

        log_event(
            logger,
            logging.INFO,
            "chat.message.route",
            conversation_id=conversation_id,
            query_id=query_id,
            mode=router_decision.get("mode"),
            intent=router_decision.get("intent"),
            rewritten_query_chars=len(rewritten_query),
            selected_artifact=bool(selected_artifact),
            selected_context_mode=selected_context_mode,
            search_museum_slug=search_museum_slug,
            search_museum_id=search_museum_id,
        )
        self._rag_debug_json(
            "rag.router_decision",
            {
                "conversation_id": conversation_id,
                "query_id": query_id,
                "input": {
                    "museum_slug": payload.museum_slug,
                    "museum_id": payload.museum_id,
                    "language": language,
                    "message": original_message,
                    "message_chars": len(original_message),
                    "has_metadata": bool(payload.metadata),
                },
                "router_decision": router_decision,
                "context_policy": context_policy,
                "selected_artifact": selected_artifact,
                "selected_context_mode": selected_context_mode,
                "search_scope": search_scope.model_dump(mode="json"),
            },
        )

        carry_filters = bool(router_decision.get("carry_filters", False))
        carry_sort = bool(router_decision.get("carry_sort", False))
        use_history_for_answer = bool(router_decision.get("use_history_for_answer", False))

        base_filters = state.filters if carry_filters else {}
        base_sort = state.sort if carry_sort else {}
        effective_filters = self._merge_state_with_delta(
            base=base_filters,
            delta=router_decision.get("filters_delta"),
        )
        effective_sort = self._merge_state_with_delta(
            base=base_sort,
            delta=router_decision.get("sort_delta"),
        )
        # O tipo de peça que o visitante disse («pinturas com barcos»): a função trouxe-o e a mensagem tem
        # a palavra. Filtra pela categoria do catálogo; se assim não houver nada, procura-se sem ele.
        function_category = ""
        function_scope: dict[str, Any] = self._no_function_scope()
        function_author: AuthorGroup | None = None
        function_ids: set[str] | None = None
        if function_call is not None and function_call.name == function_calls.SEARCH:
            function_category = str(function_call.args.get("type") or "")
            if function_category:
                # o filtro leva o nome como o catálogo o escreve («Escultura/Arquitectura»)
                labels = await self._museum_categories(museum_slug=payload.museum_slug, museum_id=self._resolve_museum_id(payload))
                label = next((label for label, _count in labels if fold_request(label) == function_category), function_category)
                effective_filters = {**effective_filters, "category": label}

        retrieval_context = ""
        retrieved_docs_count = 0
        retrieved_docs: list[dict[str, object]] = []
        retrieval_request: dict[str, Any] = {}
        image_matches: list[ImageMatchResult] = []
        artifact_results: list[ArtifactResult] = []
        artifact_image_hits: list[dict[str, Any]] = []
        # posição de cada peça no ramo das legendas, quando ele correu (perguntas visuais)
        visual_caption_ranks: dict[str, int] = {}
        text_results_default_page_size = self._text_results_default_page_size()
        text_results_page = max(payload.results_page, 1)
        text_results_page_size = self._resolve_results_page_size(
            payload.results_page_size,
            default_size=text_results_default_page_size,
        )
        text_results_window_size = min(text_results_page * text_results_page_size, 50)
        # CHAT_PRESELECT_CARDS_CANDIDATES: a pesquisa traz mais fichas do que a
        # página, para o modelo de pré-processamento escolher entre elas.
        preselect_candidates = self._preselect_candidate_count(
            page=text_results_page, page_size=text_results_page_size, response_type=requested_format.type
        )
        if preselect_candidates:
            text_results_window_size = max(text_results_window_size, preselect_candidates)
        if (
            selected_artifact
            and selected_context_mode == "selected_artifact"
        ):
            await self._emit_status(status_cb, "status.searching_collection", language=language)
            retrieval_started_at = time.monotonic()
            (
                retrieval_context,
                retrieved_docs_count,
                retrieved_docs,
                retrieval_request,
            ) = await self._retrieve_selected_artifact_context(
                museum_slug=reference_museum_slug,
                museum_id=reference_museum_id,
                selected_artifact=selected_artifact,
                query=payload.message,
            )
            retrieval_request["search_scope"] = search_scope.model_dump(mode="json")
            retrieval_latency_ms = (time.monotonic() - retrieval_started_at) * 1000
            await self._emit_status(
                status_cb,
                "status.artifacts_found",
                language=language,
                artifact_count=retrieved_docs_count,
            )
            if retrieved_docs:
                artifact_ids = [
                    str(doc.get("artifact_id") or "").strip()
                    for doc in retrieved_docs
                    if str(doc.get("artifact_id") or "").strip()
                ]
                if artifact_ids:
                    try:
                        artifact_image_hits = await self.opensearch_gateway.fetch_images_by_artifact_ids(
                            museum_slug=reference_museum_slug,
                            museum_id=reference_museum_id,
                            artifact_ids=artifact_ids,
                            per_artifact=1,
                            max_total=max(len(artifact_ids), 1),
                        )
                    except Exception as exc:
                        log_event(
                            logger,
                            logging.WARNING,
                            "chat.message.thumbnail_fetch.error",
                            conversation_id=conversation_id,
                            query_id=query_id,
                            artifact_count=len(artifact_ids),
                            error=exc,
                        )
                        artifact_image_hits = []
                    image_matches = self._build_image_matches(
                        image_hits=artifact_image_hits,
                        artifact_docs=retrieved_docs,
                    )
        elif (
            selected_artifact
            and selected_context_mode == "anchored_similarity"
        ):
            await self._emit_status(status_cb, "status.searching_collection", language=language)
            retrieval_started_at = time.monotonic()
            (
                retrieval_context,
                retrieved_docs_count,
                retrieved_docs,
                retrieval_request,
            ) = await self._retrieve_anchored_similarity_context(
                reference_museum_slug=reference_museum_slug,
                reference_museum_id=reference_museum_id,
                search_museum_slug=search_museum_slug,
                search_museum_id=search_museum_id,
                selected_artifact=selected_artifact,
                query=search_query_message,
                filters=effective_filters,
                sort=effective_sort,
                result_window_size=text_results_window_size,
            )
            retrieval_request["search_scope"] = search_scope.model_dump(mode="json")
            retrieval_latency_ms = (time.monotonic() - retrieval_started_at) * 1000
            await self._emit_status(
                status_cb,
                "status.artifacts_found",
                language=language,
                artifact_count=retrieved_docs_count,
            )
            if retrieved_docs:
                artifact_ids = [
                    str(doc.get("artifact_id") or "").strip()
                    for doc in retrieved_docs
                    if str(doc.get("artifact_id") or "").strip()
                ]
                if artifact_ids:
                    try:
                        artifact_image_hits = await self.opensearch_gateway.fetch_images_by_artifact_ids(
                            museum_slug=search_museum_slug,
                            museum_id=search_museum_id,
                            artifact_ids=artifact_ids,
                            per_artifact=1,
                            max_total=max(len(artifact_ids), 1),
                        )
                    except Exception as exc:
                        log_event(
                            logger,
                            logging.WARNING,
                            "chat.message.thumbnail_fetch.error",
                            conversation_id=conversation_id,
                            query_id=query_id,
                            artifact_count=len(artifact_ids),
                            error=exc,
                        )
                        artifact_image_hits = []
                    image_matches = self._build_image_matches(
                        image_hits=artifact_image_hits,
                        artifact_docs=retrieved_docs,
                    )
        elif router_decision["mode"] == "rag":
            # A query de retrieval e a rewritten do router (resolve follow-ups
            # com o contexto: "e de linho?" -> "vestidos de linho") quando passa
            # os guardrails; senao a mensagem do utilizador. Alimenta embedding,
            # extrator lexical, reranker e ramo t2i de forma consistente.
            retrieval_query, retrieval_query_source = self._resolve_contextual_retrieval_query(
                original_query=search_query_message,
                rewritten_query=rewritten_query,
                state=state,
                requested_museum=requested_museum,
                museum_slug=search_museum_slug,
                museum_id=search_museum_id,
                museum_name=search_museum_name,
                from_request_reading=bool(reading_request) and rewritten_query == reading_request,
            )
            # O router e erratico a resolver elipses ("e de prata?"): quando a
            # politica de contexto marca follow-up e a rewritten do router nao
            # sobreviveu aos guardrails, um resolver LLM dedicado tenta a
            # resolucao — validado pelos mesmos guardrails.
            if (
                retrieval_query_source == "user_message"
                and bool(context_policy.get("use_history_for_query", False))
            ):
                follow_up_rewrite = await self._resolve_follow_up_query_with_llm(
                    current_message=search_query_message,
                    state=state,
                )
                if follow_up_rewrite:
                    resolved_query, resolved_source = self._resolve_contextual_retrieval_query(
                        original_query=search_query_message,
                        rewritten_query=follow_up_rewrite,
                        state=state,
                        requested_museum=requested_museum,
                        museum_slug=search_museum_slug,
                        museum_id=search_museum_id,
                        museum_name=search_museum_name,
                    )
                    if resolved_source == "router_rewrite":
                        retrieval_query = resolved_query
                        retrieval_query_source = "follow_up_resolver"
            # A query aceite passa a ser A rewritten do sistema: alinha o
            # prompt de resposta e os logs com o que foi realmente pesquisado
            # (uma rewritten alucinada rejeitada nunca deve chegar ao LLM final).
            rewritten_query = retrieval_query
            router_decision["rewritten_query"] = retrieval_query
            await self._emit_status(status_cb, "status.searching_collection", language=language)
            retrieval_started_at = time.monotonic()
            # O que os outros campos da função dizem à pesquisa: o material e o autor de search_artworks, o
            # título e o número de inventário de get_artwork, o termo de explain_term.
            try:
                function_scope = await asyncio.wait_for(
                    self._function_scope(
                        function_call, message=function_message, museum_slug=search_museum_slug, museum_id=search_museum_id,
                        said=payload.message,
                    ),
                    timeout=self._FUNCTION_SCOPE_TIMEOUT_SECONDS,
                )
            except Exception as exc:  # noqa: BLE001 — sem filtros, a pesquisa corre como sempre
                log_event(logger, logging.WARNING, "chat.function_scope.error", conversation_id=conversation_id, query_id=query_id, error=exc)
                function_scope = self._no_function_scope()
            # o autor filtra só quando o visitante quer só as obras dele
            function_author = function_scope["author"] if function_scope["author_only"] else None
            function_ids = function_scope["ids"]
            if function_scope.get("drop_category"):
                # as ligações do pedido já dizem os tipos («pinturas ou esculturas»): a categoria da função não filtra
                function_category = ""
                effective_filters = {key: value for key, value in effective_filters.items() if key != "category"}
            if function_scope.get("dates_in_ids"):
                # e as datas («do século XVI ou XVII», «que não sejam do século XVIII»)
                request_period = None

            async def retrieve_text(filters: dict[str, Any], *, scoped: bool = True):
                return await self._retrieve_context(
                    museum_slug=search_museum_slug,
                    museum_id=search_museum_id,
                    query=retrieval_query,
                    filters=(
                        {**filters, "creator_ids": list(function_author.ids)}
                        if scoped and function_author is not None else filters
                    ),
                    only_ids=function_ids if scoped else None,
                    inventory_number=function_scope["inventory_number"],
                    period=request_period,
                    dates_in_ids=bool(function_scope.get("dates_in_ids")) and scoped,
                    sort=effective_sort,
                    result_window_size=text_results_window_size,
                    # Lido na mensagem do utilizador, nao na rewritten do router
                    # (que descarta "nesta visita" e afins).
                    tour_scope_expression=self._extract_tour_scope_expression(
                        search_query_message
                    ),
                    inventory_query=original_message,
                )

            retrieval_context, retrieved_docs_count, retrieved_docs, retrieval_request = await retrieve_text(effective_filters)
            if not retrieved_docs_count and not function_scope.get("only") and (
                function_category or function_author is not None or function_ids is not None
            ):
                # nada com os campos da função: procura-se outra vez sem eles
                log_event(
                    logger, logging.INFO, "chat.function_filters.dropped", conversation_id=conversation_id, query_id=query_id,
                    filters=" · ".join(self._function_filter_parts(
                        str(effective_filters.get("category") or "") if function_category else "", function_scope["read_as"],
                    )),
                )
                effective_filters = {key: value for key, value in effective_filters.items() if key != "category"}
                function_category, function_author, function_ids = "", None, None
                function_scope = {**self._no_function_scope(), "inventory_number": function_scope["inventory_number"]}
                retrieval_context, retrieved_docs_count, retrieved_docs, retrieval_request = await retrieve_text(
                    effective_filters, scoped=False
                )
            retrieved_kind = str(retrieval_request.get("kind") or "")
            said_inventory_number = str(function_scope["inventory_number"] or "")
            if retrieved_kind != "text":
                # a ficha veio pelo número de inventário ou é a apresentação do museu: os filtros não entraram
                function_author, function_ids = None, None
                function_scope = self._no_function_scope()
            if function_category:
                retrieval_request["function_type_filter"] = function_category
            if function_scope["read_as"]:
                retrieval_request["function_filters"] = dict(function_scope["read_as"])
            # o que os campos da função fizeram à pesquisa, por extenso (deploy/amalia_logs.sh)
            filter_parts = self._function_filter_parts(
                str(effective_filters.get("category") or "") if function_category and retrieved_kind == "text" else "",
                function_scope["read_as"],
            )
            if said_inventory_number:
                found = "ficha encontrada" if retrieved_kind == "inventory" else "nenhuma ficha com esse número"
                filter_parts.insert(0, f"número de inventário «{said_inventory_number}»: {found}")
            period_filter = retrieval_request.get("temporal_query") if isinstance(retrieval_request.get("temporal_query"), dict) else None
            if period_filter and period_filter.get("period"):
                filter_parts.append(f"época {period_filter['period']}: {period_filter['start_year']}–{period_filter['end_year']}")
            if filter_parts:
                log_event(
                    logger, logging.INFO, "chat.function_filters", conversation_id=conversation_id, query_id=query_id,
                    filters=" · ".join(filter_parts), results=retrieved_docs_count,
                )
            retrieval_request["museum_slug"] = search_museum_slug
            retrieval_request["search_scope"] = search_scope.model_dump(mode="json")
            retrieval_request["resolved_query"] = retrieval_query
            retrieval_request["resolved_query_source"] = retrieval_query_source
            multimodal_outcome = None
            # E7B: o ramo t2i é independente do resultado de artifact_search —
            # corre também com zero docs textuais (t2i-only), desde que o
            # retrieval textual tenha sido tentado (kind=="text").
            # Numa lista fechada (Tesouros Nacionais) a fusão visual não entra:
            # traria peças de fora da lista.
            # O mesmo com o filtro «tipo + o que se vê» dos campos enriquecidos: as legendas trariam outros tipos.
            if (
                str(retrieval_request.get("kind") or "") == "text"
                and not self._is_treasure_list_request(retrieval_request)
                and not retrieval_request.get("enriched_filter")
                # nem com as obras de um autor: as legendas trariam peças de outros
                and function_author is None
            ):
                multimodal_outcome = await self._maybe_fuse_text_to_image(
                    query_text=retrieval_query,
                    message_text=search_query_message,
                    museum_slug=search_museum_slug,
                    museum_id=search_museum_id,
                    artifact_docs=retrieved_docs,
                    conversation_id=conversation_id,
                    query_id=query_id,
                )
            if multimodal_outcome is not None:
                visual_caption_ranks = self._caption_branch_ranks(multimodal_outcome)
                # as legendas das fotografias não sabem de datas: num pedido com anos ficam as peças desses anos
                retrieved_docs = self._docs_in_request_years(list(multimodal_outcome.docs), retrieval_request)
                if function_category or function_ids is not None:
                    # as legendas das fotografias trazem peças de outros tipos e de fora do que a função pediu
                    # (o material, o título): ficam as que cabem
                    fitting = [
                        doc for doc in retrieved_docs
                        if (not function_category or fold_request(str(doc.get("category") or "")) == function_category)
                        and (function_ids is None or str(doc.get("artifact_id") or "") in function_ids)
                    ]
                    # com «só», as que não cabem não enchem os cartões
                    retrieved_docs = fitting if fitting or function_scope.get("only") else retrieved_docs
                retrieved_docs_count = len(retrieved_docs)
                context_top_k = max(self.settings.CHAT_RETRIEVAL_TOP_K, 1)
                retrieval_context = self._format_docs_for_prompt(
                    docs=retrieved_docs[:context_top_k],
                    top_k=context_top_k,
                )
                retrieval_request["kind"] = "multimodal_text"
                retrieval_request["results_total"] = retrieved_docs_count
                retrieval_request["multimodal"] = (
                    multimodal_outcome.debug_payload()
                    if self.settings.MULTIMODAL_DEBUG
                    else {
                        "router_rule": multimodal_outcome.router.rule,
                        "t2i_kept": multimodal_outcome.diagnostics.get(
                            "text_to_image", {}
                        ).get("kept_after_floor"),
                        "fused_size": multimodal_outcome.total,
                    }
                )
            retrieval_latency_ms = (time.monotonic() - retrieval_started_at) * 1000
            await self._emit_status(
                status_cb,
                "status.artifacts_found",
                language=language,
                artifact_count=retrieved_docs_count,
            )
            if retrieved_docs:
                matched_image_hits = (
                    list(multimodal_outcome.matched_image_hits)
                    if multimodal_outcome is not None
                    else []
                )
                matched_artifact_ids = {
                    str(hit.get("artifact_id") or "").strip()
                    for hit in matched_image_hits
                    if str(hit.get("artifact_id") or "").strip()
                }
                artifact_ids = [
                    str(doc.get("artifact_id") or "").strip()
                    for doc in retrieved_docs
                    if str(doc.get("artifact_id") or "").strip()
                    and str(doc.get("artifact_id") or "").strip() not in matched_artifact_ids
                ]
                if artifact_ids:
                    try:
                        artifact_image_hits = await self.opensearch_gateway.fetch_images_by_artifact_ids(
                            museum_slug=search_museum_slug,
                            museum_id=search_museum_id,
                            artifact_ids=artifact_ids,
                            per_artifact=1,
                            max_total=max(len(artifact_ids), 1),
                        )
                    except Exception as exc:
                        log_event(
                            logger,
                            logging.WARNING,
                            "chat.message.thumbnail_fetch.error",
                            conversation_id=conversation_id,
                            query_id=query_id,
                            artifact_count=len(artifact_ids),
                            error=exc,
                        )
                        artifact_image_hits = []
                # A imagem que fez match no ramo visual manda na thumbnail; os
                # restantes artefactos usam a imagem principal (fallback atual).
                artifact_image_hits = matched_image_hits + artifact_image_hits
                if artifact_image_hits:
                    image_matches = self._build_image_matches(
                        image_hits=artifact_image_hits,
                        artifact_docs=retrieved_docs,
                    )
        else:
            pass
        log_event(
            logger,
            logging.INFO,
            "chat.message.retrieval.finish",
            conversation_id=conversation_id,
            query_id=query_id,
            mode=router_decision.get("mode"),
            retrieval_kind=retrieval_request.get("kind"),
            retrieved_docs_count=retrieved_docs_count,
            image_matches=len(image_matches),
            duration_ms=round(retrieval_latency_ms, 1) if retrieval_latency_ms is not None else None,
        )
        self._rag_debug_json(
            "rag.retrieval_result",
            {
                "conversation_id": conversation_id,
                "query_id": query_id,
                "route": router_decision.get("mode"),
                "intent": router_decision.get("intent"),
                "search_scope": search_scope.model_dump(mode="json"),
                "effective_filters": effective_filters,
                "effective_sort": effective_sort,
                "latency_ms": round(retrieval_latency_ms, 1) if retrieval_latency_ms is not None else None,
                "context_chars": len(retrieval_context),
                "retrieved_docs_count": retrieved_docs_count,
                "retrieval_request": retrieval_request,
                "retrieved_docs": self._rag_debug_docs(retrieved_docs),
                "thumbnail_image_hits": self._rag_debug_docs(artifact_image_hits),
                "image_matches_count": len(image_matches),
            },
        )
        # Build the full artifact records (all images) so the detail modal matches
        # the image/model search behaviour. `artifact_image_hits` above only carries
        # one image per artifact (for the result-card thumbnails), so passing it here
        # would cap the modal gallery at a single image.
        artifact_results = await self._build_artifact_results(
            museum_slug=search_museum_slug,
            museum_id=search_museum_id,
            artifact_docs=retrieved_docs,
        )
        navigation_targets = self._resolve_navigation_targets(
            museum_slug=search_museum_slug,
            museum_id=search_museum_id,
            docs=retrieved_docs,
        )
        image_matches = self._enrich_image_matches(
            context="text",
            conversation_id=conversation_id,
            museum_slug=search_museum_slug,
            image_matches=image_matches,
            artifact_results=artifact_results,
            navigation_targets=navigation_targets,
        )
        (
            paged_artifact_results,
            paged_image_matches,
            paged_navigation_targets,
            results_page,
            results_page_size,
            results_total,
            results_has_more,
        ) = self._build_paged_results(
            state=state,
            artifact_results=artifact_results,
            image_matches=image_matches,
            navigation_targets=navigation_targets,
            page=payload.results_page,
            page_size=payload.results_page_size,
            default_page_size=text_results_default_page_size,
            total_override=retrieved_docs_count,
            retrieval_request=retrieval_request,
        )
        results_request_id = str(
            state.last_paged_retrieval_request.get("results_request_id") or ""
        ).strip() or None
        retrieval_kind_for_log = str(retrieval_request.get("kind") or "")
        # O modelo de pré-processamento escolhe os cartões que correspondem ao
        # pedido antes de a resposta ser escrita: a AMÁLIA só vê esses, e o
        # texto e os cartões ficam a falar das mesmas peças.
        preselection: dict[str, Any] | None = None
        # Numa pergunta visual, o que as legendas dizem de cada peça candidata
        # (e, com CHAT_VISUAL_CARD_CANDIDATES, as peças que só as legendas
        # encontraram entram na escolha).
        visual_facts: dict[str, str] = {}
        visual_extra_candidates: list[ArtifactResult] = []
        if visual_caption_ranks and results_page <= 1:
            base_count = max(preselect_candidates, len(paged_artifact_results))
            base_ids = {artifact.artifact_id for artifact in artifact_results[:base_count]}
            extra_limit = max(int(getattr(self.settings, "CHAT_VISUAL_CARD_CANDIDATES", 0) or 0), 0)
            visual_extra_candidates = sorted(
                (
                    artifact for artifact in artifact_results[base_count:]
                    if artifact.artifact_id in visual_caption_ranks and artifact.artifact_id not in base_ids
                ),
                key=lambda artifact: visual_caption_ranks[artifact.artifact_id],
            )[:extra_limit]
            visual_facts = await self._fetch_visual_card_facts(
                [artifact.artifact_id for artifact in [*artifact_results[:base_count], *visual_extra_candidates]]
            )
            if not visual_facts:
                # sem o aspeto no cartão, o modelo não tinha como as escolher
                visual_extra_candidates = []
        # Um conjunto que a função já fechou (as obras de um autor, as peças com um título, as fichas que
        # falam de um termo) é todo o que foi pedido: os cartões da página ficam escolhidos sem perguntar ao
        # modelo. Em produção a escolha deixava «Quem foi Gregório Lopes?» e «Fala-me do estilo manuelino»
        # sem cartão nenhum (2026-12-07).
        function_closed_set = function_author is not None or any(key in function_scope["read_as"] for key in ("title", "term"))
        chooses_cards = (
            requested_format.type == "text"
            and retrieval_kind_for_log != "anchored_similarity"
            and results_page <= 1
            and len(paged_artifact_results) > 1
            and not self._is_treasure_list_request(retrieval_request)
        )
        if chooses_cards and function_closed_set:
            preselection = {
                "rule": "preselect", "function_closed_set": True,
                "shown_before": len(paged_artifact_results), "shown_after": len(paged_artifact_results),
            }
            log_event(
                logger, logging.INFO, "chat.card_preselection",
                conversation_id=conversation_id, query_id=query_id, **preselection,
            )
        elif chooses_cards:
            widened = preselect_candidates > len(paged_artifact_results) and len(artifact_results) > len(paged_artifact_results)
            candidate_results = artifact_results[:preselect_candidates] if widened else paged_artifact_results
            preselect_message = str(router_decision.get("rewritten_query") or "").strip() or original_message
            # As peças que só o ramo das legendas encontrou são julgadas à parte, pelo
            # aspeto, ao mesmo tempo que a escolha dos cartões (CHAT_VISUAL_CARD_CANDIDATES).
            (
                chosen_artifact_results,
                chosen_image_matches,
                chosen_navigation_targets,
                preselection,
            ), visual_picks = await asyncio.gather(
                self._preselect_cards(
                    user_message=preselect_message,
                    language=language,
                    artifact_results=candidate_results,
                    image_matches=image_matches if widened else paged_image_matches,
                    navigation_targets=navigation_targets if widened else paged_navigation_targets,
                    visual_facts=visual_facts,
                ),
                self._pick_visual_candidates(
                    user_message=preselect_message, candidates=visual_extra_candidates, visual_facts=visual_facts,
                ),
            )
            if visual_facts:
                preselection.update(visual_facts=len(visual_facts), visual_candidates=len(visual_extra_candidates))
            if (
                visual_facts
                and preselection.get("asks_for") == "one"
                and chosen_artifact_results
                and all(self._request_names_card(preselect_message, card) for card in chosen_artifact_results)
            ):
                # O pedido é por uma peça que ele próprio nomeia («Tentações de Santo Antão»): o ramo visual
                # ligou-se a mais. As peças que a escolha pelo aspeto aceitou não são essa peça (em produção
                # entravam sete, e o texto falava de Santo António), e a resposta não é a de uma pergunta pelo
                # aspeto: sem isto o modelo final não via o pedido e «Quem pintou as Tentações de Santo
                # Antão?» ficava sem resposta («Encontrei as seguintes peças…»).
                preselection.update(visual_picks_ignored=len(visual_picks), named_piece=True)
                visual_picks = []
                visual_facts = {}
            if visual_picks and preselection.get("rule") in {"preselect", "preselect_none"}:
                # primeiro as escolhidas entre as da pesquisa, depois as do aspeto, pela ordem das legendas
                chosen_artifact_results = [*chosen_artifact_results, *visual_picks]
                chosen_image_matches, chosen_navigation_targets = self._results_of(
                    chosen_artifact_results, image_matches, navigation_targets
                )
                preselection.update(rule="preselect", visual_picked=len(visual_picks))
                widened = True
            if widened and preselection.get("rule") in {"preselect", "preselect_none"}:
                # as escolhidas, pela ordem da pesquisa, até encher a página
                page_ids = {artifact.artifact_id for artifact in paged_artifact_results}
                (
                    paged_artifact_results,
                    paged_image_matches,
                    paged_navigation_targets,
                ) = self._cap_preselected_cards(
                    chosen_artifact_results, chosen_image_matches, chosen_navigation_targets, limit=results_page_size
                )
                beyond_page = [a.artifact_id for a in paged_artifact_results if a.artifact_id not in page_ids]
                # o «ver mais» não as volta a mostrar
                state.last_paged_retrieval_request["preselected_beyond_page_ids"] = beyond_page
                preselection.update(
                    candidates=len(candidate_results),
                    shown_after=len(paged_artifact_results),
                    beyond_page=len(beyond_page),
                )
            elif not widened:
                paged_artifact_results, paged_image_matches, paged_navigation_targets = (
                    chosen_artifact_results, chosen_image_matches, chosen_navigation_targets
                )
            # com mais candidatas e sem escolha utilizável ficam as fichas da página
            log_event(
                logger, logging.INFO, "chat.card_preselection",
                conversation_id=conversation_id, query_id=query_id, **preselection,
            )
        # O pré-processamento disse que nenhum cartão corresponde (lista vazia).
        # Não se mostra nada, não há «ver mais» e a resposta escreve-se sem
        # fichas (nem as da pesquisa, que ele acabou de rejeitar).
        preselected_none = preselection is not None and preselection.get("rule") == "preselect_none"

        def answer_selects_cards() -> bool:
            # O modelo escolhe os cartões: só com mais do que um cartão visível
            # (com um só, nada há a escolher) e nunca na semelhança ancorada,
            # cujo contexto repete os rótulos [doc_N] da peça de referência.
            return (
                requested_format.type == "text"
                and retrieval_kind_for_log != "anchored_similarity"
                and len(paged_artifact_results) > 1
                # numa lista fechada (Tesouros Nacionais) todos os cartões correspondem
                and not self._is_treasure_list_request(retrieval_request)
                # com os cartões já escolhidos pelo pré-processamento, a AMÁLIA só escreve
                and not (preselection is not None and preselection.get("rule") == "preselect")
            )

        # A ficha do autor e «só peças do autor»
        # decidem-se aqui, com os cartões já escolhidos e antes de a resposta ser
        # escrita, para o texto falar logo dos cartões que ficam. Quando é a
        # AMÁLIA a escolher os cartões ao escrever, eles só se conhecem depois:
        # fica o passo de handle_message.
        author_first: dict[str, Any] | None = None
        if (
            requested_format.type == "text"
            and results_page <= 1
            and paged_artifact_results
            and not preselected_none
            and not answer_selects_cards()
        ):
            author_first = await self._author_before_answer(
                payload,
                group=function_scope["author"],
                group_only=bool(function_scope["author_only"]),
                group_message=function_message,
                provisional=ChatMessageResponse(
                    conversation_id=conversation_id,
                    query_id=query_id,
                    response_format=requested_format,
                    reply="",
                    image_matches=paged_image_matches,
                    artifact_results=paged_artifact_results,
                    navigation_targets=paged_navigation_targets,
                    results_page=results_page,
                    results_page_size=results_page_size,
                    results_total=results_total,
                    results_has_more=results_has_more,
                    results_request_id=results_request_id,
                    search_scope=search_scope,
                ),
            )
            if author_first["applied"]:
                restricted = author_first["response"]
                paged_artifact_results = list(restricted.artifact_results)
                paged_image_matches = list(restricted.image_matches)
                paged_navigation_targets = list(restricted.navigation_targets)
                results_total = restricted.results_total
                results_has_more = restricted.results_has_more
        author_card_first = author_first["author"] if author_first is not None else None
        # a resposta só fala de estar ou não na visita se o visitante o perguntou
        speaks_of_tour = self._asks_about_tour(
            original_message, str(router_decision.get("rewritten_query") or ""), retrieval_request=retrieval_request
        )
        # a abertura com os números do catálogo, quando os cartões são só do autor
        author_opening = (
            self._author_counts_opening(
                author=author_card_first, total=results_total, shown=len(paged_artifact_results), language=language,
                tour_presence=speaks_of_tour,
            )
            if author_first is not None and author_first["applied"]
            else None
        )
        if preselected_none:
            results_total = 0
            results_has_more = False
        # Os alvos de navegação dizem o que está nesta
        # visita; numa pesquisa noutro museu os alvos são de outra visita e não contam.
        # Só no prompt da resposta final (a escolha dos cartões já foi feita).
        prompt_navigation_targets = None if search_scope.is_cross_museum else paged_navigation_targets
        visible_retrieval_context = self._build_visible_results_retrieval_context(
            artifact_results=paged_artifact_results,
            image_matches=[],
            page=results_page,
            page_size=results_page_size,
            total=results_total,
            prefer_artifact_results=True,
            include_image_matches_section=False,
            navigation_targets=prompt_navigation_targets,
            visual_facts=visual_facts,
            tour_presence=speaks_of_tour,
        )
        retrieval_mode_for_log = (
            retrieval_kind_for_log
            if retrieval_kind_for_log in {"selected_artifact", "anchored_similarity"}
            else ("hybrid_text" if router_decision.get("mode") == "rag" else "none")
        )
        if retrieval_kind_for_log == "inventory":
            # o fast-path de inventário distingue-se nos registos (nos do estudo era hybrid_text)
            retrieval_mode_for_log = "inventory_lookup"
        retrieved_source_for_log = (
            retrieval_kind_for_log
            if retrieval_kind_for_log in {"selected_artifact", "anchored_similarity"}
            else "hybrid"
        )
        final_retrieval_context = (
            retrieval_context
            if retrieval_kind_for_log == "anchored_similarity"
            else (visible_retrieval_context or retrieval_context)
        )
        if preselected_none:
            final_retrieval_context = ""
        national_treasure_info = retrieval_request.get("national_treasure")
        treasure_note = (
            self._national_treasure_note(
                national_treasure_info, language, visible=paged_artifact_results, found=results_total
            )
            if isinstance(national_treasure_info, dict)
            else ""
        )
        if treasure_note:
            final_retrieval_context = f"{treasure_note}\n{final_retrieval_context}".strip()
        retry_context_result_count = (
            0
            if retrieval_kind_for_log == "anchored_similarity"
            else len(paged_artifact_results)
        )
        self._rag_debug_json(
            "rag.visible_context",
            {
                "conversation_id": conversation_id,
                "query_id": query_id,
                "retrieval_kind": retrieval_kind_for_log,
                "retrieval_mode": retrieval_mode_for_log,
                "results": {
                    "page": results_page,
                    "page_size": results_page_size,
                    "total": results_total,
                    "has_more": results_has_more,
                    "shown_artifacts": len(paged_artifact_results),
                    "shown_images": len(paged_image_matches),
                    "navigation_targets": len(paged_navigation_targets),
                },
                "visible_context_chars": len(visible_retrieval_context),
                "final_retrieval_context_chars": len(final_retrieval_context),
                "artifact_results": [
                    result.model_dump(mode="json")
                    for result in paged_artifact_results[:8]
                ],
                "image_matches": [
                    result.model_dump(mode="json")
                    for result in paged_image_matches[:8]
                ],
                "navigation_targets": [
                    result.model_dump(mode="json")
                    for result in paged_navigation_targets[:8]
                ],
            },
        )

        # com o autor decidido antes da resposta, os cartões já são os finais
        select_cards = author_first is None and answer_selects_cards()

        def build_text_final_message_for_result_count(result_count: int) -> str:
            limited_visible_retrieval_context = self._build_visible_results_retrieval_context(
                artifact_results=paged_artifact_results[: max(result_count, 0)],
                image_matches=[],
                page=results_page,
                page_size=results_page_size,
                total=results_total,
                prefer_artifact_results=True,
                include_image_matches_section=False,
                navigation_targets=prompt_navigation_targets,
                tour_presence=speaks_of_tour,
            )
            limited_final_retrieval_context = (
                retrieval_context
                if retrieval_kind_for_log == "anchored_similarity"
                else limited_visible_retrieval_context
            )
            if treasure_note:
                limited_final_retrieval_context = f"{treasure_note}\n{limited_final_retrieval_context}".strip()
            return self._build_final_prompt(
                payload=payload,
                state=state,
                router_decision=router_decision,
                retrieval_context=limited_final_retrieval_context,
                effective_filters=effective_filters,
                effective_sort=effective_sort,
                use_history_for_answer=use_history_for_answer,
                museum_slug=search_museum_slug,
                museum_name=search_museum_name,
                select_cards=select_cards,
            )

        # Numa resposta com dois ou mais cartões, o pré-processamento escreve o rascunho: a abertura, que
        # responde ao que foi perguntado, e uma frase por cartão, que vai no cartão. Qualquer falha deixa o
        # prompt de sempre, com a lista no texto.
        answer_draft: AnswerDraft | None = None
        draft_question = str(router_decision.get("rewritten_query") or "").strip() or original_message
        if (
            requested_format.type == "text"
            and results_page <= 1
            and len(paged_artifact_results) >= 2
            and not select_cards
            and not preselected_none
            and retrieval_kind_for_log != "anchored_similarity"
            and not self._is_treasure_list_request(retrieval_request)
        ):
            try:
                answer_draft = await self._draft_answer(
                    user_message=draft_question,
                    cards=paged_artifact_results, language=language, visual_facts=visual_facts,
                    fixed_opening=author_opening,
                    # «O que é um biombo?»: os cartões são as peças cujas fichas falam do termo
                    term=function_scope["term"],
                    # «peças barrocas»: os cartões são as peças das datas dessa época
                    period=periods.by_key(str((retrieval_request.get("temporal_query") or {}).get("period") or "")),
                )
                log_event(
                    logger, logging.INFO, "chat.draft",
                    conversation_id=conversation_id, query_id=query_id, **answer_draft.info,
                )
            except Exception as exc:  # noqa: BLE001
                log_event(logger, logging.WARNING, "chat.draft.error", error=exc)
                answer_draft = None
        # A frase de cada peça vai no cartão dela e o texto é a abertura do rascunho, que já está
        # escrita: nessas respostas o modelo final não é chamado e não há prompt final.
        if answer_draft is not None:
            paged_artifact_results = [
                card.model_copy(update={"card_summary": summary})
                for card, summary in zip(paged_artifact_results, answer_draft.summaries)
            ]
            if isinstance(state.last_paged_retrieval_request, dict):
                # os cartões de «Ver mais resultados» levam a sua frase, escrita com o mesmo pedido
                state.last_paged_retrieval_request["card_summaries"] = {"question": draft_question, "visual": bool(visual_facts)}
            final_message = ""
        else:
            final_message = self._build_final_prompt(
                payload=payload,
                state=state,
                router_decision=router_decision,
                retrieval_context=final_retrieval_context,
                effective_filters=effective_filters,
                effective_sort=effective_sort,
                use_history_for_answer=use_history_for_answer,
                museum_slug=search_museum_slug,
                museum_name=search_museum_name,
                select_cards=select_cards,
            )
        self._rag_debug_json(
            "rag.final_prompt",
            {
                "conversation_id": conversation_id,
                "query_id": query_id,
                "model_override": payload.model_override,
                "response_format": requested_format.model_dump(mode="json"),
                "final_prompt_chars": len(final_message),
                "retrieval_context_chars": len(final_retrieval_context),
                "retry_context_result_count": retry_context_result_count,
                "use_history_for_answer": use_history_for_answer,
                "router_decision": router_decision,
            },
        )
        await self._emit_status(status_cb, "status.generating_final_answer", language=language)

        # Com um canal SSE ativo, os tokens da resposta final seguem para o
        # cliente à medida que chegam; o evento `result` (texto sanitizado)
        # continua a ser o payload autoritativo. Pedidos sem stream e formatos
        # JSON não enviam tokens.
        stream_cb_factory = None
        if status_cb is not None and requested_format.type == "text":
            stream_cb_factory = self._make_token_emitter(status_cb, query_id=query_id)
            if select_cards:
                stream_cb_factory = self._card_selection_stream_factory(stream_cb_factory)
        reply_docs = (
            []
            if preselected_none
            else (self._artifact_results_as_prompt_docs(paged_artifact_results) or retrieved_docs)
        )
        list_planned = has_answer_list_plan(final_message)
        lists_cards = requested_format.type == "text" and not self._is_treasure_list_request(retrieval_request)

        def sanitize_reply(raw: str) -> str:
            # o que a AMÁLIA disser da visita sai antes da sanitização, que tiraria só o rótulo do cartão
            text = raw if speaks_of_tour else self._strip_tour_talk(raw, paged_artifact_results)
            return self._sanitize_assistant_reply(text, docs=reply_docs, language=language)

        def finish_reply(text: str, report: dict[str, Any] | None = None) -> str:
            if lists_cards:
                text = self._mention_every_card(
                    text, paged_artifact_results, language=language, list_planned=list_planned, report=report,
                )
                text = self._bold_names_in_list(text, paged_artifact_results)
            if author_opening:
                # a abertura com os números e a lista da AMÁLIA
                text = self._author_answer_with_counts(
                    text, author=author_card_first, total=results_total,
                    shown=len(paged_artifact_results), language=language, tour_presence=speaks_of_tour,
                )
            return text

        finish_committed: Callable[[str], Awaitable[None]] | None = None
        flush_author_opening: Callable[[], Awaitable[None]] | None = None
        flush_bold_names: Callable[[], Awaitable[None]] | None = None
        # com rascunho o texto já está escrito e segue de uma vez, mais abaixo
        streams_the_model = stream_cb_factory is not None and answer_draft is None
        if (
            streams_the_model
            and list_planned
            and lists_cards
            and not select_cards
        ):
            # só chega ao visitante texto que fica na resposta final
            stream_cb_factory, finish_committed = self._committed_list_stream(
                stream_cb_factory, lambda raw, report=None: finish_reply(sanitize_reply(raw), report), opening=author_opening,
            )
        elif streams_the_model and author_opening:
            stream_cb_factory, flush_author_opening = self._author_opening_stream(stream_cb_factory, author_opening)
        # o nome das peças a negrito já no streaming (o filtro mais perto do modelo)
        if (
            streams_the_model
            and finish_committed is None
            and paged_artifact_results
            and not preselected_none
            and not self._is_treasure_list_request(retrieval_request)
        ):
            stream_cb_factory, flush_bold_names = self._bold_names_stream(stream_cb_factory, paged_artifact_results)

        llm_started_at = time.monotonic()
        try:
            if answer_draft is not None:
                # o texto é a abertura do rascunho; quem a escreveu foi o
                # pré-processamento (ou os números do catálogo, numa resposta por autor)
                llm_response = LLMResponse(
                    text=answer_draft.opening,
                    model=(
                        "deterministic:author_counts" if answer_draft.fixed_opening
                        else str(self.settings.llm_model_resolved)
                    ),
                    response_format=requested_format, finish_reason="stop",
                )
            else:
                llm_response = await self._generate_final_answer_with_context_retries(
                    initial_message=final_message,
                    response_format=requested_format,
                    system_prompt=self._final_system_prompt(payload.system_prompt, language),
                    model_override=payload.model_override,
                    visible_result_count=retry_context_result_count,
                    build_message_for_result_count=build_text_final_message_for_result_count,
                    stream_cb_factory=stream_cb_factory,
                )
        except LLMServiceError as exc:
            llm_latency_ms = (time.monotonic() - llm_started_at) * 1000
            log_event(
                logger,
                logging.ERROR,
                "chat.message.llm.error",
                conversation_id=conversation_id,
                query_id=query_id,
                duration_ms=round(llm_latency_ms, 1),
                error=exc,
            )
            # Soft-fail in dev so frontend keeps moving while LLM infra is still unstable.
            fallback = translate("error.llm_unavailable", language, error=str(exc))
            await self._emit_query_log(
                payload=payload,
                conversation_id=conversation_id,
                query_id=query_id,
                language=language,
                raw_query=original_message,
                resolved_query=rewritten_query,
                lexical_query=retrieval_request.get("lexical_query"),
                embedding_query=retrieval_request.get("query_text"),
                route=str(router_decision.get("mode")),
                retrieval_mode=retrieval_mode_for_log,
                filters_applied={
                    "filters": effective_filters,
                    "sort": effective_sort,
                    "temporal_query": retrieval_request.get("temporal_query"),
                    "tour_scope": retrieval_request.get("tour_scope"),
                    "selected_artifact": retrieval_request.get("selected_artifact"),
                    "selected_context_mode": retrieval_request.get("selected_context_mode"),
                    "target_museum": retrieval_request.get("search_scope"),
                },
                boosts_applied=self._text_boosts_applied_for_log(
                    router_decision=router_decision,
                    retrieval_request=retrieval_request,
                ),
                retrieved_artifacts=self._log_retrieved_artifact_entries(retrieved_docs, source=retrieved_source_for_log),
                shown_artifacts=self._log_shown_artifact_entries(paged_artifact_results),
                navigation_targets=self._log_navigation_target_entries(
                    navigation_targets=paged_navigation_targets,
                    artifact_results=paged_artifact_results,
                ),
                latency_retrieval_ms=retrieval_latency_ms,
                latency_llm_ms=llm_latency_ms,
                latency_total_ms=(time.monotonic() - request_started_at) * 1000,
                status="error",
                error=str(exc),
                opensearch_query=retrieval_request.get("opensearch_query"),
            )
            return ChatMessageResponse(
                conversation_id=conversation_id,
                query_id=query_id,
                response_format=requested_format,
                reply=fallback,
                model_hint=payload.model_override
                or self.settings.llm_model_resolved,
                image_matches=paged_image_matches,
                artifact_results=paged_artifact_results,
                navigation_targets=paged_navigation_targets,
                results_page=results_page,
                results_page_size=results_page_size,
                results_total=results_total,
                results_has_more=results_has_more,
                results_request_id=results_request_id,
                search_scope=search_scope,
                author=author_card_first,
            )
        if flush_bold_names is not None:
            await flush_bold_names()
        if flush_author_opening is not None:
            await flush_author_opening()
        llm_latency_ms = (time.monotonic() - llm_started_at) * 1000
        log_event(
            logger,
            logging.INFO,
            "chat.message.llm.finish",
            conversation_id=conversation_id,
            query_id=query_id,
            model=llm_response.model,
            response_format=llm_response.response_format.type,
            duration_ms=round(llm_latency_ms, 1),
        )

        # O bloco «[[cartões: …]]» sai antes da sanitização, que trocaria os
        # rótulos [doc_N] pelos títulos.
        llm_text, model_cards = (
            self._split_card_selection(llm_response.text) if select_cards else (llm_response.text, None)
        )
        if answer_draft is not None:
            final_reply_text = answer_draft.opening
        else:
            final_reply_text = sanitize_reply(llm_text)
        # Quick win FILT-02 (modo observação): regista títulos/inventários
        # citados que não existem nos cartões visíveis. Nunca altera a resposta.
        grounding_report = self._grounding_report(
            reply=final_reply_text,
            docs=reply_docs,
            conversation_id=conversation_id,
            query_id=query_id,
            user_message=original_message,
        )
        card_selection: dict[str, Any] | None = preselection
        if select_cards:
            (
                paged_artifact_results,
                paged_image_matches,
                paged_navigation_targets,
                results_total,
                results_has_more,
                card_selection,
            ) = self._select_cards(
                user_message=original_message,
                retrieval_request=retrieval_request,
                artifact_results=paged_artifact_results,
                image_matches=paged_image_matches,
                navigation_targets=paged_navigation_targets,
                model_indices=model_cards,
                results_total=results_total,
                results_has_more=results_has_more,
                reply_text=final_reply_text,
            )
            log_event(
                logger,
                logging.INFO,
                "chat.card_selection",
                conversation_id=conversation_id,
                query_id=query_id,
                **card_selection,
            )

        if answer_draft is None:
            final_reply_text = finish_reply(final_reply_text)
        elif stream_cb_factory is not None:
            # o modelo final não escreveu: o texto segue de uma vez
            await stream_cb_factory()(final_reply_text)
        if finish_committed is not None:
            # o streaming enviou o princípio deste texto: segue o que falta
            await finish_committed(final_reply_text)

        if not carry_filters:
            state.filters = {}
        if not carry_sort:
            state.sort = {}

        self._apply_router_decision_to_state(state=state, router_decision=router_decision)
        self._update_last_result_ids(
            state=state,
            # sem cartões mostrados, «a segunda» do turno seguinte não se refere a nada
            artifact_docs=[] if preselected_none else retrieved_docs,
            preserve_existing_when_empty=bool(router_decision.get("use_history_for_query", False)),
        )
        self.session_store.append_turn(state, role="assistant", text=final_reply_text)
        self._update_rolling_summary(
            state=state,
            latest_user_message=payload.message,
            latest_assistant_message=final_reply_text,
            router_decision=router_decision,
        )
        self.session_store.save(state)
        await self._emit_status(status_cb, "status.answer_ready", language=language)

        await self._emit_query_log(
            payload=payload,
            conversation_id=conversation_id,
            query_id=query_id,
            language=language,
            raw_query=original_message,
            resolved_query=rewritten_query,
            lexical_query=retrieval_request.get("lexical_query"),
            embedding_query=retrieval_request.get("query_text"),
            route=str(router_decision.get("mode")),
            retrieval_mode=retrieval_mode_for_log,
            filters_applied={
                "filters": effective_filters,
                "sort": effective_sort,
                "temporal_query": retrieval_request.get("temporal_query"),
                "tour_scope": retrieval_request.get("tour_scope"),
                "selected_artifact": retrieval_request.get("selected_artifact"),
                "selected_context_mode": retrieval_request.get("selected_context_mode"),
                "target_museum": retrieval_request.get("search_scope"),
            },
            boosts_applied=self._text_boosts_applied_for_log(
                router_decision=router_decision,
                retrieval_request=retrieval_request,
            ),
            retrieved_artifacts=self._log_retrieved_artifact_entries(retrieved_docs, source=retrieved_source_for_log),
            shown_artifacts=self._log_shown_artifact_entries(paged_artifact_results),
            navigation_targets=self._log_navigation_target_entries(
                navigation_targets=paged_navigation_targets,
                artifact_results=paged_artifact_results,
            ),
            latency_retrieval_ms=retrieval_latency_ms,
            latency_llm_ms=llm_latency_ms,
            latency_total_ms=(time.monotonic() - request_started_at) * 1000,
            status="ok",
            error=None,
            opensearch_query=retrieval_request.get("opensearch_query"),
            extra={
                "llm_finish_reason": getattr(llm_response, "finish_reason", None),
                "llm_usage": getattr(llm_response, "usage", None),
                "llm_endpoint": getattr(llm_response, "endpoint", None),
                "grounding": grounding_report,
                "card_selection": card_selection,
                "national_treasure": national_treasure_info,
            },
        )

        log_event(
            logger,
            logging.INFO,
            "chat.message.finish",
            conversation_id=conversation_id,
            query_id=query_id,
            status="ok",
            results_total=results_total,
            shown_artifacts=len(paged_artifact_results),
            shown_images=len(paged_image_matches),
            duration_ms=round((time.monotonic() - request_started_at) * 1000, 1),
        )

        return ChatMessageResponse(
            conversation_id=conversation_id,
            query_id=query_id,
            response_format=llm_response.response_format,
            reply=final_reply_text,
            reply_json=llm_response.parsed_json,
            model_hint=llm_response.model,
            image_matches=paged_image_matches,
            artifact_results=paged_artifact_results,
            navigation_targets=paged_navigation_targets,
            results_page=results_page,
            results_page_size=results_page_size,
            results_total=results_total,
            results_has_more=results_has_more,
            results_request_id=results_request_id,
            search_scope=search_scope,
            author=author_card_first,
        )

    async def regenerate_last_reply(
        self,
        payload: ChatRegenerateRequest,
        *,
        status_cb: StatusCallback | None = None,
    ) -> ChatMessageResponse:
        state = self.session_store.load_or_create(
            conversation_id=payload.conversation_id,
            museum_slug=payload.museum_slug,
        )
        language = self._sync_state_language(state, payload.language)
        if not state.history:
            raise ValueError(translate("error.no_history_regenerate", language))

        while state.history and state.history[-1].role == "assistant":
            state.history.pop()

        if not state.history or state.history[-1].role != "user":
            raise ValueError(translate("error.no_user_message_regenerate", language))

        last_user_message = state.history[-1].text
        state.history.pop()
        self.session_store.save(state)

        regenerated_payload = ChatMessageRequest(
            museum_slug=payload.museum_slug,
            museum_id=payload.museum_id,
            museum_name=payload.museum_name,
            language=language,
            message=last_user_message,
            conversation_id=payload.conversation_id,
            response_format=payload.response_format,
            system_prompt=payload.system_prompt,
            model_override=payload.model_override,
            metadata=payload.metadata,
        )
        return await self.handle_message(regenerated_payload, status_cb=status_cb)

    async def handle_image_message(
        self,
        payload: ChatImageMessageRequest,
        *,
        image_bytes: bytes,
        image_filename: str | None = None,
        image_content_type: str | None = None,
        status_cb: StatusCallback | None = None,
    ) -> ChatMessageResponse:
        conversation_id = payload.conversation_id or str(uuid4())
        requested_format = payload.response_format or ResponseFormatObject(type="text")
        query_id = str(uuid4())
        request_started_at = time.monotonic()
        retrieval_latency_ms: float | None = None
        llm_latency_ms: float | None = None
        explicit_museum_id = self._resolve_explicit_museum_id_values(
            museum_id=payload.museum_id,
            metadata=payload.metadata,
        )
        museum_id = self._resolve_museum_id_values(
            museum_slug=payload.museum_slug,
            museum_id=payload.museum_id,
            metadata=payload.metadata,
        )
        state = self.session_store.load_or_create(
            conversation_id=conversation_id,
            museum_slug=payload.museum_slug,
        )
        language = self._sync_state_language(state, payload.language)
        user_message = (payload.message or "").strip() or translate(
            "message.default_image_query",
            language,
        )
        requested_museum = self._resolve_requested_search_museum(user_message)
        if requested_museum is not None:
            museum_id = requested_museum.museum_id
            explicit_museum_id = requested_museum.museum_id
        search_museum_slug = requested_museum.museum_slug if requested_museum else payload.museum_slug
        search_museum_id = museum_id
        search_museum_name = (
            requested_museum.museum_name
            if requested_museum
            else payload.museum_name
        )
        search_scope = self._build_search_scope(
            current_museum_slug=payload.museum_slug,
            current_museum_id=self._resolve_museum_id_values(
                museum_slug=payload.museum_slug,
                museum_id=payload.museum_id,
                metadata=payload.metadata,
            ),
            current_museum_name=payload.museum_name,
            search_museum_slug=search_museum_slug,
            search_museum_id=search_museum_id,
            search_museum_name=search_museum_name,
        )

        self.session_store.append_turn(state, role="user", text=user_message)
        log_event(
            logger,
            logging.INFO,
            "chat.image.start",
            conversation_id=conversation_id,
            query_id=query_id,
            museum_slug=payload.museum_slug,
            museum_id=payload.museum_id,
            search_museum_slug=search_museum_slug,
            search_museum_id=search_museum_id,
            language=language,
            response_format=requested_format.type,
            image_filename=image_filename,
            image_content_type=image_content_type,
            image_bytes=len(image_bytes or b""),
            message_chars=len(user_message),
        )
        await self._emit_status(status_cb, "status.analyzing_image", language=language)

        image_matches: list[ImageMatchResult] = []
        artifact_docs: list[dict[str, object]] = []
        artifact_results: list[ArtifactResult] = []
        navigation_targets: list[TourNavigationTarget] = []
        image_results_total = 0
        image_opensearch_query: dict[str, Any] | None = None
        retrieval_started_at = time.monotonic()
        try:
            image_embedding = await self.embedding_provider.embed_multimodal_image_bytes(
                image_bytes=image_bytes,
                text=None,
            )
        except Exception as exc:
            retrieval_latency_ms = (time.monotonic() - retrieval_started_at) * 1000
            log_event(
                logger,
                logging.ERROR,
                "chat.image.embedding.error",
                conversation_id=conversation_id,
                query_id=query_id,
                duration_ms=round(retrieval_latency_ms, 1),
                error=exc,
            )
            fallback = translate("error.image_processing_failed", language)
            await self._emit_query_log(
                payload=payload,
                conversation_id=conversation_id,
                query_id=query_id,
                language=language,
                raw_query=user_message,
                resolved_query=user_message,
                lexical_query=None,
                embedding_query=None,
                route="image_search",
                retrieval_mode="image_similarity",
                system_config=self._image_system_config(
                    modality="image", image_bytes=image_bytes),
                filters_applied={
                    "filters": dict(state.filters),
                    "sort": dict(state.sort),
                    "target_museum": search_scope.model_dump(mode="json"),
                },
                boosts_applied={"image_in_tour_boost": self.settings.IMAGE_IN_TOUR_BOOST},
                retrieved_artifacts=[],
                shown_artifacts=[],
                navigation_targets=[],
                latency_retrieval_ms=retrieval_latency_ms,
                latency_llm_ms=None,
                latency_total_ms=(time.monotonic() - request_started_at) * 1000,
                status="error",
                error=str(exc),
            )
            return ChatMessageResponse(
                conversation_id=conversation_id,
                query_id=query_id,
                response_format=requested_format,
                reply=fallback,
                model_hint=payload.model_override or self.settings.llm_model_resolved,
                search_scope=search_scope,
            )

        await self._emit_status(status_cb, "status.searching_collection", language=language)
        image_candidates_k = max(
            self.settings.CHAT_IMAGE_RETRIEVAL_TOP_K,
            self.settings.CHAT_IMAGE_ARTIFACT_TOP_K,
            self.settings.CHAT_RETRIEVAL_CANDIDATES,
            1,
        )
        # Visual reranking scores a wider i2i pool and truncates back to
        # image_candidates_k afterwards (downstream shape unchanged).
        vl_stage = self._resolve_vl_rerank_stage()
        image_rerank_pool_k = image_candidates_k
        if vl_stage != "off":
            image_rerank_pool_k = max(
                image_candidates_k,
                int(self.settings.VL_RERANKER_CANDIDATES),
            )
        image_retrieval_window_size = self._image_retrieval_window_size(
            minimum=image_rerank_pool_k,
        )
        try:
            image_page = await self.opensearch_gateway.search_similar_images_page(
                museum_slug=search_museum_slug,
                museum_id=search_museum_id,
                image_embedding=image_embedding,
                from_offset=0,
                page_size=image_rerank_pool_k,
                retrieval_window_size=image_retrieval_window_size,
            )
            image_opensearch_query = image_page.query_body
            image_hits = image_page.results
            image_results_total = self._bounded_retrieval_total(
                image_page.total,
                image_retrieval_window_size,
            )
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "chat.image.search.error",
                conversation_id=conversation_id,
                query_id=query_id,
                duration_ms=round((time.monotonic() - retrieval_started_at) * 1000, 1),
                error=exc,
            )
            image_hits = []

        # Passe local (pool i2i pré-fusão): corre em local/both, e em global
        # apenas para pedidos SÓ-imagem (aí o pool i2i é o pool inteiro). Em
        # global com texto o rerank é adiado para o pool fundido pós-RRF.
        user_query_text = (payload.message or "").strip()
        has_query_text = bool(user_query_text)
        run_local_vl_pass = self._local_vl_rerank_pass_enabled(
            vl_stage, has_query_text=has_query_text
        )
        image_hits = await self._maybe_rerank_image_hits(
            query_text=user_query_text,
            query_image_bytes=image_bytes,
            image_hits=image_hits,
            top_k=image_candidates_k,
            enabled=run_local_vl_pass,
        )

        # E8: imagem+texto — quando o utilizador forneceu texto real e o modo
        # multimodal está ligado, funde i2i + joint imagem+texto + t2i +
        # pesquisa documental.
        image_text_outcome = None
        if image_hits:
            image_text_outcome = await self._maybe_fuse_image_text(
                message_text=user_query_text,
                museum_slug=search_museum_slug,
                museum_id=search_museum_id,
                i2i_hits=image_hits,
                conversation_id=conversation_id,
                query_id=query_id,
                query_image_bytes=image_bytes,
            )
        if image_text_outcome is not None and vl_stage in {"global", "both"}:
            # Rerank VL global: a query multimodal completa avalia o top-N
            # fundido — candidatos de TODAS as origens, não só do pool i2i.
            image_text_outcome = await self._maybe_global_vl_rerank_outcome(
                outcome=image_text_outcome,
                query_text=user_query_text,
                query_image_bytes=image_bytes,
                conversation_id=conversation_id,
                query_id=query_id,
            )
        elif (
            image_text_outcome is None
            and image_hits
            and has_query_text
            and vl_stage == "global"
        ):
            # Fusão indisponível (modo off ou falha isolada): o pool i2i é o
            # pool inteiro — o passe único de rerank corre agora para o stage
            # global não degradar silenciosamente face ao comportamento local.
            image_hits = await self._maybe_rerank_image_hits(
                query_text=user_query_text,
                query_image_bytes=image_bytes,
                image_hits=image_hits,
                top_k=image_candidates_k,
                enabled=True,
            )

        # Instrumentation: the two image modalities must be distinguishable in
        # the query log (user-study requirement) — plain upload logs
        # image_similarity; the fused joint image+text path logs
        # image_text_joint.
        retrieval_mode_used = ("image_text_joint" if image_text_outcome is not None
                               else "image_similarity")
        if image_text_outcome is not None:
            artifact_docs = list(image_text_outcome.docs)
            image_results_total = image_text_outcome.total
            image_matches = self._build_image_matches(
                image_hits=image_text_outcome.matched_image_hits,
                artifact_docs=artifact_docs,
            )
            await self._emit_status(
                status_cb,
                "status.artifacts_found",
                language=language,
                artifact_count=len(artifact_docs),
            )
        elif image_hits:
            try:
                artifact_docs = await self._fetch_artifact_docs_for_image_hits(
                    museum_slug=search_museum_slug,
                    museum_id=search_museum_id,
                    artifact_museum_id=explicit_museum_id,
                    image_hits=image_hits,
                    top_k=image_candidates_k,
                )
            except Exception as exc:
                log_event(
                    logger,
                    logging.WARNING,
                    "chat.image.artifact_fetch.error",
                    conversation_id=conversation_id,
                    query_id=query_id,
                    image_hits=len(image_hits),
                    error=exc,
                )
                artifact_docs = []

            image_matches = self._build_image_matches(image_hits=image_hits, artifact_docs=artifact_docs)
            await self._emit_status(
                status_cb,
                "status.artifacts_found",
                language=language,
                artifact_count=len(artifact_docs),
            )
        else:
            await self._emit_status(
                status_cb,
                "status.artifacts_found",
                language=language,
                artifact_count=0,
            )
        retrieval_latency_ms = (time.monotonic() - retrieval_started_at) * 1000
        log_event(
            logger,
            logging.INFO,
            "chat.image.retrieval.finish",
            conversation_id=conversation_id,
            query_id=query_id,
            image_hits=len(image_hits),
            artifact_docs=len(artifact_docs),
            results_total=image_results_total,
            duration_ms=round(retrieval_latency_ms, 1),
        )

        artifact_results = await self._build_artifact_results(
            museum_slug=search_museum_slug,
            museum_id=search_museum_id,
            artifact_docs=artifact_docs,
        )
        navigation_targets = self._resolve_navigation_targets(
            museum_slug=search_museum_slug,
            museum_id=search_museum_id,
            docs=artifact_docs,
        )
        image_matches = self._enrich_image_matches(
            context="image",
            conversation_id=conversation_id,
            museum_slug=search_museum_slug,
            image_matches=image_matches,
            artifact_results=artifact_results,
            navigation_targets=navigation_targets,
        )
        (
            paged_artifact_results,
            paged_image_matches,
            paged_navigation_targets,
            results_page,
            results_page_size,
            results_total,
            results_has_more,
        ) = self._build_paged_results(
            state=state,
            artifact_results=artifact_results,
            image_matches=image_matches,
            navigation_targets=navigation_targets,
            page=payload.results_page,
            page_size=payload.results_page_size,
            default_page_size=max(self.settings.CHAT_IMAGE_ARTIFACT_TOP_K, 1),
            total_override=image_results_total,
            retrieval_request={
                # multimodal_image: paginação pós-fusão via snapshot cacheado
                # (o materializer media re-executaria a pesquisa e desfaria a
                # fusão página a página).
                "kind": "multimodal_image" if image_text_outcome is not None else "image",
                "museum_id": search_museum_id,
                "museum_slug": search_museum_slug,
                "artifact_museum_id": explicit_museum_id,
                "search_scope": search_scope.model_dump(mode="json"),
                "image_embedding": image_embedding,
                "retrieval_window_size": image_retrieval_window_size,
                "results_total": image_results_total,
                "opensearch_query": image_opensearch_query,
                "user_message": user_query_text or None,
                "multimodal": (
                    image_text_outcome.debug_payload()
                    if self.settings.MULTIMODAL_DEBUG
                    else {
                        "vl_rerank_stage": vl_stage,
                        "branch_sizes": image_text_outcome.diagnostics.get(
                            "fusion", {}
                        ).get("branch_sizes"),
                        "global_vl_rerank": image_text_outcome.diagnostics.get(
                            "global_vl_rerank"
                        ),
                        "fused_size": image_text_outcome.total,
                    }
                )
                if image_text_outcome is not None
                else None,
            },
        )
        results_request_id = str(
            state.last_paged_retrieval_request.get("results_request_id") or ""
        ).strip() or None

        retrieval_context = self._build_visible_results_retrieval_context(
            artifact_results=paged_artifact_results,
            image_matches=paged_image_matches,
            page=results_page,
            page_size=results_page_size,
            total=results_total,
            match_section_label="visible_image_retrieval_matches",
        )
        retry_context_result_count = (
            len(paged_image_matches) if paged_image_matches else len(paged_artifact_results)
        )

        def build_image_final_message_for_result_count(result_count: int) -> str:
            limited_retrieval_context = self._build_visible_results_retrieval_context(
                artifact_results=paged_artifact_results[: max(result_count, 0)],
                image_matches=paged_image_matches[: max(result_count, 0)],
                page=results_page,
                page_size=results_page_size,
                total=results_total,
                match_section_label="visible_image_retrieval_matches",
            )
            return self._media_final_prompt(
                modality="image",
                museum_name=search_museum_name,
                filters_state=effective_filters,
                user_message=user_message,
                retrieval_context=limited_retrieval_context,
                language=language,
            )

        router_decision: dict[str, object] = {
            "mode": "rag",
            "intent": "image_search",
            "rewritten_query": user_message,
            "needs_retrieval": True,
            "reason": "image_upload",
            "filters_delta": {},
            "sort_delta": {},
        }
        effective_filters = dict(state.filters)
        effective_sort = dict(state.sort)

        final_message = self._media_final_prompt(
            modality="image",
            museum_name=search_museum_name,
            filters_state=effective_filters,
            user_message=user_message,
            retrieval_context=retrieval_context,
            language=language,
        )
        await self._emit_status(status_cb, "status.generating_final_answer", language=language)

        llm_started_at = time.monotonic()
        try:
            llm_response = await self._generate_final_answer_with_context_retries(
                initial_message=final_message,
                response_format=requested_format,
                system_prompt=self._final_system_prompt(payload.system_prompt, language),
                model_override=payload.model_override,
                visible_result_count=retry_context_result_count,
                build_message_for_result_count=build_image_final_message_for_result_count,
                stream_cb_factory=self._final_answer_stream_factory(
                    status_cb, requested_format, query_id=query_id
                ),
            )
        except LLMServiceError as exc:
            llm_latency_ms = (time.monotonic() - llm_started_at) * 1000
            log_event(
                logger,
                logging.ERROR,
                "chat.image.llm.error",
                conversation_id=conversation_id,
                query_id=query_id,
                duration_ms=round(llm_latency_ms, 1),
                error=exc,
            )
            fallback = translate("error.llm_unavailable", language, error=str(exc))
            await self._emit_query_log(
                payload=payload,
                conversation_id=conversation_id,
                query_id=query_id,
                language=language,
                raw_query=user_message,
                resolved_query=user_message,
                lexical_query=None,
                embedding_query=None,
                route="image_search",
                retrieval_mode=retrieval_mode_used,
                system_config=self._image_system_config(
                    modality=("image_text" if image_text_outcome is not None
                              else "image"),
                    image_bytes=image_bytes, outcome=image_text_outcome),
                filters_applied={
                    "filters": effective_filters,
                    "sort": effective_sort,
                    "target_museum": search_scope.model_dump(mode="json"),
                },
                boosts_applied={"image_in_tour_boost": self.settings.IMAGE_IN_TOUR_BOOST},
                retrieved_artifacts=self._log_retrieved_artifact_entries(artifact_docs, source="image"),
                shown_artifacts=self._log_shown_artifact_entries(paged_artifact_results),
                navigation_targets=self._log_navigation_target_entries(
                    navigation_targets=paged_navigation_targets,
                    artifact_results=paged_artifact_results,
                ),
                latency_retrieval_ms=retrieval_latency_ms,
                latency_llm_ms=llm_latency_ms,
                latency_total_ms=(time.monotonic() - request_started_at) * 1000,
                status="error",
                error=str(exc),
                opensearch_query=image_opensearch_query,
            )
            return ChatMessageResponse(
                conversation_id=conversation_id,
                query_id=query_id,
                response_format=requested_format,
                reply=fallback,
                model_hint=payload.model_override or self.settings.llm_model_resolved,
                image_matches=paged_image_matches,
                artifact_results=paged_artifact_results,
                navigation_targets=paged_navigation_targets,
                results_page=results_page,
                results_page_size=results_page_size,
                results_total=results_total,
                results_has_more=results_has_more,
                results_request_id=results_request_id,
                search_scope=search_scope,
            )
        llm_latency_ms = (time.monotonic() - llm_started_at) * 1000
        log_event(
            logger,
            logging.INFO,
            "chat.image.llm.finish",
            conversation_id=conversation_id,
            query_id=query_id,
            model=llm_response.model,
            response_format=llm_response.response_format.type,
            duration_ms=round(llm_latency_ms, 1),
        )

        reply_docs = self._artifact_results_as_prompt_docs(paged_artifact_results) or artifact_docs
        final_reply_text = self._sanitize_assistant_reply(
            llm_response.text,
            docs=reply_docs,
            language=language,
        )
        grounding_report = self._grounding_report(
            reply=final_reply_text,
            docs=reply_docs,
            conversation_id=conversation_id,
            query_id=query_id,
            user_message=user_message,
        )

        self._apply_router_decision_to_state(state=state, router_decision=router_decision)
        self._update_last_result_ids(
            state=state,
            artifact_docs=artifact_docs,
        )
        self.session_store.append_turn(state, role="assistant", text=final_reply_text)
        self._update_rolling_summary(
            state=state,
            latest_user_message=user_message,
            latest_assistant_message=final_reply_text,
            router_decision=router_decision,
        )
        self.session_store.save(state)
        await self._emit_status(status_cb, "status.answer_ready", language=language)

        await self._emit_query_log(
            payload=payload,
            conversation_id=conversation_id,
            query_id=query_id,
            language=language,
            raw_query=user_message,
            resolved_query=user_message,
            lexical_query=None,
            embedding_query=None,
            route="image_search",
            retrieval_mode=retrieval_mode_used,
            system_config=self._image_system_config(
                modality=("image_text" if image_text_outcome is not None else "image"),
                image_bytes=image_bytes, outcome=image_text_outcome),
            filters_applied={
                "filters": effective_filters,
                "sort": effective_sort,
                "target_museum": search_scope.model_dump(mode="json"),
            },
            boosts_applied={"image_in_tour_boost": self.settings.IMAGE_IN_TOUR_BOOST},
            retrieved_artifacts=self._log_retrieved_artifact_entries(artifact_docs, source="image"),
            shown_artifacts=self._log_shown_artifact_entries(paged_artifact_results),
            navigation_targets=self._log_navigation_target_entries(
                navigation_targets=paged_navigation_targets,
                artifact_results=paged_artifact_results,
            ),
            latency_retrieval_ms=retrieval_latency_ms,
            latency_llm_ms=llm_latency_ms,
            latency_total_ms=(time.monotonic() - request_started_at) * 1000,
            status="ok",
            error=None,
            opensearch_query=image_opensearch_query,
            extra={
                "llm_finish_reason": getattr(llm_response, "finish_reason", None),
                "llm_usage": getattr(llm_response, "usage", None),
                "llm_endpoint": getattr(llm_response, "endpoint", None),
                "grounding": grounding_report,
            },
        )

        log_event(
            logger,
            logging.INFO,
            "chat.image.finish",
            conversation_id=conversation_id,
            query_id=query_id,
            status="ok",
            results_total=results_total,
            shown_artifacts=len(paged_artifact_results),
            shown_images=len(paged_image_matches),
            duration_ms=round((time.monotonic() - request_started_at) * 1000, 1),
        )

        return ChatMessageResponse(
            conversation_id=conversation_id,
            query_id=query_id,
            response_format=llm_response.response_format,
            reply=final_reply_text,
            reply_json=llm_response.parsed_json,
            model_hint=llm_response.model,
            image_matches=paged_image_matches,
            artifact_results=paged_artifact_results,
            navigation_targets=paged_navigation_targets,
            results_page=results_page,
            results_page_size=results_page_size,
            results_total=results_total,
            results_has_more=results_has_more,
            results_request_id=results_request_id,
            search_scope=search_scope,
        )

    async def handle_model_message(
        self,
        payload: ChatModelMessageRequest,
        *,
        model_bytes: bytes,
        model_filename: str | None = None,
        model_content_type: str | None = None,
        status_cb: StatusCallback | None = None,
    ) -> ChatMessageResponse:
        conversation_id = payload.conversation_id or str(uuid4())
        requested_format = payload.response_format or ResponseFormatObject(type="text")
        query_id = str(uuid4())
        request_started_at = time.monotonic()
        retrieval_latency_ms: float | None = None
        llm_latency_ms: float | None = None
        explicit_museum_id = self._resolve_explicit_museum_id_values(
            museum_id=payload.museum_id,
            metadata=payload.metadata,
        )
        museum_id = self._resolve_museum_id_values(
            museum_slug=payload.museum_slug,
            museum_id=payload.museum_id,
            metadata=payload.metadata,
        )
        state = self.session_store.load_or_create(
            conversation_id=conversation_id,
            museum_slug=payload.museum_slug,
        )
        language = self._sync_state_language(state, payload.language)
        user_message = (payload.message or "").strip() or translate(
            "message.default_model_query",
            language,
        )
        requested_museum = self._resolve_requested_search_museum(user_message)
        if requested_museum is not None:
            museum_id = requested_museum.museum_id
            explicit_museum_id = requested_museum.museum_id
        search_museum_slug = requested_museum.museum_slug if requested_museum else payload.museum_slug
        search_museum_id = museum_id
        search_museum_name = (
            requested_museum.museum_name
            if requested_museum
            else payload.museum_name
        )
        search_scope = self._build_search_scope(
            current_museum_slug=payload.museum_slug,
            current_museum_id=self._resolve_museum_id_values(
                museum_slug=payload.museum_slug,
                museum_id=payload.museum_id,
                metadata=payload.metadata,
            ),
            current_museum_name=payload.museum_name,
            search_museum_slug=search_museum_slug,
            search_museum_id=search_museum_id,
            search_museum_name=search_museum_name,
        )

        self.session_store.append_turn(state, role="user", text=user_message)
        log_event(
            logger,
            logging.INFO,
            "chat.model.start",
            conversation_id=conversation_id,
            query_id=query_id,
            museum_slug=payload.museum_slug,
            museum_id=payload.museum_id,
            search_museum_slug=search_museum_slug,
            search_museum_id=search_museum_id,
            language=language,
            response_format=requested_format.type,
            model_filename=model_filename,
            model_content_type=model_content_type,
            model_bytes=len(model_bytes or b""),
            message_chars=len(user_message),
        )
        await self._emit_status(status_cb, "status.preparing_model", language=language)

        image_matches: list[ImageMatchResult] = []
        artifact_docs: list[dict[str, object]] = []
        artifact_results: list[ArtifactResult] = []
        navigation_targets: list[TourNavigationTarget] = []
        file_name = (model_filename or "model.glb").strip() or "model.glb"
        model_results_total = 0
        model_image_embeddings: list[list[float]] = []
        model_opensearch_query: dict[str, Any] | None = None

        retrieval_started_at = time.monotonic()
        try:
            retrieval_result = await self.model_retrieval_service.retrieve(
                museum_slug=search_museum_slug,
                museum_id=search_museum_id,
                model_bytes=model_bytes,
                file_name=file_name,
                artifact_museum_id=explicit_museum_id,
                progress_cb=lambda message, fields: self._emit_status(
                    status_cb,
                    message,
                    language=language,
                    **fields,
                ),
            )
            artifact_docs = list(retrieval_result.artifact_docs)
            model_results_total = retrieval_result.image_hits_total
            model_image_embeddings = retrieval_result.image_embeddings
            model_opensearch_query = retrieval_result.opensearch_query
            image_matches = self._build_image_matches(
                image_hits=retrieval_result.image_hits,
                artifact_docs=artifact_docs,
            )
        except Exception as exc:
            retrieval_latency_ms = (time.monotonic() - retrieval_started_at) * 1000
            log_event(
                logger,
                logging.ERROR,
                "chat.model.retrieval.error",
                conversation_id=conversation_id,
                query_id=query_id,
                file_name=file_name,
                duration_ms=round(retrieval_latency_ms, 1),
                error=exc,
            )
            fallback = translate("error.model_processing_failed", language)
            await self._emit_query_log(
                payload=payload,
                conversation_id=conversation_id,
                query_id=query_id,
                language=language,
                raw_query=user_message,
                resolved_query=user_message,
                lexical_query=None,
                embedding_query=None,
                route="model_search",
                retrieval_mode="model_multiview_similarity",
                filters_applied={
                    "filters": dict(state.filters),
                    "sort": dict(state.sort),
                    "target_museum": search_scope.model_dump(mode="json"),
                },
                boosts_applied={"image_in_tour_boost": self.settings.IMAGE_IN_TOUR_BOOST},
                retrieved_artifacts=[],
                shown_artifacts=[],
                navigation_targets=[],
                latency_retrieval_ms=retrieval_latency_ms,
                latency_llm_ms=None,
                latency_total_ms=(time.monotonic() - request_started_at) * 1000,
                status="error",
                error=str(exc),
            )
            return ChatMessageResponse(
                conversation_id=conversation_id,
                query_id=query_id,
                response_format=requested_format,
                reply=fallback,
                model_hint=payload.model_override or self.settings.llm_model_resolved,
                search_scope=search_scope,
            )
        retrieval_latency_ms = (time.monotonic() - retrieval_started_at) * 1000
        log_event(
            logger,
            logging.INFO,
            "chat.model.retrieval.finish",
            conversation_id=conversation_id,
            query_id=query_id,
            file_name=file_name,
            artifact_docs=len(artifact_docs),
            image_matches=len(image_matches),
            results_total=model_results_total,
            duration_ms=round(retrieval_latency_ms, 1),
        )

        await self._emit_status(
            status_cb,
            "status.artifacts_found",
            language=language,
            artifact_count=len(artifact_docs),
        )

        artifact_results = await self._build_artifact_results(
            museum_slug=search_museum_slug,
            museum_id=search_museum_id,
            artifact_docs=artifact_docs,
        )
        navigation_targets = self._resolve_navigation_targets(
            museum_slug=search_museum_slug,
            museum_id=search_museum_id,
            docs=artifact_docs,
        )
        image_matches = self._enrich_image_matches(
            context="model",
            conversation_id=conversation_id,
            museum_slug=search_museum_slug,
            image_matches=image_matches,
            artifact_results=artifact_results,
            navigation_targets=navigation_targets,
        )
        (
            paged_artifact_results,
            paged_image_matches,
            paged_navigation_targets,
            results_page,
            results_page_size,
            results_total,
            results_has_more,
        ) = self._build_paged_results(
            state=state,
            artifact_results=artifact_results,
            image_matches=image_matches,
            navigation_targets=navigation_targets,
            page=payload.results_page,
            page_size=payload.results_page_size,
            default_page_size=max(self.settings.CHAT_IMAGE_ARTIFACT_TOP_K, 1),
            total_override=model_results_total,
            retrieval_request={
                "kind": "model",
                "museum_id": search_museum_id,
                "museum_slug": search_museum_slug,
                "artifact_museum_id": explicit_museum_id,
                "search_scope": search_scope.model_dump(mode="json"),
                "image_embeddings": model_image_embeddings,
                "retrieval_window_size": retrieval_result.retrieval_window_size,
                "results_total": model_results_total,
                "opensearch_query": model_opensearch_query,
            },
        )
        results_request_id = str(
            state.last_paged_retrieval_request.get("results_request_id") or ""
        ).strip() or None

        retrieval_context = self._build_visible_results_retrieval_context(
            artifact_results=paged_artifact_results,
            image_matches=paged_image_matches,
            page=results_page,
            page_size=results_page_size,
            total=results_total,
            match_section_label="visible_model_view_matches",
        )
        retry_context_result_count = (
            len(paged_image_matches) if paged_image_matches else len(paged_artifact_results)
        )

        def build_model_final_message_for_result_count(result_count: int) -> str:
            limited_retrieval_context = self._build_visible_results_retrieval_context(
                artifact_results=paged_artifact_results[: max(result_count, 0)],
                image_matches=paged_image_matches[: max(result_count, 0)],
                page=results_page,
                page_size=results_page_size,
                total=results_total,
                match_section_label="visible_model_view_matches",
            )
            return self._media_final_prompt(
                modality="model",
                museum_name=search_museum_name,
                filters_state=effective_filters,
                user_message=user_message,
                retrieval_context=limited_retrieval_context,
                language=language,
            )

        router_decision: dict[str, object] = {
            "mode": "rag",
            "intent": "model_search",
            "rewritten_query": user_message,
            "needs_retrieval": True,
            "reason": "model_upload",
            "filters_delta": {},
            "sort_delta": {},
        }
        effective_filters = dict(state.filters)
        effective_sort = dict(state.sort)

        final_message = self._media_final_prompt(
            modality="model",
            museum_name=search_museum_name,
            filters_state=effective_filters,
            user_message=user_message,
            retrieval_context=retrieval_context,
            language=language,
        )
        await self._emit_status(status_cb, "status.generating_final_answer", language=language)

        llm_started_at = time.monotonic()
        try:
            llm_response = await self._generate_final_answer_with_context_retries(
                initial_message=final_message,
                response_format=requested_format,
                system_prompt=self._final_system_prompt(payload.system_prompt, language),
                model_override=payload.model_override,
                visible_result_count=retry_context_result_count,
                build_message_for_result_count=build_model_final_message_for_result_count,
                stream_cb_factory=self._final_answer_stream_factory(
                    status_cb, requested_format, query_id=query_id
                ),
            )
        except LLMServiceError as exc:
            llm_latency_ms = (time.monotonic() - llm_started_at) * 1000
            log_event(
                logger,
                logging.ERROR,
                "chat.model.llm.error",
                conversation_id=conversation_id,
                query_id=query_id,
                duration_ms=round(llm_latency_ms, 1),
                error=exc,
            )
            fallback = translate("error.llm_unavailable", language, error=str(exc))
            await self._emit_query_log(
                payload=payload,
                conversation_id=conversation_id,
                query_id=query_id,
                language=language,
                raw_query=user_message,
                resolved_query=user_message,
                lexical_query=None,
                embedding_query=None,
                route="model_search",
                retrieval_mode="model_multiview_similarity",
                filters_applied={
                    "filters": effective_filters,
                    "sort": effective_sort,
                    "target_museum": search_scope.model_dump(mode="json"),
                },
                boosts_applied={"image_in_tour_boost": self.settings.IMAGE_IN_TOUR_BOOST},
                retrieved_artifacts=self._log_retrieved_artifact_entries(artifact_docs, source="model"),
                shown_artifacts=self._log_shown_artifact_entries(paged_artifact_results),
                navigation_targets=self._log_navigation_target_entries(
                    navigation_targets=paged_navigation_targets,
                    artifact_results=paged_artifact_results,
                ),
                latency_retrieval_ms=retrieval_latency_ms,
                latency_llm_ms=llm_latency_ms,
                latency_total_ms=(time.monotonic() - request_started_at) * 1000,
                status="error",
                error=str(exc),
                opensearch_query=model_opensearch_query,
            )
            return ChatMessageResponse(
                conversation_id=conversation_id,
                query_id=query_id,
                response_format=requested_format,
                reply=fallback,
                model_hint=payload.model_override or self.settings.llm_model_resolved,
                image_matches=paged_image_matches,
                artifact_results=paged_artifact_results,
                navigation_targets=paged_navigation_targets,
                results_page=results_page,
                results_page_size=results_page_size,
                results_total=results_total,
                results_has_more=results_has_more,
                results_request_id=results_request_id,
                search_scope=search_scope,
            )
        llm_latency_ms = (time.monotonic() - llm_started_at) * 1000
        log_event(
            logger,
            logging.INFO,
            "chat.model.llm.finish",
            conversation_id=conversation_id,
            query_id=query_id,
            model=llm_response.model,
            response_format=llm_response.response_format.type,
            duration_ms=round(llm_latency_ms, 1),
        )

        reply_docs = self._artifact_results_as_prompt_docs(paged_artifact_results) or artifact_docs
        final_reply_text = self._sanitize_assistant_reply(
            llm_response.text,
            docs=reply_docs,
            language=language,
        )
        grounding_report = self._grounding_report(
            reply=final_reply_text,
            docs=reply_docs,
            conversation_id=conversation_id,
            query_id=query_id,
            user_message=user_message,
        )

        self._apply_router_decision_to_state(state=state, router_decision=router_decision)
        self._update_last_result_ids(
            state=state,
            artifact_docs=artifact_docs,
        )
        self.session_store.append_turn(state, role="assistant", text=final_reply_text)
        self._update_rolling_summary(
            state=state,
            latest_user_message=user_message,
            latest_assistant_message=final_reply_text,
            router_decision=router_decision,
        )
        self.session_store.save(state)
        await self._emit_status(status_cb, "status.answer_ready", language=language)

        await self._emit_query_log(
            payload=payload,
            conversation_id=conversation_id,
            query_id=query_id,
            language=language,
            raw_query=user_message,
            resolved_query=user_message,
            lexical_query=None,
            embedding_query=None,
            route="model_search",
            retrieval_mode="model_multiview_similarity",
            filters_applied={
                "filters": effective_filters,
                "sort": effective_sort,
                "target_museum": search_scope.model_dump(mode="json"),
            },
            boosts_applied={"image_in_tour_boost": self.settings.IMAGE_IN_TOUR_BOOST},
            retrieved_artifacts=self._log_retrieved_artifact_entries(artifact_docs, source="model"),
            shown_artifacts=self._log_shown_artifact_entries(paged_artifact_results),
            navigation_targets=self._log_navigation_target_entries(
                navigation_targets=paged_navigation_targets,
                artifact_results=paged_artifact_results,
            ),
            latency_retrieval_ms=retrieval_latency_ms,
            latency_llm_ms=llm_latency_ms,
            latency_total_ms=(time.monotonic() - request_started_at) * 1000,
            status="ok",
            error=None,
            opensearch_query=model_opensearch_query,
            extra={
                "llm_finish_reason": getattr(llm_response, "finish_reason", None),
                "llm_usage": getattr(llm_response, "usage", None),
                "llm_endpoint": getattr(llm_response, "endpoint", None),
                "grounding": grounding_report,
            },
        )

        log_event(
            logger,
            logging.INFO,
            "chat.model.finish",
            conversation_id=conversation_id,
            query_id=query_id,
            status="ok",
            results_total=results_total,
            shown_artifacts=len(paged_artifact_results),
            shown_images=len(paged_image_matches),
            duration_ms=round((time.monotonic() - request_started_at) * 1000, 1),
        )

        return ChatMessageResponse(
            conversation_id=conversation_id,
            query_id=query_id,
            response_format=llm_response.response_format,
            reply=final_reply_text,
            reply_json=llm_response.parsed_json,
            model_hint=llm_response.model,
            image_matches=paged_image_matches,
            artifact_results=paged_artifact_results,
            navigation_targets=paged_navigation_targets,
            results_page=results_page,
            results_page_size=results_page_size,
            results_total=results_total,
            results_has_more=results_has_more,
            results_request_id=results_request_id,
            search_scope=search_scope,
        )

    def _is_tour_pieces_list_query(self, message: str) -> bool:
        """«Que peças posso ver nesta visita?», «o que há para ver na visita?»,
        «lista as peças da visita», «what can I see in this tour?».

        Nomeia a visita, pede peças em geral (ou «o que ver»), e não traz
        mais nada: «que vestidos há nesta visita» é uma pesquisa com âmbito."""
        tokens = self._fold_query_text(message).split()
        if not tokens or not any(t in _TOUR_SCOPE_WORDS for t in tokens):
            return False
        asks_pieces = any(t in _TOUR_PIECES_WORDS for t in tokens)
        asks_what_to_see = ("que" in tokens or "what" in tokens) and any(
            t in {"ver", "visitar", "observar", "conhecer", "see", "visit"} for t in tokens
        )
        if not (asks_pieces or asks_what_to_see):
            return False
        return all(t in _TOUR_PIECES_LIST_WORDS for t in tokens)

    async def _answer_tour_pieces_fast_path(
        self,
        *,
        payload: ChatMessageRequest,
        state: ChatSessionState,
        conversation_id: str,
        query_id: str,
        language: str,
        requested_format: ResponseFormatObject,
        request_started_at: float,
        status_cb: StatusCallback | None,
    ) -> ChatMessageResponse:
        """Todas as peças assinaladas na visita, pela ordem da visita, sem
        pesquisa nem LLM: as fichas vêm do índice numa só chamada e os cartões
        saem paginados («ver mais» pela cache da sessão)."""
        museum_slug = payload.museum_slug
        museum_id = self._resolve_museum_id(payload)
        await self._emit_status(status_cb, "status.analyzing_request", language=language)
        rooms = self.tour_navigation_service.list_rooms(museum_slug=museum_slug, museum_id=museum_id)
        inventories: list[str] = []
        targets: list[dict[str, Any]] = []
        seen: set[str] = set()
        rooms_with_pieces = 0
        for room in rooms:
            if room.get("inventories"):
                rooms_with_pieces += 1
            room_inventories = [i for i in (room.get("inventories") or []) if self._normalize_inventory_key(i) not in seen]
            for inventory in room_inventories:
                seen.add(self._normalize_inventory_key(inventory))
                inventories.append(inventory)
            targets.extend(room.get("targets") or [])
        described = {"known": bool(inventories), "scope": "tour", "room": None, "inventories": inventories, "targets": targets}

        def intro(docs: list[dict[str, object]]) -> str:
            if not docs:
                return translate("message.tour_pieces_none", language)
            return translate("message.tour_pieces_list", language, count=len(docs), rooms=rooms_with_pieces)

        return await self._finish_tour_context_answer(
            payload=payload,
            state=state,
            conversation_id=conversation_id,
            query_id=query_id,
            language=language,
            requested_format=requested_format,
            request_started_at=request_started_at,
            status_cb=status_cb,
            described=described,
            room_name=None,
            intro=intro,
            pieces_key=None,
            facts=None,
            fast_path="tour_pieces",
            tour_room=None,
            log_extra={"tour_pieces": {"inventories": len(inventories), "rooms": rooms_with_pieces}},
        )

    def _catalogue_date_text(self, doc: dict[str, Any]) -> str:
        """O texto da data de uma ficha, para os cartões e para os prompts: os
        números do export («16», «-5») saem por extenso («século XVI», «século
        V a.C.»); o texto livre fica como está no índice."""
        raw = str(doc.get("date_or_period") or "").strip()
        return readable_catalogue_date(raw, doc.get("start_year"), doc.get("end_year"))

    # ----- Listagens do acervo ----- #

    _FUNCTION_CHOICE_TIMEOUT_SECONDS = 6.0
    _SMALL_TALK_REPLIES = {
        "greeting": "message.smalltalk_reply", "thanks": "message.smalltalk_thanks_reply", "goodbye": "message.smalltalk_bye_reply",
    }

    async def _museum_categories(self, *, museum_slug: str, museum_id: str | None) -> list[tuple[str, int]]:
        """As categorias do catálogo deste museu, (nome, peças), das que têm mais para as que têm menos.
        Pedem-se uma vez por museu."""
        cache = getattr(self, "_museum_categories_cache", None)
        if cache is None:
            cache = self._museum_categories_cache = {}
        cache_key = (museum_slug, museum_id)
        if cache_key not in cache:
            result = await self.opensearch_gateway.aggregate_facet(museum_slug=museum_slug, museum_id=museum_id, field="category", size=60)
            cache[cache_key] = [(str(label), int(count or 0)) for label, count in result.get("values") or []]
        return cache[cache_key]

    async def _function_scope(
        self, call: FunctionCall | None, *, message: str, museum_slug: str, museum_id: str | None, said: str | None = None,
    ) -> dict[str, Any]:
        """O que os campos da função dizem à pesquisa, depois de conferidos com os dados do museu.

        search_artworks: o `material` passa a ser as peças que o têm (o material normalizado dos campos
        enriquecidos, mais as fichas que o escrevem) e o `author`, o autor do museu com esse nome.
        get_artwork: o `inventory_number` vai buscar a ficha; sem ele, o `title` passa a ser as peças com
        esse título. explain_term: as peças cujas fichas falam do termo.

        O autor é o passo «só peças do autor» feito antes da pesquisa: com o nome confirmado na lista de
        autores do museu, o modelo diz se o visitante quer só as obras dele (build_author_only_prompt;
        «obras de Cranach e de Holbein» e «parecidas com as de Zurbarán» não são). Com «A» a pesquisa
        filtra pelo autor. Depois da pesquisa já não se pergunta nada (_author_before_answer).

        Devolve {"ids": as peças a que a pesquisa fica restrita, ou None; "author": AuthorGroup ou None;
        "author_only": se a pesquisa filtra por ele; "inventory_number"; "term": o termo, quando há fichas
        que falam dele; "read_as": o que ficou, para o registo}. Um campo que os dados não confirmam não
        filtra: a pesquisa corre como sem ele. Uma falha é «sem filtros». `said`: a mensagem do visitante, quando
        `message` é o pedido completado de um seguimento (as ligações dela valem por cima, _logic_scope)."""
        scope: dict[str, Any] = self._no_function_scope()
        if not museum_id:
            return scope

        async def with_text(text: str, fields: list[str]) -> list[str]:
            return await self.opensearch_gateway.artifact_ids_with_text(museum_id=museum_id, text=text, fields=fields)

        if call is None:
            # Sem função, um «sem» ou um «só» ainda é um filtro: «Há esculturas que não sejam portuguesas?» saiu como
            # `list_values · field=origins`, que não existe, e a pesquisa trazia esculturas portuguesas.
            try:
                await self._logic_scope(scope, args={}, message=message, said=said, museum_slug=museum_slug,
                                        museum_id=museum_id, with_text=with_text, restrictive_only=True)
            except Exception as exc:  # noqa: BLE001
                log_event(logger, logging.WARNING, "chat.logic_scope.error", error=exc)
            return scope
        args, read_as = call.args, scope["read_as"]

        async def author(name: str, *, said_by_model: bool) -> bool:
            """Regista o autor do museu que o nome diz e se a pesquisa filtra por ele; False sem autor.
            `said_by_model`: o modelo pôs o nome no campo `author`. Num termo de explain_term («Quem foi a
            rainha D. Amélia?») ainda não se sabe se é um artista: pergunta-se (build_author_name_prompt)."""
            group = author_named(name, await self._author_directory(museum_slug=museum_slug, museum_id=museum_id)) if name else None
            if group is None:
                return False
            words = words_in_message(message, group) or name
            if not said_by_model and await self._what_the_words_name(message=message, words=words) != "A":
                return False
            answer = await self._asks_only_for_author(message=message, words=words)
            if answer is None:
                return False  # a pergunta falhou: o autor decide-se depois da pesquisa, como sempre
            scope["author"], scope["author_only"] = group, answer == "A"
            read_as["author"] = {"name": group.name, "only": answer == "A"}
            return True

        try:
            if call.name == function_calls.SEARCH:
                material = str(args.get("material") or "").strip()
                if material:
                    vocabulary = (await self._enriched_vocabulary(museum_id)).get("enr_materiais") or []
                    values = enriched_fields.values_in(material, vocabulary)
                    ids: set[str] = set()
                    if values:
                        ids.update(await self.opensearch_gateway.enriched_artifact_ids(
                            museum_id=museum_id, clauses=[{"enr_materiais": values}]
                        ))
                    for text in values or [material]:
                        ids.update(await with_text(text, ["search_text"]))
                    if ids:
                        scope["ids"] = ids
                        read_as["material"] = {"said": material, "values": values, "pieces": len(ids)}
                await author(str(args.get("author") or "").strip(), said_by_model=True)
                try:
                    await self._logic_scope(
                        scope, args=args, message=message, said=said, museum_slug=museum_slug, museum_id=museum_id, with_text=with_text)
                except Exception as exc:  # noqa: BLE001
                    # as ligações só mudam o scope no fim: uma falha deixa os outros campos como estavam
                    log_event(logger, logging.WARNING, "chat.logic_scope.error", error=exc)
            elif call.name == function_calls.ARTWORK:
                number = str(args.get("inventory_number") or "").strip()
                title = str(args.get("title") or "").strip()
                if number:
                    scope["inventory_number"] = number
                elif title:
                    titled = await with_text(title, ["title"])
                    if titled:
                        scope["ids"] = set(titled)
                        read_as["title"] = {"said": title, "pieces": len(titled)}
            elif call.name == function_calls.EXPLAIN:
                term = str(args.get("term") or "").strip()
                # «estilo manuelino», «arte namban»: as fichas dizem «manuelino» e «namban», sem a palavra da classe
                bare = " ".join(word for word in term.split() if fold_request(word) not in self._TERM_CLASS_WORDS) or term
                # «Quem foi Gregório Lopes?»: o termo é um autor do museu
                speaking = [] if await author(term, said_by_model=False) else (await with_text(bare, ["search_text"]) if term else [])
                if speaking:
                    scope["ids"], scope["term"] = set(speaking), term
                    read_as["term"] = {"said": term, "pieces": len(speaking)}
        except Exception as exc:  # noqa: BLE001
            log_event(logger, logging.WARNING, "chat.function_scope.error", function=call.name, error=exc)
            return self._no_function_scope()
        return scope

    _MATERIAL_FIELDS = ["support_or_material.text", "technique.text"]

    async def _logic_scope(
        self, scope: dict[str, Any], *, args: dict[str, Any], message: str, museum_slug: str, museum_id: str, with_text,
        said: str | None = None, restrictive_only: bool = False,
    ) -> None:
        """As ligações do pedido («e», «ou», «só/apenas», «sem/exceto/que não sejam») em todos os campos que se
        conferem com o índice: o tipo, o material, a técnica, a origem, o autor e a época (app/services/
        request_logic.py, docs/e-ou-so-sem.md). Cada valor passa a ser as peças que o têm; os valores ligados
        juntam-se («ou»: umas ou outras; «e» no material e na técnica: as que têm os dois, se houver), «sem» tira
        e «só» fica com as que têm esse valor e nenhum outro do mesmo campo. Os campos diferentes cruzam-se.

        Sem ligações no pedido não muda nada. Com elas, as peças que ficam são o filtro (scope["ids"]) e a
        pesquisa não volta a correr sem ele nem enche os cartões com peças parecidas (scope["only"]): sem peças, a
        resposta diz que não há. Os campos da função que as ligações cobrem deixam de filtrar por si (o tipo do
        catálogo, o autor, os anos que a pesquisa leria no pedido: «que não sejam do século XVIII» não pode
        filtrar pelo século XVIII)."""
        text = request_logic.fold(message)
        if not text:
            return
        vocabulary = await self._enriched_vocabulary(museum_id)
        categories = [label for label, _count in await self._museum_categories(museum_slug=museum_slug, museum_id=museum_id)]
        authors = await self._logic_authors(text, args=args, museum_slug=museum_slug, museum_id=museum_id)
        patterns = request_logic.vocabulary_patterns(vocabulary, categories)
        logic = request_logic.parse(text, patterns, [m for m, _g in authors])
        if said and request_logic.fold(said) != text:
            # Num seguimento, o modelo completa o pedido e às vezes deixa cair a ligação: «e apenas de prata» depois
            # de «Encontra cruzes de prata» deu outra vez «Encontra cruzes de prata». O que a mensagem do visitante
            # liga vale por cima (request_logic.overlay).
            logic = request_logic.overlay(logic, request_logic.parse(request_logic.fold(said), patterns))
        # um autor sozinho («só as obras de Zurbarán», «pinturas de Bosch do século XVI ou XVII») fica com o passo do
        # autor (a ficha dele e «só as obras dele?»); as ligações tratam os autores ligados e os que ficam de fora
        logic.groups = [g for g in logic.groups if not (g.field == "autor" and len(g.values) == 1 and not g.negated)]
        if not logic.active or restrictive_only and not any(g.negated or g.only for g in logic.groups):
            # sem função só contam «sem» e «só»: «a diferença entre óleo e têmpera» não é um filtro
            return
        groups_by_key = {mention.value: group for mention, group in authors}
        originals = {
            field: {request_logic.fold(value): value for value in vocabulary.get(enriched) or []}
            for field, enriched in (("tipo", "enr_tipo"), ("material", "enr_materiais"), ("tecnica", "enr_tecnicas"))
        }
        category_labels = {request_logic.fold(label): label for label in categories}
        gateway = self.opensearch_gateway

        async def where(clause: dict[str, Any] | None) -> set[str]:
            return set(await gateway.artifact_ids_where(museum_id=museum_id, clause=clause))

        async def any_text(words: list[str], fields: list[str]) -> set[str]:
            if not words:
                return set()
            return await where({"bool": {"should": [
                {"multi_match": {"query": word, "fields": fields, "type": "phrase"}} for word in words
            ], "minimum_should_match": 1}})

        async def enriched(field: str, values: list[str]) -> set[str]:
            values = [value for value in values if value]
            if not values:
                return set()
            return set(await gateway.enriched_artifact_ids(museum_id=museum_id, clauses=[{field: values}]))

        def years(value: str) -> tuple[int, int]:
            start, end = value.split(":")
            return int(start), int(end)

        async def pieces(field: str, value: str, *, only: bool) -> set[str]:
            """As peças com este valor; com `only`, as que não têm outro do mesmo campo."""
            if field == "tipo":
                found = await enriched("enr_tipo", [originals["tipo"].get(value, "")])
                starts = [f"{lead}{form}" for form in request_logic.forms(value)
                          for lead in ("", "par de ", "conjunto de ", "pequeno ", "pequena ")]
                found |= set(await gateway.artifact_ids_with_title_start(museum_id=museum_id, starts=starts))
                if value in category_labels:
                    found |= await where({"term": {"category": category_labels[value]}})
                return found
            if field == "material":
                original = originals["material"].get(value, value)
                # como o `material` da função: o campo enriquecido e as fichas que o escrevem
                found = await enriched("enr_materiais", [original]) | set(await with_text(original, self._MATERIAL_FIELDS)) | set(
                    await with_text(original, ["search_text"]))
                if only:
                    group = next((g for g in request_logic.MATERIAL_GROUPS if value in g), None)
                    if group is not None:
                        # os outros materiais do vocabulário do museu e os dos grupos, sem as decorações; as
                        # palavras de duas letras («lã») apanhavam outras coisas nas fichas
                        known = set(originals["material"]) | {v for g in request_logic.MATERIAL_GROUPS for v in g}
                        others = sorted(v for v in known - group - request_logic.DECORATION if len(v) > 2)
                        found -= await any_text([originals["material"].get(v, v) for v in others], self._MATERIAL_FIELDS)
                return found
            if field == "tecnica":
                original = originals["tecnica"].get(value, value)
                return await enriched("enr_tecnicas", [original]) | set(await with_text(original, ["technique.text"]))
            if field == "origem":
                found = await origin_pieces([value])
                if only:
                    found -= await origin_pieces([c for c in request_logic.ORIGINS if c != value])
                return found
            if field == "autor":
                group = groups_by_key.get(value)
                if group is None:
                    return set()
                found = await where({"terms": {"creator_ids": list(group.ids)}})
                if only and found:
                    docs = await gateway.fetch_artifacts_by_ids(
                        museum_slug=museum_slug, museum_id=museum_id, artifact_ids=sorted(found), top_k=len(found))
                    mine = set(group.ids)
                    found = {str(doc.get("artifact_id")) for doc in docs if set(doc.get("creator_ids") or []) <= mine}
                return found
            if field == "epoca":
                start, end = years(value)
                if only:  # as datas cabem inteiras
                    return await where({"bool": {"filter": [
                        {"range": {"start_year": {"gte": start, "lte": end}}}, {"range": {"end_year": {"gte": start, "lte": end}}}]}})
                return await where({"bool": {"filter": [
                    {"range": {"start_year": {"lte": end}}}, {"range": {"end_year": {"gte": start}}}]}})
            return set()

        async def origin_pieces(countries: list[str]) -> set[str]:
            """As peças destes países: o país enriquecido e o centro de fabrico (o país, as cidades, o adjetivo)."""
            words = [word for country in countries
                     for word in request_logic.ORIGIN_PLACES.get(country, ()) + request_logic.ORIGIN_WORDS.get(country, ())]
            return await enriched("enr_origem_pais", countries) | await any_text(words, ["production_center.text"])

        async def known(field: str) -> set[str] | None:
            """As peças cujas fichas dizem este campo; None: todas. «Esculturas que não sejam de madeira» são as
            que as fichas dizem de outro material: só 64 das 299 esculturas dizem o material, e as outras, muitas
            de madeira, não podem passar por «não são de madeira». Um autor que não está na ficha não é o
            que se tira; um tipo, todas as peças o têm."""
            if field == "material":
                words = {request_logic.fold(v) for v in originals["material"]} | {v for g in request_logic.MATERIAL_GROUPS for v in g}
                return await enriched("enr_materiais", list(originals["material"].values())) | await any_text(
                    sorted(w for w in words if len(w) > 2), self._MATERIAL_FIELDS)
            if field == "origem":
                return await origin_pieces(list(request_logic.ORIGINS))
            if field == "epoca":
                return await where({"exists": {"field": "start_year"}})
            if field == "tecnica":
                return await enriched("enr_tecnicas", list(originals["tecnica"].values())) | await where(
                    {"bool": {"must": [{"exists": {"field": "technique"}}], "must_not": [{"term": {"technique": ""}}]}})
            return None

        async def group_pieces(group: request_logic.Group) -> set[str]:
            sets = [await pieces(group.field, value, only=group.only and not group.negated) for value in group.values]
            if group.op == "and" and len(sets) > 1:
                both = set.intersection(*sets)
                if both:
                    return both
            return set().union(*sets)

        found_by_group = [(group, await group_pieces(group)) for group in logic.groups]

        def combine(groups: list[tuple[request_logic.Group, set[str]]]) -> tuple[dict[str, set[str]], set[str]]:
            included: dict[str, set[str]] = {}
            excluded: set[str] = set()
            for group, found in groups:
                if group.negated:
                    excluded |= found
                else:
                    # o mesmo campo em sítios diferentes («brincos de ouro e colares de prata»): uns ou outros
                    included[group.field] = included.get(group.field, set()) | found
            return included, excluded

        # Uma origem pedida só filtra onde as fichas dizem a origem: das 1465 pinturas só 26 a dizem, e «pinturas
        # portuguesas ou espanholas» ficava com 19 pinturas espanholas e catalãs. Se menos de metade das peças candidatas a diz, essa origem fica
        # com a pesquisa por palavras, como antes. («Que não sejam portuguesas» fica: são as que as fichas dizem
        # de outro sítio.)
        if any(group.field == "origem" and not group.negated for group, _found in found_by_group):
            others, _excluded = combine([(g, f) for g, f in found_by_group if g.field != "origem"])
            candidates = set.intersection(*others.values()) if others else await where(None)
            with_origin = await known("origem") or set()
            if candidates and len(candidates & with_origin) < len(candidates) / 2:
                found_by_group = [(g, f) for g, f in found_by_group if g.field != "origem" or g.negated]
                logic.groups = [g for g in logic.groups if g.field != "origem" or g.negated]
                scope["read_as"]["origin_unknown"] = {"pieces": len(candidates), "with_origin": len(candidates & with_origin)}
                if not logic.active:
                    return
        included, excluded = combine(found_by_group)
        if included:
            ids = set.intersection(*included.values())
        else:
            ids = await where(None)
        ids -= excluded
        for field in sorted({group.field for group in logic.groups if group.negated}):
            known_ids = await known(field)
            if known_ids is not None:
                ids &= known_ids
        if "material" not in logic.fields() and scope["ids"] is not None:
            ids &= scope["ids"]
        scope["ids"], scope["only"] = ids, True
        scope["drop_category"] = "tipo" in logic.fields()
        scope["dates_in_ids"] = "epoca" in logic.fields()
        if "autor" in logic.fields():
            # os autores ligados («de Cranach e de Holbein», «que não sejam de Bosch») já estão nas peças
            scope["author"], scope["author_only"] = None, False
            scope["read_as"].pop("author", None)
        if "material" in logic.fields():
            scope["read_as"].pop("material", None)
        scope["read_as"]["logic"] = {"said": logic.describe({key: g.name for key, g in groups_by_key.items()}), "pieces": len(ids)}

    @staticmethod
    def _authors_named_any(name: str, directory: AuthorDirectory) -> AuthorGroup | None:
        """O autor que o nome diz (author_named) ou, quando o nome serve a vários («Cranach»: o Velho e o Jovem),
        todos eles juntos, até quatro: numa ligação («obras de Cranach e de Holbein») ficam as obras de todos."""
        group = author_named(name, directory)
        if group is not None:
            return group
        words = {token for token in fold_request(name).split() if len(token) >= 3 and not token.isdigit()}
        if not words or words <= {"de", "da", "do", "dos", "das"}:
            return None
        having = [g for g in directory.groups if words <= g.tokens and not is_unknown_author(g.name)]
        if not 1 < len(having) <= 4:
            return None
        return AuthorGroup(
            key="+".join(g.key for g in having), name=" / ".join(g.name for g in having),
            ids=[i for g in having for i in g.ids], names=[n for g in having for n in g.names],
            count=sum(g.count for g in having), tokens=frozenset().union(*(g.tokens for g in having)),
        )

    async def _logic_authors(
        self, text: str, *, args: dict[str, Any], museum_slug: str, museum_id: str,
    ) -> list[tuple[request_logic.Mention, AuthorGroup]]:
        """Os autores do museu que o pedido (dobrado) nomeia: o do campo `author` da função (que pode trazer
        vários, «Cranach e Holbein») e os que estão ligados a ele por «e», «ou», «nem» ou vírgulas («de Bosch ou
        de Dürer»). Cada um com a posição no texto."""
        said = str(args.get("author") or "").strip()
        if not said:
            return []
        directory = await self._author_directory(museum_slug=museum_slug, museum_id=museum_id)
        found: list[tuple[request_logic.Mention, AuthorGroup]] = []

        def place(group: AuthorGroup, after: int = 0) -> request_logic.Mention | None:
            words = [w for w in request_logic.fold(words_in_message(text, group)).split() if w != ","]
            if not words:
                return None
            match = re.search(r"\b" + r"\s+(?:\w+\s+)?".join(map(re.escape, words)) + r"\b", text[after:])
            if not match:
                return None
            return request_logic.Mention("autor", group.key, after + match.start(), after + match.end())

        for part in re.split(r"\s*(?:,|\be\b|\bou\b|\bnem\b)\s*", said):
            group = self._authors_named_any(part, directory) if part.strip() else None
            mention = place(group) if group is not None else None
            if mention is not None and all(mention.value != other.value for other, _g in found):
                found.append((mention, group))
        # os nomes ligados aos que se encontraram
        queue = list(found)
        while queue:
            mention, _group = queue.pop(0)
            more = re.match(r"\s*(?:,|e|ou|nem)\s+(?:(?:de|do|da|dos|das)\s+)?((?:\w+\s*){1,4})", text[mention.end:])
            if not more:
                continue
            words = more.group(1).split()
            for size in range(len(words), 0, -1):
                group = self._authors_named_any(" ".join(words[:size]), directory)
                if group is not None and all(group.key != other.value for other, _g in found):
                    start = mention.end + more.start(1)
                    new = request_logic.Mention("autor", group.key, start, start + len(" ".join(words[:size])))
                    found.append((new, group))
                    queue.append((new, group))
                    break
        return found

    @staticmethod
    def _function_filter_parts(type_label: str, read_as: dict[str, Any]) -> list[str]:
        """O que os campos da função filtraram, em frases curtas para o registo: «tipo Escultura», «material
        «marfim»: 106 peças», «autor Gregório Lopes: só as obras dele», «título «Ecce Homo»: 5 peças»."""
        def pieces(count: int) -> str:
            return "1 peça" if count == 1 else f"{count} peças"

        parts: list[str] = [f"tipo {type_label}"] if type_label else []
        material = read_as.get("material")
        if material:
            values = [value for value in material["values"] if fold_request(value) != fold_request(material["said"])]
            known = f" (no vocabulário: {', '.join(material['values'])})" if values else ""
            parts.append(f"material «{material['said']}»{known}: {pieces(material['pieces'])}")
        author = read_as.get("author")
        if author:
            parts.append(
                f"autor {author['name']}: " + ("só as obras dele" if author["only"] else "não filtra (o pedido não é só pelas obras dele)")
            )
        for key, label in (("title", "título"), ("term", "termo")):
            if read_as.get(key):
                parts.append(f"{label} «{read_as[key]['said']}»: {pieces(read_as[key]['pieces'])}")
        if read_as.get("origin_unknown"):
            unknown = read_as["origin_unknown"]
            parts.append(f"origem: só {unknown['with_origin']} de {pieces(unknown['pieces'])} a dizem nas fichas, não filtra")
        if read_as.get("logic"):
            parts.append(f"ligações «{read_as['logic']['said']}»: {pieces(read_as['logic']['pieces'])}")
        return parts

    @staticmethod
    def _within_ids(filters: dict[str, Any], only_ids: set[str] | None) -> dict[str, Any]:
        """Os filtros com a pesquisa restrita a estas peças. Junta-se ao que já as restringe (Tesouros
        Nacionais, o filtro dos campos enriquecidos): ficam as que estão nos dois; sem nenhuma em comum, a
        pesquisa não encontra nada (e quem a chamou procura outra vez sem os campos da função)."""
        if only_ids is None:
            return filters
        current = filters.get("artifact_id")
        within = [value for value in current if value in only_ids] if isinstance(current, list) else sorted(only_ids)
        return {**filters, "artifact_id": within or ["(nenhuma)"]}

    # o índice e, com um autor, uma ou duas perguntas ao modelo
    _FUNCTION_SCOPE_TIMEOUT_SECONDS = 8.0
    _TERM_CLASS_WORDS = frozenset({"estilo", "arte", "tecnica", "epoca", "periodo", "movimento", "style", "art", "technique", "period"})

    @staticmethod
    def _no_function_scope() -> dict[str, Any]:
        return {"ids": None, "author": None, "author_only": False, "inventory_number": None, "term": None, "read_as": {}, "only": False}

    async def _choose_function(
        self, *, message: str, museum_name: str | None, museum_slug: str, museum_id: str | None,
        seen: dict[str, str] | None = None,
    ) -> FunctionCall | None:
        """O modelo de pré-processamento escolhe uma das oito funções para a mensagem (app/services/function_calls.py)
        e preenche os campos; a chamada volta já conferida. Um pedido só, no formato de funções do modelo.
        Falha, demora, resposta em texto ou chamada que não se aproveita: None, e a mensagem segue como uma pesquisa.
        `seen["written"]` fica com o que o modelo escreveu, antes da conferência (para o registo)."""
        cleaned = (message or "").strip()
        if not cleaned:
            return None
        try:
            # as categorias deste museu que o modelo pode pôr no campo `type` (as chaves do índice)
            categories = function_calls.usable_categories(await self._museum_categories(museum_slug=museum_slug, museum_id=museum_id))
        except Exception:  # noqa: BLE001 — sem as categorias o campo `type` não vai
            categories = []
        try:
            response = await asyncio.wait_for(
                self.preprocess_llm_service.generate(
                    step="escolha_da_funcao",
                    message=function_calls.build_function_choice_prompt(message=cleaned, museum_name=museum_name),
                    response_format=ResponseFormatObject(type="text"),
                    system_prompt=None, model_override=None, max_tokens=200,
                    tools=function_calls.build_tools(categories),
                ),
                timeout=self._FUNCTION_CHOICE_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 — sem escolha, a mensagem é uma pesquisa
            log_event(logger, logging.WARNING, "chat.function_choice.llm_error", error=exc)
            return None
        text = str(getattr(response, "text", "") or "")
        if seen is not None:
            written = function_calls.parse_call(text)
            seen["written"] = (
                " · ".join(part for part in (written[0], function_calls.fields_text(written[1])) if part)
                if written else f"(texto, sem função) {' '.join(text.split())[:120]}"
            )
        return function_calls.read_call(text, message=cleaned, categories=categories)

    def _museum_info_reply(self, *, topic: str, language: str, museum_id: str | None) -> str:
        """Horários, bilhetes, morada, contactos: não estão nas fichas, e o modelo inventava-os. A morada
        diz-se quando o perfil do museu a tem; o resto remete para o site oficial."""
        profile = self._museum_profile_for(museum_id) or {}
        address = str(profile.get("address") or "").strip()
        if topic == "location" and address:
            return translate("message.museum_info_location_reply", language, address=address)
        return translate("message.museum_info_reply", language)

    async def _listing_category_in_message(
        self, folded_message: str, *, museum_slug: str, museum_id: str | None
    ) -> tuple[str, str] | None:
        """A categoria do museu que a mensagem diz («que autores de pintura há?»):
        (chave do índice, nome no catálogo). É uma procura na lista de categorias
        que o museu tem, não uma decisão: a mais comprida que lá estiver."""
        categories = await self._museum_categories(museum_slug=museum_slug, museum_id=museum_id)
        found = [
            (folded, label) for folded, label in ((self._fold_query_text(label), label) for label, _count in categories)
            if len(folded) >= 4 and re.search(rf"\b{re.escape(folded)}s?\b", folded_message)
        ]
        if not found:
            return None
        folded, label = max(found, key=lambda item: len(item[0]))
        return unicodedata.normalize("NFKD", label.strip().lower()).encode("ascii", "ignore").decode(), label

    # Campos cujos valores se comparam com a mensagem, por listagem. Materiais e
    # técnicas vão juntos: o catálogo escreve o material na técnica («Tafetá de seda»).
    _LISTING_VALUE_FIELDS: dict[str, tuple[str, ...]] = {
        "creators": ("creators",),
        "categories": ("category",),
        "materials": ("support_or_material", "technique"),
        "techniques": ("technique", "support_or_material"),
        "places": ("production_center",),
    }

    async def _listing_vocabulary(
        self, facet: ListingFacet, *, museum_slug: str, museum_id: str | None
    ) -> tuple[frozenset[str], frozenset[str]]:
        """Como o catálogo deste museu escreve os valores do que se ia listar:
        (frases, palavras). Frases são os valores partidos pela pontuação
        («Paris, França» → «paris», «franca»). Palavras: nos autores, as dos
        nomes; nos materiais e técnicas, a primeira de cada valor e as que
        aparecem em cinco ou mais valores («seda» em «Tafetá de seda»).
        Medido a 2026-11-17 no MNAA, MNT e MNSR: nenhuma das 70 listagens de
        tests/listing_request_cases.py tem uma destas palavras; as palavras das
        próprias perguntas («peças», «feitas») aparecem em três valores ou menos."""
        cache = getattr(self, "_listing_vocabulary_cache", None)
        if cache is None:
            cache = self._listing_vocabulary_cache = {}
        cache_key = (museum_slug, museum_id, facet.key)
        if cache_key in cache:
            return cache[cache_key]
        phrases: set[str] = set()
        words: set[str] = set()
        in_values: dict[str, int] = {}
        for field in self._LISTING_VALUE_FIELDS.get(facet.key, ()):
            result = await self.opensearch_gateway.aggregate_facet(
                museum_slug=museum_slug, museum_id=museum_id, field=field, size=3000, labels=False
            )
            for value, _count in result.get("values") or []:
                tokens = self._fold_query_text(value).split()
                if facet.key in {"materials", "techniques"}:
                    for token in set(tokens):
                        in_values[token] = in_values.get(token, 0) + 1
                    if tokens and len(tokens[0]) >= 5:
                        words.add(tokens[0])
                for part in re.split(r"[,;/()\[\]\-–:.?]+|\s+(?:ou|e|and|or)\s+", str(value)):
                    folded = self._fold_query_text(part)
                    if len(folded) >= 4:
                        phrases.add(folded)
                    if facet.key == "creators":
                        words.update(token for token in folded.split() if len(token) >= 5)
        words.update(token for token, count in in_values.items() if count >= 5 and len(token) >= 4)
        cache[cache_key] = (frozenset(phrases), frozenset(words))
        return cache[cache_key]

    @staticmethod
    def _message_names_a_listed_value(
        folded_message: str, phrases: frozenset[str], words: frozenset[str], ignored: set[str]
    ) -> bool:
        """A mensagem diz um dos valores que a lista teria («peças vindas do Japão»,
        «esculturas em madeira», «peças de seda»): o visitante quer as peças com
        esse valor, não a lista. É uma comparação com o que o catálogo tem, depois
        de o modelo ter dito que era uma listagem: em 198 pesquisas do tipo «que
        peças de X há?», o modelo deixava passar 29."""
        message_words = set(folded_message.split())
        if (words & message_words) - ignored:
            return True
        for phrase in phrases:
            tokens = phrase.split()
            if set(tokens) <= ignored or tokens[0] not in message_words:
                continue
            if len(tokens) == 1 or re.search(rf"\b{re.escape(phrase)}\b", folded_message):
                return True
        return False

    # ----- Campos enriquecidos ----- #

    async def _enriched_vocabulary(self, museum_id: str | None) -> dict[str, list[str]]:
        """Os valores que o museu tem nos campos enriquecidos, guardados dez minutos.
        Tudo vazio quando o museu ainda não tem enriquecimento."""
        if not museum_id:
            return {}
        cache = getattr(self, "_enriched_vocabulary_cache", None)
        if cache is None:
            cache = self._enriched_vocabulary_cache = {}
        cached = cache.get(museum_id)
        if cached is not None and time.monotonic() - cached[0] < 600:
            return cached[1]
        vocabulary = await self.opensearch_gateway.enriched_vocabulary(museum_id=museum_id, fields=enriched_fields.SUBJECT_FIELDS)
        cache[museum_id] = (time.monotonic(), vocabulary)
        return vocabulary

    async def _enriched_subject_ids(
        self, *, subject: str, museum_id: str | None, conversation_id: str, query_id: str
    ) -> list[str] | None:
        """As peças que o assunto de uma contagem designa, lido pelos campos
        enriquecidos («cadeiras» → tipo de objeto; «prata» → material). None quando
        não se aplica: museu sem enriquecimento, ou uma palavra do assunto que
        não é valor de nenhuma lista. Aí a contagem faz-se pelo texto das fichas."""
        if not subject or not museum_id:
            return None
        try:
            vocabulary = await self._enriched_vocabulary(museum_id)
            clauses = enriched_fields.match_subject(subject, vocabulary) if any(vocabulary.values()) else None
            if clauses is None:
                return None
            ids = await self.opensearch_gateway.enriched_artifact_ids(museum_id=museum_id, clauses=clauses)
        except Exception as exc:  # noqa: BLE001 — sem enriquecimento a contagem segue pelo texto
            log_event(logger, logging.WARNING, "chat.enriched_fields.error", conversation_id=conversation_id, query_id=query_id, error=exc)
            return None
        log_event(
            logger, logging.INFO, "chat.enriched_fields",
            conversation_id=conversation_id, query_id=query_id, subject=subject, read_as=enriched_fields.describe(clauses), pieces=len(ids),
        )
        return ids

    async def _enriched_search_filter(self, query: str, *, museum_id: str | None) -> dict[str, Any] | None:
        """As peças a que um pedido de pesquisa fica limitado, ou None: museu sem enriquecimento, pedido que
        não é «tipo + o que se vê», ou nenhuma peça assim."""
        if not museum_id:
            return None
        try:
            clauses = enriched_fields.match_search(query, await self._enriched_vocabulary(museum_id))
            if clauses is None:
                return None
            ids = await self.opensearch_gateway.enriched_artifact_ids(museum_id=museum_id, clauses=clauses)
        except Exception as exc:  # noqa: BLE001 — sem enriquecimento a pesquisa segue como sempre
            log_event(logger, logging.WARNING, "chat.enriched_fields.error", where="search", error=exc)
            return None
        log_event(logger, logging.INFO, "chat.enriched_fields", where="search", query=query,
                  read_as=enriched_fields.describe(clauses), pieces=len(ids))
        return {"ids": ids, "read_as": enriched_fields.describe(clauses), "pieces": len(ids)} if ids else None

    async def _answer_catalogue_listing_fast_path(
        self,
        *,
        facet: ListingFacet,
        payload: ChatMessageRequest,
        state: ChatSessionState,
        conversation_id: str,
        query_id: str,
        language: str,
        requested_format: ResponseFormatObject,
        request_started_at: float,
        status_cb: StatusCallback | None,
    ) -> ChatMessageResponse | None:
        """«Que autores há?», «que tipos de peças tem o museu?»: os valores de um
        campo em todas as fichas, com contagem, por modelo de texto e sem
        cartões. Devolve None quando não há nada para listar ou a mensagem diz
        um dos valores; quem chama segue então para a pesquisa."""
        common = dict(
            payload=payload, state=state, conversation_id=conversation_id, query_id=query_id, language=language,
            requested_format=requested_format, request_started_at=request_started_at, status_cb=status_cb,
        )
        museum_slug = payload.museum_slug
        museum_id = self._resolve_museum_id(payload)
        in_tour = mentions_tour_scope(payload.message)
        if facet.key == "centuries":
            # «Tens peças do século XIX?», «da época medieval?»: diz um período, quer
            # peças e não a contagem
            if (await self._interpret_temporal_query(payload.message, period=self._period_said(payload.message))).start_year is not None:
                return None
            return await self._answer_catalogue_analytics_fast_path(
                analytics=AnalyticsQuery(kind=CENTURIES, subject="", in_tour=in_tour), **common
            )
        scope = translate("message.analytics_scope_tour" if in_tour else "message.analytics_scope_museum", language)
        category: tuple[str, str] | None = None
        result: dict[str, Any] = {}
        listing_key = f"message.listing_{facet.key}"
        if facet.field is None:
            intro = translate(f"message.listing_{facet.key}", language, scope=scope)
        else:
            await self._emit_status(status_cb, "status.searching_collection", language=language)
            folded_message = self._fold_query_text(payload.message)
            try:
                if facet.key != "categories":
                    category = await self._listing_category_in_message(folded_message, museum_slug=museum_slug, museum_id=museum_id)
                phrases, words = await self._listing_vocabulary(facet, museum_slug=museum_slug, museum_id=museum_id)
                # o nome do museu e a categoria a que a pergunta se limita não são valores pedidos
                ignored = set(self._fold_query_text(payload.museum_name or "").split())
                ignored |= set(self._fold_query_text(category[1]).split()) if category else set()
                if self._message_names_a_listed_value(folded_message, phrases, words, ignored):
                    return None
                enriched_field = {"materials": "enr_materiais", "techniques": "enr_tecnicas"}.get(facet.key)
                if (
                    enriched_field and museum_id
                    and any((await self._enriched_vocabulary(museum_id)).values())
                ):
                    # os valores normalizados («prata», «madeira») em vez do texto livre do campo
                    listing_key += "_enriched"
                    result = await self.opensearch_gateway.aggregate_enriched_facet(
                        museum_id=museum_id, field=enriched_field, in_tour=in_tour,
                        category=category[0] if category else None, size=max(facet.top * 4, 60),
                    )
                else:
                    result = await self.opensearch_gateway.aggregate_facet(
                        museum_slug=museum_slug, museum_id=museum_id, field=facet.field, in_tour=in_tour,
                        category=category[0] if category else None, size=max(facet.top * 4, 60),
                    )
            except Exception as exc:
                log_event(logger, logging.WARNING, "chat.catalogue_listing.error", conversation_id=conversation_id, query_id=query_id, error=exc)
                return None
            values = list(result.get("values") or [])
            if not values:
                return None
            shown = values[: facet.top]
            intro = translate(
                listing_key, language, scope=scope,
                subject=translate("message.listing_category", language, category=category[1]) if category else "",
                distinct=int(result.get("distinct") or 0), filled=int(result.get("filled") or 0), total=int(result.get("total") or 0),
                shown=len(shown), listing=", ".join(f"{label} ({count})" for label, count in shown),
            )
        log_event(
            logger, logging.INFO, "chat.catalogue_listing",
            conversation_id=conversation_id, query_id=query_id, facet=facet.key, in_tour=in_tour,
            category=category[1] if category else None, values=len(result.get("values") or []),
        )
        return await self._finish_tour_context_answer(
            **common,
            described={"known": True, "scope": "catalogue", "room": None, "inventories": [], "targets": []},
            room_name=None,
            intro=intro,
            pieces_key=None,
            facts=[intro],
            fast_path="catalogue_listing",
            tour_room=None,
            docs=[],
            use_llm_wording=False,
            log_extra={
                "catalogue_listing": {
                    "facet": facet.key, "in_tour": in_tour, "category": category[1] if category else None,
                    "distinct": result.get("distinct"), "filled": result.get("filled"), "total": result.get("total"),
                    "values": (result.get("values") or [])[:40], "opensearch_query": result.get("query_body"),
                }
            },
        )

    # ----- Analítica do acervo ----- #

    def _analytics_date_label(self, doc: dict[str, object], language: str) -> str:
        """«do século XVIII», «dos séculos XVIII a XIX», «de 1730», «de 1715–1730»."""
        en = normalize_language(language) == "en"
        start, end = doc.get("start_year"), doc.get("end_year")
        if not isinstance(start, int) or isinstance(start, bool):
            return str(doc.get("date_or_period") or "").strip()
        end = end if isinstance(end, int) and not isinstance(end, bool) else start
        a, b = century_of(start), century_of(end)

        def bounds(century: int) -> tuple[int, int]:
            return ((century - 1) * 100 + 1, century * 100) if century > 0 else (century * 100, century * 100 + 99)

        # datado só por século: o intervalo cobre os séculos inteiros
        if start == bounds(a)[0] and end == bounds(b)[1]:
            if a == b:
                return translate("message.analytics_date_century", language, century=century_label(a, english=en))
            return translate("message.analytics_date_centuries", language, start=century_label(a, english=en), end=century_label(b, english=en))
        if start == end:
            return translate("message.analytics_date_year", language, year=self._analytics_year_text(start, en))
        return translate("message.analytics_date_years", language, start=self._analytics_year_text(start, en), end=self._analytics_year_text(end, en))

    @staticmethod
    def _analytics_year_text(year: int, english: bool) -> str:
        if year < 0:
            return f"{-year} BC" if english else f"{-year} a.C."
        return str(year)

    async def _answer_catalogue_analytics_fast_path(
        self,
        *,
        analytics: AnalyticsQuery,
        payload: ChatMessageRequest,
        state: ChatSessionState,
        conversation_id: str,
        query_id: str,
        language: str,
        requested_format: ResponseFormatObject,
        request_started_at: float,
        status_cb: StatusCallback | None,
    ) -> ChatMessageResponse:
        """«Qual é a peça mais antiga?», «quantas peças há nesta visita?», «de
        que século é a maioria?», «que autor tem mais obras?»: calculado no
        OpenSearch, resposta por template com os factos e os cartões."""
        museum_slug = payload.museum_slug
        museum_id = self._resolve_museum_id(payload)
        en = normalize_language(language) == "en"
        await self._emit_status(status_cb, "status.searching_collection", language=language)

        # período explícito («do século XVIII», «entre 1800 e 1850») como filtro
        temporal = await self._interpret_temporal_query(payload.message, period=self._period_said(payload.message))
        filters = self._merge_temporal_filter({}, temporal)
        subject = analytics.subject
        if temporal.start_year is not None and temporal.end_year is not None:
            subject = parse_catalogue_analytics(self._strip_temporal_expression_from_query(payload.message, temporal))
            subject = subject.subject if subject else analytics.subject
        # «qual é o tesouro nacional mais antigo?»: a lista filtra; o assunto
        # que sobra («de pintura») escolhe dentro dela, pelas mesmas regras
        # da pesquisa
        treasure_subject = tuple(treasure_fold(strip_treasure_words(subject)).split())
        filters, treasure_info = await self._apply_national_treasure_intent(
            message=payload.message, museum_id=museum_id, filters=filters, subject_tokens=treasure_subject,
        )
        if treasure_info is not None:
            subject = " ".join(treasure_subject)
        # o assunto lido pelos campos enriquecidos: conta-se o que a peça é, e não as
        # fichas em que a palavra aparece
        enriched_ids: list[str] | None = None
        if treasure_info is None:
            enriched_ids = await self._enriched_subject_ids(
                subject=subject, museum_id=museum_id, conversation_id=conversation_id, query_id=query_id
            )
        if enriched_ids is not None:
            # lista vazia = nenhuma peça: um id que não existe faz a contagem dar zero
            filters = {**filters, "artifact_id": enriched_ids or ["(nenhuma)"]}
        cards = max(int(getattr(self.settings, "CHAT_CATALOGUE_ANALYTICS_CARDS", 24)), 1)
        kind = analytics.kind
        try:
            result = await self.opensearch_gateway.aggregate_artifacts(
                museum_slug=museum_slug,
                museum_id=museum_id,
                in_tour=analytics.in_tour,
                subject="" if (treasure_info is not None or enriched_ids is not None) else subject,
                filters=filters,
                order=("asc" if kind == OLDEST else "desc") if kind in {OLDEST, NEWEST} else None,
                size=cards if kind in {OLDEST, NEWEST} else (8 if kind == COUNT and subject else 0),
                centuries=kind == CENTURIES,
                top_creators=5 if kind == TOP_CREATORS else 0,
            )
        except Exception as exc:
            log_event(logger, logging.WARNING, "chat.catalogue_analytics.error", conversation_id=conversation_id, query_id=query_id, error=exc)
            result = {"docs": [], "total_all": 0, "total_dated": 0, "centuries": [], "creators": []}

        docs: list[dict[str, object]] = list(result.get("docs") or [])
        total_all = int(result.get("total_all") or 0)
        total_dated = int(result.get("total_dated") or 0)
        scope = translate("message.analytics_scope_tour" if analytics.in_tour else "message.analytics_scope_museum", language)
        subject_text = translate("message.analytics_subject", language, subject=subject) if subject else ""
        if treasure_info is not None:
            subject_text = translate("message.analytics_treasure", language) + subject_text
        period_text = ""
        if temporal.start_year is not None and temporal.end_year is not None:
            period_text = translate(
                "message.analytics_period", language,
                start=self._analytics_year_text(temporal.start_year, en), end=self._analytics_year_text(temporal.end_year, en),
            )
        pct = round(100 * total_dated / total_all) if total_all else 0
        facts: list[str] = []
        cards_docs: list[dict[str, object]] = []

        if kind in {OLDEST, NEWEST}:
            if not docs:
                intro = translate("message.analytics_none", language, scope=scope, subject=subject_text)
            else:
                first = docs[0]
                cards_docs = docs
                intro = translate(
                    f"message.analytics_{kind}", language,
                    dated=total_dated, pct=pct, total=total_all, scope=scope, subject=subject_text,
                    title=str(first.get("title") or "").strip() or "—",
                    inventory=self._doc_inventory(first) or "—",
                    date=self._analytics_date_label(first, language), shown=len(docs),
                )
                facts = [
                    (f"Objects with a date in the record {scope}{subject_text}: {total_dated} of {total_all}" if en
                     else f"Peças com data na ficha {scope}{subject_text}: {total_dated} de {total_all}"),
                    (f"The {'oldest' if kind == OLDEST else 'most recent'} is {first.get('title')} ({self._doc_inventory(first)}), {self._analytics_date_label(first, language)}" if en
                     else f"A mais {'antiga' if kind == OLDEST else 'recente'} é «{first.get('title')}» ({self._doc_inventory(first)}), {self._analytics_date_label(first, language)}"),
                    ("The cards below are in that order" if en else "Os cartões abaixo estão por essa ordem"),
                ]
        elif kind == COUNT:
            cards_docs = docs if subject else []
            dated_note = translate("message.analytics_count_dated", language, dated=total_dated)
            intro = translate(
                "message.analytics_count", language, count=total_all, scope=scope, subject=subject_text,
                period=period_text, dated_note=dated_note,
            )
            if cards_docs:
                intro += translate("message.analytics_count_cards", language)
            facts = [f"{'Objects' if en else 'Peças'} {scope}{subject_text}{period_text}: {total_all}; {dated_note}"]
        elif kind == CENTURIES:
            # as chaves são séculos (o campo start_century do índice; negativo antes de Cristo)
            buckets = sorted(((int(key), count) for key, count in result.get("centuries") or []), key=lambda b: b[0])
            if not buckets:
                intro = translate("message.analytics_none", language, scope=scope, subject=subject_text)
            else:
                top_century, top_count = max(buckets, key=lambda b: b[1])
                listing = ", ".join(f"{century_label(c, english=en)} {n}" for c, n in buckets)
                intro = translate(
                    "message.analytics_centuries", language, dated=total_dated, scope=scope, subject=subject_text,
                    top=century_label(top_century, english=en), top_count=top_count, listing=listing,
                    undated=max(total_all - total_dated, 0),
                )
                facts = [intro]
        else:  # TOP_CREATORS
            creators = list(result.get("creators") or [])
            if not creators:
                intro = translate("message.analytics_none", language, scope=scope, subject=subject_text)
            else:
                listing = ", ".join(f"{name} ({count})" for name, count in creators)
                intro = translate(
                    "message.analytics_top_creators", language, scope=scope, subject=subject_text,
                    listing=listing, total=total_all, attributed=int(result.get("total_attributed") or 0),
                )
                facts = [intro]

        targets = self._resolve_target_dicts(
            museum_slug=museum_slug, museum_id=museum_id,
            inventories=[self._doc_inventory(d) for d in cards_docs if self._doc_inventory(d)],
        ) if cards_docs else []
        described = {
            "known": bool(cards_docs) or total_all > 0, "scope": "catalogue", "room": None,
            "inventories": [self._doc_inventory(d) for d in cards_docs if self._doc_inventory(d)], "targets": targets,
        }
        log_event(
            logger, logging.INFO, "chat.catalogue_analytics",
            conversation_id=conversation_id, query_id=query_id, kind=kind, subject=subject, in_tour=analytics.in_tour,
            total_all=total_all, total_dated=total_dated, cards=len(cards_docs),
        )
        return await self._finish_tour_context_answer(
            payload=payload,
            state=state,
            conversation_id=conversation_id,
            query_id=query_id,
            language=language,
            requested_format=requested_format,
            request_started_at=request_started_at,
            status_cb=status_cb,
            described=described,
            room_name=None,
            intro=intro,
            pieces_key=None,
            facts=facts or None,
            fast_path="catalogue_analytics",
            tour_room=None,
            docs=cards_docs,
            use_llm_wording=False,
            log_extra={
                "catalogue_analytics": {
                    "kind": kind, "subject": subject, "in_tour": analytics.in_tour,
                    "temporal": self._temporal_query_filter_payload(temporal),
                    "total_all": total_all, "total_dated": total_dated,
                    "centuries": result.get("centuries"), "creators": result.get("creators"),
                    "opensearch_query": result.get("query_body"),
                }
            },
        )

    def _is_tour_location_query(self, message: str) -> bool:
        folded = self._fold_query_text(message)
        if not folded:
            return False
        return any(re.match(pattern, folded) for pattern in _TOUR_LOCATION_PATTERNS)

    def _tour_location_from_metadata(
        self,
        metadata: dict[str, Any] | None,
    ) -> dict[str, str | None] | None:
        """Posição na visita enviada pelo widget (`metadata.tour_location`)."""
        if not isinstance(metadata, dict):
            return None
        raw = metadata.get("tour_location")
        if not isinstance(raw, dict):
            return None

        def _text(*keys: str) -> str | None:
            for key in keys:
                value = raw.get(key)
                text = str(value).strip() if value is not None else ""
                if text:
                    return text
            return None

        panorama_key = _text("panorama_key", "panorama_id", "panoramaKey")
        room = _text("room", "location")
        if not panorama_key and not room:
            return None
        return {"panorama_key": panorama_key, "room": room, "title": _text("title")}

    async def _answer_tour_location_fast_path(
        self,
        *,
        payload: ChatMessageRequest,
        state: ChatSessionState,
        conversation_id: str,
        query_id: str,
        language: str,
        requested_format: ResponseFormatObject,
        request_started_at: float,
        status_cb: StatusCallback | None,
    ) -> ChatMessageResponse:
        """«Onde estou?» respondido a partir da visita, não do acervo.

        Fonte de verdade: a posição que o widget envia (panorama/sala) e os
        overlays desse panorama nos ficheiros poi_tours. Sem posição, diz que
        não sabe (antes, a pesquisa híbrida inventava uma «sala»). Cartões =
        as peças assinaladas nesse ponto, na ordem da visita, com os alvos de
        navegação do próprio panorama. Sem chamadas ao LLM.
        """
        museum_slug = payload.museum_slug
        museum_id = self._resolve_museum_id(payload)
        location = self._tour_location_from_metadata(payload.metadata)
        await self._emit_status(status_cb, "status.analyzing_request", language=language)

        described: dict[str, Any] = {"known": False, "scope": "none", "room": None, "inventories": [], "targets": []}
        if location is not None:
            try:
                described = self.tour_navigation_service.describe_location(
                    museum_slug=museum_slug,
                    museum_id=museum_id,
                    panorama_key=location.get("panorama_key"),
                    room=location.get("room"),
                )
            except Exception as exc:
                log_event(logger, logging.WARNING, "chat.tour_location.describe.error", error=exc)
        room_name = described.get("room") or (location or {}).get("room") or (location or {}).get("title")
        if location is None:
            intro = translate("message.tour_location_unknown", language)
            pieces_key = None
            facts: list[str] | None = None
        else:
            intro = (
                translate("message.tour_location_here", language, room=room_name)
                if room_name
                else translate("message.tour_location_here_unnamed", language)
            )
            pieces_key = (
                "message.tour_location_pieces"
                if described.get("scope") == "panorama"
                else "message.tour_location_room_pieces"
            )
            facts = [
                (f"O visitante está agora em: {room_name}" if room_name else "O visitante está num ponto da visita sem nome")
                if normalize_language(language) != "en"
                else (f"The visitor is now in: {room_name}" if room_name else "The visitor is at an unnamed point of the tour")
            ]
        return await self._finish_tour_context_answer(
            payload=payload,
            state=state,
            conversation_id=conversation_id,
            query_id=query_id,
            language=language,
            requested_format=requested_format,
            request_started_at=request_started_at,
            status_cb=status_cb,
            described=described,
            room_name=room_name,
            intro=intro,
            pieces_key=pieces_key,
            facts=facts,
            fast_path="tour_location",
            tour_room=None,
            log_extra={
                "tour_location": {
                    "sent": location,
                    "known": bool(described.get("known")),
                    "scope": described.get("scope"),
                    "room": room_name,
                    "inventories": list(described.get("inventories") or []),
                }
            },
        )

    @staticmethod
    def _tour_room_pieces(room: dict[str, Any]) -> list[TourRoomPiece]:
        """Peças de uma zona, uma por n.º de inventário, pela ordem da visita."""
        pieces: list[TourRoomPiece] = []
        seen: set[str] = set()
        for target in room.get("targets") or []:
            inventory = str(target.get("inventory_id") or "").strip()
            overlay = str(target.get("overlay_id") or "").strip()
            panorama = str(target.get("panorama_key") or "").strip()
            if not inventory or not overlay or not panorama or inventory.lower() in seen:
                continue
            seen.add(inventory.lower())
            pieces.append(
                TourRoomPiece(
                    inventory_id=inventory,
                    title=str(target.get("title") or "").strip() or None,
                    overlay_id=overlay,
                    panorama_key=panorama,
                )
            )
        return pieces

    @staticmethod
    def _asks_for_tour_areas_list(folded: str, tokens: list[str]) -> bool:
        """«Que salas há?», «listas as áreas do museu?», «por onde posso andar?»."""
        if any(t in _TOUR_PIECES_WORDS for t in tokens):
            return False
        if _TOUR_WHERE_TO_GO_PATTERN.search(folded):
            return True
        index = next((i for i, t in enumerate(tokens) if t in _TOUR_AREA_PLURALS), None)
        if index is None:
            return False
        # «pinturas de salas», «mobiliário das salas»: a zona é complemento de outra coisa
        if index > 0 and tokens[index - 1] in {"de", "da", "do", "das", "dos", "of", "com", "with", "em", "in"}:
            before = [t for t in tokens[:index - 1] if t not in _TOUR_LIST_TAIL_WORDS]
            if before:
                return False
        return all(t in _TOUR_LIST_TAIL_WORDS or t in _TOUR_AREA_PLURALS for t in tokens[index + 1:])

    def _match_tour_room_query(
        self,
        message: str,
        *,
        museum_slug: str,
        museum_id: str | None,
    ) -> dict[str, Any] | None:
        """Pergunta sobre um lugar da visita («e a sala cantonal?», «encontra o
        pátio», «leva-me ao claustro», «encontra as salas deste museu»).

        Devolve {"kind": "room", ...} para um lugar conhecido, {"kind":
        "choices", "candidates": [...]} quando o nome serve a vários («o
        claustro», «o túmulo»), {"kind": "list"} para a lista de lugares,
        {"kind": "unknown", "name": …} para uma sala que não existe na visita,
        ou None (segue para o router: é uma pesquisa).
        """
        folded = self._fold_query_text(message)
        if not folded:
            return None
        tokens = folded.split()
        if self._asks_for_tour_areas_list(folded, tokens):
            return {"kind": "list"}
        try:
            match = self.tour_navigation_service.match_rooms(museum_slug=museum_slug, museum_id=museum_id, text=message)
        except Exception as exc:
            log_event(logger, logging.WARNING, "chat.tour_room.find.error", error=exc)
            return None
        if match is not None:
            matched = match["matched_tokens"]
            # Iniciais do nome na visita («Túmulo de V. da Gama»): «vasco» cobre o «V».
            initials = {
                t for c in match["candidates"] for alias in c.get("aliases") or [c.get("folded") or ""]
                for t in alias.split() if len(t) == 1 and t.isalpha()
            }
            remainder = [
                t for t in tokens
                if t not in matched and t not in _TOUR_ROOM_QUESTION_WORDS and not (len(t) == 1 and t.isalpha())
                and not (len(t) >= 3 and t[0] in initials)
            ]
            # «encontra peças de D. Manuel»: pedir peças com o nome do lugar só
            # meio presente é uma pesquisa, não a «Capela dos filhos de D. Manuel I».
            asks_for_pieces = any(t in {"pecas", "peca", "objetos", "objeto", "obras", "obra", "artefactos", "objects", "pieces", "works"} for t in tokens)
            if not match.get("full") and asks_for_pieces:
                return None
            if not remainder:
                candidates = match["candidates"]
                full_match = bool(match.get("full"))
                if len(candidates) == 1:
                    return {"kind": "room", **candidates[0], "matched_tokens": matched, "full_match": full_match}
                return {"kind": "choices", "candidates": candidates, "full_match": full_match}
            # «vestidos na sala cantonal» é uma pesquisa (não cai para a lista)
            if any(t in matched for t in tokens):
                return None
        # Sala pedida que não existe: «e a sala das armas?» -> o nome vem logo a
        # seguir à palavra de tipo (e às ligações); «vestidos da sala» não é isto.
        type_words = {"sala", "capela", "galeria", "zona", "room", "chapel"}
        for index, token in enumerate(tokens):
            if token not in type_words:
                continue
            following = [t for t in tokens[index + 1:] if t not in {"da", "de", "do", "das", "dos", "of", "the"}]
            leftover = [t for t in following if t not in _TOUR_ROOM_QUESTION_WORDS]
            before = [t for t in tokens[:index] if t not in _TOUR_ROOM_QUESTION_WORDS]
            if leftover and len(leftover) <= 4 and not before:
                return {"kind": "unknown", "name": " ".join(leftover)}
        return None

    async def _answer_tour_room_fast_path(
        self,
        *,
        room_query: dict[str, Any],
        payload: ChatMessageRequest,
        state: ChatSessionState,
        conversation_id: str,
        query_id: str,
        language: str,
        requested_format: ResponseFormatObject,
        request_started_at: float,
        status_cb: StatusCallback | None,
    ) -> ChatMessageResponse:
        museum_slug = payload.museum_slug
        museum_id = self._resolve_museum_id(payload)
        await self._emit_status(status_cb, "status.analyzing_request", language=language)
        rooms = self.tour_navigation_service.list_rooms(museum_slug=museum_slug, museum_id=museum_id)
        room_targets = [
            TourRoomTarget(
                room=str(r["room"]),
                panorama_key=str(r["panorama_keys"][0]),
                overlay_id=None,
                piece_count=len(r.get("inventories") or []),
                description=r.get("description"),
                pieces=self._tour_room_pieces(r),
            )
            for r in rooms
            if r.get("panorama_keys")
        ]
        described: dict[str, Any] = {"known": False, "scope": "none", "room": None, "inventories": [], "targets": []}
        tour_room: TourRoomTarget | None = None
        tour_rooms: list[TourRoomTarget] = []
        facts: list[str] | None = None
        pieces_key: str | None = None
        kind = room_query.get("kind")
        if kind == "list":
            intro = translate("message.tour_rooms_list", language, count=len(room_targets))
            tour_rooms = room_targets
            room_name = None
        elif kind == "choices":
            wanted = {str(c.get("room") or "") for c in room_query.get("candidates") or []}
            tour_rooms = [t for t in room_targets if t.room in wanted]
            intro = translate("message.tour_room_choices", language, count=len(tour_rooms))
            room_name = None
        elif kind == "unknown":
            intro = translate("message.tour_room_unknown", language)
            tour_rooms = room_targets
            room_name = None
        else:
            room_name = str(room_query.get("room") or "")
            described = {
                "known": True,
                "scope": "room",
                "room": room_name,
                "inventories": list(room_query.get("inventories") or []),
                "targets": list(room_query.get("targets") or []),
            }
            panorama_keys = list(room_query.get("panorama_keys") or [])
            description = str(room_query.get("description") or "").strip() or None
            if panorama_keys:
                tour_room = TourRoomTarget(
                    room=room_name,
                    panorama_key=panorama_keys[0],
                    overlay_id=None,
                    piece_count=len(described["inventories"]),
                    description=description,
                )
            intro = translate("message.tour_room_intro", language, room=room_name)
            if description:
                intro = f"{intro} {description}"
            pieces_key = "message.tour_location_room_pieces"
            en = normalize_language(language) == "en"
            facts = [
                (f"The tour area asked about exists in the virtual tour: {room_name}" if en
                 else f"A zona da visita perguntada existe na visita virtual: {room_name}"),
                ("The visitor can go there with the button under the answer" if en
                 else "O visitante pode ir até lá com o botão que aparece por baixo da resposta"),
            ]
            if description:
                facts.append(
                    (f"Curated description of the area: {description}" if en
                     else f"Descrição curada da zona: {description}")
                )
        return await self._finish_tour_context_answer(
            payload=payload,
            state=state,
            conversation_id=conversation_id,
            query_id=query_id,
            language=language,
            requested_format=requested_format,
            request_started_at=request_started_at,
            status_cb=status_cb,
            described=described,
            room_name=room_name,
            intro=intro,
            pieces_key=pieces_key,
            facts=facts,
            fast_path="tour_room",
            tour_room=tour_room,
            tour_rooms=tour_rooms,
            log_extra={
                "tour_room": {
                    "kind": kind,
                    "room": room_name,
                    "asked": room_query.get("name"),
                    "inventories": list(described.get("inventories") or []),
                    "panorama_key": tour_room.panorama_key if tour_room else None,
                    "rooms_listed": len(tour_rooms),
                }
            },
        )

    async def _finish_tour_context_answer(
        self,
        *,
        payload: ChatMessageRequest,
        state: ChatSessionState,
        conversation_id: str,
        query_id: str,
        language: str,
        requested_format: ResponseFormatObject,
        request_started_at: float,
        status_cb: StatusCallback | None,
        described: dict[str, Any],
        room_name: str | None,
        intro: str | Callable[[list[dict[str, object]]], str],
        pieces_key: str | None,
        facts: list[str] | None,
        fast_path: str,
        tour_room: TourRoomTarget | None,
        log_extra: dict[str, Any],
        tour_rooms: list[TourRoomTarget] | None = None,
        docs: list[dict[str, object]] | None = None,
        use_llm_wording: bool | None = None,
    ) -> ChatMessageResponse:
        """Parte comum das respostas de contexto da visita (posição, zona) e da
        analítica do acervo.

        Busca as fichas das peças assinaladas (ordem da visita) — ou usa as
        `docs` já vindas da pesquisa —, compõe a resposta — template, ou
        redação do LLM com os factos e os cartões trancados quando
        `use_llm_wording` (por omissão, redigida pelo LLM) — e fecha estado,
        log e resposta como as outras rotas.
        """
        museum_slug = payload.museum_slug
        museum_id = self._resolve_museum_id(payload)
        inventories: list[str] = list(described.get("inventories") or [])

        retrieval_started_at = time.monotonic()
        if docs is not None:
            docs = list(docs)
            inventories = inventories or [self._doc_inventory(doc) for doc in docs if self._doc_inventory(doc)]
        else:
            docs = []
        if inventories and not docs:
            try:
                fetched = await self.opensearch_gateway.fetch_artifacts_by_inventory_numbers(
                    museum_slug=museum_slug,
                    museum_id=museum_id,
                    inventory_numbers=inventories,
                    top_k=max(len(inventories), 1),
                )
            except Exception as exc:
                log_event(logger, logging.WARNING, "chat.tour_context.fetch.error", error=exc)
                fetched = []
            # Ordem da visita, não a do OpenSearch.
            order = {self._normalize_inventory_key(inv): index for index, inv in enumerate(inventories)}
            docs = sorted(
                fetched,
                key=lambda doc: order.get(self._normalize_inventory_key(self._doc_inventory(doc)), len(order)),
            )
        retrieval_latency_ms = (time.monotonic() - retrieval_started_at) * 1000

        # A lista de todas as peças só sabe quantas tem depois de ir ao índice.
        parts = [intro(docs) if callable(intro) else intro]
        if pieces_key is not None:
            if docs:
                pieces = "; ".join(self._tour_location_piece_label(doc) for doc in docs)
                parts.append(translate(pieces_key, language, count=len(docs), pieces=pieces))
            else:
                parts.append(translate("message.tour_location_no_pieces", language))
        if tour_room is not None:
            parts.append(translate("message.tour_room_go", language))
        template_reply = " ".join(parts)

        reply = template_reply
        llm_latency_ms = 0.0
        llm_response = None
        wording = "template"
        # a frase é redigida pelo LLM a partir dos factos da visita, salvo quando quem chama pede o template
        llm_wording = True if use_llm_wording is None else use_llm_wording
        if facts is not None and llm_wording:
            en = normalize_language(language) == "en"
            llm_facts = list(facts)
            if docs:
                listing = "; ".join(self._tour_location_piece_label(doc) for doc in docs)
                llm_facts.append(
                    (f"Highlighted pieces in this area ({len(docs)}), in tour order: {listing}" if en
                     else f"Peças assinaladas nesta zona ({len(docs)}), pela ordem da visita: {listing}")
                )
            else:
                llm_facts.append("There are no highlighted pieces in this area" if en
                                 else "Não há peças assinaladas nesta zona")
            prompt = build_tour_context_prompt(
                museum_name=payload.museum_name,
                user_message=payload.message,
                facts=llm_facts,
                cards_context=self._format_docs_compact(docs=docs) if docs else "",
                language=language,
            )
            await self._emit_status(status_cb, "status.generating_final_answer", language=language)
            llm_started_at = time.monotonic()
            try:
                llm_response = await self._generate_final_answer_with_context_retries(
                    initial_message=prompt,
                    response_format=requested_format,
                    system_prompt=self._final_system_prompt(payload.system_prompt, language),
                    model_override=payload.model_override,
                    visible_result_count=0,
                    build_message_for_result_count=lambda _n: prompt,
                    stream_cb_factory=self._final_answer_stream_factory(
                        status_cb, requested_format, query_id=query_id
                    ),
                )
                text = self._sanitize_assistant_reply(llm_response.text, docs=docs, language=language)
                if text.strip():
                    reply = text
                    wording = "llm"
            except LLMServiceError as exc:
                log_event(
                    logger, logging.WARNING, "chat.tour_context.llm.error",
                    conversation_id=conversation_id, query_id=query_id, error=exc,
                )
            llm_latency_ms = (time.monotonic() - llm_started_at) * 1000
        # O nome da zona vem da visita, não dos cartões: citá-lo em negrito
        # («**Sala da Música**») não é inventar um título.
        grounding_report = self._grounding_report(
            reply=reply, docs=docs, conversation_id=conversation_id, query_id=query_id,
            user_message=" ".join(part for part in (payload.message, room_name) if part),
        ) if wording == "llm" else None

        artifact_results = await self._build_artifact_results(
            museum_slug=museum_slug,
            museum_id=museum_id,
            artifact_docs=docs,
        ) if docs else []
        wanted_inventories = {self._normalize_inventory_key(self._doc_inventory(doc)) for doc in docs}
        navigation_targets = [
            built
            for target in described.get("targets") or []
            if self._normalize_inventory_key(str(target.get("inventory_id") or "")) in wanted_inventories
            and (built := self._navigation_target_from_dict(target)) is not None
        ]

        router_decision: dict[str, object] = {
            "mode": "rag",
            "intent": "search",
            "rewritten_query": payload.message,
            "needs_retrieval": False,
            "reason": f"deterministic_{fast_path}_fast_path",
            "is_follow_up": False,
            "use_history_for_query": False,
            "use_history_for_answer": False,
            "carry_filters": False,
            "carry_sort": False,
            "filters_delta": {},
            "sort_delta": {},
        }
        log_event(
            logger,
            logging.INFO,
            "chat.message.route",
            conversation_id=conversation_id,
            query_id=query_id,
            mode="rag",
            intent="search",
            fast_path=fast_path,
            location_known=bool(described.get("known")),
            scope=described.get("scope"),
            pieces=len(docs),
            wording=wording,
        )
        retrieval_request = {
            "kind": fast_path,
            "museum_id": museum_id,
            "museum_slug": museum_slug,
            "original_query": payload.message,
            "results_total": len(artifact_results),
        }
        (
            paged_artifacts,
            _paged_images,
            paged_targets,
            results_page,
            results_page_size,
            results_total,
            results_has_more,
        ) = self._build_paged_results(
            state=state,
            artifact_results=artifact_results,
            image_matches=[],
            navigation_targets=navigation_targets,
            page=payload.results_page,
            page_size=payload.results_page_size,
            default_page_size=self._text_results_default_page_size(),
            total_override=len(artifact_results),
            retrieval_request=retrieval_request,
        )
        results_request_id = str(
            state.last_paged_retrieval_request.get("results_request_id") or ""
        ).strip() or None
        state.filters = {}
        state.sort = {}
        self._apply_router_decision_to_state(state=state, router_decision=router_decision)
        self._update_last_result_ids(state=state, artifact_docs=docs, preserve_existing_when_empty=False)
        self.session_store.append_turn(state, role="assistant", text=reply)
        self._update_rolling_summary(
            state=state,
            latest_user_message=payload.message,
            latest_assistant_message=reply,
            router_decision=router_decision,
        )
        self.session_store.save(state)
        await self._emit_status(status_cb, "status.answer_ready", language=language)
        total_ms = (time.monotonic() - request_started_at) * 1000
        await self._emit_query_log(
            payload=payload,
            conversation_id=conversation_id,
            query_id=query_id,
            language=language,
            raw_query=(payload.message or "").strip(),
            resolved_query=(payload.message or "").strip(),
            lexical_query=None,
            embedding_query=None,
            route="rag",
            retrieval_mode=fast_path,
            filters_applied={"filters": {}, "sort": {}},
            boosts_applied={},
            retrieved_artifacts=self._log_retrieved_artifact_entries(docs, source=fast_path),
            shown_artifacts=self._log_shown_artifact_entries(paged_artifacts),
            navigation_targets=self._log_navigation_target_entries(
                navigation_targets=paged_targets,
                artifact_results=paged_artifacts,
            ),
            latency_retrieval_ms=retrieval_latency_ms if inventories else None,
            latency_llm_ms=llm_latency_ms,
            latency_total_ms=total_ms,
            status="ok",
            error=None,
            opensearch_query=None,
            extra={
                "fast_path": fast_path,
                "wording": wording,
                "llm_finish_reason": getattr(llm_response, "finish_reason", None),
                "llm_usage": getattr(llm_response, "usage", None),
                "llm_endpoint": getattr(llm_response, "endpoint", None),
                "grounding": grounding_report,
                **log_extra,
            },
        )
        log_event(
            logger,
            logging.INFO,
            "chat.message.finish",
            conversation_id=conversation_id,
            query_id=query_id,
            status="ok",
            fast_path=fast_path,
            duration_ms=round(total_ms, 1),
        )
        return ChatMessageResponse(
            conversation_id=conversation_id,
            query_id=query_id,
            response_format=requested_format,
            reply=reply,
            model_hint=f"{'llm' if wording == 'llm' else 'deterministic'}:{fast_path}",
            artifact_results=paged_artifacts,
            navigation_targets=paged_targets,
            tour_room=tour_room,
            tour_rooms=list(tour_rooms or []),
            results_page=results_page,
            results_page_size=results_page_size,
            results_total=results_total,
            results_has_more=results_has_more,
            results_request_id=results_request_id,
            search_scope=self._build_search_scope(
                current_museum_slug=museum_slug,
                current_museum_id=museum_id,
                current_museum_name=payload.museum_name,
                search_museum_slug=museum_slug,
                search_museum_id=museum_id,
                search_museum_name=payload.museum_name,
            ),
        )

    @staticmethod
    def _normalize_inventory_key(value: str | None) -> str:
        return re.sub(r"[^A-Z0-9]+", "", str(value or "").upper())

    def _tour_location_piece_label(self, doc: dict[str, object]) -> str:
        title = str(doc.get("title") or "").strip()
        inventory = self._doc_inventory(doc)
        if title and inventory:
            return f"{title} ({inventory})"
        return title or inventory or str(doc.get("artifact_id") or "")

    async def _answer_smalltalk_fast_path(
        self,
        *,
        payload: ChatMessageRequest,
        state: ChatSessionState,
        conversation_id: str,
        query_id: str,
        language: str,
        requested_format: ResponseFormatObject,
        request_started_at: float,
        status_cb: StatusCallback | None,
        reply: str | None = None,
        fast_path: str = "smalltalk",
    ) -> ChatMessageResponse:
        """Resposta determinística a saudações (quick win LLM-01).

        Reproduz o que a rota llm_only faz ao estado e ao log — histórico,
        rolling summary, evento backend_query com route=llm_only /
        retrieval_mode=none — mas sem qualquer chamada ao LLM. O evento leva
        `fast_path="smalltalk"` e `latency_llm_ms=0` para ser distinguível.

        Com `reply` dado, é esse o texto (a recusa das salvaguardas, com
        `fast_path="guardrails"`).
        """
        # «obrigado» e «adeus» não se respondem com «Olá!»
        tokens = set(self._fold_query_text(payload.message).split())
        if reply is not None:
            pass
        elif tokens & _SMALLTALK_THANKS_WORDS:
            reply = translate("message.smalltalk_thanks_reply", language)
        elif tokens & _SMALLTALK_BYE_WORDS:
            reply = translate("message.smalltalk_bye_reply", language)
        else:
            reply = translate("message.smalltalk_reply", language)
        router_decision: dict[str, object] = {
            "mode": "llm_only",
            "intent": "fallback",
            "rewritten_query": payload.message,
            "needs_retrieval": False,
            "reason": "deterministic_smalltalk_fast_path",
            "is_follow_up": False,
            "use_history_for_query": False,
            "use_history_for_answer": False,
            "carry_filters": False,
            "carry_sort": False,
            "filters_delta": {},
            "sort_delta": {},
        }
        log_event(
            logger,
            logging.INFO,
            "chat.message.route",
            conversation_id=conversation_id,
            query_id=query_id,
            mode="llm_only",
            intent="fallback",
            fast_path=fast_path,
        )
        # Mesma rotação da cache de resultados paginados que a rota llm_only
        # faz (lista vazia): «ver mais» de mensagens antigas continua a
        # funcionar por results_request_id.
        (
            _paged_artifacts,
            _paged_images,
            _paged_targets,
            results_page,
            results_page_size,
            results_total,
            results_has_more,
        ) = self._build_paged_results(
            state=state,
            artifact_results=[],
            image_matches=[],
            navigation_targets=[],
            page=payload.results_page,
            page_size=payload.results_page_size,
            default_page_size=self._text_results_default_page_size(),
            total_override=0,
            retrieval_request={},
        )
        results_request_id = str(
            state.last_paged_retrieval_request.get("results_request_id") or ""
        ).strip() or None
        # Mesma limpeza de estado que a rota llm_only (carry_* = False).
        state.filters = {}
        state.sort = {}
        self._apply_router_decision_to_state(state=state, router_decision=router_decision)
        self._update_last_result_ids(
            state=state,
            artifact_docs=[],
            preserve_existing_when_empty=False,
        )
        self.session_store.append_turn(state, role="assistant", text=reply)
        self._update_rolling_summary(
            state=state,
            latest_user_message=payload.message,
            latest_assistant_message=reply,
            router_decision=router_decision,
        )
        self.session_store.save(state)
        await self._emit_status(status_cb, "status.answer_ready", language=language)
        total_ms = (time.monotonic() - request_started_at) * 1000
        await self._emit_query_log(
            payload=payload,
            conversation_id=conversation_id,
            query_id=query_id,
            language=language,
            raw_query=(payload.message or "").strip(),
            resolved_query=(payload.message or "").strip(),
            lexical_query=None,
            embedding_query=None,
            route="llm_only",
            retrieval_mode="none",
            filters_applied={"filters": {}, "sort": {}},
            boosts_applied={},
            retrieved_artifacts=[],
            shown_artifacts=[],
            navigation_targets=[],
            latency_retrieval_ms=None,
            latency_llm_ms=0.0,
            latency_total_ms=total_ms,
            status="ok",
            error=None,
            opensearch_query=None,
            extra={"fast_path": fast_path},
        )
        log_event(
            logger,
            logging.INFO,
            "chat.message.finish",
            conversation_id=conversation_id,
            query_id=query_id,
            status="ok",
            fast_path=fast_path,
            duration_ms=round(total_ms, 1),
        )
        return ChatMessageResponse(
            conversation_id=conversation_id,
            query_id=query_id,
            response_format=requested_format,
            reply=reply,
            model_hint=f"deterministic:{fast_path}",
            results_page=results_page,
            results_page_size=results_page_size,
            results_total=results_total,
            results_has_more=results_has_more,
            results_request_id=results_request_id,
            search_scope=self._build_search_scope(
                current_museum_slug=payload.museum_slug,
                current_museum_id=self._resolve_museum_id(payload),
                current_museum_name=payload.museum_name,
                search_museum_slug=payload.museum_slug,
                search_museum_id=self._resolve_museum_id(payload),
                search_museum_name=payload.museum_name,
            ),
        )

    async def _guard_verdict(self, message: str, *, conversation_id: str, query_id: str):
        """O veredicto das salvaguardas para a mensagem, ou None quando não há (desligadas, modelo em
        baixo, resposta que não se lê): sem veredicto o chat segue."""
        guard = getattr(self, "_guard_service", None)
        if guard is None:
            from app.services.guardrails import guard_from_settings

            guard = self._guard_service = guard_from_settings(self.settings) or False
        if not guard:
            return None
        verdict = await guard.classify(message)
        if verdict is not None:
            log_event(
                logger, logging.INFO, "chat.guard", conversation_id=conversation_id, query_id=query_id, **verdict.payload(),
            )
        return verdict

    def _is_obvious_greeting_or_smalltalk(self, message: str) -> bool:
        """Saudação, agradecimento, despedida ou conversa sem pedido («olá
        irmão», «tudo bem contigo?», «obrigado!», «ok», «quem és tu?»).

        Por estrutura, não por lista de frases: basta que nenhuma palavra seja
        de conteúdo (tudo saudação, vocativo, cortesia ou enchimento). Assim
        «olá, encontra vestidos» continua a ser pesquisa. Medido a 2026-09-17:
        «olá irmão» ia para a pesquisa e o LLM inventava três peças.
        """
        folded = self._fold_query_text(message)
        if not folded:
            return False
        tokens = folded.split()
        if len(tokens) > 12:
            return False
        if all(t in _SMALLTALK_WORDS for t in tokens):
            return True
        # «quem és tu?», «o que sabes fazer?», «podes ajudar-me?»: pedido de
        # ajuda ou apresentação, sem assunto do acervo
        core = _SMALLTALK_PREFIX.sub("", folded)
        return any(re.fullmatch(pattern, core) for pattern in _SMALLTALK_PATTERNS)

    def _fallback_router_decision(
        self,
        message: str,
        *,
        context_policy: dict[str, object],
    ) -> dict[str, object]:
        if self._is_obvious_greeting_or_smalltalk(message):
            return {
                "mode": "llm_only",
                "intent": "fallback",
                "rewritten_query": message,
                "needs_retrieval": False,
                "reason": "router_unavailable_deterministic_fallback_llm_only",
                "is_follow_up": bool(context_policy.get("is_follow_up", False)),
                "use_history_for_query": False,
                "use_history_for_answer": bool(
                    context_policy.get("use_history_for_answer", False)
                ),
                "carry_filters": False,
                "carry_sort": False,
                "filters_delta": {},
                "sort_delta": {},
            }

        return {
            "mode": "rag",
            "intent": "search",
            "rewritten_query": message,
            "needs_retrieval": True,
            "reason": "router_unavailable_deterministic_fallback_rag",
            "is_follow_up": bool(context_policy.get("is_follow_up", False)),
            "use_history_for_query": False,
            "use_history_for_answer": bool(
                context_policy.get("use_history_for_answer", False)
            ),
            "carry_filters": False,
            "carry_sort": False,
            "filters_delta": {},
            "sort_delta": {},
        }

    def _deterministic_router_decision(
        self,
        *,
        payload: ChatMessageRequest,
        context_policy: dict[str, object],
    ) -> dict[str, object]:
        """Router sem LLM (CHAT_ROUTER_MODE=deterministic).

        Tudo o que não é small talk (já tratado antes, ou pelo fallback) vai a
        retrieval; a política de contexto decide seguimento e uso de histórico;
        a query de retrieval é a mensagem do utilizador (as elipses passam pelo
        resolver dedicado, como já acontecia quando a rewritten do router não
        sobrevivia aos guardrails); filtros temporais e de âmbito continuam a
        vir da extração determinística em _retrieve_context.
        """
        if self._is_obvious_greeting_or_smalltalk(payload.message):
            return self._fallback_router_decision(payload.message, context_policy=context_policy)
        is_follow_up = bool(context_policy.get("is_follow_up", False))
        use_history_for_query = bool(context_policy.get("use_history_for_query", False))
        use_history_for_answer = bool(context_policy.get("use_history_for_answer", False))
        return {
            "mode": "rag",
            "intent": "refine" if use_history_for_query else "search",
            "rewritten_query": (payload.message or "").strip(),
            "needs_retrieval": True,
            "reason": f"deterministic_router:{context_policy.get('reason', '')}",
            "is_follow_up": is_follow_up,
            "use_history_for_query": use_history_for_query,
            "use_history_for_answer": use_history_for_answer,
            "carry_filters": use_history_for_query,
            "carry_sort": use_history_for_query,
            "filters_delta": {},
            "sort_delta": {},
        }

    async def _route_message(
        self,
        *,
        payload: ChatMessageRequest,
        state: ChatSessionState,
        context_policy: dict[str, object],
    ) -> dict[str, object]:
        if str(getattr(self.settings, "CHAT_ROUTER_MODE", "llm") or "llm").lower() == "deterministic":
            return self._deterministic_router_decision(payload=payload, context_policy=context_policy)
        router_schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "mode": {"type": "string", "enum": ["rag", "llm_only"]},
                "intent": {
                    "type": "string",
                    # «plan_route»: pedido de percurso temático ambíguo para as regras
                    "enum": ["overview", "search", "refine", "fallback", "plan_route"],
                },
                "is_follow_up": {"type": "boolean"},
                "use_history_for_query": {"type": "boolean"},
                "use_history_for_answer": {"type": "boolean"},
                "carry_filters": {"type": "boolean"},
                "carry_sort": {"type": "boolean"},
                "rewritten_query": {"type": "string"},
                "needs_retrieval": {"type": "boolean"},
                "reason": {"type": "string"},
                "filters_delta": {
                    "type": "object",
                    "additionalProperties": {
                        "anyOf": [
                            {"type": "string"},
                            {"type": "number"},
                            {"type": "boolean"},
                            {"type": "null"},
                        ]
                    },
                },
                "sort_delta": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                },
            },
            "required": [
                "mode",
                "intent",
                "is_follow_up",
                "use_history_for_query",
                "use_history_for_answer",
                "carry_filters",
                "carry_sort",
                "rewritten_query",
                "needs_retrieval",
                "reason",
                "filters_delta",
                "sort_delta",
            ],
        }

        use_history_for_query_hint = bool(context_policy.get("use_history_for_query", False))
        use_history_for_answer_hint = bool(context_policy.get("use_history_for_answer", False))
        include_aux_context = use_history_for_query_hint or use_history_for_answer_hint
        history_lines = (
            [
                f"- {turn.role}: {turn.text}"
                for turn in state.history[-min(self.settings.CHAT_HISTORY_WINDOW, 4) :]
            ]
            if include_aux_context
            else []
        )
        conversation_state_aux: dict[str, object] = {
            "intent_prev": state.intent,
            "history_size": len(state.history),
        }
        router_prompt = build_router_user_prompt(
            museum_slug=payload.museum_slug,
            museum_name=payload.museum_name,
            rolling_summary=state.rolling_summary if include_aux_context else "",
            filters_state={
                key: value
                for key, value in state.filters.items()
                if key != "artifact_id"
            },
            sort_state=state.sort,
            history_lines=history_lines,
            current_user_message=payload.message,
            router_schema=router_schema,
            context_policy_hint=context_policy,
            conversation_state_aux=conversation_state_aux,
            language=state.language,
        )

        router_response = await self.preprocess_llm_service.generate(
            step="router",
            message=router_prompt,
            response_format=ResponseFormatObject(type="json_object"),
            system_prompt=get_router_system_prompt(language=state.language),
            # o model_override do pedido é do LLM principal; não serve noutro servidor
            model_override=payload.model_override if self.preprocess_llm_service is self.llm_service else None,
        )

        parsed = router_response.parsed_json
        if not isinstance(parsed, dict):
            raise LLMServiceError("Router did not return an object.")

        mode = str(parsed.get("mode", "llm_only"))
        intent = str(parsed.get("intent", "fallback"))
        rewritten_query = str(parsed.get("rewritten_query", payload.message))
        needs_retrieval = bool(parsed.get("needs_retrieval", mode == "rag"))
        reason = str(parsed.get("reason", ""))
        is_follow_up = bool(parsed.get("is_follow_up", context_policy.get("is_follow_up", False)))
        use_history_for_query = bool(
            parsed.get(
                "use_history_for_query",
                context_policy.get("use_history_for_query", False),
            )
        )
        use_history_for_answer = bool(
            parsed.get(
                "use_history_for_answer",
                context_policy.get("use_history_for_answer", False),
            )
        )
        carry_filters = bool(parsed.get("carry_filters", context_policy.get("carry_filters", False)))
        carry_sort = bool(parsed.get("carry_sort", context_policy.get("carry_sort", False)))
        filters_delta = parsed.get("filters_delta") or {}
        sort_delta = parsed.get("sort_delta") or {}

        if not isinstance(filters_delta, dict):
            filters_delta = {}
        if not isinstance(sort_delta, dict):
            sort_delta = {}

        # a mesma regra da política de contexto: uma pergunta de âmbito da
        # visita não é seguimento, salvo se for elíptica («e nesta visita?»)
        if self._extract_tour_scope_expression(payload.message) and not self._is_elliptical_tour_scope_query(payload.message):
            is_follow_up = False
            use_history_for_query = False
            carry_filters = False
            carry_sort = False
            filters_delta.pop("artifact_id", None)
            reason = self._append_reason_tag(reason, "guardrail_tour_scope_query")

        if mode not in {"rag", "llm_only"}:
            mode = "llm_only"
        if intent not in {"overview", "search", "refine", "fallback"}:
            intent = "fallback"
        if not is_follow_up:
            use_history_for_query = False
            carry_filters = False
            carry_sort = False
        if not use_history_for_query:
            carry_filters = False
            carry_sort = False
        if intent in {"search", "refine"}:
            if mode != "rag" or not needs_retrieval:
                reason = self._append_reason_tag(
                    reason,
                    "guardrail_search_requires_retrieval",
                )
            mode = "rag"
            needs_retrieval = True
        elif needs_retrieval:
            if mode != "rag":
                reason = self._append_reason_tag(
                    reason,
                    "guardrail_needs_retrieval_requires_rag",
                )
            mode = "rag"
            needs_retrieval = True
        elif mode == "rag":
            needs_retrieval = True
        else:
            needs_retrieval = False

        return {
            "mode": mode,
            "intent": intent,
            "is_follow_up": is_follow_up,
            "use_history_for_query": use_history_for_query,
            "use_history_for_answer": use_history_for_answer,
            "carry_filters": carry_filters,
            "carry_sort": carry_sort,
            "rewritten_query": rewritten_query,
            "needs_retrieval": needs_retrieval,
            "reason": reason,
            "filters_delta": filters_delta,
            "sort_delta": sort_delta,
        }

    @staticmethod
    def _append_reason_tag(reason: str, tag: str) -> str:
        cleaned_reason = str(reason or "").strip()
        cleaned_tag = str(tag or "").strip()
        if not cleaned_tag:
            return cleaned_reason
        if not cleaned_reason:
            return cleaned_tag
        if cleaned_tag in cleaned_reason:
            return cleaned_reason
        return f"{cleaned_reason} | {cleaned_tag}"

    def _apply_context_policy_guardrails(
        self,
        *,
        router_decision: dict[str, object],
        context_policy: dict[str, object],
        user_message: str,
    ) -> dict[str, object]:
        guarded = dict(router_decision)
        if not bool(context_policy.get("use_history_for_query", False)):
            return guarded

        guarded["is_follow_up"] = True
        guarded["use_history_for_query"] = True
        guarded["carry_filters"] = True
        guarded["carry_sort"] = True

        # Follow-up queries can still use non-artifact state filters.
        guarded["mode"] = "rag"
        guarded["needs_retrieval"] = True

        rewritten_query = str(guarded.get("rewritten_query", "")).strip()
        if not rewritten_query:
            guarded["rewritten_query"] = user_message

        reason = str(guarded.get("reason", "")).strip()
        guarded["reason"] = self._append_reason_tag(
            reason,
            "guardrail_context_policy_follow_up",
        )
        return guarded

    def _inventory_candidate_variants(self, value: str) -> list[str]:
        folded = self._fold_query_text(value)
        compact = re.sub(r"[^a-z0-9]+", "", folded, flags=re.UNICODE)

        variants: list[str] = []

        def add(candidate: str) -> None:
            cleaned = candidate.strip()
            if cleaned and cleaned not in variants:
                variants.append(cleaned)

        add(folded)
        for prefix in sorted(_INVENTORY_PREFIXES, key=len, reverse=True):
            if not compact.startswith(prefix):
                continue
            suffix = compact[len(prefix):]
            if suffix and re.search(r"\d", suffix):
                add(f"{prefix} {suffix}")
                break
        add(compact)
        return variants

    def _looks_like_inventory_suffix(self, token: str) -> bool:
        cleaned = str(token or "").strip()
        return bool(cleaned and len(cleaned) <= 32 and re.search(r"\d", cleaned))

    def _looks_like_common_year(self, token: str) -> bool:
        cleaned = str(token or "").strip()
        if not re.fullmatch(r"\d{4}", cleaned):
            return False
        year = int(cleaned)
        return 1500 <= year <= 2099

    def _add_inventory_candidate(
        self,
        candidates: list[str],
        seen: set[str],
        value: str,
    ) -> None:
        for candidate in self._inventory_candidate_variants(value):
            if candidate in seen:
                continue
            seen.add(candidate)
            candidates.append(candidate)

    def _extract_structured_inventory_candidates(self, folded: str) -> list[str]:
        """Candidatos canónicos a partir da gramática real dos inventários
        (quick win SRCH-04). Devolve as formas que batem no
        `term` exato de `inventory_number` (normalizador lowercase+ascii) e,
        quando há sigla de coleção, também a forma com «cmp/ mnsr».
        """
        found: list[str] = []

        def add(value: str) -> None:
            cleaned = value.strip()
            if cleaned and cleaned not in found:
                found.append(cleaned)

        for match in _INVENTORY_V2_MNSR_NUMBER_FIRST.finditer(folded):
            num = match.group("num")
            code = match.group("type")
            coll = match.group("coll")
            if coll:
                add(f"{num} {code} {coll}/ mnsr")
            add(f"{num} {code} mnsr")
        for match in _INVENTORY_V2_MNSR_PREFIX_FIRST.finditer(folded):
            add(f"{match.group('num')} {match.group('type')} mnsr")
        for match in _INVENTORY_V2_MNAZ.finditer(folded):
            add(f"mnaz {match.group('num')} {match.group('type')}")
        for match in _INVENTORY_V2_MJ.finditer(folded):
            if match.group("sn"):
                add(f"mj_sn_{match.group('sn')}")
                continue
            base = f"mj_{match.group('kind')}{match.group('num')}"
            if match.group("sub"):
                add(f"{base}/{match.group('sub')}")
            add(base)
        return found

    def _extract_inventory_candidates(self, query: str) -> list[str]:
        folded = self._fold_query_text(query)
        if not folded:
            return []

        tokens = folded.split()
        prefix_set = set(_INVENTORY_PREFIXES)
        candidates: list[str] = []
        seen: set[str] = set()

        # Formas canónicas primeiro: são as que batem no term exato; o
        # resto da função continua a correr e acrescenta as variantes
        # históricas.
        for candidate in self._extract_structured_inventory_candidates(folded):
            if candidate not in seen:
                seen.add(candidate)
                candidates.append(candidate)

        for index, token in enumerate(tokens):
            if token in prefix_set and index + 1 < len(tokens):
                suffix = tokens[index + 1]
                if self._looks_like_inventory_suffix(suffix):
                    self._add_inventory_candidate(candidates, seen, f"{token} {suffix}")
                continue

            for prefix in sorted(_INVENTORY_PREFIXES, key=len, reverse=True):
                if not token.startswith(prefix) or token == prefix:
                    continue
                suffix = token[len(prefix):]
                if self._looks_like_inventory_suffix(suffix):
                    self._add_inventory_candidate(candidates, seen, token)
                break

        for index, token in enumerate(tokens):
            if token not in _ARTIFACT_REFERENCE_MARKERS:
                continue
            value_index = index + 1
            if (
                value_index < len(tokens)
                and tokens[value_index] in _ARTIFACT_REFERENCE_NUMBER_CONNECTORS
            ):
                value_index += 1
            if value_index >= len(tokens):
                continue
            value = tokens[value_index]
            if not self._looks_like_inventory_suffix(value):
                continue
            if self._looks_like_common_year(value):
                continue

            parts = [value]
            next_index = value_index + 1
            if (
                next_index < len(tokens)
                and re.fullmatch(r"[a-z0-9]{1,6}", tokens[next_index])
                and re.search(r"\d", tokens[next_index])
            ):
                parts.append(tokens[next_index])
            self._add_inventory_candidate(candidates, seen, " ".join(parts))

        for index in range(len(tokens)):
            for marker in _EXPLICIT_INVENTORY_MARKERS:
                marker_size = len(marker)
                if tuple(tokens[index : index + marker_size]) != marker:
                    continue
                window_start = index + marker_size
                window = tokens[window_start : window_start + 4]
                for offset, token in enumerate(window):
                    if token in prefix_set and offset + 1 < len(window):
                        suffix = window[offset + 1]
                        if self._looks_like_inventory_suffix(suffix):
                            self._add_inventory_candidate(
                                candidates,
                                seen,
                                f"{token} {suffix}",
                            )
                    elif self._looks_like_inventory_suffix(token):
                        self._add_inventory_candidate(candidates, seen, token)
                break

        return candidates

    def _retrieve_museum_overview_context(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        raw_query: str,
    ) -> tuple[str, int, list[dict[str, object]], dict[str, Any]] | None:
        """Fast-path deterministico para "fala-me do museu": responde com o
        perfil estatico do museu (app/data/museum_profiles.json) em vez de
        pesquisar artefactos — sem cartoes espurios, sem ramo visual (o hook
        multimodal exige kind=="text")."""
        profile = self._museum_profile_for(museum_id or museum_slug)
        if profile is None:
            return None
        if not self._is_museum_overview_query(
            raw_query,
            museum_name=str(profile.get("name") or ""),
        ):
            return None

        lines = [f"nome: {profile.get('name')}"]
        description = str(profile.get("description") or "").strip()
        if description:
            lines.append(f"descricao: {description}")
        address = str(profile.get("address") or "").strip()
        if address:
            lines.append(f"morada: {address}")
        year = profile.get("inauguration_year")
        if year:
            lines.append(f"ano_de_inauguracao: {year}")
        context = "[museu]\n" + "\n".join(lines)

        log_event(
            logger,
            logging.INFO,
            "chat.retrieval.museum_overview",
            museum_slug=museum_slug,
            museum_id=museum_id,
            query_chars=len(raw_query),
        )
        retrieval_request: dict[str, Any] = {
            "kind": "museum_overview",
            "museum_id": museum_id,
            "museum_slug": museum_slug,
            "original_query": raw_query,
            "results_total": 0,
        }
        return context, 0, [], retrieval_request

    async def _retrieve_inventory_context(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        raw_query: str,
        inventory_number: str | None = None,
    ) -> tuple[str, int, list[dict[str, object]], dict[str, Any]] | None:
        """`inventory_number`: o número que a função leu na mensagem («1086 Pint»). Vale quando as regras não
        leem nenhum, e só com a ficha que tem exatamente esse número."""
        inventory_candidates = self._extract_inventory_candidates(raw_query)
        from_function = False
        if (inventory_number or "").strip():
            said = re.sub(r"[^a-z0-9]+", "", self._fold_query_text(str(inventory_number)))
            if said not in {re.sub(r"[^a-z0-9]+", "", self._fold_query_text(c)) for c in inventory_candidates}:
                inventory_candidates, from_function = [str(inventory_number).strip()], True
        if not inventory_candidates:
            return None

        top_k = min(max(self.settings.CHAT_RETRIEVAL_TOP_K, 1), 5)
        try:
            docs = await self.opensearch_gateway.search_artifacts_by_inventory_candidates(
                museum_slug=museum_slug,
                museum_id=museum_id,
                inventory_numbers=inventory_candidates,
                top_k=top_k,
            )
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "chat.retrieval.inventory.error",
                museum_slug=museum_slug,
                museum_id=museum_id,
                inventory_count=len(inventory_candidates),
                error=exc,
            )
            return None

        if not docs:
            return None

        # Com uma referência exata na pergunta, mostrar só as fichas cujo
        # inventário coincide com um candidato: a lista de 5 «parecidos»
        # (793 Cer, 406 Mob, ...) levava o LLM a descrever a peça errada
        # (medido 2026-09-15: «o cartão confirma apenas a arca 770 Mob»).
        wanted = {re.sub(r"[^a-z0-9]+", "", self._fold_query_text(c)) for c in inventory_candidates}
        exact = [
            doc for doc in docs
            if re.sub(r"[^a-z0-9]+", "", self._fold_query_text(str(doc.get("inventory_number") or ""))) in wanted
        ]
        if exact:
            docs = exact
        elif from_function:
            # o número da função só serve com a ficha exata: «parecidos» seriam outra peça
            return await self._retrieve_inventory_context(museum_slug=museum_slug, museum_id=museum_id, raw_query=raw_query)

        docs_for_context = docs[:top_k]
        context = self._format_docs_for_prompt(docs=docs_for_context, top_k=top_k)
        retrieval_request = {
            "kind": "inventory",
            "museum_id": museum_id,
            "museum_slug": museum_slug,
            "original_query": raw_query,
            "search_query": raw_query,
            "query_text": raw_query,
            "inventory_candidates": inventory_candidates,
            "filters": {},
            "sort": {},
            "results_total": len(docs),
        }
        return context, len(docs), docs, retrieval_request

    async def _retrieve_context(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        query: str,
        filters: dict[str, object],
        sort: dict[str, object],
        result_window_size: int | None = None,
        tour_scope_expression: str | None = None,
        inventory_query: str | None = None,
        only_ids: set[str] | None = None,
        inventory_number: str | None = None,
        period: Period | None = None,
        dates_in_ids: bool = False,
    ) -> tuple[str, int, list[dict[str, object]], dict[str, Any]]:
        """`only_ids`: as peças a que os campos da função restringem a pesquisa (_function_scope).
        `inventory_number`: o número de inventário que a função leu na mensagem. `period`: a época ou o
        estilo do pedido (_request_period). `dates_in_ids`: as datas do pedido já estão em `only_ids` (as
        ligações do pedido, _logic_scope), e a pesquisa não as lê outra vez."""
        raw_query = (query or "").strip()
        overview_result = self._retrieve_museum_overview_context(
            museum_slug=museum_slug,
            museum_id=museum_id,
            raw_query=raw_query,
        )
        if overview_result is not None:
            return overview_result
        # O número de inventário é lido na
        # MENSAGEM ORIGINAL: a query contextual já vem sem o código do museu
        # («793 Mob MNSR» -> «793 Mob», por _strip_unrequested_museum_terms),
        # o que impedia o fast-path de inventário (medido em 2026-09-15).
        inventory_source = raw_query
        if (inventory_query or "").strip():
            inventory_source = str(inventory_query).strip()
        inventory_result = await self._retrieve_inventory_context(
            museum_slug=museum_slug,
            museum_id=museum_id,
            raw_query=inventory_source,
            inventory_number=inventory_number,
        )
        if inventory_result is not None:
            return inventory_result

        temporal_query = (
            TemporalQuery(None, None, None, None) if dates_in_ids
            else await self._interpret_temporal_query(raw_query, period=period)
        )
        # O ambito da visita ("nesta visita", "no tour 360") tem de ser lido na
        # MENSAGEM ORIGINAL: a rewritten do router remove estas expressoes ao
        # extrair a expressao nominal pesquisavel, pelo que ler daqui perderia
        # o filtro in_tour. O chamador passa-a explicitamente; o fallback
        # mantem o comportamento para chamadas que nao a fornecem.
        tour_scope_expression = (
            tour_scope_expression
            or self._extract_tour_scope_expression(raw_query)
        )
        retrieval_filters = self._merge_temporal_filter(filters, temporal_query)
        retrieval_filters = self._merge_tour_scope_filter(
            retrieval_filters,
            tour_scope_expression,
        )
        # a palavra de um estilo fica no texto («barrocas»): as datas filtram e ela ordena dentro delas
        search_query = raw_query if temporal_query.period else self._strip_temporal_expression_from_query(raw_query, temporal_query)
        search_query = self._strip_tour_scope_expression_from_query(
            search_query,
            tour_scope_expression,
        )
        # Tesouros Nacionais: a lista filtra (combinada com época e âmbito, que
        # já estão nos filtros) e as palavras «tesouro nacional» saem da
        # pesquisa, para o resto do pedido («de pintura», «a Fuga para o
        # Egipto») mandar no ranking.
        # lido já sem época nem âmbito, que estão nos filtros
        retrieval_filters, national_treasure_info = await self._apply_national_treasure_intent(
            message=search_query,
            museum_id=museum_id,
            filters=retrieval_filters,
        )
        if national_treasure_info is not None:
            search_query = strip_treasure_words(search_query)
        # «pinturas com animais»: só as peças desse tipo em que o modelo de visão viu animais
        enriched_search: dict[str, Any] | None = None
        if national_treasure_info is None and "artifact_id" not in retrieval_filters:
            enriched_search = await self._enriched_search_filter(search_query, museum_id=museum_id)
        if enriched_search is not None:
            retrieval_filters = {**retrieval_filters, "artifact_id": enriched_search["ids"]}
        retrieval_filters = self._within_ids(retrieval_filters, only_ids)
        if not search_query:
            search_query = "objetos"
        original_search_query = search_query
        lexical_query_fallback = self._build_lexical_query(
            query=search_query,
            museum_slug=museum_slug,
            museum_id=museum_id,
        )
        # lexical_query is intentionally short and optimized for BM25.
        lexical_query = lexical_query_fallback
        # embedding_query keeps the original/resolved natural-language request for semantic retrieval.
        embedding_query = original_search_query
        query_rewrite_source = "heuristic"

        # o modelo resume o pedido em palavras-chave; quando falha fica a heurística
        llm_lexical_query, _ = await self._rewrite_retrieval_query_with_llm(
            query=search_query,
            museum_slug=museum_slug,
            museum_id=museum_id,
            filters=filters,
            sort=sort,
        )
        if llm_lexical_query and not temporal_query.period:
            llm_lexical_query = self._strip_temporal_expression_from_query(
                llm_lexical_query,
                temporal_query,
            )
            llm_lexical_query = self._strip_tour_scope_expression_from_query(
                llm_lexical_query,
                tour_scope_expression,
            )
        if llm_lexical_query:
            lexical_query = llm_lexical_query
            query_rewrite_source = "llm"

        temporal_filter_payload = self._temporal_query_filter_payload(temporal_query)

        tour_scope_filter_payload = self._tour_scope_filter_payload(tour_scope_expression)

        try:
            # com a instrução «query» do modelo de embeddings: o índice foi embebido como documento
            query_embedding = await self.embedding_provider.embed_text(embedding_query, as_query=True)
        except NotImplementedError:
            log_event(
                logger,
                logging.WARNING,
                "chat.retrieval.embedding.unsupported",
                museum_slug=museum_slug,
                museum_id=museum_id,
                query_chars=len(embedding_query),
            )
            return "", 0, [], {}
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "chat.retrieval.embedding.error",
                museum_slug=museum_slug,
                museum_id=museum_id,
                query_chars=len(embedding_query),
                error=exc,
            )
            return "", 0, [], {}

        final_top_k = max(self.settings.CHAT_RETRIEVAL_TOP_K, 1)
        if result_window_size is None:
            retrieval_page_size = max(
                self.settings.CHAT_RETRIEVAL_CANDIDATES,
                final_top_k,
                1,
            )
        else:
            retrieval_page_size = max(int(result_window_size), final_top_k, 1)
        # Second-stage reranking scores a wider first-stage pool and truncates
        # back to retrieval_page_size afterwards (downstream shape unchanged).
        rerank_pool_size = retrieval_page_size
        if self.settings.CHAT_ENABLE_RERANKING:
            rerank_pool_size = max(
                retrieval_page_size,
                int(self.settings.RERANKER_CANDIDATES),
            )
        retrieval_window_size = self._text_retrieval_window_size(
            minimum=rerank_pool_size,
        )
        retrieval_boosts = self._matched_retrieval_boosts_for_log(
            query_text=embedding_query,
            lexical_query=lexical_query,
        )
        retrieval_boosts = retrieval_boosts + self._matched_lay_vocabulary_for_log(
            museum_slug=museum_slug,
            museum_id=museum_id,
            query_text=embedding_query,
            lexical_query=lexical_query,
        )
        self._rag_debug_json(
            "rag.text_query_plan",
            {
                "museum_slug": museum_slug,
                "museum_id": museum_id,
                "raw_query": raw_query,
                "search_query": search_query,
                "embedding_query": embedding_query,
                "lexical_query": lexical_query,
                "query_rewrite_source": query_rewrite_source,
                "filters": dict(retrieval_filters),
                "sort": dict(sort),
                "temporal_query": self._temporal_query_filter_payload(temporal_query),
                "tour_scope": self._tour_scope_filter_payload(tour_scope_expression),
                "retrieval_page_size": retrieval_page_size,
                "retrieval_window_size": retrieval_window_size,
                "retrieval_boosts": retrieval_boosts,
                "query_embedding": query_embedding,
            },
        )

        fetch_size = max(int(rerank_pool_size), 1)
        try:
            page_result = await self.opensearch_gateway.search_relevant_context_page(
                museum_slug=museum_slug,
                museum_id=museum_id,
                query_text=embedding_query,
                lexical_query=lexical_query,
                query_embedding=query_embedding,
                from_offset=0,
                page_size=fetch_size,
                filters=retrieval_filters,
                sort=sort,
                retrieval_window_size=max(retrieval_window_size, fetch_size),
            )
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "chat.retrieval.opensearch.error",
                museum_slug=museum_slug,
                museum_id=museum_id,
                page_size=retrieval_page_size,
                retrieval_window_size=retrieval_window_size,
                error=exc,
            )
            return "", 0, [], {}

        docs = list(page_result.results)
        results_total = self._bounded_retrieval_total(page_result.total, retrieval_window_size)
        retrieval_request = {
            "kind": "text",
            "museum_id": museum_id,
            "museum_slug": museum_slug,
            "original_query": raw_query,
            "search_query": search_query,
            "query_text": embedding_query,
            "lexical_query": lexical_query,
            "query_rewrite_source": query_rewrite_source,
            "query_embedding": query_embedding,
            "filters": dict(retrieval_filters),
            "sort": dict(sort),
            "retrieval_boosts": retrieval_boosts,
            "retrieval_window_size": retrieval_window_size,
            "results_total": results_total,
            "temporal_query": temporal_filter_payload,
            "tour_scope": tour_scope_filter_payload,
            "opensearch_query": getattr(page_result, "query_body", None),
        }
        if national_treasure_info is not None:
            retrieval_request["national_treasure"] = national_treasure_info
        if enriched_search is not None:
            retrieval_request["enriched_filter"] = {"read_as": enriched_search["read_as"], "pieces": enriched_search["pieces"]}

        if not docs:
            return "", results_total, [], retrieval_request

        docs = await self._maybe_rerank_text_docs(
            query_text=embedding_query,
            docs=docs,
            top_k=retrieval_page_size,
        )

        context_top_k = final_top_k
        if result_window_size is not None:
            try:
                context_top_k = max(
                    context_top_k,
                    min(max(int(result_window_size), 1), len(docs)),
                )
            except (TypeError, ValueError):
                pass
        docs_for_context = docs[:context_top_k]
        context = self._format_docs_for_prompt(docs=docs_for_context, top_k=context_top_k)
        return context, results_total, docs, retrieval_request

    def _tokenize_for_language_guardrail(self, text: str) -> list[str]:
        normalized = unicodedata.normalize("NFKD", (text or "").casefold())
        folded = "".join(
            char for char in normalized if not unicodedata.combining(char)
        )
        return re.findall(r"[a-z0-9]+", folded, flags=re.UNICODE)

    def _is_probably_portuguese_query(self, text: str) -> bool:
        tokens = self._tokenize_for_language_guardrail(text)
        if not tokens:
            return False
        pt_hits = sum(token in _PT_QUERY_LANGUAGE_HINTS for token in tokens)
        en_hits = sum(token in _EN_QUERY_LANGUAGE_HINTS for token in tokens)
        if re.search(r"[ãõáàâéêíóôúç]", (text or "").casefold()):
            pt_hits += 1
        return pt_hits > en_hits and pt_hits > 0

    def _is_probably_english_query(self, text: str) -> bool:
        tokens = self._tokenize_for_language_guardrail(text)
        if not tokens:
            return False
        en_hits = sum(token in _EN_QUERY_LANGUAGE_HINTS for token in tokens)
        pt_hits = sum(token in _PT_QUERY_LANGUAGE_HINTS for token in tokens)
        return en_hits > pt_hits and en_hits > 0

    def _query_terms_overlap_source(self, source: str, candidate: str) -> bool:
        source_tokens = {
            token for token in self._tokenize_for_language_guardrail(source) if len(token) > 1
        }
        candidate_tokens = [
            token for token in self._tokenize_for_language_guardrail(candidate) if len(token) > 1
        ]
        if not source_tokens or not candidate_tokens:
            return False
        return any(token in source_tokens for token in candidate_tokens)

    def _fold_query_text(self, text: str) -> str:
        normalized = unicodedata.normalize("NFKD", (text or "").casefold())
        folded = "".join(
            char for char in normalized if not unicodedata.combining(char)
        )
        return re.sub(r"[^a-z0-9]+", " ", folded, flags=re.UNICODE).strip()

    def _fold_query_text_with_index(self, text: str) -> tuple[str, list[int]]:
        folded_chars: list[str] = []
        source_indices: list[int] = []
        for index, char in enumerate(text or ""):
            normalized = unicodedata.normalize("NFKD", char.casefold())
            for normalized_char in normalized:
                if unicodedata.combining(normalized_char):
                    continue
                folded_chars.append(normalized_char if normalized_char.isalnum() else " ")
                source_indices.append(index)
        return "".join(folded_chars), source_indices

    def _temporal_alias_expressions(self, temporal_query: TemporalQuery) -> list[str]:
        expressions: list[str] = []
        if temporal_query.expression:
            expressions.append(temporal_query.expression)
        for aliases, candidate in _HARDCODED_HISTORICAL_PERIODS:
            if (
                candidate.start_year == temporal_query.start_year
                and candidate.end_year == temporal_query.end_year
                and candidate.expression == temporal_query.expression
            ):
                expressions.extend(aliases)
        seen: set[str] = set()
        deduped: list[str] = []
        for expression in expressions:
            folded = self._fold_query_text(expression)
            if not folded or folded in seen:
                continue
            seen.add(folded)
            deduped.append(expression)
        return deduped

    def _strip_temporal_expression_from_query(
        self,
        text: str,
        temporal_query: TemporalQuery,
    ) -> str:
        raw_text = (text or "").strip()
        if (
            not raw_text
            or temporal_query.start_year is None
            or temporal_query.end_year is None
        ):
            return raw_text

        folded_text, source_indices = self._fold_query_text_with_index(raw_text)
        if not folded_text or not source_indices:
            return raw_text

        year = r"(?:1[0-9]{3}|20[0-9]{2}|21[0-9]{2})"
        patterns = [
            rf"\b(?:entre|de)\s+{year}\s+(?:e|a|ate)\s+{year}\b",
            rf"\b(?:no\s+periodo|do\s+periodo|periodo)\s+{year}\s+(?:(?:e|a|ate)\s+)?{year}\b",
            rf"\b{year}\s+(?:e|a|ate)\s+{year}\b",
        ]

        for expression in self._temporal_alias_expressions(temporal_query):
            tokens = self._fold_query_text(expression).split()
            if not tokens:
                continue
            phrase = r"\s+".join(re.escape(token) for token in tokens)
            patterns.append(
                rf"\b(?:(?:de|do|da|dos|das|no|na|nos|nas|em)\s+)?"
                rf"{phrase}(?:\s+de\s+d\s+joao\s+(?:v|vi))?\b"
            )

        remove_mask = [False] * len(raw_text)
        for pattern in patterns:
            for match in re.finditer(pattern, folded_text):
                if match.end() <= match.start():
                    continue
                start = source_indices[match.start()]
                end = source_indices[match.end() - 1] + 1
                for index in range(start, min(end, len(remove_mask))):
                    remove_mask[index] = True

        cleaned = "".join(
            char for index, char in enumerate(raw_text) if not remove_mask[index]
        )
        cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned)
        return cleaned.strip(" ,.;:!?")

    def _extract_tour_scope_expression(self, text: str) -> str | None:
        raw_text = (text or "").strip()
        if not raw_text:
            return None

        folded_text, source_indices = self._fold_query_text_with_index(raw_text)
        if not folded_text or not source_indices:
            return None

        for pattern in _TOUR_SCOPE_PATTERNS:
            match = re.search(pattern, folded_text)
            if not match:
                continue
            start = source_indices[match.start()]
            end = source_indices[match.end() - 1] + 1
            expression = raw_text[start:end].strip(" ,.;:!?")
            return expression or None

        return None

    def _is_elliptical_tour_scope_query(self, text: str) -> bool:
        """Âmbito da visita sem assunto próprio: «E apenas nesta visita?»,
        «e nesta visita?», «nesta visita», «quais estão nesta visita?». O
        assunto está na conversa anterior, por isso é um seguimento. Tirada a
        expressão da visita, o que sobra ou está vazio, ou começa por «e»/
        «então»/«agora», ou só tem palavras de ligação. «O que há nesta
        visita?» e «encontra retratos nesta visita» ficam autónomas.
        Medido em produção (2026-10-21): «Encontra vestidos de criança» → «E
        apenas nesta visita?» pesquisava «apenas» entre as peças da visita."""
        expression = self._extract_tour_scope_expression(text)
        if not expression:
            return False
        remainder = self._strip_tour_scope_expression_from_query(text, expression)
        tokens = self._fold_query_text(remainder).split()
        if not tokens:
            return True
        if tokens[0] in {"e", "entao", "agora", "and"}:
            return True
        return all(token in _TOUR_SCOPE_ELLIPSIS_TOKENS for token in tokens)

    def _strip_tour_scope_expression_from_query(
        self,
        text: str,
        tour_scope_expression: str | None,
    ) -> str:
        raw_text = (text or "").strip()
        if not raw_text or not tour_scope_expression:
            return raw_text

        folded_text, source_indices = self._fold_query_text_with_index(raw_text)
        if not folded_text or not source_indices:
            return raw_text

        remove_mask = [False] * len(raw_text)
        for pattern in _TOUR_SCOPE_PATTERNS:
            for match in re.finditer(pattern, folded_text):
                if match.end() <= match.start():
                    continue
                start = source_indices[match.start()]
                end = source_indices[match.end() - 1] + 1
                for index in range(start, min(end, len(remove_mask))):
                    remove_mask[index] = True

        cleaned = "".join(
            char for index, char in enumerate(raw_text) if not remove_mask[index]
        )
        cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned)
        return cleaned.strip(" ,.;:!?")

    def _extract_explicit_temporal_query(self, text: str) -> TemporalQuery:
        folded = self._fold_query_text(text)
        if not folded:
            return TemporalQuery(None, None, None, None)

        year = r"(?:1[0-9]{3}|20[0-9]{2}|21[0-9]{2})"
        explicit_patterns = (
            rf"\b(?:entre|de)\s+({year})\s+(?:e|a|ate)\s+({year})\b",
            rf"\b(?:no\s+periodo|do\s+periodo|periodo)\s+({year})\s+(?:(?:e|a|ate)\s+)?({year})\b",
            rf"\b({year})\s+(?:e|a|ate)\s+({year})\b",
        )
        for pattern in explicit_patterns:
            match = re.search(pattern, folded)
            if not match:
                continue
            start_year = int(match.group(1))
            end_year = int(match.group(2))
            if start_year > end_year:
                start_year, end_year = end_year, start_year
            return TemporalQuery(
                start_year=start_year,
                end_year=end_year,
                expression=match.group(0),
                confidence=1.0,
            )

        return TemporalQuery(None, None, None, None)

    def _resolve_hardcoded_historical_period(self, text: str) -> TemporalQuery:
        folded = self._fold_query_text(text)
        if not folded:
            return TemporalQuery(None, None, None, None)

        for aliases, temporal_query in _HARDCODED_HISTORICAL_PERIODS:
            for alias in aliases:
                folded_alias = self._fold_query_text(alias)
                if not folded_alias:
                    continue
                if (
                    temporal_query.expression == "periodo joanino"
                    and re.search(r"\b(?:d\s*)?joao\s+vi\b", folded)
                ):
                    continue
                if re.search(rf"\b{re.escape(folded_alias)}\b", folded):
                    return temporal_query

        return TemporalQuery(None, None, None, None)

    def _parse_supported_century(self, token: str) -> int | None:
        normalized = (token or "").casefold().strip()
        if not normalized:
            return None
        if normalized in _ROMAN_CENTURY_NUMERALS:
            return _ROMAN_CENTURY_NUMERALS[normalized]

        match = re.match(r"^([0-9]{1,2})", normalized)
        if not match:
            return None
        century = int(match.group(1))
        if not 15 <= century <= 30:
            return None
        return century

    # «antes de Cristo», «a.C.» (dobrado fica «a c»), «antes da era cristã», «BC»
    _BEFORE_CHRIST = r"(?:antes\s+de\s+cristo|a\s+c|antes\s+da\s+era\s+(?:crista|comum)|before\s+christ|bce?)"
    # «depois de Cristo», «d.C.» (dobrado fica «d c»), «da era cristã», «AD»
    _AFTER_CHRIST = r"(?:depois\s+de\s+cristo|d\s+c|da\s+era\s+(?:crista|comum)|after\s+christ|anno\s+domini|a\s+d)"
    # as siglas curtas sem pontos («aC», «dC», «AD», «CE») só contam depois de um século ou de um ano: sozinhas
    # são palavras de mais («ac», «ad»)
    _BEFORE_CHRIST_SHORT = r"(?:ac|bc|bce)"
    _AFTER_CHRIST_SHORT = r"(?:dc|ad|ce)"
    _ERA_CENTURY = r"\b(?:seculo|sec|century)\s+([ivxlcdm]+|[0-9]{1,2}(?:o|a|st|nd|rd|th)?)\s+"
    # um ano: «500 a.C.», «no ano 79 d.C.», «AD 79»
    _ERA_YEAR = r"\b([0-9]{1,4})\s+"

    @staticmethod
    def _low_century(token: str) -> int | None:
        """O número de um século escrito em romano ou em algarismos, também os baixos (I a L), que
        _parse_supported_century não aceita."""
        if token.isalpha():
            roman = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
            values = [roman[letter] for letter in token]
            century = sum(-v if i + 1 < len(values) and v < values[i + 1] else v for i, v in enumerate(values))
        else:
            century = int(re.match(r"[0-9]+", token).group(0))
        return century if 1 <= century <= 50 else None

    def _extract_before_christ_temporal_query(self, text: str) -> TemporalQuery:
        """Os anos antes e depois de Cristo, ditos assim. O catálogo guarda os anos antes de Cristo negativos
        (o Efebo, «século V a.C.», é −500 a −401; o Apolo, «século I a.C. – século I d.C.», é −100 a 100).
        «século V a.C.» é −500 a −401 e «século II d.C.» é 101 a 200; «antes de Cristo» sozinho é tudo até ao
        ano −1 e «depois de Cristo» sozinho tudo desde o ano 1; os dois no mesmo pedido («do século I a.C. ao
        século II d.C.») vão de um ao outro. Sem isto «estátuas antes de Cristo de mármore» não tinha filtro
        de datas e a abertura dizia «não são anteriores a Cristo» ao lado de esculturas do Renascimento e de
        Rodin (2026-12-09); e «século V a.C.» era 401–500."""
        folded = self._fold_query_text(text)
        before = re.search(rf"\b{self._BEFORE_CHRIST}\b", folded) if folded else None
        after = re.search(rf"\b{self._AFTER_CHRIST}\b", folded) if folded else None
        short = re.search(rf"\b(?:{self._BEFORE_CHRIST_SHORT}|{self._AFTER_CHRIST_SHORT})\b", folded) if folded else None
        if before is None and after is None and short is None:
            return TemporalQuery(None, None, None, None)
        ranges: list[tuple[int, int, int, int]] = []  # (início, fim, posição, fim da expressão)
        eras = (
            (-1, rf"(?:{self._BEFORE_CHRIST}|{self._BEFORE_CHRIST_SHORT})"),
            (1, rf"(?:{self._AFTER_CHRIST}|{self._AFTER_CHRIST_SHORT})"),
        )
        for era, marker in eras:
            for match in re.finditer(rf"{self._ERA_CENTURY}{marker}\b", folded):
                century = self._low_century(match.group(1))
                if century is None:
                    continue
                if era < 0:
                    ranges.append((-century * 100, -(century - 1) * 100 - 1, match.start(), match.end()))
                else:
                    ranges.append(((century - 1) * 100 + 1, century * 100, match.start(), match.end()))
            for match in re.finditer(rf"{self._ERA_YEAR}{marker}\b", folded):
                if any(r[2] <= match.start() < r[3] for r in ranges):
                    continue
                year = int(match.group(1)) * era
                ranges.append((year, year, match.start(), match.end()))
            if era > 0:  # «AD 79»: a sigla antes do ano
                for match in re.finditer(r"\b(?:ad|a\s+d)\s+([0-9]{1,4})\b", folded):
                    year = int(match.group(1))
                    ranges.append((year, year, match.start(), match.end()))
        if ranges:
            first, last = min(ranges, key=lambda r: r[2]), max(ranges, key=lambda r: r[3])
            return TemporalQuery(
                min(r[0] for r in ranges), max(r[1] for r in ranges), folded[first[2]:last[3]], 1.0
            )
        if (before is None) == (after is None):  # os dois sem séculos nem anos, ou só uma sigla curta sozinha
            return TemporalQuery(None, None, None, None)
        if before is not None:
            return TemporalQuery(-10000, -1, before.group(0), 1.0)
        return TemporalQuery(1, 9999, after.group(0), 1.0)

    def _extract_century_temporal_query(self, text: str) -> TemporalQuery:
        folded = self._fold_query_text(text)
        if not folded:
            return TemporalQuery(None, None, None, None)

        century_token = r"([ivxlcdm]+|[0-9]{1,2}(?:o|a|st|nd|rd|th)?)"
        century_patterns = (
            rf"\b(?:seculo|seculos|sec|secs|century|centuries)\s+{century_token}\b",
            rf"\b{century_token}\s+(?:seculo|seculos|sec|secs|century|centuries)\b",
        )
        for pattern in century_patterns:
            match = re.search(pattern, folded)
            if not match:
                continue
            century = self._parse_supported_century(match.group(1))
            if century is None:
                continue
            # o século XVII vai de 1601 a 1700, como no catálogo («século XVI» é 1501–1600) e em century_of. Com
            # 1600–1699 o ano 1600 ficava nos dois séculos e a pesquisa trazia as peças do século anterior:
            # em «cerâmica do século XVII», 5 dos 8 cartões eram do XVI (2026-12-09).
            start_year = (century - 1) * 100 + 1
            return TemporalQuery(
                start_year=start_year,
                end_year=start_year + 99,
                expression=match.group(0),
                confidence=1.0,
            )

        # «mobiliário setecentista», «pintura quinhentista»: o século dito pela centena
        match = re.search(rf"\b({'|'.join(_CENTURY_WORDS)})s?\b", folded)
        if match:
            start_year = (_CENTURY_WORDS[match.group(1)] - 1) * 100 + 1
            return TemporalQuery(start_year=start_year, end_year=start_year + 99, expression=match.group(0), confidence=1.0)

        return TemporalQuery(None, None, None, None)

    def _build_temporal_interpretation_prompt(self, text: str) -> str:
        """As regras na mensagem de sistema e só a pergunta na do utilizador (até 2026-12-09 ia tudo na do
        utilizador)."""
        return SplitPrompt(
            system="\n".join(
                [
                    "Interpreta referencias temporais numa pergunta sobre patrimonio/museus.",
                    "A tarefa NAO e responder ao utilizador.",
                    "Extrai um intervalo de anos apenas se a pergunta mencionar anos, datas, seculos, decadas ou um periodo historico reconhecivel.",
                    "Para periodos historicos implicitos, resolve para o intervalo historico mais usado no contexto portugues/europeu.",
                    "Nao inventes datas se nao houver referencia temporal.",
                    "Responde apenas JSON neste formato:",
                    '{"start_year":1900,"end_year":1910,"expression":"expressao temporal mencionada","confidence":0.9}',
                    "Se nao houver referencia temporal, responde:",
                    '{"start_year":null,"end_year":null,"expression":null,"confidence":0.0}',
                    "Regras:",
                    "- start_year e end_year devem ser inteiros ou null.",
                    "- expression deve ser a expressao temporal presente na pergunta, sem traduzir.",
                    "- confidence deve estar entre 0 e 1.",
                    "- Se tiveres duvida, usa null/null com confidence baixa.",
                ]
            ),
            user=f"pergunta: {text}",
        )

    @staticmethod
    def _period_said(text: str) -> Period | None:
        """A primeira época ou estilo que o texto nomeia (app/services/periods.py)."""
        return next((period for period, _words in periods.found_in(text)), None)

    def _request_period(self, call: FunctionCall | None, message: str) -> Period | None:
        """A época ou o estilo do pedido, lido das palavras dele. Em explain_term é o termo («Fala-me do
        barroco»). Numa peça concreta, num percurso, numa informação prática e na conversa não há época: o
        título de uma peça («Presépio barroco») não é um filtro de datas. Em tudo o resto é a mensagem: uma
        pesquisa, uma contagem, um pedido sem função e uma listagem que afinal segue para a pesquisa («Há
        peças da época dos Descobrimentos?», que o modelo dá às vezes a list_values)."""
        if call is not None and call.name == function_calls.EXPLAIN:
            return self._period_said(str(call.args.get("term") or ""))
        if call is not None and call.name in (function_calls.ARTWORK, function_calls.ROUTE, function_calls.INFO, function_calls.SMALL_TALK):
            return None
        return self._period_said(message)

    async def _interpret_temporal_query(self, text: str, *, period: Period | None = None) -> TemporalQuery:
        """Os anos de que o pedido fala. Por ordem: anos escritos («entre 1800 e 1850»), os períodos de
        sempre («período pombalino»), um século, a época ou o estilo que quem chama leu no pedido (`period`)
        e, com uma palavra de tempo na mensagem, o que o modelo disser. Datas escritas mandam na época:
        «barroco do século XVII» é o século XVII. Antes de tudo, «antes de Cristo»: os anos são negativos."""
        before_christ = self._extract_before_christ_temporal_query(text)
        if before_christ.start_year is not None and before_christ.end_year is not None:
            return before_christ

        explicit = self._extract_explicit_temporal_query(text)
        if explicit.start_year is not None and explicit.end_year is not None:
            return explicit

        hardcoded_period = self._resolve_hardcoded_historical_period(text)
        if hardcoded_period.start_year is not None and hardcoded_period.end_year is not None:
            return hardcoded_period

        century = self._extract_century_temporal_query(text)
        if century.start_year is not None and century.end_year is not None:
            return century

        if period is not None:
            words = next((said for found, said in periods.found_in(text) if found is period), None)
            return TemporalQuery(period.start_year, period.end_year, words, 1.0, period.key)

        folded = self._fold_query_text(text)
        temporal_hints = (
            "periodo",
            "epoca",
            "era",
            "seculo",
            "seculos",
            "sec",
            "secs",
            "century",
            "centuries",
            "decada",
            "anos",
        )
        if not folded or not any(re.search(rf"\b{hint}\b", folded) for hint in temporal_hints):
            return TemporalQuery(None, None, None, None)

        try:
            response = await self.preprocess_llm_service.generate(
                step="interpretacao_temporal",
                message=self._build_temporal_interpretation_prompt(text),
                response_format=ResponseFormatObject(type="json_object"),
                system_prompt=(
                    "Es um interpretador temporal para retrieval museologico. "
                    "Responde sempre JSON valido e nunca texto livre."
                ),
                model_override=None,
            )
        except Exception:
            return TemporalQuery(None, None, None, None)

        payload = response.parsed_json
        if not isinstance(payload, dict):
            return TemporalQuery(None, None, None, None)

        start_year = payload.get("start_year")
        end_year = payload.get("end_year")
        confidence = payload.get("confidence")
        if not isinstance(start_year, int) or not isinstance(end_year, int):
            return TemporalQuery(None, None, None, None)
        if start_year > end_year:
            start_year, end_year = end_year, start_year
        resolved_confidence = (
            float(confidence)
            if isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
            else 0.0
        )
        if resolved_confidence < 0.55:
            return TemporalQuery(None, None, None, None)

        expression = str(payload.get("expression") or "").strip() or None
        return TemporalQuery(
            start_year=start_year,
            end_year=end_year,
            expression=expression,
            confidence=max(0.0, min(resolved_confidence, 1.0)),
        )

    def _temporal_query_filter_payload(
        self,
        temporal_query: TemporalQuery,
    ) -> dict[str, object] | None:
        if temporal_query.start_year is None or temporal_query.end_year is None:
            return None
        return {
            "start_year": temporal_query.start_year,
            "end_year": temporal_query.end_year,
            "expression": temporal_query.expression,
            "confidence": temporal_query.confidence,
            "include_unknown": False,
            **({"period": temporal_query.period} if temporal_query.period else {}),
        }

    @staticmethod
    def _docs_in_request_years(docs: list[dict[str, object]], retrieval_request: dict[str, Any]) -> list[dict[str, object]]:
        """As peças que são dos anos do pedido («pratas barrocas», «do século XVII»), pela regra do filtro da
        pesquisa: os anos da peça tocam os do pedido, e uma peça sem anos fica de fora. Sem anos no pedido
        ficam todas. A pesquisa de texto já vem filtrada; a das legendas das fotografias não («pratas
        barrocas nesta visita» mostrava pratos de 1756–1761, 2026-12-09)."""
        years = retrieval_request.get("temporal_query")
        if not isinstance(years, dict) or not isinstance(years.get("start_year"), int) or not isinstance(years.get("end_year"), int):
            return docs
        kept = []
        for doc in docs:
            start, end = doc.get("start_year"), doc.get("end_year")
            if not isinstance(start, int) and not isinstance(end, int):
                continue
            first = start if isinstance(start, int) else end
            last = end if isinstance(end, int) else start
            if first <= years["end_year"] and last >= years["start_year"]:
                kept.append(doc)
        return kept

    def _merge_temporal_filter(
        self,
        filters: dict[str, object],
        temporal_query: TemporalQuery,
    ) -> dict[str, object]:
        temporal_filter = self._temporal_query_filter_payload(temporal_query)
        if not temporal_filter:
            return dict(filters)
        merged = dict(filters)
        merged["_temporal_interval"] = temporal_filter
        return merged

    def _tour_scope_filter_payload(
        self,
        tour_scope_expression: str | None,
    ) -> dict[str, object] | None:
        expression = str(tour_scope_expression or "").strip()
        if not expression:
            return None
        return {
            "in_tour": True,
            "expression": expression,
        }

    def _merge_tour_scope_filter(
        self,
        filters: dict[str, object],
        tour_scope_expression: str | None,
    ) -> dict[str, object]:
        if not tour_scope_expression:
            return dict(filters)
        merged = dict(filters)
        merged["in_tour"] = True
        return merged

    def _has_query_language_mismatch(self, source: str, candidate: str) -> bool:
        source_pt = self._is_probably_portuguese_query(source)
        source_en = self._is_probably_english_query(source)
        candidate_pt = self._is_probably_portuguese_query(candidate)
        candidate_en = self._is_probably_english_query(candidate)
        if source_pt:
            if candidate_en and not candidate_pt:
                return True
            if candidate_pt or self._query_terms_overlap_source(source, candidate):
                return False
            return True
        if source_en and candidate_pt and not candidate_en:
            return True
        return False

    def _strip_unrequested_museum_terms(
        self,
        *,
        text: str,
        original: str,
        museum_slug: str | None,
        museum_id: str | None,
        museum_name: str | None,
    ) -> str:
        """Remove nome/slug/id do museu de ``text`` quando o utilizador NAO os
        escreveu em ``original`` (a pesquisa ja esta limitada ao museu; termos
        do museu injetados pelo LLM so poluem BM25/embeddings)."""
        original_folded = self._fold_query_text(original)
        banned_sequences: list[list[str]] = []
        for term in (museum_slug, museum_id, museum_name):
            term_folded = self._fold_query_text(str(term or ""))
            if not term_folded or term_folded in original_folded:
                continue
            banned_sequences.append(term_folded.split())
        if not banned_sequences:
            return text

        raw_tokens = text.split()
        folded_tokens = [self._fold_query_text(token) for token in raw_tokens]
        keep = [True] * len(raw_tokens)
        for sequence in banned_sequences:
            length = len(sequence)
            if length == 0:
                continue
            for start in range(0, len(folded_tokens) - length + 1):
                if folded_tokens[start : start + length] == sequence and all(
                    keep[start : start + length]
                ):
                    for index in range(start, start + length):
                        keep[index] = False

        kept_tokens = [token for token, flag in zip(raw_tokens, keep) if flag]
        # preposicoes orfas no fim ("vestidos pretos no" -> "vestidos pretos")
        dangling = {"no", "na", "nos", "nas", "do", "da", "dos", "das", "de", "em", "ao", "a", "o"}
        while kept_tokens and self._fold_query_text(kept_tokens[-1]) in dangling:
            kept_tokens.pop()
        return " ".join(kept_tokens).strip()

    def _filter_lexical_to_source(self, candidate: str, source: str) -> str:
        """Garantia dura de que o extrator lexical so EXTRAI: qualquer token do
        candidato que nao exista na fonte e descartado (o prompt proibe
        sinonimos/traducoes, logo subset e o contrato)."""
        source_tokens = set(self._fold_query_text(source).split())
        kept: list[str] = []
        for token in candidate.split():
            folded = self._fold_query_text(token)
            if folded and folded in source_tokens:
                kept.append(token)
        return " ".join(kept).strip()

    def _resolve_contextual_retrieval_query(
        self,
        *,
        original_query: str,
        rewritten_query: str,
        state: ChatSessionState,
        requested_museum: Any | None,
        museum_slug: str | None,
        museum_id: str | None,
        museum_name: str | None,
        from_request_reading: bool = False,
    ) -> tuple[str, str]:
        """Escolhe a query de retrieval: a rewritten do router (resolvida com o
        contexto conversacional, ex. "e de linho?" -> "vestidos de linho") quando
        passa os guardrails, senao a mensagem do utilizador.

        Guardrails deterministicos, por ordem: strip de museu pedido/injetado,
        lingua igual, tamanho, e anti-invencao (a rewritten tem de partilhar
        pelo menos um token significativo com a mensagem atual ou com as
        ultimas mensagens do utilizador — mata reescritas alucinadas tipo
        "Ola" -> "Qual e o nome do museu?").
        """
        original = (original_query or "").strip()
        candidate = (rewritten_query or "").strip()
        if not candidate or not original:
            return original, "user_message"

        candidate = self._strip_search_museum_expression_from_query(
            candidate,
            requested_museum,
        )
        candidate = self._strip_unrequested_museum_terms(
            text=candidate,
            original=original,
            museum_slug=museum_slug,
            museum_id=museum_id,
            museum_name=museum_name,
        ).strip()
        if not candidate:
            return original, "user_message"
        if self._fold_query_text(candidate) == self._fold_query_text(original):
            return original, "user_message"
        if len(candidate) > 220:
            return original, "user_message"
        # A heurística de língua (listas de palavras) rejeita «Who made the
        # Tentações de Santo Antão?»: pergunta em inglês com o título da ficha.
        # No pedido reescrito pela leitura do pedido a língua já
        # foi decidida pelo modelo; o anti-invenção abaixo continua a valer.
        if not from_request_reading and self._has_query_language_mismatch(original, candidate):
            return original, "user_message"

        # Um pedido reescrito por inteiro traz artigos e preposições que a
        # mensagem não tinha («the», «das», «que»): aí só contam as palavras de
        # quatro ou mais letras.
        min_token_length = 4 if from_request_reading else 3
        candidate_tokens = {
            token
            for token in self._fold_query_text(candidate).split()
            if len(token) >= min_token_length
        }
        if not candidate_tokens:
            return original, "user_message"
        source_tokens: set[str] = set()
        source_texts = [original]
        user_turns = [
            turn.text
            for turn in state.history
            if str(getattr(turn, "role", "")) == "user"
        ]
        source_texts.extend(user_turns[-3:])
        if from_request_reading:
            # o pedido reescrito pode nomear a peça que o guia mostrou
            # («And who made it?» -> «Who made the Custódia?»)
            source_texts.extend(self._last_shown_card_texts(state))
        for source_text in source_texts:
            source_tokens.update(
                self._fold_query_text(source_text).split()
            )
        # Anti-invencao estrito: a rewritten so RESOLVE referencias — TODOS os
        # seus tokens significativos tem de existir na mensagem atual ou nas
        # ultimas mensagens do utilizador. Um follow-up legitimo ("e de linho?"
        # -> "vestidos de linho") passa porque "vestidos" vem do historico;
        # substituicoes alucinadas ("vestidos de seda" -> "vestidos de linho"
        # na primeira mensagem) sao rejeitadas.
        if not candidate_tokens.issubset(source_tokens):
            return original, "user_message"

        return candidate, "router_rewrite"

    @staticmethod
    def _last_shown_card_texts(state: ChatSessionState, limit: int = 8) -> list[str]:
        """Título, n.º de inventário e autores dos cartões do último turno com resultados."""
        texts: list[str] = []
        for card in (getattr(state, "last_paged_artifact_results", None) or [])[:limit]:
            if not isinstance(card, dict):
                continue
            creators = card.get("creators") or card.get("creator") or []
            if isinstance(creators, str):
                creators = [creators]
            parts = [str(card.get("title") or "").strip(), str(card.get("inventory_number") or "").strip()]
            parts.extend(str(name).strip() for name in creators if str(name or "").strip())
            text = " ".join(part for part in parts if part)
            if text:
                texts.append(text)
        return texts

    def _request_reading_history(self, state: ChatSessionState, max_turns: int = 6) -> list[str]:
        """A conversa anterior, como o modelo a leu na medição: «Visitante: …» e
        «Guia: mostrou N peças: Título (n.º, autor); …». O último turno do guia
        leva os cartões que mostrou; os anteriores, o início do texto.
        """
        previous = list(state.history[:-1])[-max_turns:]
        last_assistant = max((i for i, turn in enumerate(previous) if str(getattr(turn, "role", "")) != "user"), default=-1)
        cards = [card for card in (getattr(state, "last_paged_artifact_results", None) or [])[:8] if isinstance(card, dict)]
        lines: list[str] = []
        for index, turn in enumerate(previous):
            text = re.sub(r"\s+", " ", str(getattr(turn, "text", "") or "")).strip()
            if str(getattr(turn, "role", "")) == "user":
                if text:
                    lines.append(f"Visitante: {text[:300]}")
                continue
            if index == last_assistant and cards:
                shown = []
                for card in cards:
                    creators = card.get("creators") or card.get("creator") or []
                    if isinstance(creators, str):
                        creators = [creators]
                    detail = ", ".join(
                        part for part in [str(card.get("inventory_number") or "").strip(), *[str(c).strip() for c in creators[:2]]] if part
                    )
                    title = str(card.get("title") or "").strip() or "(sem título)"
                    shown.append(f"{title} ({detail})" if detail else title)
                noun = "peça" if len(shown) == 1 else "peças"
                lines.append(f"Guia: mostrou {len(shown)} {noun}: " + "; ".join(shown))
            elif text:
                lines.append(f"Guia: {text[:200]}")
        return lines

    async def _read_request_with_llm(
        self,
        *,
        message: str,
        state: ChatSessionState,
        museum_name: str | None,
    ) -> dict[str, Any] | None:
        """Leitura do pedido pelo modelo de pré-processamento.
        Devolve None se a chamada falhar ou a resposta não for a pedida: o
        seguimento decide-se então pelas expressões regulares.
        """
        cleaned = (message or "").strip()
        if not cleaned:
            return None
        prompt = build_request_reading_prompt(
            museum_name=museum_name,
            history_lines=self._request_reading_history(state),
            message=cleaned,
        )
        try:
            response = await self.preprocess_llm_service.generate(
                step="leitura_do_pedido",
                message=prompt,
                response_format=ResponseFormatObject(type="json_object"),
                system_prompt=None,
                model_override=None,
                max_tokens=200,
            )
        except Exception:
            return None
        data = response.parsed_json
        if not isinstance(data, dict) or not isinstance(data.get("seguimento"), bool):
            return None
        language = str(data.get("lingua") or "").strip().lower()
        request = str(data.get("pedido") or "").strip()
        follow_up = bool(data["seguimento"])
        if follow_up:
            # O pedido completo de um seguimento vem sempre da segunda pergunta, que parte do último pedido completo e
            # tem exemplos: o da leitura perdia o resto do pedido («e depois de cristo?» → «Depois de Cristo?»,
            # 2026-12-09). Se a segunda pergunta devolver a mensagem como veio, ela percebe-se sozinha: a leitura
            # tinha-a por seguimento sem o ser (3 de 4 mensagens completas depois de uma conversa, na medição).
            completed = await self._complete_follow_up_request(message=cleaned, state=state)
            if completed and self._fold_query_text(completed) == self._fold_query_text(cleaned):
                follow_up, request = False, cleaned
            elif completed:
                request = completed
        return {
            "language": language if language in {"pt", "en", "es"} else None,
            "follow_up": follow_up,
            "request": request,
        }

    # palavras que só uma das línguas usa (sem «a», «as», «do», «no», «me», que as duas têm)
    _LANGUAGE_WORDS = {
        "pt": frozenset((
            "de da das dos em na nas nos num numa um uma uns umas que com para por pelo pela ao aos e o os ha sao foi tem "
            "quem onde qual quais quando como porque mostra mostrame encontra encontrame procura procuro tens temos existe "
            "existem sobre mais isto esta este estas estes essa esse peca pecas obra obras quero ver fala falame diz dizme "
            "algum alguma alguns algumas apenas so tambem muito feito feita feitos feitas pintou fez"
        ).split()),
        "en": frozenset((
            "the of and in on an with who what where which when how why show find is are was were any does did there this "
            "these those about more made by from want see tell have has only please can you could would some painted"
        ).split()),
    }

    @classmethod
    def _written_in(cls, message: str, language: str | None, *, rather_than: str) -> bool:
        """A mensagem tem palavras de `language` e nenhuma de `rather_than`: a leitura que diz outra língua enganou-se.
        «Encontra cruzes de ouro» foi lido como inglês (2026-12-09) e a resposta saiu em inglês; uma mensagem sem
        palavras de nenhuma das duas («Bosch», «Hello») fica com a língua da leitura."""
        mine, theirs = cls._LANGUAGE_WORDS.get(str(language or "")), cls._LANGUAGE_WORDS.get(rather_than)
        if not mine or not theirs:
            return False
        words = set(fold_request(message).replace("-", "").split()) | set(fold_request(message).split())
        return bool(words & mine) and not words & theirs

    def _previous_request(self, state: ChatSessionState) -> str:
        """O último pedido completo do visitante: o guardado na sessão ou, sem ele, a última mensagem dele."""
        if (state.last_request or "").strip():
            return state.last_request.strip()
        previous = [turn for turn in state.history[:-1] if str(getattr(turn, "role", "")) == "user"]
        return re.sub(r"\s+", " ", str(previous[-1].text or "")).strip() if previous else ""

    async def _complete_follow_up_request(self, *, message: str, state: ChatSessionState) -> str:
        """O pedido de um seguimento, completado a partir do último pedido completo e do que o guia mostrou a seguir.
        Vazio se a chamada falhar ou não houver pedido anterior."""
        previous_request = self._previous_request(state)
        if not previous_request:
            return ""
        guide_lines = [line for line in self._request_reading_history(state) if line.startswith("Guia: ")]
        shown = guide_lines[-1][len("Guia: "):] if guide_lines else ""
        try:
            response = await self.preprocess_llm_service.generate(
                step="pedido_completo",
                message=build_follow_up_request_prompt(previous_request=previous_request, shown=shown, message=message),
                response_format=ResponseFormatObject(type="json_object"),
                system_prompt=None,
                model_override=None,
                max_tokens=120,
            )
        except Exception:  # noqa: BLE001 — fica o pedido como veio
            return ""
        data = response.parsed_json
        return self._bare_rewritten_request(data.get("pedido")) if isinstance(data, dict) else ""

    @staticmethod
    def _bare_rewritten_request(value: Any) -> str:
        """O pedido reescrito sem o que a AMÁLIA às vezes lhe põe à volta: aspas, ou uma frase a anunciá-lo
        («A mensagem reescrita é: 'Mostra-me brincos de prata.'» → «Mostra-me brincos de prata.»)."""
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        announced = re.match(r"^[^'\"«“]{0,120}:\s*['\"«“](?P<request>.+?)['\"»”]\.?$", text)
        if announced:
            text = announced["request"]
        return text.strip(" '\"«»“”")

    def _apply_request_reading(
        self,
        *,
        reading: dict[str, Any],
        context_policy: dict[str, object],
        message: str,
        state: ChatSessionState,
    ) -> tuple[dict[str, object], str]:
        """A leitura do modelo decide se a mensagem é um seguimento. Devolve a
        política de contexto e o pedido reescrito a usar («» quando não há).
        Sem conversa anterior não há seguimento, diga o modelo o que disser.
        """
        has_previous_context = bool(state.history[:-1] or state.rolling_summary.strip())
        if context_policy.get("reason") in {"empty_message", "explicit_new_query"} or not has_previous_context:
            return context_policy, ""
        policy = dict(context_policy)
        if not reading["follow_up"]:
            if bool(policy.get("use_history_for_query", False)):
                policy.update(
                    is_follow_up=False, use_history_for_query=False, use_history_for_answer=False,
                    carry_filters=False, carry_sort=False, reason="request_reading_standalone",
                )
            return policy, ""
        request = reading["request"]
        if not request or self._fold_query_text(request) == self._fold_query_text(message):
            # seguimento sem reescrita útil: fica a decisão que já havia
            return policy, ""
        if not bool(policy.get("use_history_for_query", False)):
            policy.update(
                is_follow_up=True, use_history_for_query=True, use_history_for_answer=True,
                carry_filters=False, carry_sort=False, reason="request_reading_follow_up",
            )
        return policy, request

    async def _resolve_follow_up_query_with_llm(
        self,
        *,
        current_message: str,
        state: ChatSessionState,
    ) -> str:
        """Resolver dedicado de follow-ups elipticos ("e de prata?").

        Chamada LLM pequena e de tarefa unica, usada apenas quando o router
        nao resolveu a referencia. O output passa pelos MESMOS guardrails
        deterministicos antes de ser aceite.
        """
        cleaned = (current_message or "").strip()
        if not cleaned:
            return ""
        user_turns = [
            str(turn.text)
            for turn in state.history
            if str(getattr(turn, "role", "")) == "user"
        ]
        previous_user_messages = [text for text in user_turns[:-1] if text.strip()][-3:]
        if not previous_user_messages:
            return ""

        prompt = build_follow_up_resolution_prompt(
            current_message=cleaned,
            previous_user_messages=previous_user_messages,
        )
        try:
            response = await self.preprocess_llm_service.generate(
                step="resolucao_do_seguimento",
                message=prompt,
                response_format=ResponseFormatObject(type="json_object"),
                system_prompt=FOLLOW_UP_RESOLUTION_SYSTEM_PROMPT,
                model_override=None,
            )
        except Exception:
            return ""
        payload = response.parsed_json
        if not isinstance(payload, dict):
            return ""
        return str(payload.get("resolved_query") or "").strip()

    async def _rewrite_retrieval_query_with_llm(
        self,
        *,
        query: str,
        museum_slug: str,
        museum_id: str | None,
        filters: dict[str, object],
        sort: dict[str, object],
    ) -> tuple[str, str]:
        raw_query = (query or "").strip()
        if not raw_query:
            return "", ""

        prompt = build_retrieval_query_rewrite_prompt(
            user_query=raw_query,
            filters=dict(filters),
            sort=dict(sort),
        )
        try:
            response = await self.preprocess_llm_service.generate(
                step="reescrita_da_pesquisa",
                message=prompt,
                response_format=ResponseFormatObject(type="json_object"),
                # a instrução vai na mensagem de sistema pelo próprio prompt (split_at); até 2026-12-09 ia
                # também aqui um resumo dela, e o modelo recebia as cinco primeiras linhas duas vezes
                system_prompt=None,
                model_override=None,
            )
        except Exception:
            return "", ""

        payload = response.parsed_json
        if not isinstance(payload, dict):
            return "", ""

        lexical_query = str(payload.get("lexical_query") or "").strip()
        if lexical_query and self._has_query_language_mismatch(raw_query, lexical_query):
            lexical_query = ""
        # O extrator so pode EXTRAIR: tokens fora da fonte (museus injetados,
        # pesquisas inventadas para saudacoes, etc.) sao descartados; se nada
        # sobrar, o chamador cai na heuristica deterministica.
        if lexical_query:
            lexical_query = self._filter_lexical_to_source(lexical_query, raw_query)
        return lexical_query, ""

    def _build_lexical_query(
        self,
        *,
        query: str,
        museum_slug: str,
        museum_id: str | None,
    ) -> str:
        def _fold_token(value: str) -> str:
            normalized_value = unicodedata.normalize("NFKD", value.casefold())
            return "".join(
                char for char in normalized_value if not unicodedata.combining(char)
            )

        text = (query or "").strip().lower()
        if not text:
            return ""

        for pattern in (
            r"\b(no|na|do|da|em)\s+museu\s+[a-z0-9_-]+\b",
            r"\bmuseu\s+[a-z0-9_-]+\b",
        ):
            text = re.sub(pattern, " ", text, flags=re.IGNORECASE)

        normalized = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
        tokens = [token for token in normalized.split() if token]

        drop_tokens = {
            "no",
            "na",
            "nos",
            "nas",
            "do",
            "da",
            "dos",
            "das",
            "de",
            "a",
            "o",
            "as",
            "os",
            "um",
            "uma",
            "uns",
            "umas",
            "e",
            "ou",
            "que",
            "para",
            "por",
            "com",
            "sem",
            "sobre",
            "em",
            "ao",
            "aos",
            "encontra",
            "encontrar",
            "procura",
            "procurar",
            "procuro",
            "mostrar",
            "mostra",
            "dizer",
            "diz",
            "fala",
            "falar",
            "ver",
            "podes",
            "pode",
            "podem",
            "conseguir",
            "consegues",
            "eu",
            "me",
            "mim",
            "tu",
            "te",
            "ti",
            "voce",
            "voces",
            "isto",
            "isso",
            "este",
            "esta",
            "estes",
            "estas",
            "esse",
            "essa",
            "esses",
            "essas",
            "desse",
            "dessa",
            "desses",
            "dessas",
            "neste",
            "nesta",
            "nestes",
            "nestas",
            "nesse",
            "nessa",
            "nesses",
            "nessas",
            "quero",
            "queria",
            "queremos",
            "preciso",
            "precisava",
            "favor",
            "porfavor",
            "ok",
            "okay",
            "nope",
            "nao",
            "sim",
            "entao",
            "bom",
            "ora",
            "tipo",
            "agora",
            "antes",
            "obra",
            "peca",
            "pecas",
            "museu",
            "colecao",
            "colecoes",
            "acervo",
            "artefacto",
            "artefactos",
        }
        drop_tokens = {_fold_token(token) for token in drop_tokens}
        drop_tokens.add(_fold_token((museum_slug or "").strip().lower()))
        if museum_id:
            drop_tokens.add(_fold_token(museum_id.strip().lower()))

        filtered: list[str] = []
        fallback: list[str] = []
        seen_filtered: set[str] = set()
        seen_fallback: set[str] = set()
        for token in tokens:
            folded = _fold_token(token)
            if len(folded) <= 1:
                continue
            if folded not in seen_fallback:
                seen_fallback.add(folded)
                fallback.append(token)
            if folded in drop_tokens:
                continue
            if folded in seen_filtered:
                continue
            seen_filtered.add(folded)
            filtered.append(token)

        if filtered:
            return " ".join(filtered[:12])

        if fallback:
            return " ".join(fallback[:12])

        return ""

    def _derive_context_policy(
        self,
        *,
        message: str,
        state: ChatSessionState,
    ) -> dict[str, object]:
        def _policy(
            *,
            is_follow_up: bool,
            use_history_for_query: bool,
            use_history_for_answer: bool,
            carry_filters: bool,
            carry_sort: bool,
            reason: str,
        ) -> dict[str, object]:
            return {
                "is_follow_up": is_follow_up,
                "use_history_for_query": use_history_for_query,
                "use_history_for_answer": use_history_for_answer,
                "carry_filters": carry_filters,
                "carry_sort": carry_sort,
                "reason": reason,
            }

        text = (message or "").strip().lower()
        if not text:
            return _policy(
                is_follow_up=False,
                use_history_for_query=False,
                use_history_for_answer=False,
                carry_filters=False,
                carry_sort=False,
                reason="empty_message",
            )

        has_previous_context = bool(state.history[:-1] or state.rolling_summary.strip())
        if not has_previous_context:
            return _policy(
                is_follow_up=False,
                use_history_for_query=False,
                use_history_for_answer=False,
                carry_filters=False,
                carry_sort=False,
                reason="no_previous_context",
            )

        standalone_patterns = (
            r"\bnova\s+(pesquisa|busca|consulta|quest[ãa]o|pergunta)\b",
            r"\b(do zero|novo tema|mudar de tema|outro tema|novo pedido)\b",
            r"\bsem rela[cç][ãa]o com (a )?(anterior|ultima)\b",
            r"\bmudando de assunto\b",
        )
        if any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in standalone_patterns):
            return _policy(
                is_follow_up=False,
                use_history_for_query=False,
                use_history_for_answer=False,
                carry_filters=False,
                carry_sort=False,
                reason="explicit_new_query",
            )

        if self._extract_tour_scope_expression(text):
            # «E apenas nesta visita?» depois de «Encontra vestidos de criança»:
            # o âmbito da visita vem na mensagem, o assunto vem da conversa.
            # Antes (até 2026-10-21) esta regra ganhava sempre às referenciais
            # e o resolver de seguimentos nunca corria: pesquisava-se «apenas».
            if self._is_elliptical_tour_scope_query(text):
                return _policy(
                    is_follow_up=True,
                    use_history_for_query=True,
                    use_history_for_answer=True,
                    carry_filters=True,
                    carry_sort=True,
                    reason="tour_scope_follow_up",
                )
            return _policy(
                is_follow_up=False,
                use_history_for_query=False,
                use_history_for_answer=False,
                carry_filters=False,
                carry_sort=False,
                reason="tour_scope_query",
            )

        referential_query_patterns = (
            r"^\s*(e|ent[aã]o|agora)\b",
            r"^\s*(h[aá]|tem|existe[m]?|mostra)\s+mais\b",
            r"\b(deste|desta|desses|dessas|disso|nisso|daquilo)\b",
            r"\b(neste|nesta|nestes|nestas|nesse|nessa|nesses|nessas)\b",
            r"\b(esse|essa|esses|essas)\b",
            r"\b(nele|nela|dele|dela|disto|nisto)\b",
            r"\b(anterior|ultima|acima|mesmo|mesma)\b",
            r"\b(mais recente|mais antigo|mais antiga)\b",
            r"\b(do s[eé]culo|desse s[eé]culo)\b",
            r"\b(s[oó] os|s[oó] as|apenas os|apenas as)\b",
        )
        if any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in referential_query_patterns):
            return _policy(
                is_follow_up=True,
                use_history_for_query=True,
                use_history_for_answer=True,
                carry_filters=True,
                carry_sort=True,
                reason="referential_follow_up_query",
            )

        referential_answer_patterns = (
            r"\b(explica melhor|detalha|resume|reformula|desenvolve|continua)\b",
            r"\b(com mais detalhe|mais detalhe)\b",
        )
        if any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in referential_answer_patterns):
            return _policy(
                is_follow_up=True,
                use_history_for_query=False,
                use_history_for_answer=True,
                carry_filters=False,
                carry_sort=False,
                reason="referential_follow_up_answer_only",
            )

        return _policy(
            is_follow_up=False,
            use_history_for_query=False,
            use_history_for_answer=False,
            carry_filters=False,
            carry_sort=False,
            reason="standalone_query_default",
        )

    def _doc_inventory(self, doc: dict[str, object]) -> str:
        return str(doc.get("inventory_number") or doc.get("inventory") or "").strip()

    def _doc_search_text(self, doc: dict[str, object]) -> str:
        return str(doc.get("search_text") or doc.get("full_text") or "").strip()

    def _image_hit_inventory(self, hit: dict[str, object]) -> str:
        return str(hit.get("inventory_number") or hit.get("inventory") or "").strip()

    def _image_match_name(self, hit: dict[str, object]) -> str:
        local_path = str(hit.get("local_path") or "").strip()
        if local_path:
            return local_path.replace("\\", "/").strip("/")

        original_image_name = str(hit.get("original_image_name") or "").strip()
        if original_image_name:
            return original_image_name

        image_id = str(hit.get("image_id") or hit.get("id") or "").strip()
        if image_id:
            return f"{image_id.replace(':', '_')}.jpg"
        return ""

    def _format_docs_for_prompt(self, *, docs: list[dict[str, object]], top_k: int) -> str:
        snippets: list[str] = []
        excluded_keys = {
            "artifact_id",
            "search_text",
            "full_text",
            "creator_ids",
            "set_ids",
            "set_numbers",
            "exhibition_ids",
            "exhibition_types",
            "bibliography",
            "origin_history",
            "historical_origin",
        }
        for index, doc in enumerate(docs[: max(top_k, 1)], start=1):
            prompt_doc = {
                key: value
                for key, value in doc.items()
                if key not in excluded_keys and value not in (None, "")
            }
            # só a marca positiva (como no cartão compacto)
            if prompt_doc.get("national_treasure") is not True:
                prompt_doc.pop("national_treasure", None)
            prompt_doc.pop("set_object_counts", None)
            snippet = json.dumps(prompt_doc, ensure_ascii=True)
            snippets.append(f"[doc_{index}] {snippet}")
        return "\n".join(snippets)

    _COMPACT_CARD_DESCRIPTION_CHARS = 280
    _COMPACT_CARD_PROVENANCE_CHARS = 160

    def _format_docs_compact(
        self,
        *,
        docs: list[dict[str, object]],
        description_chars: int | None = None,
    ) -> str:
        """Cartões compactos para o prompt final (quick win PR-01).

        Um bloco por cartão, rotulado [doc_N] como o formato histórico, com os
        campos que um visitante pergunta: título, inventário, categoria, data,
        materiais/técnica, autor, descrição truncada, proveniência e se está
        na visita. A proveniência (campo «incorporation») é o que distingue
        peças com o mesmo título quando o visitante usa o nome corrente:
        a «Custódia de Belém» é uma de seis fichas «Custódia», e só a
        incorporação diz que veio do Mosteiro de Belém (2026-11-16).
        Nada de artifact_id, image_paths, sets/exhibitions ids ou search_text.
        `description_chars` alarga a descrição quando o cartão é um só
        (apresentação de uma peça).
        """
        limit = max(int(description_chars), 1) if description_chars else self._COMPACT_CARD_DESCRIPTION_CHARS

        def text(value: object) -> str:
            if isinstance(value, list):
                return ", ".join(str(item).strip() for item in value if str(item).strip())
            return re.sub(r"\s+", " ", str(value or "")).strip()

        def truncate(value: str) -> str:
            if len(value) <= limit:
                return value
            cut = value[: limit + 1]
            cut = cut[: cut.rfind(" ")] if " " in cut else cut[:limit]
            return cut.rstrip(" ,;:") + "…"

        cards: list[str] = []
        for index, doc in enumerate(docs, start=1):
            inventory = text(doc.get("inventory_number")) or text(doc.get("inventory"))
            title = text(doc.get("title"))
            if not title:
                # sem título, a peça chama-se pelo n.º de inventário
                title = inventory or "sem título"
            category = text(doc.get("category"))
            super_category = text(doc.get("super_category"))
            if super_category and super_category.casefold() != category.casefold():
                category = f"{category} ({super_category})" if category else super_category
            creators = text(doc.get("creators")) or text(doc.get("creator"))
            materials = text(doc.get("support_or_material"))
            technique = text(doc.get("technique"))
            date = text(self._catalogue_date_text(doc))
            if not date:
                start, end = doc.get("start_year"), doc.get("end_year")
                if isinstance(start, int) and isinstance(end, int) and start != end:
                    date = f"{start}–{end}"
                elif isinstance(start, int):
                    date = str(start)
            description = truncate(text(doc.get("description")))
            production = text(doc.get("production_center"))
            provenance = text(doc.get("incorporation"))
            if len(provenance) > self._COMPACT_CARD_PROVENANCE_CHARS:
                provenance = provenance[: self._COMPACT_CARD_PROVENANCE_CHARS].rstrip(" ,;:") + "…"
            in_tour = doc.get("in_tour")
            museum = text(doc.get("museum"))

            lines = [f"[doc_{index}] Título: {title} | Inventário: {inventory or 'não indicado'}"]
            facts = [
                f"Categoria: {category or 'não indicada'}",
                f"Data: {date or 'não indicada'}",
            ]
            if materials:
                facts.append(f"Materiais: {materials}")
            if technique:
                facts.append(f"Técnica: {technique}")
            if creators:
                facts.append(f"Autor: {creators}")
            if production:
                facts.append(f"Centro de fabrico: {production}")
            if museum:
                facts.append(f"Museu: {museum}")
            lines.append("    " + " | ".join(facts))
            if description:
                lines.append(f"    Descrição: {description}")
            visual = text(doc.get("visual_facts"))
            if visual:
                lines.append(f"    Aspeto na fotografia: {visual}")
            if provenance:
                lines.append(f"    Proveniência: {provenance}")
            if isinstance(in_tour, bool):
                lines.append(f"    Na visita virtual: {'sim' if in_tour else 'não'}")
            if self._doc_is_national_treasure(doc):
                lines.append("    Tesouro Nacional: sim")
            cards.append("\n".join(lines))
        return "\n".join(cards)

    def _as_string_list(self, value: object) -> list[str]:
        if not isinstance(value, list):
            return []
        items: list[str] = []
        for item in value:
            text = str(item or "").strip()
            if text:
                items.append(text)
        return items

    async def _build_artifact_results(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        artifact_docs: list[dict[str, object]],
        max_images_per_artifact: int | None = None,
        artifact_image_hits: list[dict[str, Any]] | None = None,
    ) -> list[ArtifactResult]:
        if not artifact_docs:
            return []

        artifact_ids = self._extract_artifact_ids_from_docs(artifact_docs)
        image_hits: list[dict[str, Any]] = list(artifact_image_hits or [])
        image_limit = (
            max(int(max_images_per_artifact), 0)
            if max_images_per_artifact is not None
            else None
        )
        if artifact_ids and image_limit != 0 and artifact_image_hits is None:
            if image_limit is None:
                per_artifact = 1
                total_expected = 0
                for doc in artifact_docs:
                    raw_count = doc.get("image_count")
                    if isinstance(raw_count, str) and raw_count.strip().isdigit():
                        count = int(raw_count.strip())
                    elif isinstance(raw_count, (int, float)):
                        count = int(raw_count)
                    else:
                        count = 0
                    count = max(count, 1)
                    per_artifact = max(per_artifact, count)
                    total_expected += count

                per_artifact = min(per_artifact, 120)
                max_total = min(max(total_expected, len(artifact_ids)), 1000)
            else:
                per_artifact = max(image_limit, 1)
                max_total = max(len(artifact_ids) * per_artifact, 1)

            try:
                image_hits = await self.opensearch_gateway.fetch_images_by_artifact_ids(
                    museum_slug=museum_slug,
                    museum_id=museum_id,
                    artifact_ids=artifact_ids,
                    per_artifact=per_artifact,
                    max_total=max_total,
                )
            except Exception as exc:
                image_hits = []

        images_by_artifact: dict[str, list[dict[str, Any]]] = {}
        for hit in image_hits:
            artifact_id = str(hit.get("artifact_id") or "").strip()
            if not artifact_id:
                continue
            images_by_artifact.setdefault(artifact_id, []).append(hit)

        results: list[ArtifactResult] = []
        for doc in artifact_docs:
            artifact_id = str(doc.get("artifact_id") or "").strip()
            if not artifact_id:
                continue

            images: list[ArtifactImageResult] = []
            seen_keys: set[str] = set()

            def _append_image(
                *,
                image_id: str | None = None,
                image_order: int | None = None,
                local_path: str | None = None,
                source_url: str | None = None,
                caption: str | None = None,
                alt_text: str | None = None,
                original_image_name: str | None = None,
            ) -> None:
                normalized_image_id = str(image_id or "").strip() or None
                normalized_local_path = str(local_path or "").strip().replace("\\", "/") or None
                normalized_source_url = str(source_url or "").strip() or None
                normalized_original_name = str(original_image_name or "").strip() or None
                if normalized_original_name is None and normalized_local_path:
                    normalized_original_name = normalized_local_path.strip("/")
                if normalized_original_name is None and normalized_source_url:
                    normalized_original_name = Path(
                        urlparse(normalized_source_url).path
                    ).name.strip() or None
                if normalized_original_name is None and normalized_image_id:
                    normalized_original_name = f"{normalized_image_id.replace(':', '_')}.jpg"

                dedupe_key = (
                    normalized_image_id
                    or normalized_local_path
                    or normalized_source_url
                    or normalized_original_name
                )
                if image_limit is not None and len(images) >= image_limit:
                    return
                if not dedupe_key:
                    return
                if dedupe_key in seen_keys:
                    return
                seen_keys.add(dedupe_key)

                images.append(
                    ArtifactImageResult(
                        original_image_name=normalized_original_name,
                        image_id=normalized_image_id,
                        image_order=image_order,
                        local_path=normalized_local_path,
                        source_url=normalized_source_url,
                        caption=str(caption or "").strip() or None,
                        alt_text=str(alt_text or "").strip() or None,
                    )
                )

            for hit in images_by_artifact.get(artifact_id, []):
                _append_image(
                    image_id=str(hit.get("image_id") or hit.get("id") or "").strip() or None,
                    image_order=(
                        hit.get("image_order")
                        if isinstance(hit.get("image_order"), int)
                        else None
                    ),
                    local_path=str(hit.get("local_path") or "").strip() or None,
                    source_url=str(hit.get("source_url") or "").strip() or None,
                    caption=str(hit.get("caption") or "").strip() or None,
                    alt_text=str(hit.get("alt_text") or "").strip() or None,
                    original_image_name=str(hit.get("original_image_name") or "").strip() or None,
                )

            image_paths = self._as_string_list(doc.get("image_paths"))
            image_urls = self._as_string_list(doc.get("image_urls"))
            image_ids = self._as_string_list(doc.get("image_ids"))
            max_len = max(len(image_paths), len(image_urls), len(image_ids))
            for index in range(max_len):
                _append_image(
                    image_id=image_ids[index] if index < len(image_ids) else None,
                    local_path=image_paths[index] if index < len(image_paths) else None,
                    source_url=image_urls[index] if index < len(image_urls) else None,
                )

            raw_image_count = doc.get("image_count")
            image_count_value: int | None = None
            if isinstance(raw_image_count, str) and raw_image_count.strip().isdigit():
                image_count_value = int(raw_image_count.strip())
            elif isinstance(raw_image_count, (int, float)):
                image_count_value = int(raw_image_count)
            if image_count_value is not None and image_count_value < 0:
                image_count_value = None

            # --- Campos relacionais (export relacional do RAIZ) ---
            def _as_str_list(value: Any) -> list[str]:
                if not isinstance(value, list):
                    return []
                out: list[str] = []
                for item in value:
                    if item is None:
                        continue
                    text = str(item).strip()
                    if text:
                        out.append(text)
                return out

            def _as_int(value: Any) -> int | None:
                if isinstance(value, bool):
                    return None
                if isinstance(value, int):
                    return value
                if isinstance(value, float):
                    return int(value)
                if isinstance(value, str) and value.strip().lstrip("-").isdigit():
                    return int(value.strip())
                return None

            creators_list = _as_str_list(doc.get("creators"))
            legacy_creator = str(doc.get("creator") or "").strip()
            if not creators_list and legacy_creator:
                creators_list = [legacy_creator]
            creator_value = legacy_creator or (creators_list[0] if creators_list else None)

            raw_in_tour = doc.get("in_tour")
            in_tour_bool = bool(raw_in_tour) if not isinstance(raw_in_tour, str) else raw_in_tour.strip().lower() in {"true", "1", "yes"}

            results.append(
                ArtifactResult(
                    artifact_id=artifact_id,
                    tipo_inventario=str(doc.get("tipo_inventario") or "").strip() or None,
                    inventory_number=self._doc_inventory(doc) or None,
                    title=str(doc.get("title") or "").strip() or None,
                    museum_id=str(doc.get("museum_id") or "").strip() or None,
                    museum=str(doc.get("museum") or doc.get("museum_name") or "").strip() or None,
                    category=str(doc.get("category") or "").strip() or None,
                    super_category=str(doc.get("super_category") or "").strip() or None,
                    creator=creator_value,
                    creators=creators_list,
                    creator_ids=_as_str_list(doc.get("creator_ids")),
                    date_or_period=self._catalogue_date_text(doc) or None,
                    start_year=_as_int(doc.get("start_year")),
                    end_year=_as_int(doc.get("end_year")),
                    support_or_material=str(
                        doc.get("support_or_material") or doc.get("support") or ""
                    ).strip()
                    or None,
                    technique=str(doc.get("technique") or "").strip() or None,
                    origin_history=str(
                        doc.get("origin_history") or doc.get("historical_origin") or ""
                    ).strip()
                    or None,
                    incorporation=str(doc.get("incorporation") or "").strip() or None,
                    production_center=str(
                        doc.get("production_center")
                        or doc.get("manufacturer_location")
                        or doc.get("location")
                        or ""
                    ).strip()
                    or None,
                    description=str(doc.get("description") or "").strip() or None,
                    search_text=self._doc_search_text(doc) or None,
                    detail_type=str(doc.get("detail_type") or "").strip() or None,
                    detail_url=str(doc.get("detail_url") or "").strip() or None,
                    in_tour=in_tour_bool,
                    sets=_as_str_list(doc.get("sets")),
                    set_ids=_as_str_list(doc.get("set_ids")),
                    set_numbers=_as_str_list(doc.get("set_numbers")),
                    exhibitions=_as_str_list(doc.get("exhibitions")),
                    exhibition_ids=_as_str_list(doc.get("exhibition_ids")),
                    exhibition_types=_as_str_list(doc.get("exhibition_types")),
                    exhibition_count=_as_int(doc.get("exhibition_count")),
                    bibliography=str(doc.get("bibliography") or "").strip() or None,
                    bibliography_count=_as_int(doc.get("bibliography_count")),
                    image_count=image_count_value,
                    images=images,
                )
            )

        await self._attach_set_object_counts(results)
        self._attach_national_treasure(results, fallback_museum_id=museum_id)
        return results

    def _national_treasure_registry(self):
        return get_national_treasure_registry()

    def _attach_national_treasure(self, results: list[ArtifactResult], *, fallback_museum_id: str | None) -> None:
        """national_treasure em cada cartão, pelo nationalTreasure dos mapas dos
        POIs (sem índice)."""
        registry = self._national_treasure_registry()
        for result in results:
            result.national_treasure = registry.is_treasure(result.museum_id or fallback_museum_id, [result.inventory_number])

    def _doc_is_national_treasure(self, doc: dict[str, object]) -> bool:
        flag = doc.get("national_treasure")
        if isinstance(flag, bool):
            return flag
        return self._national_treasure_registry().is_treasure(str(doc.get("museum_id") or ""), [self._doc_inventory(doc)])

    async def _national_treasure_docs(self, museum_id: str | None) -> list[dict[str, object]]:
        """As fichas da lista de Tesouros Nacionais do museu, com cache por
        museu e versão do ficheiro (10 min, para apanhar reindexações)."""
        registry = self._national_treasure_registry()
        museum = (museum_id or "").strip().lower()
        keys = sorted(registry.keys(museum))
        if not keys:
            return []
        cache = getattr(self, "_national_treasure_cache", None)
        if cache is None:
            cache = {}
            self._national_treasure_cache = cache
        cache_key = (museum, registry.version)
        cached = cache.get(cache_key)
        if cached is not None and time.monotonic() - cached[0] < 600:
            return list(cached[1])
        docs = await self.opensearch_gateway.fetch_artifacts_by_inventory_keys(museum_id=museum, keys=keys)
        cache[cache_key] = (time.monotonic(), list(docs))
        return list(docs)

    @staticmethod
    def _is_treasure_list_request(retrieval_request: dict[str, Any]) -> bool:
        info = retrieval_request.get("national_treasure")
        return isinstance(info, dict) and info.get("kind") == TREASURE_LIST

    def _national_treasure_note(
        self,
        info: dict[str, Any],
        language: str | None,
        visible: list[ArtifactResult] | None = None,
        found: int | None = None,
    ) -> str:
        """Factos para o prompt final dos pedidos sobre Tesouros Nacionais. Na
        pergunta («é tesouro nacional?»), diz já quais dos cartões estão na
        lista: o 9B mistura peças com o mesmo título."""
        en = normalize_language(language) == "en"
        total = int(info.get("museum_total") or 0)
        cats = ", ".join(f"{name} {count}" for name, count in (info.get("categories") or []))
        if info.get("kind") == TREASURE_QUESTION:
            rule = (
                f"Question about National Treasures: an object is a National Treasure only if its card says "
                f"\"Tesouro Nacional: sim\". This museum's official list has {total}." if en else
                f"Pergunta sobre Tesouros Nacionais: uma peça só é Tesouro Nacional se o cartão disser «Tesouro Nacional: sim». "
                f"A lista oficial do museu tem {total}."
            )
            if visible is None:
                return rule
            listed = [f"«{r.title or '—'}» ({r.inventory_number or '—'})" for r in visible if r.national_treasure]
            if listed:
                return rule + (f" Of the cards below, on the list: {', '.join(listed)}; the others are not." if en
                               else f" Dos cartões abaixo, estão na lista: {', '.join(listed)}; os outros não.")
            return rule + (" None of the cards below is on the list." if en else " Nenhum dos cartões abaixo está na lista.")
        matched = int(info.get("matched") or 0)
        if not total:
            return ("This museum has no objects on the National Treasures list." if en
                    else "Este museu não tem peças na lista de Tesouros Nacionais.")
        subject = " ".join(info.get("subject") or [])
        # o resto do pedido (época, visita) ainda pode reduzir a lista
        narrowed = found is not None and 0 <= found < matched
        if narrowed:
            matched = int(found or 0)
        # a contagem final vai à frente: o 9B lia «Correspondem a: 18» e respondia
        # «existe um tesouro», ou contava só os cartões que destacava
        listing = (f"official list: {total}" if en else f"lista oficial: {total}") + (f" — {cats}" if cats else "")
        what = (f"National Treasures of “{subject}”" if en else f"Tesouros Nacionais de «{subject}»") if subject else (
            "National Treasures" if en else "Tesouros Nacionais")
        if narrowed:
            what += " that match the request" if en else " que correspondem ao pedido"
        head = (f"This museum has {matched} {what} ({listing})." if en
                else f"Este museu tem {matched} {what} ({listing}).")
        if not matched:
            return head + (" None is shown." if en else " Não há nenhum a mostrar.")
        shown = len(visible) if visible is not None else 0
        if 0 < shown < matched:
            return head + (f" The {shown} cards below are some of them; there are {matched} in total." if en
                           else f" Os {shown} cartões abaixo são alguns deles; ao todo são {matched}.")
        return head + (" Every card below is a National Treasure." if en else " Todos os cartões abaixo são Tesouro Nacional.")

    async def _apply_national_treasure_intent(
        self,
        *,
        message: str,
        museum_id: str | None,
        filters: dict[str, object],
        subject_tokens: tuple[str, ...] | None = None,
    ) -> tuple[dict[str, object], dict[str, Any] | None]:
        """Pedido sobre Tesouros Nacionais: na lista
        («tesouros nacionais de pintura»), restringe a pesquisa às fichas da
        lista que correspondem ao assunto; na pergunta («é tesouro
        nacional?»), não filtra — o cartão de cada peça diz se é. Devolve os
        filtros e a informação para o prompt e o registo."""
        intent = parse_treasure_intent(message)
        if intent is None:
            return filters, None
        if subject_tokens is not None:
            # a analítica já separou o assunto das palavras da pergunta («mais antigo»)
            intent = TreasureIntent(TREASURE_LIST, tuple(subject_tokens))
        try:
            docs = await self._national_treasure_docs(museum_id)
        except Exception as exc:
            log_event(logger, logging.WARNING, "chat.national_treasures.error", museum_id=museum_id, error=exc)
            docs = []
        categories = Counter(str(d.get("category") or "").strip() for d in docs if str(d.get("category") or "").strip())
        info: dict[str, Any] = {
            "kind": intent.kind,
            "museum_total": len(docs),
            "categories": categories.most_common(),
            "subject": list(intent.subject_tokens),
        }
        if intent.kind == TREASURE_QUESTION:
            return filters, info
        matching = [d for d in docs if subject_matches(intent.subject_tokens, d)]
        info["matched"] = len(matching)
        updated = dict(filters)
        updated["artifact_id"] = [str(d.get("artifact_id")) for d in matching if d.get("artifact_id")] or [TREASURE_NO_MATCH_ID]
        return updated, info

    async def _attach_set_object_counts(self, results: list[ArtifactResult]) -> None:
        """Preenche set_object_counts (total de peças de cada conjunto, pela
        ordem de set_ids) numa só ida ao índice para todos os cartões. Todas as
        respostas com cartões passam por _build_artifact_results: pesquisa,
        «ver mais», cartões agrupados, visita, analítica e describe. Se o
        índice falhar, os conjuntos ficam com 0 e a resposta segue."""
        set_ids = [sid for result in results for sid in result.set_ids]
        if not set_ids:
            return
        try:
            counts = await self.opensearch_gateway.fetch_set_object_counts(set_ids=set_ids)
        except Exception as exc:  # nunca bloqueia os cartões
            log_event(logger, logging.WARNING, "chat.set_object_counts.error", set_ids=len(set_ids), error=exc)
            counts = {}
        for result in results:
            result.set_object_counts = [int(counts.get(sid, 0)) for sid in result.set_ids]

    async def get_artifact_full(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        artifact_id: str,
    ) -> ArtifactResult | None:
        """Devolve um ArtifactResult completo (com imagens) por id, ou None."""
        artifact_id = (artifact_id or "").strip()
        if not artifact_id:
            return None
        docs = await self.opensearch_gateway.fetch_artifacts_by_ids(
            museum_slug=museum_slug,
            museum_id=museum_id,
            artifact_ids=[artifact_id],
            top_k=1,
        )
        if not docs:
            return None
        results = await self._build_artifact_results(
            museum_slug=museum_slug,
            museum_id=museum_id,
            artifact_docs=docs,
        )
        return results[0] if results else None

    async def get_artifact_full_by_inventory(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        inventory_number: str,
    ) -> ArtifactResult | None:
        """Devolve um ArtifactResult completo por numero de inventario, ou None."""
        inventory_number = (inventory_number or "").strip()
        if not inventory_number:
            return None
        # A visita anuncia o número que lá está escrito, que pode não ser o do
        # catálogo («MNAz 6991 Az» na visita, «MNAz 6991/2 Az» no catálogo). Os
        # ficheiros da visita não se podem corrigir (o player passa a mostrar a
        # marca de água do 3DVista), por isso a correspondência está no mapa
        # dos POIs (`inventoryIdsOriginal` -> `inventoryIds`) e aplica-se aqui.
        try:
            corrected = self.tour_navigation_service.corrected_inventories(
                museum_slug=museum_slug, museum_id=museum_id, inventory=inventory_number
            )
        except Exception:  # pragma: no cover - tradução auxiliar; nunca bloqueia
            corrected = []
        if corrected:
            inventory_number = corrected[0]
        docs = await self.opensearch_gateway.fetch_artifacts_by_inventory_numbers(
            museum_slug=museum_slug,
            museum_id=museum_id,
            inventory_numbers=[inventory_number],
            top_k=1,
        )
        if not docs:
            docs = await self.opensearch_gateway.search_artifacts_by_inventory_candidates(
                museum_slug=museum_slug,
                museum_id=museum_id,
                inventory_numbers=[inventory_number],
                top_k=1,
            )
        if not docs:
            return None
        results = await self._build_artifact_results(
            museum_slug=museum_slug,
            museum_id=museum_id,
            artifact_docs=docs,
        )
        return results[0] if results else None

    def _build_related_artifact_images(self, art: dict[str, Any]) -> list[ArtifactImageResult]:
        related_images: list[ArtifactImageResult] = []
        image_paths = self._as_string_list(art.get("image_paths"))
        image_urls = self._as_string_list(art.get("image_urls"))
        image_ids = self._as_string_list(art.get("image_ids") or art.get("image_file_ids"))
        max_len = min(max(len(image_paths), len(image_urls), len(image_ids)), 1)
        for index in range(max_len):
            image_id = image_ids[index] if index < len(image_ids) else None
            local_path = image_paths[index] if index < len(image_paths) else None
            source_url = image_urls[index] if index < len(image_urls) else None
            original_name = local_path
            if not original_name and image_id:
                original_name = f"{image_id.replace(':', '_')}.jpg"
            if original_name or image_id or local_path or source_url:
                related_images.append(
                    ArtifactImageResult(
                        original_image_name=original_name,
                        image_id=image_id,
                        local_path=local_path,
                        source_url=source_url,
                    )
                )
        return related_images

    async def _build_related_images_lookup(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        related_docs: list[dict[str, Any]],
    ) -> dict[str, list[ArtifactImageResult]]:
        if not related_docs:
            return {}

        artifact_ids = self._extract_artifact_ids_from_docs(related_docs)
        image_hits: list[dict[str, Any]] = []
        if artifact_ids:
            try:
                image_hits = await self.opensearch_gateway.fetch_images_by_artifact_ids(
                    museum_slug=museum_slug,
                    museum_id=museum_id,
                    artifact_ids=artifact_ids,
                    per_artifact=1,
                    max_total=max(len(artifact_ids), 1),
                )
            except Exception as exc:
                image_hits = []

        artifact_results = await self._build_artifact_results(
            museum_slug=museum_slug,
            museum_id=museum_id,
            artifact_docs=related_docs,
            max_images_per_artifact=1,
            artifact_image_hits=image_hits,
        )
        return {
            result.artifact_id: result.images
            for result in artifact_results
            if result.artifact_id
        }

    def _build_navigation_lookup_for_related(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        related_docs: list[dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        inventories: list[str] = []
        for art in related_docs:
            inv = str(art.get("inventory_number") or "").strip()
            if inv:
                inventories.append(inv)

        navigation_lookup: dict[str, dict[str, Any]] = {}
        if not inventories:
            return navigation_lookup

        try:
            navigation_targets_raw = self._resolve_target_dicts(
                museum_slug=museum_slug, museum_id=museum_id, inventories=inventories,
            )
        except Exception:
            return navigation_lookup

        # Pela chave normalizada: o mapa dos POIs escreve «28 tap» e a ficha
        # «28 Tap», e a peça ficava sem o alvo do seu próprio hotspot.
        for tgt in navigation_targets_raw:
            inv_id = normalize_object_inventory(tgt.get("inventory_id"))
            if inv_id and inv_id not in navigation_lookup:
                navigation_lookup[inv_id] = tgt
        return navigation_lookup

    def _build_related_item(
        self,
        art: dict[str, Any],
        *,
        navigation_lookup: dict[str, dict[str, Any]],
        images_by_artifact: dict[str, list[ArtifactImageResult]] | None = None,
    ) -> RelatedArtifactItem:
        artifact_id = str(art.get("artifact_id") or "")
        inv = str(art.get("inventory_number") or "").strip() or None
        nav = navigation_lookup.get(normalize_object_inventory(inv)) if inv else None
        nav_target = self._navigation_target_from_dict(nav) if nav else None
        # Uma peça com alvo está na visita, diga o índice o que disser (o campo
        # está desatualizado). Nunca passa de sim a não.
        in_tour = bool(art.get("in_tour")) or nav_target is not None
        related_images = (
            (images_by_artifact or {}).get(artifact_id)
            or self._build_related_artifact_images(art)
        )
        return RelatedArtifactItem(
            artifact_id=artifact_id,
            inventory_number=inv,
            title=str(art.get("title") or "").strip() or None,
            museum_id=str(art.get("museum_id") or "").strip() or None,
            museum=str(art.get("museum") or "").strip() or None,
            category=str(art.get("category") or "").strip() or None,
            creators=list(art.get("creators") or []),
            date_or_period=self._catalogue_date_text(art) or None,
            detail_type=str(art.get("detail_type") or "").strip() or None,
            detail_url=str(art.get("detail_url") or "").strip() or None,
            in_tour=in_tour,
            image_count=art.get("image_count") if isinstance(art.get("image_count"), int) else None,
            images=related_images,
            navigation_target=nav_target,
        )

    async def get_related_artifacts_page(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        artifact_id: str,
        tipo: str,
        entity_id: str,
        offset: int,
        limit: int,
    ) -> RelatedArtifactsPageResponse:
        cleaned_tipo = (tipo or "").strip()
        if cleaned_tipo not in {"conjunto", "exposicao"}:
            raise ValueError("tipo invalido.")
        cleaned_entity_id = (entity_id or "").strip()
        cleaned_artifact_id = (artifact_id or "").strip()
        resolved_offset = max(int(offset), 0)
        resolved_limit = max(1, min(int(limit), 50))

        related, total = await self.opensearch_gateway.fetch_artifacts_by_entity(
            tipo=cleaned_tipo,
            entity_id=cleaned_entity_id,
            museum_slug=museum_slug,
            museum_id=museum_id,
            top_k=resolved_limit,
            from_offset=resolved_offset,
            exclude_artifact_id=cleaned_artifact_id or None,
        )
        navigation_lookup = await asyncio.to_thread(
            self._build_navigation_lookup_for_related,
            museum_slug=museum_slug,
            museum_id=museum_id,
            related_docs=related,
        )
        images_by_artifact = await self._build_related_images_lookup(
            museum_slug=museum_slug,
            museum_id=museum_id,
            related_docs=related,
        )
        artifacts = [
            self._build_related_item(
                art,
                navigation_lookup=navigation_lookup,
                images_by_artifact=images_by_artifact,
            )
            for art in related
        ]
        return RelatedArtifactsPageResponse(
            artifact_id=cleaned_artifact_id,
            tipo=cleaned_tipo,  # type: ignore[arg-type]
            entity_id=cleaned_entity_id,
            artifacts=artifacts,
            artifacts_offset=resolved_offset,
            artifacts_limit=resolved_limit,
            artifacts_total=max(int(total), 0),
            artifacts_has_more=resolved_offset + len(artifacts) < max(int(total), 0),
        )

    # ------------------------------------------------------------------ #
    # Modal de detalhe: autores + conjuntos + exposicoes do artefacto.
    # ------------------------------------------------------------------ #
    async def get_artifact_detail_context(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        artifact_id: str,
    ) -> ArtifactDetailContextResponse:
        """Devolve, para um artefacto, info expandida de autores/conjuntos/exposicoes
        + listas de outros artefactos ligados a cada conjunto/exposicao."""
        artifact_id = (artifact_id or "").strip()
        if not artifact_id:
            return ArtifactDetailContextResponse(artifact_id="")

        # 1) Obter o artifact_doc para saber os ids das entidades a buscar.
        artifact_docs = await self.opensearch_gateway.fetch_artifacts_by_ids(
            museum_slug=museum_slug,
            museum_id=museum_id,
            artifact_ids=[artifact_id],
            top_k=1,
        )
        if not artifact_docs:
            return ArtifactDetailContextResponse(artifact_id=artifact_id)
        doc = artifact_docs[0]

        def _as_list(value: Any) -> list[str]:
            if isinstance(value, str):
                return [
                    item.strip()
                    for item in re.split(r"[;,\n|]+", value)
                    if item.strip()
                ]
            if not isinstance(value, list):
                return []
            return [str(v).strip() for v in value if str(v or "").strip()]

        def _entity_lookup_ids(tipo: str, values: list[str]) -> list[str]:
            prefix = f"{tipo}:"
            candidates: list[str] = []
            seen: set[str] = set()
            for value in values:
                cleaned = str(value or "").strip()
                if not cleaned:
                    continue
                variants = (
                    [cleaned, cleaned[len(prefix) :]]
                    if cleaned.startswith(prefix)
                    else [f"{prefix}{cleaned}", cleaned]
                )
                for variant in variants:
                    normalized = variant.strip()
                    if not normalized or normalized in seen:
                        continue
                    seen.add(normalized)
                    candidates.append(normalized)
            return candidates

        creator_ids = _as_list(doc.get("creator_ids"))
        set_ids = _as_list(doc.get("set_ids"))
        exhibition_ids = _as_list(doc.get("exhibition_ids"))

        # Conjuntos/exposicoes usam entity_id prefixado no indice relacional. Autores
        # sao mais simples: creator_ids ja contem o _id do indice cultural_heritage_authors.
        prefixed_sets = _entity_lookup_ids("conjunto", set_ids)
        prefixed_exhibitions = _entity_lookup_ids("exposicao", exhibition_ids)

        top_k_related = int(getattr(self.settings, "CHAT_RELATED_ARTIFACTS_PAGE_SIZE", 10) or 10)

        # 2) Buscar metainfo de cada entidade em paralelo.
        authors_task = self.opensearch_gateway.fetch_authors_by_ids(
            author_ids=creator_ids,
        ) if creator_ids else asyncio.sleep(0, result=[])
        sets_task = self.opensearch_gateway.fetch_entities_by_ids(
            tipo="conjunto", entity_ids=prefixed_sets,
        ) if prefixed_sets else asyncio.sleep(0, result=[])
        exhibitions_task = self.opensearch_gateway.fetch_entities_by_ids(
            tipo="exposicao", entity_ids=prefixed_exhibitions,
        ) if prefixed_exhibitions else asyncio.sleep(0, result=[])

        authors_docs, sets_docs, exhibitions_docs = await asyncio.gather(
            authors_task, sets_task, exhibitions_task,
            return_exceptions=False,
        )

        # 3) Para cada conjunto/exposicao, buscar artefactos relacionados em paralelo.
        set_related_tasks = [
            self.opensearch_gateway.fetch_artifacts_by_entity(
                tipo="conjunto",
                entity_id=str(s.get("entity_id") or ""),
                museum_slug=museum_slug,
                museum_id=museum_id,
                top_k=top_k_related,
                exclude_artifact_id=artifact_id,
            )
            for s in sets_docs
        ]
        exhibition_related_tasks = [
            self.opensearch_gateway.fetch_artifacts_by_entity(
                tipo="exposicao",
                entity_id=str(e.get("entity_id") or ""),
                museum_slug=museum_slug,
                museum_id=museum_id,
                top_k=top_k_related,
                exclude_artifact_id=artifact_id,
            )
            for e in exhibitions_docs
        ]
        all_related = await asyncio.gather(
            *(set_related_tasks + exhibition_related_tasks), return_exceptions=False
        )
        set_related = all_related[: len(set_related_tasks)]
        exhibition_related = all_related[len(set_related_tasks) :]

        # 4) Resolver imagens e navigation_targets dos artefactos relacionados (em massa).
        all_related_docs: list[dict[str, Any]] = []
        all_inventories: list[str] = []
        for related, _total in list(set_related) + list(exhibition_related):
            all_related_docs.extend(related)
            for art in related:
                inv = str(art.get("inventory_number") or "").strip()
                if inv:
                    all_inventories.append(inv)
        images_by_artifact = await self._build_related_images_lookup(
            museum_slug=museum_slug,
            museum_id=museum_id,
            related_docs=all_related_docs,
        )
        # O mesmo critério dos cartões do chat e de /artifacts/related (hotspots e
        # peças localizadas offline num panorama): com «só hotspots» a primeira
        # página das relacionadas vinha sem «Ver na tour» e as seguintes com ele.
        navigation_lookup: dict[str, dict[str, Any]] = {}
        if all_inventories:
            navigation_lookup = await asyncio.to_thread(
                self._build_navigation_lookup_for_related,
                museum_slug=museum_slug,
                museum_id=museum_id,
                related_docs=all_related_docs,
            )

        # 5) Construir resposta.
        authors_response: list[AuthorEntity] = []
        for a in authors_docs:
            biography = str(a.get("biografia") or a.get("biography") or "").strip() or None
            authors_response.append(
                AuthorEntity(
                    entity_id=str(a.get("entity_id") or ""),
                    name=str(a.get("name") or "").strip() or None,
                    atividade=str(a.get("atividade") or "").strip() or None,
                    data_nascimento=str(a.get("data_nascimento") or "").strip() or None,
                    data_obito=str(a.get("data_obito") or "").strip() or None,
                    local_nascimento=str(a.get("local_nascimento") or "").strip() or None,
                    local_obito=str(a.get("local_obito") or "").strip() or None,
                    biografia=biography,
                    biography=biography,
                    url=str(a.get("url") or "").strip() or None,
                    n_objetos=a.get("n_objetos") if isinstance(a.get("n_objetos"), int) else None,
                )
            )

        sets_response: list[SetEntityWithArtifacts] = []
        for s, (related, total) in zip(sets_docs, set_related):
            sets_response.append(
                SetEntityWithArtifacts(
                    entity_id=str(s.get("entity_id") or ""),
                    name=str(s.get("name") or "").strip() or None,
                    num_conjunto=str(s.get("num_conjunto") or "").strip() or None,
                    historial=str(s.get("historial") or "").strip() or None,
                    descricao=str(s.get("descricao") or "").strip() or None,
                    url=str(s.get("url") or "").strip() or None,
                    n_objetos=total,
                    artifacts=[
                        self._build_related_item(
                            a,
                            navigation_lookup=navigation_lookup,
                            images_by_artifact=images_by_artifact,
                        )
                        for a in related
                    ],
                    artifacts_returned=len(related),
                )
            )

        exhibitions_response: list[ExhibitionEntityWithArtifacts] = []
        for e, (related, total) in zip(exhibitions_docs, exhibition_related):
            exhibitions_response.append(
                ExhibitionEntityWithArtifacts(
                    entity_id=str(e.get("entity_id") or ""),
                    name=str(e.get("name") or "").strip() or None,
                    tipo_exposicao=str(e.get("tipo_exposicao") or "").strip() or None,
                    local=str(e.get("local") or "").strip() or None,
                    ano_inicial=e.get("ano_inicial") if isinstance(e.get("ano_inicial"), int) else None,
                    ano_final=e.get("ano_final") if isinstance(e.get("ano_final"), int) else None,
                    texto=str(e.get("texto") or "").strip() or None,
                    ficha_tecnica=str(e.get("ficha_tecnica") or "").strip() or None,
                    url=str(e.get("url") or "").strip() or None,
                    n_objetos=total,
                    artifacts=[
                        self._build_related_item(
                            a,
                            navigation_lookup=navigation_lookup,
                            images_by_artifact=images_by_artifact,
                        )
                        for a in related
                    ],
                    artifacts_returned=len(related),
                )
            )

        return ArtifactDetailContextResponse(
            artifact_id=artifact_id,
            authors=authors_response,
            sets=sets_response,
            exhibitions=exhibitions_response,
        )

    def _build_image_matches(
        self,
        *,
        image_hits: list[dict[str, object]],
        artifact_docs: list[dict[str, object]],
    ) -> list[ImageMatchResult]:
        doc_by_inventory: dict[str, dict[str, object]] = {}
        ordered_inventories: list[str] = []
        doc_by_id: dict[str, dict[str, object]] = {}
        ordered_artifact_ids: list[str] = []
        for doc in artifact_docs:
            inventory = self._doc_inventory(doc)
            if inventory:
                inventory_key = inventory.casefold()
                doc_by_inventory[inventory_key] = doc
                if inventory_key not in ordered_inventories:
                    ordered_inventories.append(inventory_key)

            artifact_id = str(doc.get("artifact_id") or "").strip()
            if artifact_id:
                doc_by_id[artifact_id] = doc
                if artifact_id not in ordered_artifact_ids:
                    ordered_artifact_ids.append(artifact_id)

        best_hit_by_inventory: dict[str, dict[str, object]] = {}
        best_hit_by_artifact: dict[str, dict[str, object]] = {}

        def register_best(
            bucket: dict[str, dict[str, object]],
            key: str,
            hit: dict[str, object],
            score_value: float,
            original_image_name: str,
        ) -> None:
            current_best = bucket.get(key)
            if current_best is None:
                bucket[key] = {
                    "hit": hit,
                    "score_value": score_value,
                    "original_image_name": original_image_name,
                }
                return

            current_score = current_best.get("score_value")
            current_score_value = (
                float(current_score)
                if isinstance(current_score, (int, float))
                else float("-inf")
            )
            if score_value > current_score_value:
                bucket[key] = {
                    "hit": hit,
                    "score_value": score_value,
                    "original_image_name": original_image_name,
                }

        for hit in image_hits:
            original_image_name = self._image_match_name(hit)
            if not original_image_name:
                continue
            inventory = self._image_hit_inventory(hit)
            artifact_id = str(hit.get("artifact_id") or "").strip()
            score_raw = hit.get("score")
            score_value = float(score_raw) if isinstance(score_raw, (int, float)) else float("-inf")
            if inventory:
                register_best(
                    best_hit_by_inventory,
                    inventory.casefold(),
                    hit,
                    score_value,
                    original_image_name,
                )
            if artifact_id:
                register_best(
                    best_hit_by_artifact,
                    artifact_id,
                    hit,
                    score_value,
                    original_image_name,
                )

        def build_match(
            *,
            best_entry: dict[str, object],
            doc: dict[str, object],
        ) -> ImageMatchResult | None:
            hit_obj = best_entry.get("hit")
            if not isinstance(hit_obj, dict):
                return None
            hit: dict[str, object] = hit_obj
            original_image_name = str(best_entry.get("original_image_name") or "").strip()
            if not original_image_name:
                original_image_name = self._image_match_name(hit)
            if not original_image_name:
                return None

            score_raw = hit.get("score")
            score: float | None = None
            if isinstance(score_raw, (int, float)):
                score = float(score_raw)

            return ImageMatchResult(
                original_image_name=original_image_name,
                artifact_id=str(doc.get("artifact_id") or hit.get("artifact_id") or "").strip()
                or None,
                score=score,
                title=str(doc.get("title") or hit.get("artifact_title") or "").strip() or None,
                inventory=self._doc_inventory(doc) or self._image_hit_inventory(hit) or None,
                image_id=str(hit.get("image_id") or hit.get("id") or "").strip() or None,
                local_path=str(hit.get("local_path") or "").strip() or None,
                source_url=str(hit.get("source_url") or "").strip() or None,
            )

        matches: list[ImageMatchResult] = []
        for inventory_key in ordered_inventories:
            best_entry = best_hit_by_inventory.get(inventory_key)
            if not isinstance(best_entry, dict):
                continue
            doc = doc_by_inventory.get(inventory_key, {})
            match = build_match(best_entry=best_entry, doc=doc)
            if match is not None:
                matches.append(match)

        if matches:
            return matches

        for artifact_id in ordered_artifact_ids:
            best_entry = best_hit_by_artifact.get(artifact_id)
            if not isinstance(best_entry, dict):
                continue
            doc = doc_by_id.get(artifact_id, {})
            match = build_match(best_entry=best_entry, doc=doc)
            if match is not None:
                matches.append(match)
        return matches

    def _enrich_image_matches(
        self,
        *,
        context: str,
        conversation_id: str,
        museum_slug: str,
        image_matches: list[ImageMatchResult],
        artifact_results: list[ArtifactResult],
        navigation_targets: list[TourNavigationTarget],
    ) -> list[ImageMatchResult]:
        if not image_matches:
            return []

        artifact_by_id = {
            artifact.artifact_id: artifact
            for artifact in artifact_results
            if artifact.artifact_id
        }
        artifact_by_inventory = {
            str(artifact.inventory_number or "").strip().casefold(): artifact
            for artifact in artifact_results
            if str(artifact.inventory_number or "").strip()
        }
        navigation_by_inventory = {
            str(target.inventory_id or "").strip().casefold(): target
            for target in navigation_targets
            if str(target.inventory_id or "").strip()
        }

        enriched: list[ImageMatchResult] = []
        for match in image_matches:
            artifact_id = str(match.artifact_id or "").strip()
            inventory = str(match.inventory or "").strip()
            inventory_key = inventory.casefold()
            artifact = artifact_by_inventory.get(inventory_key) if inventory_key else None
            if artifact is None and artifact_id:
                artifact = artifact_by_id.get(artifact_id)

            target: TourNavigationTarget | None = None
            if inventory_key:
                target = navigation_by_inventory.get(inventory_key)
            if target is None and artifact is not None:
                artifact_inventory = str(artifact.inventory_number or "").strip()
                if artifact_inventory:
                    target = navigation_by_inventory.get(artifact_inventory.casefold())

            enriched.append(
                match.model_copy(
                    update={
                        "artifact": artifact.model_dump(exclude_none=True) if artifact else None,
                        "navigation_target": target.model_dump(exclude_none=True) if target else None,
                    }
                )
            )

        return enriched

    def _get_panorama_object_store(self) -> PanoramaObjectStore:
        store = getattr(self, "_panorama_object_store", None)
        if store is None:
            store = get_panorama_object_store()
            if store.directory != self.settings.poi_tours_dir_resolved:
                store = PanoramaObjectStore(self.settings.poi_tours_dir_resolved)
            self._panorama_object_store = store
        return store

    # Sem limite de alvos: para escolher o melhor hotspot de cada peça é preciso vê-los todos.
    _ALL_HOTSPOT_TARGETS = 100_000

    def _nearby_panoramas(self, museum_slug: str) -> Callable[[str], set[str]] | None:
        """panorama → panoramas a poucas ligações, pelo grafo da visita
        (poi_tours/tour-graph-<museu>.json); None se o museu não tem grafo."""
        try:
            store = getattr(self, "_route_graph_store", None) or getattr(self, "_tour_graph_store", None)
            if store is None:
                store = get_tour_graph_store()
                if store.directory != self.settings.poi_tours_dir_resolved:
                    store = TourGraphStore(self.settings.poi_tours_dir_resolved)
                self._tour_graph_store = store
            graph = store.get(museum_slug)
        except Exception:  # sem grafo fica a identificação mais segura
            return None
        if graph is None:
            return None
        hops = int(getattr(self.settings, "TOUR_TARGETS_CLOSEST_VIEW_HOPS", 2) or 0)
        return lambda panorama_key: graph.nearby(panorama_key, hops)

    def _hotspot_target_dicts(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        inventories: list[str],
        store: PanoramaObjectStore | None,
    ) -> list[dict[str, Any]]:
        """Alvos dos hotspots destes n.ºs de inventário. Com `store`, um por
        peça pedida: de uma peça assinalada em vários panoramas fica o hotspot
        do panorama em que ela aparece maior (o 1.º do ficheiro se a indexação
        não a recortou em nenhum). Sem `store`, os de sempre."""
        nav = self.tour_navigation_service
        if store is None:
            return list(
                nav.resolve_targets(
                    museum_slug=museum_slug, museum_id=museum_id, inventories=inventories, limit=max(len(inventories), 1),
                )
            )
        resolved: list[dict[str, Any]] = []
        asked: set[str] = set()
        taken: set[tuple[str, str]] = set()  # um hotspot com duas peças serve a primeira, como sempre
        for inventory in inventories:
            key = normalize_object_inventory(inventory)
            if not key or key in asked:
                continue
            asked.add(key)
            options = [
                target
                for target in nav.resolve_targets(
                    museum_slug=museum_slug, museum_id=museum_id, inventories=[inventory], limit=self._ALL_HOTSPOT_TARGETS,
                )
                if (target["overlay_id"], target["panorama_key"]) not in taken
            ]
            if not options:
                continue

            def size(target: dict[str, Any], inventory: str = inventory) -> float:
                try:
                    return store.view_size(museum_slug, inventory, target.get("panorama_key"))
                except Exception:
                    return 0.0

            # max() fica com o primeiro dos maiores: em empate, a ordem do ficheiro
            best = max(options, key=size) if len(options) > 1 else options[0]
            taken.add((best["overlay_id"], best["panorama_key"]))
            # o n.º como o mapa dos POIs o escreve, a não ser que lá esteja
            # misturado com outro texto («MNAA, Inv, 73 Tap»): aí vale o pedido
            if normalize_object_inventory(best.get("inventory_id")) != key:
                best = {**best, "inventory_id": inventory}
            resolved.append(best)
        return resolved

    def _resolve_target_dicts(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        inventories: list[str],
        objects: bool = True,
    ) -> list[dict[str, Any]]:
        """Alvos de «Ver na tour» para estes n.ºs de inventário: os hotspots do
        mapa dos POIs e, para as peças sem hotspot, a posição em que a
        indexação offline as localizou num panorama (só
        localizações definitivas, ver PanoramaObjectStore.locate). De uma
        peça vista em vários panoramas sai o mais próximo dela;
        `objects=False` fica só pelos hotspots."""
        inventories = [str(i or "").strip() for i in inventories if str(i or "").strip()]
        if not inventories:
            return []
        nav = self.tour_navigation_service
        store: PanoramaObjectStore | None = None
        try:
            store = self._get_panorama_object_store()
        except Exception:  # sem pasta de objetos não se perde o resto
            store = None
        resolved = self._hotspot_target_dicts(
            museum_slug=museum_slug, museum_id=museum_id, inventories=inventories, store=store,
        )
        if not objects or store is None:
            return resolved
        covered = {nav.normalize_inventory_key(str(t.get("inventory_id") or "")) for t in resolved}
        min_score = float(getattr(self.settings, "TOUR_OBJECT_TARGETS_MIN_SCORE", 0.80))
        nearby = self._nearby_panoramas(museum_slug)
        for inventory in inventories:
            key = nav.normalize_inventory_key(inventory)
            if not key or key in covered:
                continue
            covered.add(key)
            located = store.locate(museum_slug, inventory, min_score=min_score, nearby=nearby)
            if located is None:
                continue
            location = nav.panorama_room(museum_slug=museum_slug, museum_id=museum_id, panorama_key=located["panorama_key"])
            resolved.append(object_navigation_target(located, inventory_id=inventory, location=location))
        return resolved

    @staticmethod
    def _navigation_target_from_dict(item: dict[str, Any]) -> TourNavigationTarget | None:
        overlay_id = str(item.get("overlay_id") or "").strip()
        panorama_key = str(item.get("panorama_key") or "").strip()
        inventory_id = str(item.get("inventory_id") or "").strip()
        if not overlay_id or not panorama_key or not inventory_id:
            return None
        source = "object" if item.get("source") == "object" else "hotspot"
        return TourNavigationTarget(
            overlay_id=overlay_id,
            panorama_key=panorama_key,
            inventory_id=inventory_id,
            location=str(item.get("location") or "").strip() or None,
            title=str(item.get("title") or "").strip() or None,
            source=source,
            yaw=item.get("yaw") if isinstance(item.get("yaw"), (int, float)) else None,
            pitch=item.get("pitch") if isinstance(item.get("pitch"), (int, float)) else None,
            score=item.get("score") if isinstance(item.get("score"), (int, float)) else None,
        )

    def _resolve_navigation_targets(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        docs: list[dict[str, object]],
    ) -> list[TourNavigationTarget]:
        inventories: list[str] = []
        for doc in docs:
            inventory = self._doc_inventory(doc)
            if inventory:
                inventories.append(inventory)

        if not inventories:
            return []

        resolved = self._resolve_target_dicts(museum_slug=museum_slug, museum_id=museum_id, inventories=inventories)
        targets: list[TourNavigationTarget] = []
        for item in resolved:
            target = self._navigation_target_from_dict(item)
            if target is not None:
                targets.append(target)
        return targets

    # ----- O modelo escolhe os cartões ----- #

    @property
    def preprocess_llm_service(self) -> Any:
        """O LLM das chamadas JSON antes da resposta (leitura do pedido,
        listagens, autor, reescrita, tema dos percursos, escolha dos cartões,
        rascunho). É a AMÁLIA, como o do texto final; os testes põem aqui um
        modelo falso à parte."""
        return getattr(self, "_preprocess_llm_service", None) or self.llm_service

    @preprocess_llm_service.setter
    def preprocess_llm_service(self, value: Any) -> None:
        self._preprocess_llm_service = value

    def _preselect_candidate_count(self, *, page: int, page_size: int, response_type: str) -> int:
        """Quantas fichas dar a escolher (CHAT_PRESELECT_CARDS_CANDIDATES); 0 = só as da página."""
        if response_type != "text" or page > 1:
            return 0
        wanted = int(getattr(self.settings, "CHAT_PRESELECT_CARDS_CANDIDATES", 0) or 0)
        return min(wanted, 50) if wanted > page_size else 0

    @staticmethod
    def _results_of(
        artifact_results: list[ArtifactResult],
        image_matches: list[ImageMatchResult],
        navigation_targets: list[TourNavigationTarget],
    ) -> tuple[list[ImageMatchResult], list[TourNavigationTarget]]:
        """As imagens e os alvos de navegação que pertencem a estes cartões."""

        def norm(value: str | None) -> str:
            return str(value or "").strip().casefold()

        kept = {artifact.artifact_id for artifact in artifact_results}
        inventories = {norm(artifact.inventory_number) for artifact in artifact_results if norm(artifact.inventory_number)}
        images = [m for m in image_matches if str(m.artifact_id or "").strip() in kept or norm(m.inventory) in inventories]
        targets = [t for t in navigation_targets if norm(t.inventory_id) in inventories]
        return images, targets

    async def _pick_visual_candidates(
        self,
        *,
        user_message: str,
        candidates: list[ArtifactResult],
        visual_facts: dict[str, str],
    ) -> list[ArtifactResult]:
        """Das peças que só o ramo das legendas encontrou, as que têm o aspeto pedido.

        O modelo de pré-processamento responde «sim» ou «não» a cada uma, com
        uma linha por peça (título e aspeto). Sem resposta utilizável não
        entra nenhuma: a escolha dos cartões da pesquisa segue como sempre.
        """
        lines = [
            (artifact, str(artifact.title or "").strip() or "sem título", visual_facts[artifact.artifact_id])
            for artifact in candidates
            if visual_facts.get(artifact.artifact_id)
        ]
        if not lines:
            return []
        prompt = build_visual_pick_prompt(
            user_message=user_message, pieces=[(title, facts) for _artifact, title, facts in lines]
        )
        started_at = time.monotonic()
        try:
            response = await asyncio.wait_for(
                self.preprocess_llm_service.generate(
                    step="escolha_visual",
                    message=prompt, response_format=ResponseFormatObject(type="json_object"),
                    max_tokens=60 + 20 * len(lines),  # a AMÁLIA escreve uma peça por linha
                ),
                timeout=float(getattr(self.settings, "CHAT_PRESELECT_CARDS_TIMEOUT_SECONDS", 4.0) or 4.0),
            )
            parsed = getattr(response, "parsed_json", None)
        except Exception as exc:  # noqa: BLE001 — sem resposta não entra nenhuma
            log_event(logger, logging.WARNING, "chat.visual_pick.error", error=type(exc).__name__, candidates=len(lines))
            return []
        picked: list[ArtifactResult] = []
        if isinstance(parsed, dict):
            for label, verdict in parsed.items():
                match = re.search(r"(\d{1,3})", str(label))
                index = int(match.group(1)) if match else 0
                if 1 <= index <= len(lines) and str(verdict).strip().casefold().startswith("s"):
                    artifact = lines[index - 1][0]
                    if artifact not in picked:
                        picked.append(artifact)
        log_event(
            logger, logging.INFO, "chat.visual_pick",
            candidates=len(lines), picked=len(picked), elapsed_ms=round((time.monotonic() - started_at) * 1000, 1),
        )
        return picked

    @staticmethod
    def _cap_preselected_cards(
        artifact_results: list[ArtifactResult],
        image_matches: list[ImageMatchResult],
        navigation_targets: list[TourNavigationTarget],
        *,
        limit: int,
    ) -> tuple[list[ArtifactResult], list[ImageMatchResult], list[TourNavigationTarget]]:
        """Os primeiros `limit` cartões escolhidos, com as imagens e os alvos de navegação deles."""
        artifacts = list(artifact_results)[: max(int(limit), 1)]
        if len(artifacts) == len(artifact_results):
            return artifacts, list(image_matches), list(navigation_targets)

        def norm(value: str | None) -> str:
            return str(value or "").strip().casefold()

        kept = {artifact.artifact_id for artifact in artifacts}
        inventories = {norm(artifact.inventory_number) for artifact in artifacts if norm(artifact.inventory_number)}
        images = [m for m in image_matches if str(m.artifact_id or "").strip() in kept or norm(m.inventory) in inventories]
        targets = [t for t in navigation_targets if norm(t.inventory_id) in inventories]
        return artifacts, images, targets

    async def _preselect_cards(
        self,
        *,
        user_message: str,
        language: str | None,
        artifact_results: list[ArtifactResult],
        image_matches: list[ImageMatchResult],
        navigation_targets: list[TourNavigationTarget],
        visual_facts: dict[str, str] | None = None,
    ) -> tuple[list[ArtifactResult], list[ImageMatchResult], list[TourNavigationTarget], dict[str, Any]]:
        """Pede ao modelo de pré-processamento os cartões que correspondem ao
        pedido e reduz os resultados a esses, pela ordem
        da pesquisa.

        O relatório traz `rule`: «preselect» quando a escolha valeu (mesmo que
        sejam todos os cartões) e «preselect_failed» quando não há resposta
        utilizável (erro, tempo esgotado ou JSON sem rótulos válidos); nesse
        caso nada muda e é a AMÁLIA a escolher os cartões ao escrever.

        A lista vazia («cartoes»: []) não é falha: é o modelo a dizer que
        nenhum cartão corresponde, e o relatório traz «preselect_none» com zero
        cartões. Rótulos que não existem («doc_99») são falha.
        """
        report: dict[str, Any] = {"rule": "preselect_failed", "shown_before": len(artifact_results)}
        # Os cartões dados a este modelo ficam como o índice os dá, sem a correção
        # do in_tour pelos alvos de navegação: a redação desta escolha é sensível e o
        # efeito de lhe mudar a linha «Na visita virtual» não foi medido.
        cards_context = self._format_docs_compact(
            docs=self._artifact_results_as_prompt_docs(artifact_results, visual_facts=visual_facts)
        )
        prompt = build_card_preselection_prompt(cards_context=cards_context, user_message=user_message, language=language)
        started_at = time.monotonic()
        try:
            response = await asyncio.wait_for(
                self.preprocess_llm_service.generate(
                    step="pre_selecao_dos_cartoes",
                    message=prompt, response_format=ResponseFormatObject(type="json_object"),
                    # a lista de rótulos gasta ~6 tokens por cartão (a AMÁLIA escreve-a com mudanças de
                    # linha) e antes dela vem o que o visitante pede: uma escolha cortada contava como falha
                    max_tokens=max(320, 160 + 16 * len(artifact_results)),
                ),
                timeout=float(getattr(self.settings, "CHAT_PRESELECT_CARDS_TIMEOUT_SECONDS", 4.0) or 4.0),
            )
        except Exception as exc:  # noqa: BLE001 — sem escolha fica o fluxo antigo
            report["error"] = type(exc).__name__
            report["elapsed_ms"] = round((time.monotonic() - started_at) * 1000, 1)
            return artifact_results, image_matches, navigation_targets, report
        report["elapsed_ms"] = round((time.monotonic() - started_at) * 1000, 1)
        report["endpoint"] = getattr(response, "endpoint", None)
        parsed = getattr(response, "parsed_json", None)
        labels = self._preselection_labels(parsed)
        if labels is None:
            report["error"] = "sem lista de cartões"
            return artifact_results, image_matches, navigation_targets, report
        indices: list[int] = []
        for label in labels:
            match = re.search(r"(\d{1,3})", str(label))
            index = int(match.group(1)) if match else 0
            if 1 <= index <= len(artifact_results) and index not in indices:
                indices.append(index)
        # A AMÁLIA diz primeiro se o pedido é por uma peça concreta ou por várias. Num pedido por várias
        # peças a lista dela deixava de fora cartões certos (246 dos que o Qwen escolhia em 60 pedidos
        # reais): ficam todos os da pesquisa. É no pedido por uma peça concreta que a escolha conta.
        asks_for = fold(str(parsed.get("pede") or ""))
        report["asks_for"] = "several" if asks_for.startswith(("varias", "several")) else ("one" if asks_for else None)
        if report["asks_for"] == "several" and indices:
            # «Tentações de Santo Antão» lido como várias peças ficava com os oito cartões da pesquisa: quando
            # o pedido é o título de cartões, são esses
            titled = self._cards_titled_as_the_request(user_message, artifact_results)
            report["titled_as_request"] = len(titled)
            indices = titled or list(range(1, len(artifact_results) + 1))
        report["model_cards"] = indices
        if not indices:
            if not labels:
                # lista vazia válida: nenhum cartão corresponde ao pedido
                report.update(rule="preselect_none", shown_after=0)
                return [], [], [], report
            # «nenhum corresponde»: a decisão de como o dizer fica com a resposta final
            return artifact_results, image_matches, navigation_targets, report
        chosen = {artifact_results[index - 1].artifact_id for index in indices}
        artifacts = [artifact for artifact in artifact_results if artifact.artifact_id in chosen]

        def norm(value: str | None) -> str:
            return str(value or "").strip().casefold()

        inventories = {norm(artifact.inventory_number) for artifact in artifacts if norm(artifact.inventory_number)}
        images = [
            match for match in image_matches
            if str(match.artifact_id or "").strip() in chosen or norm(match.inventory) in inventories
        ]
        targets = [target for target in navigation_targets if norm(target.inventory_id) in inventories]
        report.update(rule="preselect", shown_after=len(artifacts))
        return artifacts, images, targets, report

    @staticmethod
    def _split_card_selection(text: str) -> tuple[str, list[int] | None]:
        """Retira o bloco «[[cartões: …]]» da resposta.

        Devolve o texto sem o bloco e os rótulos dos cartões (1-based, pela
        ordem do modelo, sem repetidos); `None` quando não há bloco e `[]`
        quando o modelo diz «nenhum». Um bloco cortado pelo limite de tokens
        («[[cartões: doc_1, doc_» no fim) também conta.
        """
        raw = text or ""
        bodies = [match.group(1) for match in _CARD_SELECTION_BLOCK.finditer(raw)]
        cleaned = _CARD_SELECTION_BLOCK.sub("", raw)
        tail = _CARD_SELECTION_OPEN_TAIL.search(cleaned)
        if tail is not None:
            bodies.append(tail.group(1))
            cleaned = cleaned[: tail.start()]
        if not bodies:
            return raw, None
        indices: list[int] = []
        body = " ".join(bodies)
        # Só os rótulos «doc_N»; números soltos apenas se não houver rótulos
        # (um inventário citado no bloco, «MNAz 12 Az», não é um cartão).
        labelled = re.findall(r"doc[_\s-]*(\d{1,3})", body, flags=re.IGNORECASE)
        for number in labelled or re.findall(r"(?<![\w/.-])(\d{1,3})(?![\w/.-])", body):
            index = int(number)
            if index > 0 and index not in indices:
                indices.append(index)
        cleaned = re.sub(r"[ \t]+\n", "\n", cleaned).rstrip()
        return cleaned, indices

    @staticmethod
    def _card_selection_stream_factory(
        factory: Callable[[], Callable[[str], Awaitable[None]]],
    ) -> Callable[[], Callable[[str], Awaitable[None]]]:
        """Envolve o emissor de tokens para o bloco «[[cartões: …]]» não chegar
        ao visitante a meio da resposta: a partir de «[[» tudo fica retido (o
        `result` final traz o texto já limpo). Se o que ficou retido crescer
        sem ser o bloco, é libertado."""

        def wrapped() -> Callable[[str], Awaitable[None]]:
            emit = factory()
            held = ""

            async def filtered(delta: str) -> None:
                nonlocal held
                buffer = held + (delta or "")
                start = buffer.find("[[")
                if start == -1:
                    if buffer.endswith("["):
                        out, held = buffer[:-1], "["
                    else:
                        out, held = buffer, ""
                else:
                    out, held = buffer[:start], buffer[start:]
                    if len(held) > 200 and not re.match(r"\[\[\s*(?:cart|card)", held, flags=re.IGNORECASE):
                        out, held = out + held, ""
                if out:
                    await emit(out)

            return filtered

        return wrapped

    def _name_tokens(self, text: str, *, stopwords: frozenset[str]) -> list[str]:
        return [token for token in self._fold_query_text(text).split() if token not in stopwords]

    @staticmethod
    def _tokens_alike(left: str, right: str) -> bool:
        """«egito» ≈ «egipto», «cenas» ≈ «cena»; nunca palavras curtas diferentes."""
        if left == right:
            return True
        if len(left) < 4 or len(right) < 4:
            return False
        return difflib.SequenceMatcher(None, left, right).ratio() >= 0.8

    def _request_names_card(self, user_message: str, card: ArtifactResult) -> bool:
        """O pedido diz o título deste cartão: todas as palavras do título estão no pedido, com tolerância a gralhas."""
        title = re.sub(r"\([^)]*\)", " ", str(card.title or "")).split("/", 1)[0]
        title_tokens = self._name_tokens(title, stopwords=_TITLE_STOPWORDS)
        query_tokens = self._name_tokens(user_message or "", stopwords=_NAME_QUERY_STOPWORDS)
        return bool(title_tokens) and all(any(self._tokens_alike(q, t) for q in query_tokens) for t in title_tokens)

    def _cards_titled_as_the_request(self, user_message: str, artifact_results: list[ArtifactResult]) -> list[int]:
        """Os cartões (1 = o primeiro) cujo título é o pedido: tirados os verbos de pesquisa e as palavras de
        ligação, o que sobra do pedido cobre o título e o título cobre-o, com tolerância a gralhas. Precisa
        de duas palavras («cadeiras» não é o nome de uma peça). Vazia quando nenhum título é o pedido, ou
        quando o são todos."""
        query_tokens = self._name_tokens(user_message or "", stopwords=_NAME_QUERY_STOPWORDS)
        if len(query_tokens) < 2:
            return []
        titled: list[int] = []
        for index, artifact in enumerate(artifact_results, start=1):
            title = re.sub(r"\([^)]*\)", " ", str(artifact.title or "")).split("/", 1)[0]
            title_tokens = self._name_tokens(title, stopwords=_TITLE_STOPWORDS)
            if not title_tokens:
                continue
            if all(any(self._tokens_alike(q, t) for t in title_tokens) for q in query_tokens) and all(
                any(self._tokens_alike(q, t) for q in query_tokens) for t in title_tokens
            ):
                titled.append(index)
        return titled if len(titled) < len(artifact_results) else []

    def _artifacts_named_in_query(
        self,
        *,
        user_message: str,
        artifact_results: list[ArtifactResult],
        retrieval_request: dict[str, Any],
    ) -> list[str]:
        """Peças que o pedido nomeia, pelo n.º de inventário ou pelo título.

        Pelo n.º: os candidatos do fast-path de inventário, ou um inventário
        de um cartão escrito na pergunta. Pelo título: o que sobra da pergunta
        sem verbos de pesquisa, âmbito da visita e palavras de ligação começa
        por um determinante no singular e cobre o título do cartão (e o
        título cobre-o), com tolerância a gralhas. Lista de artifact_id pela
        ordem dos cartões; vazia quando não é um pedido de uma peça concreta.
        """
        raw = (user_message or "").strip()
        if not raw or not artifact_results:
            return []

        def alnum(value: str) -> str:
            return re.sub(r"[^a-z0-9]+", "", self._fold_query_text(value))

        wanted = {alnum(str(c)) for c in (retrieval_request.get("inventory_candidates") or []) if str(c).strip()}
        wanted.discard("")
        query_alnum = alnum(raw)
        by_inventory: list[str] = []
        for artifact in artifact_results:
            inventory = alnum(str(artifact.inventory_number or ""))
            if not inventory:
                continue
            if inventory in wanted or (
                len(inventory) >= 3 and any(ch.isdigit() for ch in inventory) and inventory in query_alnum
            ):
                by_inventory.append(artifact.artifact_id)
        if by_inventory:
            return by_inventory

        scope = self._extract_tour_scope_expression(raw)
        without_scope = self._strip_tour_scope_expression_from_query(raw, scope) if scope else raw
        folded = self._fold_query_text(without_scope).split()
        # descarta a cabeça («encontra», «mostra-me», «onde está») até ao determinante
        head = 0
        while head < len(folded) and folded[head] not in _NAME_QUERY_SINGULAR_DETERMINERS:
            if folded[head] not in _NAME_QUERY_STOPWORDS:
                return []
            head += 1
        if head >= len(folded):
            return []
        query_tokens = [token for token in folded[head:] if token not in _NAME_QUERY_STOPWORDS]
        if len(query_tokens) < 2:
            return []

        by_title: list[str] = []
        for artifact in artifact_results:
            title = re.sub(r"\([^)]*\)", " ", str(artifact.title or "")).split("/", 1)[0]
            title_tokens = self._name_tokens(title, stopwords=_TITLE_STOPWORDS)
            if not title_tokens:
                continue
            query_covered = all(any(self._tokens_alike(q, t) for t in title_tokens) for q in query_tokens)
            title_covered = all(any(self._tokens_alike(q, t) for q in query_tokens) for t in title_tokens)
            if query_covered and title_covered:
                by_title.append(artifact.artifact_id)
        return by_title

    def _cards_cited_in_reply(self, reply: str, artifact_results: list[ArtifactResult]) -> list[str]:
        """Cartões cujo n.º de inventário ou título aparece na resposta, pela
        ordem da primeira menção. Títulos só com duas ou mais palavras: «Botão»
        aparece em qualquer resposta sobre botões."""
        folded_reply = f" {self._fold_query_text(reply)} "
        if not folded_reply.strip():
            return []
        positions: dict[str, int] = {}
        for artifact in artifact_results:
            candidates: list[str] = []
            inventory = self._fold_query_text(str(artifact.inventory_number or ""))
            if inventory and any(ch.isdigit() for ch in inventory):
                candidates.append(inventory)
            title = self._fold_query_text(str(artifact.title or ""))
            if len(title.split()) >= 2:
                candidates.append(title)
            found = [folded_reply.find(f" {c} ") for c in candidates]
            found = [p for p in found if p >= 0]
            if found and artifact.artifact_id not in positions:
                positions[artifact.artifact_id] = min(found)
        return sorted(positions, key=positions.get)

    def _select_cards(
        self,
        *,
        user_message: str,
        retrieval_request: dict[str, Any],
        artifact_results: list[ArtifactResult],
        image_matches: list[ImageMatchResult],
        navigation_targets: list[TourNavigationTarget],
        model_indices: list[int] | None,
        results_total: int,
        results_has_more: bool,
        reply_text: str = "",
    ) -> tuple[list[ArtifactResult], list[ImageMatchResult], list[TourNavigationTarget], int, bool, dict[str, Any]]:
        """Reduz os cartões aos que o modelo usou ou recomendou.

        As peças citadas no texto (n.º de inventário ou título) mandam, pela
        ordem em que aparecem: o 9B engana-se nos rótulos do bloco («doc_5»
        quando descreveu o doc_6, medido em produção a 2026-09-30). O bloco
        só decide quando o texto não cita nenhuma peça. Um pedido de uma peça
        concreta (nome ou n.º) mostra só as peças que correspondem, as citadas
        primeiro, e fecha o «ver mais». Sem citações, sem bloco e sem peça
        nomeada, fica tudo como estava.
        """
        chosen: list[str] = []
        for index in model_indices or []:
            if 1 <= index <= len(artifact_results):
                artifact_id = artifact_results[index - 1].artifact_id
                if artifact_id not in chosen:
                    chosen.append(artifact_id)
        cited = self._cards_cited_in_reply(reply_text, artifact_results)
        named = self._artifacts_named_in_query(
            user_message=user_message, artifact_results=artifact_results, retrieval_request=retrieval_request,
        )
        report: dict[str, Any] = {
            "model_cards": list(model_indices) if model_indices is not None else None,
            "model_artifacts": len(chosen),
            "cited_artifacts": len(cited),
            "block_only_dropped": len([a for a in chosen if a not in cited]) if cited else 0,
            "named_artifacts": len(named),
            "shown_before": len(artifact_results),
        }
        used = cited or chosen
        if named:
            ordered = [a for a in used if a in named] + [a for a in named if a not in used]
            total, has_more = len(ordered), False
            report["rule"] = "named"
        elif used:
            ordered, total, has_more = used, results_total, results_has_more
            report["rule"] = "cited" if cited else "model"
        else:
            report["rule"] = "unchanged"
            report["shown_after"] = len(artifact_results)
            return artifact_results, image_matches, navigation_targets, results_total, results_has_more, report

        def norm(value: str | None) -> str:
            return str(value or "").strip().casefold()

        by_id = {artifact.artifact_id: artifact for artifact in artifact_results}
        artifacts = [by_id[a] for a in ordered if a in by_id]
        rank = {artifact.artifact_id: position for position, artifact in enumerate(artifacts)}
        rank_by_inventory = {
            norm(artifact.inventory_number): position
            for position, artifact in enumerate(artifacts)
            if norm(artifact.inventory_number)
        }

        def image_rank(match: ImageMatchResult) -> int | None:
            position = rank.get(str(match.artifact_id or "").strip())
            return position if position is not None else rank_by_inventory.get(norm(match.inventory))

        images = sorted(
            (match for match in image_matches if image_rank(match) is not None),
            key=lambda match: image_rank(match) or 0,
        )
        targets = sorted(
            (target for target in navigation_targets if norm(target.inventory_id) in rank_by_inventory),
            key=lambda target: rank_by_inventory[norm(target.inventory_id)],
        )
        report["shown_after"] = len(artifacts)
        return artifacts, images, targets, total, has_more, report

    @staticmethod
    def _preselection_labels(parsed: Any) -> list | None:
        """A lista de cartões da escolha. A chave pedida é «cartoes», mas o modelo às vezes escreve-a de
        outra maneira («cartoons» em 3 de 12 escolhas com o AMALIA-S-9B-1226-DPO, 2026-12-07): vale também
        a lista de uma chave começada por «cart», «card» ou «doc», ou uma lista só com rótulos doc_N."""
        if not isinstance(parsed, dict):
            return None
        labels = parsed.get("cartoes")
        if isinstance(labels, list):
            return labels
        for key, value in parsed.items():
            if not isinstance(value, list):
                continue
            if str(key).strip().lower().startswith(("cart", "card", "doc")):
                return value
            if value and all(re.fullmatch(r"\s*\[?doc_?\d{1,3}\]?\s*", str(item), flags=re.IGNORECASE) for item in value):
                return value
        return None

    # As frases com que o prompt final apresenta os resultados, que o modelo às vezes copia para a resposta
    _PROMPT_ECHO_LINE = re.compile(
        r"(?im)^[ \t]*(?:Encontrámos \d+ resultados? para a pesquisa[^\n]*|Encontrámos esta informação para a pesquisa[^\n]*"
        r"|Aqui estão os resultados:?|We found \d+ results? for the[^\n]*|We found this information for the search[^\n]*"
        r"|Here are the results:?|CARTÕES CONFIRMADOS:?|CONFIRMED CARDS:?)[ \t]*\n?"
    )

    def _sanitize_assistant_reply(
        self,
        text: str,
        *,
        docs: list[dict[str, object]] | None = None,
        language: str | None = None,
    ) -> str:
        cleaned = self._PROMPT_ECHO_LINE.sub("", text or "").lstrip("\n")
        doc_label_map = self._build_doc_label_map(docs or [], language=language)
        if doc_label_map:
            cleaned = self._replace_doc_refs_with_labels(
                text=cleaned,
                doc_label_map=doc_label_map,
                language=language,
            )

        artifact_label = translate("sanitizer.artifact_label", language)
        context_label = translate("sanitizer.context_label", language)
        cleaned = re.sub(
            r"`?\bartifact[_-]?\d+\b`?",
            artifact_label,
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(
            r"\b(?:retrieval_context|current_message|explicit_state|recent_history_aux|rolling_summary_aux|current_page_results|current_visible_results|visible_results_count|visible_results_page|visible_results_page_size|visible_results_total|search_query|reported_total|results_page)\b",
            context_label,
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(
            r"(?i)\bcom base na informac[aã]o fornecida pelo contexto\b[:,]?\s*",
            "",
            cleaned,
        )
        cleaned = re.sub(
            r"(?i)\bbased on the information provided by the context\b[:,]?\s*",
            "",
            cleaned,
        )
        cleaned = re.sub(
            rf"\b(?:documento|document)\s+{re.escape(artifact_label)}\b",
            artifact_label,
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(
            r"\bdoc(?:umento|ument)?[_\s-]*\d+\b",
            artifact_label,
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = self._strip_card_labels(cleaned)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        cleaned = re.sub(r" +([,.;:!?])", r"\1", cleaned)
        cleaned = self._renumber_ordered_list_markers(cleaned)
        if docs and str(getattr(self.settings, "CHAT_GROUNDING_CHECK", "off") or "off").strip().lower() == "repair":
            cleaned = self._repair_inventory_mentions(cleaned, docs=docs)
        return cleaned.strip()

    @staticmethod
    def _strip_card_labels(text: str) -> str:
        """Retira os rótulos dos cartões que o modelo copia
        à letra («(Tesouro Nacional: sim)», «Na visita virtual: não»).

        São cadeias exatas que o backend escreve em `_format_docs_compact`, como
        os marcadores [doc_N]; o modelo copia-as em cerca de 5 % das respostas.
        Sai o rótulo entre parênteses, numa linha só dele (que não seja a
        primeira), depois de um separador («Título — Tesouro Nacional: sim.») ou
        como frase solta a seguir a outra. Um rótulo que faz parte de uma frase
        («está na visita virtual: sim, na sala 3») ou que abre a resposta fica.
        """
        original = text or ""
        cleaned = _CARD_LABEL_PARENS_RE.sub("", original)
        cleaned = ChatService._strip_quoted_card_labels(cleaned)
        cleaned = _CARD_LABEL_LINE_RE.sub("", cleaned)

        def inline(match: re.Match[str]) -> str:
            if match.group("sep"):
                return match.group("dot") or ""
            before = match.string[: match.start()].rstrip()
            if before and before[-1] in ".!?:":
                return ""
            return match.group(0)

        cleaned = _CARD_LABEL_INLINE_RE.sub(inline, cleaned)
        return cleaned if cleaned.strip() else original

    @staticmethod
    def _strip_quoted_card_labels(text: str) -> str:
        """Retira a oração que cita um rótulo entre aspas, a forma mais comum da fuga
        (medido a 2026-11-16 em cerca de 250 respostas): «Confirmado pelo cartão
        que indica "Tesouro Nacional: sim".» sai inteira; em «Estão na visita,
        conforme indicado no cartão "Na visita virtual: sim".» sai só a oração
        depois da vírgula. O que a frase afirmava antes fica.
        """
        while True:
            match = _CARD_LABEL_QUOTED_RE.search(text)
            if match is None:
                return text
            boundary = None
            for boundary in _CLAUSE_START_RE.finditer(text, 0, match.start()):
                pass
            if boundary is not None and boundary.group(0).lstrip()[:1] not in {".", "!", "?", "…", ""}:
                # a meio da frase: sai da vírgula (ou travessão) até ao fecho das aspas
                text = text[: boundary.start()] + text[match.end():]
                continue
            start = boundary.end() if boundary is not None else 0
            rest = re.sub(r"^[.!?…]*[ \t]*", "", text[match.end():])
            if rest[:1] in {",", ";", ":"}:
                # a frase continuava depois do rótulo: fica o resto, com maiúscula
                rest = rest[1:].lstrip()
                rest = rest[:1].upper() + rest[1:]
            text = text[:start] + rest

    @staticmethod
    def _inventory_variant_pattern(inventory: str) -> re.Pattern[str] | None:
        """Padrão das formas abreviadas de um inventário com código de tipo.

        Só para inventários «<número> <Tipo> [CMP] <MUSEU>» (ex.: «71 Cer CMP/
        MNSR»): número e museu obrigatórios, códigos intermédios opcionais,
        separadores livres. Inventários curtos («38090», «15069/1») ficam de
        fora — uma forma abreviada deles não se distingue de outro número.
        """
        tokens = re.findall(r"[A-Za-z0-9]+", inventory or "")
        if len(tokens) < 3 or not tokens[0].isdigit() or not tokens[-1].isalpha():
            return None
        if not all(token.isalpha() for token in tokens[1:]):
            return None
        separator = r"[\s/._-]*"
        middle = "".join(f"(?:{separator}{re.escape(token)})?" for token in tokens[1:-1])
        return re.compile(
            rf"(?<![\w/.-]){re.escape(tokens[0])}{middle}{separator}{re.escape(tokens[-1])}(?![\w])",
            flags=re.IGNORECASE,
        )

    def _repair_inventory_mentions(self, text: str, *, docs: list[dict[str, object]]) -> str:
        """Modo repair do grounding: repõe o inventário exato do cartão.

        Erro real observado em produção (2026-09-16): o LLM escreveu «71 CMP/MNSR»
        para o cartão «71 Cer CMP/ MNSR». Só se corrige quando a forma abreviada
        corresponde a um único cartão visível; ambíguas ficam como estão e o
        relatório de grounding continua a registá-las.
        """
        inventories: list[str] = []
        for doc in docs:
            for key in ("inventory_number", "inventory"):
                value = str(doc.get(key) or "").strip()
                if value and value not in inventories:
                    inventories.append(value)
        candidates: dict[tuple[int, int], set[str]] = {}
        for inventory in inventories:
            pattern = self._inventory_variant_pattern(inventory)
            if pattern is None:
                continue
            for match in pattern.finditer(text):
                candidates.setdefault(match.span(), set()).add(inventory)
        repairs: list[tuple[str, str]] = []
        repaired = text
        for (start, end), options in sorted(candidates.items(), reverse=True):
            if len(options) != 1:
                continue
            canonical = next(iter(options))
            found = repaired[start:end]
            if found == canonical:
                continue
            repaired = f"{repaired[:start]}{canonical}{repaired[end:]}"
            repairs.append((found, canonical))

        # Número solto depois de um rótulo de inventário («Inventário: 71»,
        # «Inv. 88»), variante também vista em produção: completa-se quando um
        # único cartão tem esse número como primeiro elemento do inventário.
        by_number: dict[str, set[str]] = {}
        for inventory in inventories:
            tokens = re.findall(r"[A-Za-z0-9]+", inventory)
            if len(tokens) > 1 and tokens[0].isdigit():
                by_number.setdefault(tokens[0], set()).add(inventory)

        def already_complete(position: int, canonical: str) -> bool:
            compact = re.sub(r"[^a-z0-9]+", "", canonical.lower())
            window = re.sub(r"[^a-z0-9]+", "", repaired[position:position + len(canonical) + 8].lower())
            return window.startswith(compact)

        label_pattern = re.compile(
            r"\b(?:invent[aá]rio|inv\.?)\s*(?:n\.?\s*[ºo°]\s*)?:?\s*(\d{1,6})(?![\w/-]|\.\w)",
            flags=re.IGNORECASE,
        )
        for match in reversed(list(label_pattern.finditer(repaired))):
            options = by_number.get(match.group(1), set())
            if len(options) != 1:
                continue
            canonical = next(iter(options))
            if already_complete(match.start(1), canonical):
                continue
            repaired = f"{repaired[:match.start(1)]}{canonical}{repaired[match.end(1):]}"
            repairs.append((match.group(1), canonical))
        if repairs:
            log_event(
                logger,
                logging.INFO,
                "chat.grounding.inventory_repaired",
                count=len(repairs),
                repairs=[f"{found} -> {canonical}" for found, canonical in reversed(repairs)][:10],
            )
        return repaired

    _QUOTED_TITLE_PATTERNS: tuple[str, ...] = (
        r"«([^»]{3,120})»",
        r"“([^”]{3,120})”",
        r"\"([^\"\n]{3,120})\"",
        r"\*\*([^*\n]{3,120})\*\*",
    )
    # «71 Cer CMP/ MNSR» tem até dois códigos entre o número e o museu.
    _INVENTORY_MENTION_PATTERN = (
        r"\b(?:(?:mnt|mnaz|mnsr|mj|mnaa|mnac|mnaj|mnar|mnap|mnmc)\s*[a-z]{0,3}\s*\d[\w./-]*"
        r"|\d{2,6}(?:\s+[a-z]{2,4}){1,2}\s+(?:mnt|mnaz|mnsr|mj))\b"
    )
    # Um inventário nunca atravessa estes caracteres; sem este corte, o texto
    # dobrado juntava «… MNSR)**\n3. **Jarra» em «mnsr 3» (falso inventário).
    _INVENTORY_SEGMENT_BREAKS = r"[\n\r()*,;:|\[\]«»\"“”–—]+"

    def _grounding_report(
        self,
        *,
        reply: str,
        docs: list[dict[str, object]] | None,
        conversation_id: str,
        query_id: str,
        user_message: str | None = None,
    ) -> dict[str, Any] | None:
        """Verificação de grounding em modo observação (quick win FILT-02).

        Compara os títulos citados (entre aspas/«»/negrito) e os números de
        inventário mencionados na resposta com os cartões visíveis. Não altera
        a resposta: devolve um relatório para o evento backend_query e emite
        um aviso quando há citações sem correspondência. CHAT_GROUNDING_CHECK
        = off desliga tudo (comportamento histórico).
        """
        mode = str(getattr(self.settings, "CHAT_GROUNDING_CHECK", "off") or "off").strip().lower()
        if mode == "off":
            return None
        text = reply or ""
        cards = list(docs or [])
        known_titles = [
            self._fold_query_text(str(doc.get("title") or ""))
            for doc in cards
            if str(doc.get("title") or "").strip()
        ]
        known_inventories = {
            re.sub(r"[^a-z0-9]+", "", self._fold_query_text(str(doc.get(key) or "")))
            for doc in cards
            for key in ("inventory_number", "inventory")
            if str(doc.get(key) or "").strip()
        }
        # Valores categóricos dos cartões (categoria, material, técnica, autor):
        # citá-los em negrito («**Mobiliário**») não é inventar uma peça.
        known_values: set[str] = set()
        for doc in cards:
            for key in ("category", "super_category", "support_or_material", "technique",
                        "creators", "creator", "date_or_period", "production_center", "museum"):
                value = doc.get(key)
                for item in (value if isinstance(value, list) else [value]):
                    folded_value = self._fold_query_text(str(item or ""))
                    if folded_value:
                        known_values.add(folded_value)

        def tokens_of(value: str) -> set[str]:
            # plural simples sobre texto folded («calcoes» ~ «calcao» -> «calc»,
            # «vestidos» ~ «vestido»); só tokens com 3+ letras
            return {re.sub(r"(oes|aes|ao|s)$", "", t) for t in value.split() if len(t) > 2}

        # Todo o texto dos cartões: uma citação de uma inscrição ou de um
        # trecho da descrição («Caprai, Rua da Misericórdia, 51-53, Lisboa»,
        # falso positivo real de 2026-09-16) está ancorada mesmo não sendo um
        # título. Tolera uma palavra mal escrita pelo LLM («Mesericórdia»).
        card_text_tokens: set[str] = set()
        for doc in cards:
            for value in doc.values():
                items = value if isinstance(value, list) else [value]
                for item in items:
                    if isinstance(item, str) and item.strip():
                        card_text_tokens |= tokens_of(self._fold_query_text(item))

        folded_user = self._fold_query_text(user_message or "")
        quoted: list[str] = []
        for pattern in self._QUOTED_TITLE_PATTERNS:
            for match in re.finditer(pattern, text):
                candidate = match.group(1).strip()
                # Negrito/aspas também servem para ênfase de frases inteiras e
                # para ecoar o pedido do utilizador; só contam como citação
                # de peça as expressões curtas, capitalizadas como um título,
                # que não vêm da pergunta.
                if len(candidate.split()) > 8 or not candidate[:1].isupper():
                    continue
                # Rótulos de formatação («**Nota:**», «**Localização:**»,
                # falso positivo real de 2026-09-16) não citam nenhuma peça.
                if candidate.rstrip().endswith(":"):
                    continue
                if candidate and candidate not in quoted:
                    quoted.append(candidate)
        unmatched_titles: list[str] = []
        for candidate in quoted:
            folded = self._fold_query_text(candidate)
            if len(folded) < 4:
                continue
            if folded_user and folded in folded_user:
                continue
            if folded in known_values:
                continue
            if any(folded in title or title in folded for title in known_titles if title):
                continue
            candidate_tokens = tokens_of(folded)
            if candidate_tokens and any(
                len(candidate_tokens & tokens_of(title)) / len(candidate_tokens | tokens_of(title)) >= 0.6
                for title in known_titles if title
            ):
                continue
            if candidate_tokens and len(candidate_tokens & card_text_tokens) / len(candidate_tokens) >= 0.75:
                continue
            unmatched_titles.append(candidate)

        mentioned_inventories: list[str] = []
        for segment in re.split(self._INVENTORY_SEGMENT_BREAKS, text):
            for match in re.finditer(self._INVENTORY_MENTION_PATTERN, self._fold_query_text(segment)):
                value = match.group(0).strip()
                if value and value not in mentioned_inventories:
                    mentioned_inventories.append(value)
        unmatched_inventories = [
            value
            for value in mentioned_inventories
            if re.sub(r"[^a-z0-9]+", "", value) not in known_inventories
        ]

        report: dict[str, Any] = {
            "mode": mode,
            "cards": len(cards),
            "quoted_titles": len(quoted),
            "unmatched_titles": unmatched_titles[:10],
            "unmatched_inventories": unmatched_inventories[:10],
            "violations": len(unmatched_titles) + len(unmatched_inventories),
        }
        if report["violations"]:
            log_event(
                logger,
                logging.WARNING,
                "chat.grounding.violation",
                conversation_id=conversation_id,
                query_id=query_id,
                cards=len(cards),
                unmatched_titles=unmatched_titles[:5],
                unmatched_inventories=unmatched_inventories[:5],
            )
        return report

    def _renumber_ordered_list_markers(self, text: str) -> str:
        item_pattern = re.compile(r"^(\s*)(\d{1,2})([.)])(\s+)(.+)$")
        lines = text.splitlines()
        item_indexes: list[int] = []

        def flush_item_indexes() -> None:
            if len(item_indexes) < 2:
                item_indexes.clear()
                return
            for list_number, line_index in enumerate(item_indexes, start=1):
                match = item_pattern.match(lines[line_index])
                if not match:
                    continue
                lines[line_index] = (
                    f"{match.group(1)}{list_number}{match.group(3)}"
                    f"{match.group(4)}{match.group(5)}"
                )
            item_indexes.clear()

        for index, line in enumerate(lines):
            if item_pattern.match(line):
                item_indexes.append(index)
                continue
            if not line.strip():
                continue
            flush_item_indexes()

        flush_item_indexes()
        return "\n".join(lines)

    def _build_doc_label_map(
        self,
        docs: list[dict[str, object]],
        *,
        language: str | None = None,
    ) -> dict[int, str]:
        labels: dict[int, str] = {}
        for index, doc in enumerate(docs, start=1):
            title = str(doc.get("title") or "").strip()
            inventory = self._doc_inventory(doc)
            if title and inventory:
                labels[index] = translate(
                    "sanitizer.titled_inventory_artifact",
                    language,
                    title=title,
                    inventory=inventory,
                )
            elif title:
                labels[index] = translate(
                    "sanitizer.titled_artifact",
                    language,
                    title=title,
                )
            elif inventory:
                labels[index] = translate(
                    "sanitizer.inventory_artifact",
                    language,
                    inventory=inventory,
                )
            else:
                labels[index] = translate("sanitizer.collection_artifact", language)
        return labels

    def _compact_for_match(self, value: str) -> str:
        lowered = (value or "").casefold()
        compact = re.sub(r"[\W_]+", "", lowered, flags=re.UNICODE)
        return compact

    def _replace_doc_refs_with_labels(
        self,
        *,
        text: str,
        doc_label_map: dict[int, str],
        language: str | None = None,
    ) -> str:
        fallback_label = translate("sanitizer.collection_artifact", language)

        def _replace(match: re.Match[str]) -> str:
            idx_text = match.group(1)
            try:
                idx = int(idx_text)
            except Exception:
                return fallback_label
            return doc_label_map.get(idx, fallback_label)

        replaced = re.sub(r"\[doc_(\d+)\]", _replace, text, flags=re.IGNORECASE)
        replaced = re.sub(r"\bdoc[_-](\d+)\b", _replace, replaced, flags=re.IGNORECASE)
        replaced = re.sub(
            r"\b(?:documento|document)\s+\[?doc[_-]?(\d+)\]?\b",
            _replace,
            replaced,
            flags=re.IGNORECASE,
        )
        return replaced

    def _build_final_prompt(
        self,
        *,
        payload: ChatMessageRequest,
        state: ChatSessionState,
        router_decision: dict[str, object],
        retrieval_context: str,
        effective_filters: dict[str, object],
        effective_sort: dict[str, object],
        use_history_for_answer: bool,
        museum_slug: str | None = None,
        museum_name: str | None = None,
        select_cards: bool = False,
    ) -> str:
        mode = str(router_decision.get("mode", "llm_only"))
        rewritten_query = str(router_decision.get("rewritten_query", payload.message))
        # Quick win PR-01: prompt final curto em PT acentuado, com os
        # cartões compactos como única fonte de factos.
        return build_final_answer_prompt_v2(
            museum_name=museum_name if museum_name is not None else payload.museum_name,
            intent=str(router_decision.get("intent", "fallback")),
            mode=mode,
            rolling_summary=state.rolling_summary if use_history_for_answer else "",
            filters_state=effective_filters,
            user_message=payload.message,
            rewritten_query=rewritten_query,
            retrieval_context=retrieval_context,
            use_history_for_answer=use_history_for_answer,
            language=state.language,
            select_cards=select_cards,
            national_treasures=True,
            # só quando os cartões desta resposta levam o aspeto
            visual_answer_rule="    Aspeto na fotografia: " in (retrieval_context or ""),
        )

    def _resolve_museum_id_values(
        self,
        *,
        museum_slug: str,
        museum_id: str | None,
        metadata: dict[str, object] | None = None,
    ) -> str | None:
        if museum_id:
            return museum_id.strip() or None

        if metadata and isinstance(metadata, dict):
            metadata_museum_id = metadata.get("museum_id")
            if isinstance(metadata_museum_id, str) and metadata_museum_id.strip():
                return metadata_museum_id.strip()

        return museum_slug.strip() or None

    def _resolve_explicit_museum_id_values(
        self,
        *,
        museum_id: str | None,
        metadata: dict[str, object] | None = None,
    ) -> str | None:
        if museum_id:
            return museum_id.strip() or None

        if metadata and isinstance(metadata, dict):
            metadata_museum_id = metadata.get("museum_id")
            if isinstance(metadata_museum_id, str) and metadata_museum_id.strip():
                return metadata_museum_id.strip()

        return None

    def _resolve_museum_id(self, payload: ChatMessageRequest) -> str | None:
        return self._resolve_museum_id_values(
            museum_slug=payload.museum_slug,
            museum_id=payload.museum_id,
            metadata=payload.metadata if isinstance(payload.metadata, dict) else None,
        )

    def _extract_artifact_ids_from_docs(self, docs: list[dict[str, object]]) -> list[str]:
        ids: list[str] = []
        seen: set[str] = set()
        for doc in docs:
            artifact_id = str(doc.get("artifact_id") or "").strip()
            if not artifact_id or artifact_id in seen:
                continue
            seen.add(artifact_id)
            ids.append(artifact_id)
        return ids

    def _update_last_result_ids(
        self,
        *,
        state: ChatSessionState,
        artifact_docs: list[dict[str, object]],
        preserve_existing_when_empty: bool = False,
    ) -> None:
        artifact_ids = self._extract_artifact_ids_from_docs(artifact_docs)
        if artifact_ids:
            state.last_result_ids = artifact_ids
        elif not preserve_existing_when_empty:
            state.last_result_ids = []

    def _merge_state_with_delta(
        self,
        *,
        base: dict[str, object],
        delta: object,
    ) -> dict[str, object]:
        merged: dict[str, object] = dict(base)
        if not isinstance(delta, dict):
            return merged

        for key, value in delta.items():
            if value is None:
                merged.pop(key, None)
            else:
                merged[key] = value

        return merged

    def _apply_router_decision_to_state(
        self,
        *,
        state: ChatSessionState,
        router_decision: dict[str, object],
    ) -> None:
        intent = router_decision.get("intent")
        if isinstance(intent, str):
            state.intent = intent

        filters_delta = router_decision.get("filters_delta")
        if isinstance(filters_delta, dict):
            for key, value in filters_delta.items():
                if key == "artifact_id":
                    continue
                if value is None:
                    state.filters.pop(key, None)
                else:
                    state.filters[key] = value

        sort_delta = router_decision.get("sort_delta")
        if isinstance(sort_delta, dict):
            for key, value in sort_delta.items():
                if value is None:
                    state.sort.pop(key, None)
                else:
                    state.sort[key] = value

    def _update_rolling_summary(
        self,
        *,
        state: ChatSessionState,
        latest_user_message: str,
        latest_assistant_message: str,
        router_decision: dict[str, object],
    ) -> None:
        line = (
            f"intent={router_decision.get('intent', 'fallback')} | "
            f"user={latest_user_message[:120]} | "
            f"assistant={latest_assistant_message[:140]}"
        )

        previous = state.rolling_summary.strip()
        candidate = f"{previous}\n{line}".strip() if previous else line
        max_chars = max(self.settings.CHAT_ROLLING_SUMMARY_MAX_CHARS, 120)
        if len(candidate) > max_chars:
            candidate = candidate[-max_chars:]
        state.rolling_summary = candidate



@lru_cache(maxsize=1)
def get_chat_service() -> ChatService:
    settings = get_settings()
    return ChatService(
        settings=settings,
        opensearch_gateway=get_opensearch_gateway(),
        embedding_provider=get_embedding_provider(),
        model_retrieval_service=get_model_retrieval_service(),
        tour_navigation_service=get_tour_navigation_service(),
        llm_service=get_llm_service(),
        session_store=get_chat_session_store(),
        query_logger=get_query_logger(),
        preprocess_llm_service=get_preprocess_llm_service(),
    )
