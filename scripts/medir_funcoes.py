"""Mede o que o chat faz a cada mensagem antes da pesquisa: segue para a pesquisa ou responde sem ela
(listagem do que existe, contagem, informação prática, conversa), e que função o modelo escolheu.

  python scripts/medir_funcoes.py [listagens] [normais] [reais=200] [--ver] [--guardar=ficheiro.json] [--registo=backend_queries.jsonl]

Corre da raiz do repositório, com o .env de produção (OpenSearch e os modelos). Sem argumentos mede tudo.
Cada mensagem passa pelo serviço do chat como em produção (regras, leitura do pedido, escolha da função);
a pesquisa não corre: quando a mensagem lá chega, conta como «pesquisa». Casos:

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
from app.schemas.chat import ChatMessageRequest  # noqa: E402
from app.services.catalogue_analytics import LISTING_FACETS  # noqa: E402
from app.services.chat_service import ChatService  # noqa: E402
from app.services.chat_session_store import ChatSessionStore  # noqa: E402
from app.services.llm_service import get_llm_service, get_preprocess_llm_service  # noqa: E402
from app.services.opensearch_client import OpenSearchGateway  # noqa: E402
from app.services.tour_navigation import TourNavigationService  # noqa: E402
from tests import listing_request_cases as casos  # noqa: E402

VER = "--ver" in sys.argv
GUARDAR = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--guardar=")), None)
REGISTO = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--registo=")), "logs/production/backend_queries.jsonl")
REAIS = next((int(a.split("=", 1)[1]) for a in sys.argv[1:] if a.startswith("reais=")), None)
PARTES = [a for a in sys.argv[1:] if a in ("listagens", "normais")]
if not PARTES and REAIS is None:
    PARTES, REAIS = ["listagens", "normais"], 200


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
