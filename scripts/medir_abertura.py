"""Mede o texto de abertura das respostas com cartões (o rascunho do pré-processamento), com pedidos reais.

  python scripts/medir_abertura.py [reais=150] [--ver] [--guardar=ficheiro.json] [--registo=backend_queries.jsonl]

Corre da raiz do repositório, com o .env de produção (OpenSearch e o modelo de pré-processamento). Para cada
um dos últimos N pedidos diferentes do MNAA em logs/production/backend_queries.jsonl (ou --registo=) que
mostraram dois cartões ou mais, vai buscar as fichas dos cartões mostrados na altura e pede a abertura como o
chat a pede (ChatService._draft_opening quando existe; senão build_draft_opening_prompt). A pesquisa não corre:
os cartões são os que o registo guardou.

Conta as aberturas que negam («Não temos…», «Não há…») apesar de haver cartões, as que saem vazias e o
tamanho. As que negam vão escritas, para ver à mão. Serve para repetir a medição quando muda o modelo ou a
redação da abertura (app/prompts/chat_prompts.py). Não escreve nos registos de produção.
"""
import ast, asyncio, json, os, re, sys, time

sys.path.insert(0, os.getcwd())
import logging  # noqa: E402

logging.disable(logging.CRITICAL)
from app.core.config import Settings  # noqa: E402
from app.prompts.chat_prompts import build_draft_opening_prompt  # noqa: E402
from app.services.chat_service import ChatService  # noqa: E402
from app.services.llm_service import get_preprocess_llm_service  # noqa: E402
from app.services.opensearch_client import OpenSearchGateway  # noqa: E402

VER = "--ver" in sys.argv
GUARDAR = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--guardar=")), None)
REGISTO = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--registo=")), "logs/production/backend_queries.jsonl")
REAIS = next((int(a.split("=", 1)[1]) for a in sys.argv[1:] if a.startswith("reais=")), 150)
# uma abertura que diz que não há o que foi pedido
NEGA = re.compile(r"\b(n[aã]o (temos|h[aá]|tem|encontr\w+|existem?|disp\w+|possu\w+)|nenhum\w*|sem (pe[cç]as|resultados))\b", re.I)


def pedidos_reais(n):
    """Os últimos n pedidos diferentes com dois cartões ou mais: [(pedido, [ids das peças mostradas])]."""
    vistos, ordem = {}, []
    with open(REGISTO, encoding="utf-8", errors="replace") as f:
        for linha in f:
            try:
                e = json.loads(linha)
            except ValueError:
                continue
            m = str(e.get("raw_query") or "").strip()
            if e.get("museum_slug") != "mnaa" or not m or len(m) > 200 or e.get("fast_path"):
                continue
            if str(e.get("retrieval_mode") or "") in ("image", "model", "anchored_similarity"):
                continue
            mostradas = e.get("shown_artifacts")
            if isinstance(mostradas, str):
                try:
                    mostradas = ast.literal_eval(mostradas)
                except (ValueError, SyntaxError):
                    mostradas = None
            ids = [str(a.get("artifact_id") or "") for a in (mostradas or []) if isinstance(a, dict) and a.get("artifact_id")]
            if len(ids) < 2:
                continue
            if m in vistos:
                ordem.remove(m)
            vistos[m] = (str(e.get("resolved_query") or m), ids[:8])
            ordem.append(m)
    return [(m, *vistos[m]) for m in ordem[-n:]]


async def principal():
    s = object.__new__(ChatService)
    s.settings = Settings(QUERY_LOG_ENABLED=False, BACKEND_LOG_ENABLED=False)
    s.preprocess_llm_service = get_preprocess_llm_service()
    s.opensearch_gateway = OpenSearchGateway(s.settings)
    semaforo = asyncio.Semaphore(4)

    async def uma(pedido, resolvido, ids):
        async with semaforo:
            docs = await s.opensearch_gateway.fetch_artifacts_by_ids(museum_slug="mnaa", museum_id="mnaa", artifact_ids=ids, top_k=len(ids))
            por_id = {str(d.get("artifact_id")): d for d in docs}
            docs = [{k: v for k, v in por_id[i].items() if k != "in_tour"} for i in ids if i in por_id]
            if len(docs) < 2:
                return None
            fichas = s._format_docs_compact(docs=docs)
            t0 = time.monotonic()
            if hasattr(s, "_draft_opening"):
                abertura, info = await s._draft_opening(user_message=resolvido, cards_text=fichas, language="pt")
            else:
                abertura = await s._draft_ask(
                    build_draft_opening_prompt(user_message=resolvido, cards=fichas, language="pt"),
                    "abertura", 150, clean=lambda value: s._without_gerund(s._draft_sentence(value, limit=300)),
                )
                info = {}
            return {"pedido": pedido, "resolvido": resolvido, "abertura": abertura or "", "info": info, "segundos": round(time.monotonic() - t0, 2),
                    "titulos": [str(d.get("title") or "")[:40] for d in docs], "fichas": fichas}

    lista = pedidos_reais(REAIS)
    res = [r for r in await asyncio.gather(*(uma(*caso) for caso in lista)) if r]
    negam = [r for r in res if NEGA.search(r["abertura"])]
    vazias = [r for r in res if not r["abertura"]]
    palavras = sorted(len(r["abertura"].split()) for r in res if r["abertura"])
    tempos = sorted(r["segundos"] for r in res)
    print(f"pedidos reais com dois cartões ou mais: {len(res)} · aberturas que negam: {len(negam)} · vazias: {len(vazias)} · "
          f"pedidas outra vez: {sum(1 for r in res if r['info'].get('asked_again'))} · "
          f"palavras (mediana {palavras[len(palavras) // 2] if palavras else 0}, máx {palavras[-1] if palavras else 0}) · "
          f"tempo mediana {tempos[len(tempos) // 2] if tempos else 0} s")
    for r in (res if VER else negam):
        print(f"   {r['pedido']!r} → {r['abertura']!r}   [{'; '.join(r['titulos'][:4])}]")
    if GUARDAR:
        json.dump(res, open(GUARDAR, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("guardado em", GUARDAR)


asyncio.run(principal())
