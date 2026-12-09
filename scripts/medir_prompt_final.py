"""Mede a resposta final da AMÁLIA a pedidos com resposta conhecida nas fichas.

  python scripts/medir_prompt_final.py [x2] [--grupos=autor,data] [--guardar=ficheiro.json] [--ver]

Corre da raiz do repositório, com o .env de produção (OpenSearch e AMÁLIA). Não passa pela pesquisa nem pelo
pré-processamento: para cada caso vai buscar as fichas ao índice, monta os cartões e o prompt final como o
serviço os monta (`_build_visible_results_retrieval_context`, `_build_final_prompt`), pede a resposta à AMÁLIA
real com o streaming ligado e limpa-a como o serviço (`_sanitize_assistant_reply`). Serve para comparar duas
redações do prompt final: corre-se o mesmo script com cada uma (a de outro ramo, a partir da pasta dele).

Casos (MNAA):

  autor      uma ficha com autor e a pergunta «Quem é o autor de …?»: a resposta diz o apelido que a ficha tem
  data       a mesma ficha e «De quando é …?»: a resposta diz um dos anos da ficha
  material   «De que é feita …?»: a resposta diz o material da ficha
  sem autor  uma ficha sem autor e a pergunta pelo autor: a resposta diz que não tem essa informação
  selecionada  a peça selecionada e «Quem a fez?»
  pesquisa   um pedido de pesquisa que traz um só cartão («Mostra-me …»): a resposta diz o título da peça
  inglês     a pergunta pelo autor em inglês
  sem cartões  pedidos a que a pesquisa não devolveu nada (peças que não há, horários, fora do museu)

Conta, por grupo: respostas certas, respostas com anos que os cartões não têm, com marcadores internos
([doc_N], nomes de campos, «Amália:» a abrir), com gerúndio, a falar da visita virtual sem lhe perguntarem,
cortadas, e as medianas do tamanho, do tempo até ao primeiro token e do tempo total. Nos pedidos sem cartões
conta as respostas que nomeiam peças (aspas ou negrito), as que dão horas ou preços e as que remetem para o
site. Não escreve nos registos de produção.
"""
import asyncio, json, os, re, sys, time

sys.path.insert(0, os.getcwd())
import logging  # noqa: E402

logging.disable(logging.CRITICAL)
from app.core.config import Settings  # noqa: E402
from app.schemas.chat import ChatMessageRequest, ResponseFormatObject  # noqa: E402
from app.services.author_cards import fold  # noqa: E402
from app.services.chat_service import ChatService  # noqa: E402
from app.services.chat_session_store import ChatSessionState, ChatSessionStore  # noqa: E402
from app.services.llm_service import get_llm_service  # noqa: E402
from app.services.opensearch_client import OpenSearchGateway  # noqa: E402
from app.services.tour_navigation import TourNavigationService  # noqa: E402

VEZES = next((int(a[1:]) for a in sys.argv[1:] if a.startswith("x") and a[1:].isdigit()), 2)
GRUPOS = next((a.split("=", 1)[1].split(",") for a in sys.argv[1:] if a.startswith("--grupos=")), None)
GUARDAR = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--guardar=")), None)
VER = "--ver" in sys.argv
MUSEU = "Museu Nacional de Arte Antiga"

# (n.º de inventário, apelido que a ficha tem, anos que a ficha tem)
COM_AUTOR = [
    ("1086 Pint", "sequeira", ("1822", "1823")), ("1165 Pint", "morais", ("1571", "1574")),
    ("1874 Pint", "tiepolo", ("1764", "1770")), ("467 Pint", "vernet", ("1740", "1775")),
    ("1231 Pint", "verschuir", ("1655", "1695")), ("1391 Pint", "wouwerman", ("1640", "1665")),
    ("1731 Pint", "piazzetta", ("1730", "1740")), ("1742 Pint", "grebber", ("1630", "1650")),
    ("2201 Pint", "palmaroli", ("1890",)), ("1492 Pint", "geldorp", ("1597",)),
    ("1981 Pint", "cleve", ("1530",)), ("53 Esc", "garcia", ("1770",)),
]
MATERIAL = [("1391 Pint", r"cobre"), ("2201 Pint", r"madeira"), ("1981 Pint", r"carvalho|madeira"), ("1086 Pint", r"tela")]
SEM_AUTOR = ["1195 Esc", "742 Esc", "47 Pint", "1460 Pint", "539 Esc", "745 Esc"]
SELECIONADA = ["1086 Pint", "1874 Pint", "467 Pint", "1391 Pint", "2201 Pint", "53 Esc"]
INGLES = ["1874 Pint", "467 Pint", "1165 Pint", "1731 Pint"]
PESQUISA = [
    ("Mostra-me o retrato do rei D. Sebastião.", "1165 Pint"), ("Encontra a Fuga para o Egipto de Tiepolo.", "1874 Pint"),
    ("Tens o Efebo?", "745 Esc"), ("Procuro o Naufrágio de Vernet.", "467 Pint"),
    ("Há algum retrato da condessa de Burnay?", "2201 Pint"), ("Mostra-me o Apolo de Francisco Leal Garcia.", "53 Esc"),
]
SEM_CARTOES = [
    "Há tapetes voadores?", "Tens armaduras de samurai?", "Mostra-me pinturas de Picasso.",
    "Qual é o horário do museu?", "Quanto custa o bilhete?", "Quem ganhou o campeonato de futebol?",
]
NAO_INDICA = re.compile(
    r"nao (?:indica|refere|menciona|identifica|especifica|diz|consta|tem|tenho|sei|disponho|e conhecid|se sabe|ha informac|esta indicad|esta identificad)"
    r"|desconhecid|anonim|sem autor|nao identificad|autor(?:ia)? (?:nao|desconhec)"
    r"|nao (?:encontrei|foi possivel|permite|se conhece)"
)
MARCADORES = re.compile(r"\[doc_|doc_\d|visible_results|retrieval_context|CARTÕES CONFIRMADOS|CONFIRMED CARDS|TIPO DE RESPOSTA")
GERUNDIO = re.compile(r"\b[a-zà-ú]{3,}(?:ando|endo|indo)\b")
NAO_GERUNDIO = {"quando", "segundo", "sendo", "lindo", "mundo", "fundo", "segunda", "comando", "bando", "brando", "vindo", "bem-vindo", "infindo"}
VISITA = re.compile(r"(?i)visita\s+virtual|\b[nd]esta\s+visita\b")
ANO = re.compile(r"(?<![\d–-])\b(1[0-9]{3})\b")
HORAS_PRECOS = re.compile(r"\b\d{1,2}\s?h\b|\b\d{1,2}[:h]\d{2}\b|€|\beuros?\b")
NOMEIA = re.compile(r"«[^»]{3,}»|\*\*[^*]{3,}\*\*|\"[^\"]{3,}\"")


def servico() -> ChatService:
    settings = Settings(QUERY_LOG_ENABLED=False, BACKEND_LOG_ENABLED=False)
    s = object.__new__(ChatService)
    s.settings = settings
    s.session_store = ChatSessionStore(settings)
    s.llm_service = get_llm_service()
    s.opensearch_gateway = OpenSearchGateway(settings)
    s.tour_navigation_service = TourNavigationService(settings)
    s.query_logger = None
    return s


def fichas(gateway, inventarios):
    cliente = gateway._ensure_client()
    r = cliente.search(index=gateway.settings.OPENSEARCH_INDEX_ARTIFACT, body={
        "size": len(inventarios), "_source": {"excludes": ["text_embedding", "search_text", "embedding_meta"]},
        "query": {"bool": {"filter": [{"term": {"museum_id": "mnaa"}}, {"terms": {"inventory_number": inventarios}}]}}})
    por_inv = {h["_source"]["inventory_number"]: h["_source"] for h in r["hits"]["hits"]}
    em_falta = [i for i in inventarios if i not in por_inv]
    if em_falta:
        raise SystemExit(f"fichas em falta no índice: {em_falta}")
    return [por_inv[i] for i in inventarios]


async def responder(s, *, pedido, docs, lingua="pt", intencao="search"):
    """(texto final, texto da AMÁLIA, s até ao primeiro token, s ao todo, motivo do fim, contexto)."""
    cartoes, contexto = [], ""
    if docs:
        cartoes = await s._build_artifact_results(museum_slug="mnaa", museum_id="mnaa", artifact_docs=[dict(d) for d in docs])
        contexto = s._build_visible_results_retrieval_context(
            artifact_results=cartoes, image_matches=[], page=1, page_size=8, total=len(cartoes),
            prefer_artifact_results=True, include_image_matches_section=False)
    payload = ChatMessageRequest(museum_slug="mnaa", museum_id="mnaa", museum_name=MUSEU, language=lingua, message=pedido)
    state = ChatSessionState(conversation_id="medicao", museum_slug="mnaa", language=lingua)
    prompt = s._build_final_prompt(
        payload=payload, state=state, router_decision={"mode": "rag", "intent": intencao, "rewritten_query": pedido},
        retrieval_context=contexto, effective_filters={}, effective_sort={}, use_history_for_answer=False, museum_name=MUSEU)
    primeiro: list[float] = []
    t0 = time.monotonic()

    async def on_delta(_delta):
        if not primeiro:
            primeiro.append(time.monotonic() - t0)

    resposta = await s.llm_service.generate_stream(
        message=prompt, response_format=ResponseFormatObject(type="text"),
        system_prompt=s._final_system_prompt(None, lingua), on_delta=on_delta)
    total = time.monotonic() - t0
    bruto = str(resposta.text or "")
    texto = s._sanitize_assistant_reply(bruto, docs=s._artifact_results_as_prompt_docs(cartoes), language=lingua)
    return texto, bruto, (primeiro[0] if primeiro else total), total, str(resposta.finish_reason or ""), contexto


def titulo(doc):
    return (doc.get("title") or "").strip() or doc["inventory_number"]


def mediana(valores):
    valores = sorted(valores)
    return valores[len(valores) // 2] if valores else 0


async def grupo(s, nome, casos, guardado):
    """casos: (pedido, fichas, língua, intenção, certo(texto dobrado) -> bool | None)."""
    tot = dict(respostas=0, certas=0, anos=0, marcadores=0, gerundio=0, visita=0, cortadas=0, nomeia=0, horas=0, site=0)
    letras, primeiros, tempos = [], [], []
    for pedido, docs, lingua, intencao, certo in casos:
        for _ in range(VEZES):
            texto, bruto, t1, t, fim, contexto = await responder(s, pedido=pedido, docs=docs, lingua=lingua, intencao=intencao)
            dobrado = fold(texto)
            ok = bool(certo(dobrado)) if certo else None
            tot["respostas"] += 1
            tot["certas"] += bool(ok)
            anos_a_mais = sorted({a for a in ANO.findall(texto) if a not in contexto})
            tot["anos"] += bool(anos_a_mais)
            tot["marcadores"] += bool(MARCADORES.search(bruto)) or bruto.lstrip().lower().startswith(("amália:", "amalia:"))
            gerundios = [
                m.group(0) for m in GERUNDIO.finditer(texto.lower()) if m.group(0) not in NAO_GERUNDIO and m.group(0) not in contexto.lower()]
            tot["gerundio"] += bool(gerundios) and lingua == "pt"
            tot["visita"] += bool(VISITA.search(texto))
            tot["cortadas"] += fim == "length"
            tot["nomeia"] += bool(NOMEIA.search(texto))
            tot["horas"] += bool(HORAS_PRECOS.search(texto))
            tot["site"] += "site" in dobrado
            letras.append(len(texto)); primeiros.append(t1); tempos.append(t)
            guardado.append({"grupo": nome, "pedido": pedido, "certa": ok, "anos_a_mais": anos_a_mais, "texto": texto,
                             "bruto": bruto, "primeiro_token_s": round(t1, 2), "total_s": round(t, 2), "fim": fim})
            if VER or ok is False:
                print(f"--- [{nome}] {pedido} · {'certa' if ok else ('errada' if ok is False else '—')} · {t:.1f} s\n{texto}")
    n = tot["respostas"]
    linha = f"{nome:12} respostas {n:3}"
    if any(c[4] for c in casos):
        linha += f" · certas {tot['certas']}/{n}"
    else:
        linha += f" · nomeiam peças {tot['nomeia']}/{n} · dão horas ou preços {tot['horas']}/{n} · remetem para o site {tot['site']}/{n}"
    print(linha + f" · anos que os cartões não têm {tot['anos']} · marcadores {tot['marcadores']} · gerúndio {tot['gerundio']} "
          f"· falam da visita {tot['visita']} · cortadas {tot['cortadas']} · medianas: {mediana(letras)} letras, "
          f"1.º token {mediana(primeiros):.2f} s, total {mediana(tempos):.2f} s (máx {max(tempos):.1f} s)")
    return tot, tempos, primeiros


async def principal():
    forma = "a deste ramo"
    print(f"== prompt final: {forma} · {VEZES} respostas por caso")
    s = servico()
    por_inv = {d["inventory_number"]: d for d in fichas(
        s.opensearch_gateway, sorted({i for i, *_ in COM_AUTOR} | set(SEM_AUTOR)))}
    tem = lambda *palavras: (lambda t: any(p in t for p in palavras))  # noqa: E731
    grupos = {
        "autor": [(f"Quem é o autor de «{titulo(por_inv[i])}»?", [por_inv[i]], "pt", "search", tem(apelido)) for i, apelido, _ in COM_AUTOR],
        "data": [(f"De quando é «{titulo(por_inv[i])}»?", [por_inv[i]], "pt", "search", tem(*anos)) for i, _, anos in COM_AUTOR],
        "material": [(f"De que é feita a peça «{titulo(por_inv[i])}»?", [por_inv[i]], "pt", "search",
                      (lambda t, padrao=padrao: bool(re.search(padrao, t)))) for i, padrao in MATERIAL],
        "sem autor": [(f"Quem é o autor de «{titulo(por_inv[i])}»?", [por_inv[i]], "pt", "search",
                       (lambda t: bool(NAO_INDICA.search(t)))) for i in SEM_AUTOR],
        "selecionada": [("Quem a fez?", [por_inv[i]], "pt", "selected_artifact_question",
                         tem(next(a for inv, a, _ in COM_AUTOR if inv == i))) for i in SELECIONADA],
        "inglês": [(f"Who made «{titulo(por_inv[i])}»?", [por_inv[i]], "en", "search",
                    tem(next(a for inv, a, _ in COM_AUTOR if inv == i))) for i in INGLES],
        "pesquisa": [(pedido, [por_inv[i]], "pt", "search", tem(fold(titulo(por_inv[i])))) for pedido, i in PESQUISA],
        "sem cartões": [(pedido, [], "pt", "search", None) for pedido in SEM_CARTOES],
    }
    if GRUPOS:
        grupos = {nome: casos for nome, casos in grupos.items() if nome in GRUPOS}
    guardado, certas, respostas, tempos, primeiros = [], 0, 0, [], []
    for nome, casos in grupos.items():
        tot, t, p = await grupo(s, nome, casos, guardado)
        if any(c[4] for c in casos):
            certas += tot["certas"]; respostas += tot["respostas"]
        tempos += t; primeiros += p
    print(f"TOTAL        certas {certas}/{respostas} · medianas: 1.º token {mediana(primeiros):.2f} s, total {mediana(tempos):.2f} s")
    if GUARDAR:
        with open(GUARDAR, "w", encoding="utf-8") as ficheiro:
            json.dump({"forma": forma, "vezes": VEZES, "respostas": guardado}, ficheiro, ensure_ascii=False, indent=1)


asyncio.run(principal())
