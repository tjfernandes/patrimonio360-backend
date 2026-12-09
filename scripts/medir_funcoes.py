"""Mede o que o chat faz a cada mensagem antes da pesquisa: segue para a pesquisa ou responde sem ela
(listagem do que existe, contagem, informação prática, conversa), e que função o modelo escolheu.

  python scripts/medir_funcoes.py [funcoes] [autores] [listagens] [normais] [reais=200] [--ver] [--guardar=ficheiro.json] [--registo=backend_queries.jsonl]

Corre da raiz do repositório, com o .env de produção (OpenSearch e os modelos). Sem argumentos mede tudo.
Cada mensagem passa pelo serviço do chat como em produção (regras, leitura do pedido, escolha da função);
a pesquisa não corre: quando a mensagem lá chega, conta como «pesquisa». Casos:

  funcoes     tests/function_choice_cases.py: a função e os campos, como o modelo os escreveu e depois de conferidos
              com a mensagem (só a escolha; o chat não corre)
  autores     tests/author_card_cases.py: o campo `author` da função dá o autor certo do museu (o filtro da pesquisa)?
              COM_AUTOR tem de dar o autor esperado; SEM_AUTOR e NAO_SO_DO_AUTOR não podem dar filtro
  listagens   tests/listing_request_cases.py, LISTAGENS e LISTAGENS_NOVAS: têm de dar a listagem certa
  normais     PEDIDOS_NORMAIS e PEDIDOS_NORMAIS_NOVOS do mesmo ficheiro: nenhum é uma listagem
  reais=N     as últimas N mensagens diferentes do MNAA em logs/production/backend_queries.jsonl (ou --registo=), com o que
              lhes foi respondido na altura (para ver à mão o que muda)

Serve para repetir a medição quando muda o modelo ou a redação de uma função (app/services/function_calls.py).
Não escreve nos registos de produção.
"""
import asyncio, json, os, sys, time
from collections import Counter

sys.path.insert(0, os.getcwd())
import logging  # noqa: E402

logging.disable(logging.CRITICAL)
from app.core.config import Settings  # noqa: E402
from app.schemas.chat import ChatMessageRequest, ResponseFormatObject  # noqa: E402
from app.services.author_cards import fold as dobrar_nome  # noqa: E402
from app.services.catalogue_analytics import LISTING_FACETS  # noqa: E402
from app.services.chat_service import ChatService  # noqa: E402
from app.services.chat_session_store import ChatSessionStore  # noqa: E402
from app.services.llm_service import get_llm_service, get_preprocess_llm_service  # noqa: E402
from app.services.opensearch_client import OpenSearchGateway  # noqa: E402
from app.services.tour_navigation import TourNavigationService  # noqa: E402
from app.services import function_calls  # noqa: E402
from tests import author_card_cases  # noqa: E402
from tests import function_choice_cases as escolhas  # noqa: E402
from tests import listing_request_cases as casos  # noqa: E402

VER = "--ver" in sys.argv
GUARDAR = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--guardar=")), None)
REGISTO = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--registo=")), "logs/production/backend_queries.jsonl")
REAIS = next((int(a.split("=", 1)[1]) for a in sys.argv[1:] if a.startswith("reais=")), None)
PARTES = [a for a in sys.argv[1:] if a in ("funcoes", "autores", "listagens", "normais")]
if not PARTES and REAIS is None:
    PARTES, REAIS = ["funcoes", "listagens", "normais"], 200
# os campos que se conferem em cada função; os que não estão nos esperados não podem vir
CAMPOS = {
    "search_artworks": ("type", "author", "century", "material", "in_tour_only"), "count_artworks": ("type", "author", "century", "material", "in_tour_only"),
    "list_values": ("field",), "get_artwork": ("title", "inventory_number"), "explain_term": ("term",), "plan_route": ("minutes", "stops"),
    "museum_info": ("topic",), "small_talk": ("kind",),
}
EXATOS = {"type", "field", "topic", "kind"}
MUSEUS = {"mnaa": "Museu Nacional de Arte Antiga", "mnsr": "Museu Nacional Soares dos Reis", "mnaz": "Museu Nacional do Azulejo",
          "mnt": "Museu Nacional do Traje", "cmag": "Casa-Museu Dr. Anastácio Gonçalves", "mj": "Museu José Malhoa"}


class _Pesquisa(Exception):
    """A mensagem chegou à pesquisa."""


class _Registo:
    def __init__(self):
        self.events = []

    async def log_event(self, event):
        self.events.append(event)


def servico() -> ChatService:
    settings = Settings(QUERY_LOG_ENABLED=False, BACKEND_LOG_ENABLED=False)
    s = object.__new__(ChatService)
    s.settings = settings
    s.session_store = ChatSessionStore(settings)
    s.llm_service = get_llm_service()
    s.preprocess_llm_service = get_preprocess_llm_service()
    s.query_logger = _Registo()
    s.opensearch_gateway = OpenSearchGateway(settings)
    s.embedding_provider = None
    s.model_retrieval_service = None
    s.tour_navigation_service = TourNavigationService(settings)
    s._reranker_service = None
    s._vl_reranker_service = None
    return s


async def uma(s, mensagem, semaforo):
    """O que o chat faz a esta mensagem: (destino, pormenor, função escolhida, segundos)."""
    async with semaforo:
        escolha = {}
        local = object.__new__(ChatService)
        local.__dict__.update(s.__dict__)
        local.query_logger = _Registo()

        async def _retrieve_context(**_kw):
            raise _Pesquisa()

        local._retrieve_context = _retrieve_context
        if hasattr(ChatService, "_choose_function"):
            async def _choose_function(**kw):
                chamada = await ChatService._choose_function(local, **kw)
                escolha["funcao"] = chamada.as_log() if chamada is not None else None
                return chamada

            local._choose_function = _choose_function
        pedido = ChatMessageRequest(museum_slug="mnaa", museum_id="mnaa", museum_name="Museu Nacional de Arte Antiga", language="pt", message=mensagem)
        t0 = time.monotonic()
        try:
            resposta = await local.handle_message(pedido)
        except _Pesquisa:
            return "pesquisa", "", escolha.get("funcao"), time.monotonic() - t0
        except Exception as exc:  # noqa: BLE001
            return "erro", f"{type(exc).__name__}: {exc}"[:120], escolha.get("funcao"), time.monotonic() - t0
        evento = next((e for e in reversed(local.query_logger.events) if e.get("event_type") == "backend_query"), {})
        destino = str(evento.get("fast_path") or evento.get("retrieval_mode") or resposta.model_hint or "outro")
        pormenor = ""
        if destino == "catalogue_listing":
            pedido_guardado = json.dumps(evento, ensure_ascii=False, default=str)
            pormenor = next((f.key for f in LISTING_FACETS.values() if f'"facet": "{f.key}"' in pedido_guardado), "")
        return destino, pormenor or (resposta.reply or "")[:90], escolha.get("funcao"), time.monotonic() - t0


def erros_dos_campos(funcao, args, esperados):
    """O que não bate certo nos campos de uma chamada (lista vazia: tudo certo)."""
    dobrar = function_calls.fold
    erros = []
    for campo in CAMPOS.get(funcao, ()):
        veio, quer = args.get(campo), esperados.get(campo)
        if campo == "in_tour_only" and dobrar(str(veio)) in ("false", "0", "nao"):
            veio = None
        if isinstance(quer, (tuple, list)):
            if veio is not None and quer[1] is not None and dobrar(str(veio)) != dobrar(str(quer[1])):
                erros.append(f"{campo} errado ({veio})")
        elif quer is None:
            if veio is not None:
                erros.append(f"{campo} a mais ({veio})")
        elif veio is None:
            erros.append(f"falta {campo}")
        elif quer is True:
            if dobrar(str(veio)) not in ("true", "1", "sim"):
                erros.append(f"{campo} errado ({veio})")
        elif isinstance(quer, int):
            if "".join(ch for ch in str(veio) if ch.isdigit()) != str(quer):
                erros.append(f"{campo} errado ({veio})")
        else:
            valor = dobrar(str(veio))
            certo = valor == dobrar(quer) if campo in EXATOS else any(dobrar(alt) in valor for alt in quer.split("|"))
            if not certo:
                erros.append(f"{campo} errado ({veio})")
    return erros


async def escolha_de(s, mensagem, semaforo, museu="mnaa"):
    """A escolha do modelo para uma mensagem: (nome e campos como os escreveu, chamada conferida, texto, segundos)."""
    async with semaforo:
        categorias = function_calls.usable_categories(await s._museum_categories(museum_slug=museu, museum_id=museu))
        t0 = time.monotonic()
        try:
            resposta = await s.preprocess_llm_service.generate(
                step="escolha_da_funcao",
                message=function_calls.build_function_choice_prompt(message=mensagem, museum_name=MUSEUS.get(museu, "museu")),
                response_format=ResponseFormatObject(type="text"),
                system_prompt=None, model_override=None, max_tokens=200, tools=function_calls.build_tools(categorias),
            )
            texto = str(resposta.text or "")
        except Exception as exc:  # noqa: BLE001
            texto = f"(erro: {exc})"
        return function_calls.parse_call(texto), function_calls.read_call(texto, message=mensagem, categories=categorias), texto, time.monotonic() - t0


def mensagens_reais(n):
    vistas, ordem = {}, []
    with open(REGISTO, encoding="utf-8", errors="replace") as f:
        for linha in f:
            try:
                e = json.loads(linha)
            except ValueError:
                continue
            m = str(e.get("raw_query") or "").strip()
            if e.get("museum_slug") != "mnaa" or not m or len(m) > 200 or str(e.get("retrieval_mode") or "") in ("image", "model", "anchored_similarity"):
                continue
            if m in vistas:
                ordem.remove(m)
            vistas[m] = str(e.get("fast_path") or e.get("retrieval_mode") or "")
            ordem.append(m)
    return [(m, vistas[m]) for m in ordem[-n:]]


async def principal():
    s, semaforo, registo = servico(), asyncio.Semaphore(4), []

    async def correr(grupo, lista, esperado=None):
        res = await asyncio.gather(*(uma(s, m, semaforo) for m in lista))
        for i, (m, (destino, pormenor, funcao, dt)) in enumerate(zip(lista, res)):
            registo.append({"grupo": grupo, "mensagem": m, "destino": destino, "pormenor": pormenor, "funcao": funcao, "segundos": round(dt, 2),
                            "esperado": esperado[i] if esperado else None})
        return res

    if "funcoes" in PARTES:
        for nome in ("VARIADOS", "PESQUISA_NOVOS", "OUTRAS_NOVOS", "PECAS", "TERMOS", "PERIODOS"):
            lista = getattr(escolhas, nome)
            res = await asyncio.gather(*(escolha_de(s, m, semaforo) for m, _, _ in lista))
            funcao_certa = campos_certos = aceite = aceite_certos = 0
            linhas = []
            for (m, esperada, esperados), (escrita, conferida, texto, dt) in zip(lista, res):
                nome_escrito, args_escritos = escrita if escrita else (None, {})
                erros = [f"função {nome_escrito or 'sem função'}"] if nome_escrito != esperada else erros_dos_campos(esperada, args_escritos, esperados)
                funcao_certa += nome_escrito == esperada
                campos_certos += not erros
                depois = None
                if conferida is not None and conferida.name == esperada:
                    aceite += 1
                    depois = erros_dos_campos(esperada, conferida.args, esperados)
                    aceite_certos += not depois
                registo.append({"grupo": f"funcoes:{nome}", "mensagem": m, "esperada": esperada, "esperados": esperados, "escrita": escrita,
                                "conferida": conferida.as_log() if conferida else None, "erros": erros, "erros_depois": depois, "texto": texto,
                                "segundos": round(dt, 2), "destino": "", "funcao": conferida.as_log() if conferida else None})
                if erros or depois or VER:
                    linhas.append(f"   {m!r} → {nome_escrito} {args_escritos} · como veio: {erros or 'certo'} · conferida: "
                                  f"{(conferida.as_log() if conferida else None)} {depois if depois is not None else ''}")
            print(f"{nome} ({len(lista)}): função certa {funcao_certa} · função e campos certos como o modelo escreveu {campos_certos} · "
                  f"aceite pelo backend com a função certa {aceite}, e com os campos certos {aceite_certos}")
            print("\n".join(linhas))
    if "autores" in PARTES:
        async def autor_de(museu, mensagem):
            escrita, conferida, _texto, dt = await escolha_de(s, mensagem, semaforo, museu)
            ambito = await s._function_scope(conferida, message=mensagem, museum_slug=museu, museum_id=museu)
            return escrita, conferida, ambito["author"] if ambito["author_only"] else None, dt

        for nome in ("COM_AUTOR", "SEM_AUTOR", "NAO_SO_DO_AUTOR"):
            lista = getattr(author_card_cases, nome)
            res = await asyncio.gather(*(autor_de(caso[0], caso[1]) for caso in lista))
            com_campo = com_filtro = certo = 0
            linhas = []
            for caso, (escrita, conferida, grupo, dt) in zip(lista, res):
                campo = (conferida.args.get("author") if conferida is not None and conferida.name == "search_artworks" else None)
                com_campo += bool(campo)
                com_filtro += grupo is not None
                esperado = caso[2] if len(caso) > 2 else None
                bate = grupo is not None and esperado is not None and all(p in dobrar_nome(grupo.name).split() for p in dobrar_nome(esperado).split())
                certo += bate
                registo.append({"grupo": f"autores:{nome}", "museu": caso[0], "mensagem": caso[1], "esperado": esperado, "escrita": escrita,
                                "campo": campo, "autor": grupo.name if grupo else None, "segundos": round(dt, 2), "destino": "",
                                "funcao": conferida.as_log() if conferida else None})
                if VER or (grupo is not None) != (nome == "COM_AUTOR") or (nome == "COM_AUTOR" and not bate):
                    linhas.append(f"   [{caso[0]}] {caso[1]!r} → {escrita[0] if escrita else None} author={campo!r} → filtro: {grupo.name if grupo else None}")
            print(f"{nome} ({len(lista)}): campo author aceite {com_campo} · filtro pelo autor {com_filtro}" + (f" · autor certo {certo}" if nome == "COM_AUTOR" else ""))
            print("\n".join(linhas))
    if "listagens" in PARTES:
        for nome, lista in (("listagens (afinação)", casos.LISTAGENS), ("listagens (novas)", casos.LISTAGENS_NOVAS)):
            chaves = [LISTING_FACETS[letra].key for _, letra in lista]
            res = await correr(nome, [m for m, _ in lista], chaves)
            # as épocas respondem-se pela contagem por século, que é outra saída com a mesma resposta
            certas = [(d == "catalogue_listing" and p == k) or (k == "centuries" and d == "catalogue_analytics") for (d, p, _, _), k in zip(res, chaves)]
            print(f"{nome}: a listagem certa em {sum(certas)}/{len(lista)}")
            for (m, _), (d, p, f, _), k, ok in zip(lista, res, chaves, certas):
                if not ok or VER:
                    print(f"   {'ok ' if ok else 'ERR'} {m!r} → {d} {p!r} (esperada {k}) · função {f}")
    if "normais" in PARTES:
        for nome, lista in (("pedidos normais (afinação)", casos.PEDIDOS_NORMAIS), ("pedidos normais (novos)", casos.PEDIDOS_NORMAIS_NOVOS)):
            res = await correr(nome, list(lista))
            destinos = Counter(d for d, _, _, _ in res)
            print(f"{nome}: {len(lista)} · seguem para a pesquisa {destinos['pesquisa']} · listagem {destinos['catalogue_listing']} · " +
                  " · ".join(f"{d} {n}" for d, n in destinos.most_common() if d not in ("pesquisa", "catalogue_listing")))
            for m, (d, p, f, _) in zip(lista, res):
                if d != "pesquisa" or VER:
                    print(f"   {m!r} → {d} {p!r} · função {f}")
    if REAIS:
        reais = mensagens_reais(REAIS)
        res = await correr("reais", [m for m, _ in reais], [antes for _, antes in reais])
        destinos = Counter(d for d, _, _, _ in res)
        print(f"mensagens reais: {len(reais)} · " + " · ".join(f"{d} {n}" for d, n in destinos.most_common()))
        for (m, antes), (d, p, f, _) in zip(reais, res):
            if d != "pesquisa" or VER:
                print(f"   {m!r} → {d} {p!r} (na altura: {antes}) · função {f}")
    tempos = sorted(r["segundos"] for r in registo)
    funcoes = Counter((r["funcao"] or {}).get("name") or "sem função" for r in registo if r["destino"] != "erro")
    print(f"tempo por mensagem até à pesquisa: mediana {tempos[len(tempos) // 2]:.2f} s, máx {tempos[-1]:.2f} s · funções: " +
          ", ".join(f"{k} {v}" for k, v in funcoes.most_common()))
    if GUARDAR:
        with open(GUARDAR, "w", encoding="utf-8") as saida:
            json.dump(registo, saida, ensure_ascii=False, indent=1)
        print(f"guardado em {GUARDAR}")


asyncio.run(principal())
