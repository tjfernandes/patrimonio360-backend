"""Mede o pedido completo dos seguimentos com o modelo de agora, pelo caminho do serviço: a leitura do pedido e,
num seguimento, a segunda pergunta (ChatService._read_request_with_llm).

  python scripts/medir_seguimentos.py [voltas] [--ver]

Corre da raiz do repositório, com o .env de produção (só o modelo de pré-processamento). Casos:
tests/follow_up_cases.py (afinação, controlo e mensagens que se percebem sozinhas) e os 16 seguimentos de
tests/request_reading_cases.py. Um pedido conta como bom quando tem as palavras pedidas e não tem as proibidas; uma
mensagem sozinha, quando volta como veio. docs/seguimentos.md. Não escreve nos registos de produção.
"""
import asyncio, os, re, sys, unicodedata

sys.path.insert(0, os.getcwd())
import logging  # noqa: E402

logging.disable(logging.CRITICAL)
from app.core.config import Settings  # noqa: E402
from app.services.chat_service import ChatService  # noqa: E402
from app.services.chat_session_store import ChatSessionState, ChatTurn  # noqa: E402
from app.services.llm_service import get_preprocess_llm_service  # noqa: E402
from tests import follow_up_cases, request_reading_cases  # noqa: E402

VOLTAS = next((int(a) for a in sys.argv[1:] if a.isdigit()), 1)
VER = "--ver" in sys.argv


def dobrar(texto) -> str:
    texto = "".join(c for c in unicodedata.normalize("NFKD", str(texto or "").casefold()) if not unicodedata.combining(c))
    return " " + re.sub(r"[^a-z0-9]+", " ", texto) + " "


def antigos():
    """Os 16 seguimentos de tests/request_reading_cases.py, no formato de tests/follow_up_cases.py."""
    out = []
    for case_id, mensagem, conversa, _i, seguimento, _l, tem, nao in request_reading_cases.CASES:
        if seguimento is not True:
            continue
        pares = [(conversa[i].split(": ", 1)[1], conversa[i + 1].split(": ", 1)[1] if i + 1 < len(conversa) else "")
                 for i in range(0, len(conversa), 2)]
        out.append((f"antigo {case_id}", "antigo", pares, mensagem,
                    [re.escape(dobrar(w).strip()) for w in tem], [re.escape(dobrar(w).strip()) for w in nao]))
    return out


GRUPOS = [("afinação", follow_up_cases.AFINACAO), ("controlo", follow_up_cases.CONTROLO),
          ("seguimentos antigos", antigos()), ("mensagens sozinhas", follow_up_cases.SOZINHAS)]


def servico_e_estado(caso):
    _id, _tipo, conversa, mensagem, _tem, _nao = caso
    service = object.__new__(ChatService)
    service.settings = Settings(QUERY_LOG_ENABLED=False, BACKEND_LOG_ENABLED=False)
    service._preprocess_llm_service = get_preprocess_llm_service()
    state = ChatSessionState(conversation_id="medir", museum_slug="mnaa")
    linhas = []
    for pedido, guia in conversa:
        cru = pedido[0] if isinstance(pedido, list) else pedido
        state.history += [ChatTurn(role="user", text=cru), ChatTurn(role="assistant", text=guia)]
        state.last_request = pedido[1] if isinstance(pedido, list) else pedido
        linhas += [f"Visitante: {cru}", f"Guia: {guia}"]
    state.history.append(ChatTurn(role="user", text=mensagem))
    service._request_reading_history = lambda _state, max_turns=6: linhas  # o guia como nos casos
    return service, state


async def um(caso, semaforo):
    async with semaforo:
        service, state = servico_e_estado(caso)
        lido = await service._read_request_with_llm(message=caso[3], state=state, museum_name="Museu Nacional de Arte Antiga")
    return lido


async def main():
    semaforo = asyncio.Semaphore(6)
    for nome, casos in GRUPOS:
        res = await asyncio.gather(*(um(c, semaforo) for c in casos for _ in range(VOLTAS)))
        maus = []
        for k, lido in enumerate(res):
            caso = casos[k // VOLTAS]
            pedido = (lido or {}).get("request") or ""
            texto = dobrar(pedido)
            if caso[1] == "sozinha":
                bom = lido is not None and dobrar(pedido) == dobrar(caso[3])
            else:
                bom = (lido is not None and all(re.search(r, texto) for r in caso[4]) and not any(re.search(r, texto) for r in caso[5]))
            if not bom:
                maus.append(f"{caso[0]:10} «{caso[3]}» → {pedido!r} (seguimento={None if lido is None else lido['follow_up']})")
            elif VER and k % VOLTAS == 0:
                print(f"      ok {caso[0]:10} «{caso[3]}» → {pedido!r}")
        print(f"{nome}: {len(res) - len(maus)}/{len(res)} bons")
        for linha in dict.fromkeys(maus):
            print("    " + linha)


asyncio.run(main())
