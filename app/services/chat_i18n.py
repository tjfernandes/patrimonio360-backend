from typing import Any, Literal

ChatLanguage = Literal["pt", "en"]
TranslationValue = str | dict[str, str]


_TRANSLATIONS: dict[str, dict[ChatLanguage, TranslationValue]] = {
    "status.analyzing_request": {
        "pt": "A analisar pedido",
        "en": "Analyzing request",
    },
    "status.searching_collection": {
        "pt": "A procurar artefactos no acervo",
        "en": "Searching the collection",
    },
    "status.artifacts_found": {
        "pt": {
            "one": "Encontrado 1 artefacto",
            "other": "Encontrados {artifact_count} artefactos",
        },
        "en": {
            "one": "Found 1 artifact",
            "other": "Found {artifact_count} artifacts",
        },
    },
    "status.generating_final_answer": {
        "pt": "A gerar resposta final",
        "en": "Generating final answer",
    },
    "status.point_segmenting": {
        "pt": "A recortar o objeto",
        "en": "Cutting out the object",
    },
    "status.point_searching": {
        "pt": "A procurar no acervo",
        "en": "Searching the collection",
    },
    "message.point_not_found_similar": {
        "pt": "Não encontro esta peça no acervo. As mais parecidas que tenho são estas.",
        "en": "I cannot find this object in the collection. These are the closest ones I have.",
    },
    "message.point_not_found": {
        "pt": "Não encontrei esta peça no acervo. Pode tentar outro ponto ou perguntar-me pelo nome da peça.",
        "en": "I could not find this object in the collection. Try another point or ask me for the object by name.",
    },
    "message.point_unavailable": {
        "pt": "Não consegui reconstruir a vista deste ponto da visita. Tente outro ponto ou pergunte-me pelo nome da peça.",
        "en": "I could not rebuild the view at this point of the tour. Try another point or ask me for the object by name.",
    },
    "status.answer_ready": {
        "pt": "Resposta pronta",
        "en": "Answer ready",
    },
    "status.analyzing_image": {
        "pt": "A analisar imagem enviada",
        "en": "Analyzing uploaded image",
    },
    "status.preparing_model": {
        "pt": "A preparar modelo 3D",
        "en": "Preparing 3D model",
    },
    "status.generating_model_views": {
        "pt": "A gerar vistas do modelo 3D",
        "en": "Generating 3D model views",
    },
    "error.no_history_regenerate": {
        "pt": "Conversa sem historico para regenerar.",
        "en": "There is no conversation history to regenerate.",
    },
    "error.no_user_message_regenerate": {
        "pt": "Nao existe mensagem de utilizador para regenerar resposta.",
        "en": "There is no user message to regenerate a reply from.",
    },
    "error.image_processing_failed": {
        "pt": "Nao consegui processar a imagem enviada. Tenta novamente com outra imagem ou formato diferente.",
        "en": "I could not process the uploaded image. Try again with another image or a different format.",
    },
    "error.model_processing_failed": {
        "pt": "Nao consegui processar o modelo 3D enviado. Tenta novamente com um ficheiro .glb, .gltf ou .obj valido.",
        "en": "I could not process the uploaded 3D model. Try again with a valid .glb, .gltf, or .obj file.",
    },
    "error.llm_unavailable": {
        "pt": "LLM indisponivel em desenvolvimento: {error}. Verifica LLM_PROVIDER/LLM_BASE_URL/model no backend .env.",
        "en": "LLM unavailable in dev: {error}. Check LLM_PROVIDER/LLM_BASE_URL/model settings in backend .env.",
    },
    "error.metadata_invalid": {
        "pt": "metadata invalido: {error}",
        "en": "Invalid metadata: {error}",
    },
    "error.response_format_invalid": {
        "pt": "response_format invalido.",
        "en": "Invalid response_format.",
    },
    "error.empty_image_upload": {
        "pt": "Imagem vazia no upload.",
        "en": "Uploaded image is empty.",
    },
    "error.empty_model_upload": {
        "pt": "Modelo 3D vazio no upload.",
        "en": "Uploaded 3D model is empty.",
    },
    "error.model_format_invalid": {
        "pt": "Formato 3D invalido. Usa {allowed}.",
        "en": "Invalid 3D format. Use {allowed}.",
    },
    "message.default_image_query": {
        "pt": "Analisa a imagem e identifica a peca mais provavel no museu.",
        "en": "Analyze the image and identify the most likely object in the museum.",
    },
    "message.default_model_query": {
        "pt": "Analisa este modelo 3D e identifica a peca mais provavel no museu.",
        "en": "Analyze this 3D model and identify the most likely object in the museum.",
    },
    "message.results_page_fallback": {
        "pt": "Aqui estao mais resultados encontrados para esta pesquisa.",
        "en": "Here are more results found for this search.",
    },
    "message.smalltalk_reply": {
        "pt": (
            "Olá! Posso ajudar a encontrar peças do museu e a explorá-las nesta visita. "
            "Diga-me o que procura: um objeto, um tema, uma época ou um autor."
        ),
        "en": (
            "Hello! I can help you find objects in the museum and explore them in this tour. "
            "Tell me what you are looking for: an object, a theme, a period or a maker."
        ),
    },
    "message.smalltalk_thanks_reply": {
        "pt": "De nada! Se quiser, continue a explorar: diga-me uma peça, um tema, uma época ou um autor.",
        "en": "You're welcome! Keep exploring if you like: name an object, a theme, a period or a maker.",
    },
    "message.smalltalk_bye_reply": {
        "pt": "Até à próxima! Boa visita.",
        "en": "See you next time! Enjoy the tour.",
    },
    "message.guard_refusal": {
        "pt": "Não posso ajudar com esse pedido. Posso ajudar com a visita e com as peças do museu.",
        "en": "I can't help with that request. I can help with the visit and with the museum's objects.",
    },
    "message.museum_info_reply": {
        "pt": "Não tenho aqui os horários, os preços nem os contactos atualizados do museu: o melhor é consultar o site oficial. Posso ajudar com as peças e com esta visita.",
        "en": "I do not have the museum's current opening hours, prices or contacts here: please check its official website. I can help with the objects and with this tour.",
    },
    "message.museum_info_location_reply": {
        "pt": "O museu fica em {address}. Para saber como chegar, os horários e os preços, o melhor é consultar o site oficial.",
        "en": "The museum is at {address}. For directions, opening hours and prices, please check its official website.",
    },
    "message.tour_location_unknown": {
        "pt": (
            "Ainda não sei em que ponto da visita está: a visita virtual não me indicou a sua posição. "
            "Avance para um panorama ou abra uma peça e volte a perguntar. Posso, entretanto, procurar peças no acervo."
        ),
        "en": (
            "I don't know where you are yet: the virtual tour hasn't reported your position. "
            "Move to a panorama or open an object and ask again. Meanwhile, I can search the collection for you."
        ),
    },
    "message.tour_location_here": {
        "pt": "Está em «{room}».",
        "en": "You are in \"{room}\".",
    },
    "message.tour_location_here_unnamed": {
        "pt": "Está num ponto da visita sem nome atribuído.",
        "en": "You are at a point of the tour without an assigned name.",
    },
    "message.tour_location_pieces": {
        "pt": {
            "one": "Neste ponto da visita está assinalada 1 peça: {pieces}. Abra o cartão para ver a ficha ou peça-me detalhes.",
            "other": "Neste ponto da visita estão assinaladas {count} peças: {pieces}. Abra um cartão para ver a ficha ou peça-me detalhes sobre uma delas.",
        },
        "en": {
            "one": "At this point of the tour there is 1 highlighted object: {pieces}. Open the card to see the record or ask me for details.",
            "other": "At this point of the tour there are {count} highlighted objects: {pieces}. Open a card to see the record or ask me for details about one of them.",
        },
    },
    "message.tour_location_room_pieces": {
        "pt": {
            "one": "Nesta sala a visita assinala 1 peça: {pieces}. Abra o cartão para ver a ficha ou peça-me detalhes.",
            "other": "Nesta sala a visita assinala {count} peças: {pieces}. Abra um cartão para ver a ficha ou peça-me detalhes sobre uma delas.",
        },
        "en": {
            "one": "In this room the tour highlights 1 object: {pieces}. Open the card to see the record or ask me for details.",
            "other": "In this room the tour highlights {count} objects: {pieces}. Open a card to see the record or ask me for details about one of them.",
        },
    },
    "message.tour_room_intro": {
        "pt": "«{room}» faz parte da visita virtual.",
        "en": "\"{room}\" is part of the virtual tour.",
    },
    "message.tour_room_go": {
        "pt": "Pode ir até lá com o botão abaixo.",
        "en": "You can go there with the button below.",
    },
    "message.tour_room_unknown": {
        "pt": "Não encontro nenhuma zona da visita com esse nome. Estas são as zonas da visita; escolha uma e levo-o até lá.",
        "en": "I can't find a tour area with that name. These are the tour areas; pick one and I will take you there.",
    },
    "message.tour_room_choices": {
        "pt": "Há {count} zonas da visita com esse nome. Escolha uma e levo-o até lá.",
        "en": "There are {count} tour areas with that name. Pick one and I will take you there.",
    },
    "message.tour_rooms_list": {
        "pt": {
            "one": "A visita virtual tem 1 zona. Pode ir até lá com o botão abaixo.",
            "other": "A visita virtual tem {count} zonas. Escolha uma e levo-o até lá.",
        },
        "en": {
            "one": "The virtual tour has 1 area. You can go there with the button below.",
            "other": "The virtual tour has {count} areas. Pick one and I will take you there.",
        },
    },
    "message.tour_location_no_pieces": {
        "pt": "Esta zona da visita não tem peças assinaladas. Diga-me o que procura e pesquiso no acervo do museu.",
        "en": "This area of the tour has no highlighted objects. Tell me what you are looking for and I will search the museum's collection.",
    },
    "message.tour_pieces_list": {
        "pt": {
            "one": "A visita virtual tem 1 peça assinalada. O cartão está abaixo: abra-o para ver a ficha ou pergunte-me por ela.",
            "other": "A visita virtual tem {count} peças assinaladas, em {rooms} zonas. Os cartões estão abaixo, pela ordem da visita: abra um para ver a ficha ou pergunte-me por uma delas.",
        },
        "en": {
            "one": "The virtual tour has 1 highlighted object. Its card is below: open it to see the record or ask me about it.",
            "other": "The virtual tour has {count} highlighted objects, in {rooms} areas. The cards are below, in tour order: open one to see the record or ask me about it.",
        },
    },
    "message.tour_pieces_none": {
        "pt": "Esta visita virtual não tem peças assinaladas. Diga-me o que procura e pesquiso no acervo do museu.",
        "en": "This virtual tour has no highlighted objects. Tell me what you are looking for and I will search the museum's collection.",
    },
    "message.analytics_scope_museum": {"pt": "do museu", "en": "in the museum"},
    "message.analytics_scope_tour": {"pt": "desta visita virtual", "en": "in this virtual tour"},
    "message.analytics_subject": {"pt": " que correspondem a «{subject}»", "en": " matching “{subject}”"},
    "message.analytics_treasure": {"pt": " classificadas como Tesouro Nacional", "en": " listed as National Treasures"},
    "message.analytics_oldest": {
        "pt": "Entre as {dated} peças com data na ficha ({pct}% das {total} {scope}{subject}), a mais antiga é «{title}» ({inventory}), {date}. Os cartões abaixo mostram as {shown} mais antigas, por ordem.",
        "en": "Among the {dated} objects with a date in their record ({pct}% of the {total} {scope}{subject}), the oldest is “{title}” ({inventory}), {date}. The cards below show the {shown} oldest, in order.",
    },
    "message.analytics_newest": {
        "pt": "Entre as {dated} peças com data na ficha ({pct}% das {total} {scope}{subject}), a mais recente é «{title}» ({inventory}), {date}. Os cartões abaixo mostram as {shown} mais recentes, por ordem.",
        "en": "Among the {dated} objects with a date in their record ({pct}% of the {total} {scope}{subject}), the most recent is “{title}” ({inventory}), {date}. The cards below show the {shown} most recent, in order.",
    },
    "message.analytics_count": {
        "pt": {
            "one": "Há 1 peça {scope}{subject}{period}; {dated_note}.",
            "other": "Há {count} peças {scope}{subject}{period}; {dated_note}.",
        },
        "en": {
            "one": "There is 1 object {scope}{subject}{period}; {dated_note}.",
            "other": "There are {count} objects {scope}{subject}{period}; {dated_note}.",
        },
    },
    "message.analytics_count_dated": {"pt": "{dated} com data na ficha", "en": "{dated} with a date in the record"},
    "message.analytics_count_cards": {"pt": " Os cartões abaixo mostram as primeiras.", "en": " The cards below show the first ones."},
    "message.analytics_centuries": {
        "pt": "Das {dated} peças com data na ficha {scope}{subject}, a maioria é do século {top} ({top_count}). Por século: {listing}. Sem data na ficha: {undated}.",
        "en": "Of the {dated} objects with a date in their record {scope}{subject}, most are from the {top} century ({top_count}). By century: {listing}. Without a date in the record: {undated}.",
    },
    "message.listing_category": {"pt": " de {category}", "en": " for {category}"},
    "message.listing_creators": {
        "pt": "Nas fichas{subject} {scope} há {distinct} autores identificados; {filled} das {total} peças têm autor indicado. Os {shown} com mais peças: {listing}.",
        "en": "The records{subject} {scope} name {distinct} makers; {filled} of {total} objects have a maker. The {shown} with the most objects: {listing}.",
    },
    "message.listing_categories": {
        "pt": "As peças {scope} dividem-se por {shown} categorias: {listing}.",
        "en": "The objects {scope} fall into {shown} categories: {listing}.",
    },
    "message.listing_materials": {
        "pt": "O material ou suporte está indicado em {filled} das {total} fichas{subject} {scope}, pelas palavras do catálogo. Os {shown} mais frequentes: {listing}.",
        "en": "The material or support is given in {filled} of {total} records{subject} {scope}, in the catalogue's own words. The {shown} most frequent: {listing}.",
    },
    "message.listing_techniques": {
        "pt": "A técnica está indicada em {filled} das {total} fichas{subject} {scope}, pelas palavras do catálogo ({distinct} formas diferentes). As {shown} mais frequentes: {listing}.",
        "en": "The technique is given in {filled} of {total} records{subject} {scope}, in the catalogue's own words ({distinct} different wordings). The {shown} most frequent: {listing}.",
    },
    # Campos enriquecidos: os valores já vêm normalizados (uma peça de «prata fundida, cinzelada» conta em «prata»)
    "message.listing_materials_enriched": {
        "pt": "Sabe-se o material de {filled} das {total} peças{subject} {scope}, pelo que as fichas dizem. Os {shown} mais frequentes: {listing}. Uma peça pode ter mais de um.",
        "en": "The material is known for {filled} of {total} objects{subject} {scope}, from what the records say. The {shown} most frequent: {listing}. An object may have more than one.",
    },
    "message.listing_techniques_enriched": {
        "pt": "Sabe-se a técnica de {filled} das {total} peças{subject} {scope}, pelo que as fichas dizem. As {shown} mais frequentes: {listing}. Uma peça pode ter mais de uma.",
        "en": "The technique is known for {filled} of {total} objects{subject} {scope}, from what the records say. The {shown} most frequent: {listing}. An object may have more than one.",
    },
    "message.listing_places": {
        "pt": "O local de fabrico está indicado em {filled} das {total} fichas{subject} {scope}. Os {shown} mais frequentes: {listing}.",
        "en": "The place of manufacture is given in {filled} of {total} records{subject} {scope}. The {shown} most frequent: {listing}.",
    },
    "message.listing_styles": {
        "pt": "As fichas {scope} não registam o estilo das peças, por isso não consigo listar estilos. Posso dizer-lhe os tipos de peças, os autores, os materiais, as técnicas, os locais de fabrico e os séculos.",
        "en": "The records {scope} do not state the style of the objects, so I cannot list styles. I can tell you the types of objects, the makers, the materials, the techniques, the places of manufacture and the centuries.",
    },
    "message.analytics_top_creators": {
        "pt": "Os autores com mais obras {scope}{subject}: {listing}. Entre {total} peças, {attributed} têm autor na ficha.",
        "en": "The makers with the most works {scope}{subject}: {listing}. Of {total} objects, {attributed} have a maker in the record.",
    },
    "message.analytics_none": {
        "pt": "Não encontrei peças com data na ficha {scope}{subject} para responder a isso.",
        "en": "I found no objects with a date in their record {scope}{subject} to answer that.",
    },
    "message.analytics_period": {"pt": " entre {start} e {end}", "en": " between {start} and {end}"},
    "message.analytics_date_century": {"pt": "do século {century}", "en": "from the {century} century"},
    "message.analytics_date_centuries": {"pt": "dos séculos {start} a {end}", "en": "from the {start} to the {end} century"},
    "message.analytics_date_year": {"pt": "de {year}", "en": "from {year}"},
    "message.analytics_date_years": {"pt": "de {start}–{end}", "en": "from {start}–{end}"},
    "message.describe_artifact_not_found": {
        "pt": "Não encontrei a ficha desta peça no acervo, por isso não a consigo apresentar. Pergunte-me por outra peça ou diga-me o que procura.",
        "en": "I could not find this object's record in the collection, so I cannot present it. Ask me about another object or tell me what you are looking for.",
    },
    "message.results_page_template": {
        "pt": {
            "one": "Página {page}: mais 1 peça desta pesquisa ({total} no total). Abra o cartão para ver a ficha ou peça-me detalhes.",
            "other": "Página {page}: mais {count} peças desta pesquisa ({total} no total). Abra um cartão para ver a ficha ou peça-me detalhes sobre uma delas.",
        },
        "en": {
            "one": "Page {page}: 1 more object for this search ({total} in total). Open the card to see the record or ask me for details.",
            "other": "Page {page}: {count} more objects for this search ({total} in total). Open a card to see the record or ask me for details about one of them.",
        },
    },
    "llm.final_language_guard": {
        "pt": "A resposta final ao utilizador deve estar integralmente em portugues.",
        "en": "The final user-facing answer must be entirely in English.",
    },
    "sanitizer.artifact_label": {
        "pt": "a peca",
        "en": "the artifact",
    },
    "sanitizer.context_label": {
        "pt": "contexto",
        "en": "context",
    },
    "sanitizer.collection_artifact": {
        "pt": "a peca do acervo",
        "en": "the artifact from the collection",
    },
    "sanitizer.titled_artifact": {
        "pt": "a peca \"{title}\"",
        "en": "the artifact \"{title}\"",
    },
    "sanitizer.titled_inventory_artifact": {
        "pt": "a peca \"{title}\" ({inventory})",
        "en": "the artifact \"{title}\" ({inventory})",
    },
    "sanitizer.inventory_artifact": {
        "pt": "a peca de inventario {inventory}",
        "en": "the artifact with inventory {inventory}",
    },
}


class _SafeFormatDict(dict[str, object]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def normalize_language(language: str | None) -> ChatLanguage:
    return "en" if (language or "").strip().lower() == "en" else "pt"


def translate(key: str, language: str | None, **params: Any) -> str:
    resolved_language = normalize_language(language)
    by_language = _TRANSLATIONS.get(key)
    if by_language is None:
        return key

    value = by_language.get(resolved_language) or by_language["pt"]
    if isinstance(value, dict):
        count_value = params.get("count", params.get("artifact_count"))
        try:
            count = int(count_value)
        except (TypeError, ValueError):
            count = 0
        template = value["one"] if count == 1 else value["other"]
    else:
        template = value

    return template.format_map(_SafeFormatDict(params))
