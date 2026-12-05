"""Repete os pedidos reais de pré-processamento guardados no registo e compara a resposta de agora com a de então.

  python scripts/medir_passos_com_pedidos_reais.py extrair [registos…] [--saida=ficheiro.json] [--modelo=Qwen]
  python scripts/medir_passos_com_pedidos_reais.py comparar ficheiro.json [--passos=a,b] [--max=60] [--ver] [--como-foi]

Corre da raiz do repositório, com o .env de produção. Com BACKEND_RAG_DEBUG_LLM_IO ligada, o registo guarda o
prompt e a resposta de cada chamada a um modelo (rag.llm_call). «extrair» junta as chamadas distintas, por passo
(por omissão as de ~/.amalia_backend.log e de logs/archive; --modelo fica só com as respondidas por esse modelo).
«comparar» refaz cada pedido com o prompt que o repositório tem agora (tira do prompt guardado a mensagem do
visitante, a conversa, os cartões) e manda-o ao modelo de pré-processamento de agora; conta em quantos a
resposta diz o mesmo que a guardada. É a maneira de saber o que muda num passo quando se troca de modelo ou de
redação, sem anotar respostas certas à mão. A resposta guardada não é a verdade: é a referência. Com --como-foi
manda o prompt guardado tal como estava (só muda o modelo); os passos que este script não sabe refazer vão
sempre assim.

Os ficheiros extraídos têm mensagens de visitantes: ficam fora do repositório. Não escreve nos registos de produção.
"""
import asyncio, glob, json, os, re, sys, time, unicodedata

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "tools", "registos"))
import logging  # noqa: E402

logging.disable(logging.CRITICAL)

# o texto livre não se compara à letra: estes passos medem-se com scripts/medir_frases_dos_cartoes.py
TEXTO_LIVRE = ("rascunho_frase", "rascunho_abertura", "resposta_final", "resposta_so_do_autor", "resposta_da_pagina_de_resultados")


def opcao(nome, omissao=None):
    return next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith(f"--{nome}=")), omissao)


def dobrar(texto) -> str:
    texto = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"[^a-z0-9]+", " ", texto).strip()


def canonico(valor):
    """A resposta sem o que não muda o que ela diz: maiúsculas, acentos, pontuação e a ordem das listas."""
    if isinstance(valor, dict):
        return {k: canonico(v) for k, v in sorted(valor.items())}
    if isinstance(valor, list):
        return sorted((canonico(v) for v in valor), key=lambda v: json.dumps(v, sort_keys=True, ensure_ascii=False))
    if isinstance(valor, str):
        return dobrar(valor)
    return valor


def ler(resposta):
    try:
        return json.loads(resposta) if isinstance(resposta, str) else resposta
    except Exception:  # noqa: BLE001
        m = re.search(r"\{.*\}", str(resposta), flags=re.S)
        try:
            return json.loads(m.group(0)) if m else None
        except Exception:  # noqa: BLE001
            return None


# ---- refazer um pedido guardado com o prompt de agora: (prompt, o que a resposta guardada diz, o que a de agora diz) ----

def _refazer_leitura(c):
    from app.prompts.query_planner_prompts import build_request_reading_prompt
    g = re.match(r"^.*?visita virtual 360° ao (?P<museu>.*?)\)\..*?\n\nCONVERSA ANTERIOR:\n(?P<conversa>.*?)\n\nMENSAGEM: (?P<mensagem>.*?)\n\nResponde só com JSON:", c["prompt"], re.S)
    if not g:
        return None
    conversa = [] if g["conversa"].strip() == "(nenhuma)" else g["conversa"].split("\n")
    diz = lambda d: {"seguimento": d.get("seguimento"), "lingua": d.get("lingua")}   # noqa: E731
    return build_request_reading_prompt(museum_name=g["museu"], history_lines=conversa, message=g["mensagem"]), diz, diz


def _refazer_reescrita(c):
    from app.prompts.query_planner_prompts import build_retrieval_query_rewrite_prompt
    g = re.search(r"\n\nuser_query: (?P<q>.*)\nactive_filters_json: (?P<f>.*)\nactive_sort_json: (?P<s>.*)\n?$", c["prompt"])
    if not g:
        return None
    diz = lambda d: d.get("lexical_query")   # noqa: E731
    return build_retrieval_query_rewrite_prompt(user_query=g["q"], filters=json.loads(g["f"]), sort=json.loads(g["s"])), diz, diz


def _refazer_seguimento(c):
    from app.prompts.query_planner_prompts import build_follow_up_resolution_prompt
    g = re.search(r"\n\nMENSAGENS_ANTERIORES:\n(?P<antes>(?:- .*\n)+)MENSAGEM_ATUAL: (?P<atual>.*)\n?$", c["prompt"])
    if not g:
        return None
    antes = [linha[2:] for linha in g["antes"].strip().split("\n")]
    diz = lambda d: d.get("resolved_query")   # noqa: E731
    return build_follow_up_resolution_prompt(current_message=g["atual"], previous_user_messages=[] if antes == ["(vazio)"] else antes), diz, diz


def _mensagem(c):
    g = re.match(r"^Mensagem de um visitante do museu:\n«(?P<m>.*?)»\n\n", c["prompt"], re.S)
    return g["m"] if g else None


def _refazer_visual(c):
    from app.prompts.query_planner_prompts import build_visual_request_prompt
    m = _mensagem(c)
    if m is None:
        return None
    return (build_visual_request_prompt(message=m),
            lambda d: str(d.get("resposta", "")).strip().upper()[:1] == "A",          # a letra A era o pedido pelo aspeto
            lambda d: dobrar(d.get("resposta")) in ("sim", "a"))


def _refazer_listagem(c):
    from app.prompts.query_planner_prompts import build_listing_guard_prompt, build_listing_request_prompt
    m = _mensagem(c)
    if m is None:
        return None
    if "A mensagem nomeia alguma coisa?" in c["prompt"]:   # a segunda pergunta: B deixava passar a listagem
        return (build_listing_guard_prompt(message=m), lambda d: str(d.get("nomeia", "")).strip().upper()[:1] == "B",
                lambda d: dobrar(d.get("geral")) == "sim")
    letra = lambda d: str(d.get("resposta", "")).strip().upper()[:1]   # noqa: E731
    return build_listing_request_prompt(message=m), letra, letra


def _refazer_cartoes(c):
    from app.prompts.chat_prompts import build_card_preselection_prompt
    g = re.match(r"^.*?\n\nCARTÕES:\n(?P<cartoes>.*)\n\nPEDIDO DO VISITANTE: (?P<pedido>.*?)\n\nIndica os cartões", c["prompt"], re.S)
    if not g:
        return None
    todos = re.findall(r"(?m)^\[(doc_\d+)\] ", g["cartoes"])

    def agora(d):
        escolhidos = set(re.findall(r"doc_\d+", json.dumps(d.get("cartoes")))) & set(todos)
        # como no serviço: num pedido por várias peças ficam todos os cartões da pesquisa
        return sorted(todos) if dobrar(d.get("pede")).startswith("varias") and escolhidos else sorted(escolhidos)

    return (build_card_preselection_prompt(cards_context=g["cartoes"], user_message=g["pedido"]),
            lambda d: sorted(set(re.findall(r"doc_\d+", json.dumps(d.get("cartoes")))) & set(todos)), agora)


REFAZER = {"leitura_do_pedido": _refazer_leitura, "reescrita_da_pesquisa": _refazer_reescrita, "resolucao_do_seguimento": _refazer_seguimento,
           "intencao_visual": _refazer_visual, "leitura_de_listagem": _refazer_listagem, "pre_selecao_dos_cartoes": _refazer_cartoes}
TOKENS = {"leitura_do_pedido": 200, "pre_selecao_dos_cartoes": 300}


def extrair():
    import amalia_logs as L

    registos = [a for a in sys.argv[2:] if not a.startswith("--")] or (
        sorted(glob.glob(os.path.join("logs", "archive", "*.log"))) + [os.path.expanduser("~/.amalia_backend.log")])
    so_modelo = opcao("modelo")
    vistos = {}
    for ficheiro in registos:
        try:
            pedidos, _ = L.load(ficheiro)
        except Exception as exc:  # noqa: BLE001
            print(f"  não se leu {ficheiro}: {exc}")
            continue
        for pedido in pedidos.values():
            for evento in pedido.events:
                d = evento.payload if evento.name == "rag.llm_call" else None
                if not isinstance(d, dict) or not isinstance(d.get("prompt"), str) or not isinstance(d.get("response"), str):
                    continue
                if so_modelo and so_modelo.casefold() not in str(d.get("model", "")).casefold():
                    continue
                vistos.setdefault((d.get("step"), d["prompt"]), {
                    "step": d.get("step"), "prompt": d["prompt"], "system_prompt": d.get("system_prompt"), "response": d["response"],
                    "response_format": d.get("response_format"), "model": d.get("model"), "ms": d.get("duration_ms")})
    saida = opcao("saida", "pedidos_reais.json")
    with open(saida, "w", encoding="utf-8") as f:
        json.dump(list(vistos.values()), f, ensure_ascii=False)
    passos = {}
    for v in vistos.values():
        passos[v["step"]] = passos.get(v["step"], 0) + 1
    print(f"{len(vistos)} chamadas distintas em {saida}: " + ", ".join(f"{k} {n}" for k, n in sorted(passos.items(), key=lambda x: -x[1])))


async def comparar():
    from app.schemas.chat import ResponseFormatObject
    from app.services.llm_service import get_preprocess_llm_service

    ficheiro = next(a for a in sys.argv[2:] if not a.startswith("--"))
    chamadas = json.load(open(ficheiro, encoding="utf-8"))
    so = opcao("passos")
    maximo = int(opcao("max", "60"))
    llm = get_preprocess_llm_service()
    print(f"modelo de agora: {llm.settings.llm_model_resolved}")
    por_passo = {}
    for c in chamadas:
        if c["step"] in TEXTO_LIVRE or (so and c["step"] not in so.split(",")):
            continue
        por_passo.setdefault(c["step"], []).append(c)
    semaforo = asyncio.Semaphore(4)

    como_foi = "--como-foi" in sys.argv

    async def uma(c):
        refeito = None if como_foi or c["step"] not in REFAZER else REFAZER[c["step"]](c)
        prompt, antes_diz, agora_diz = refeito or (c["prompt"], None, None)
        async with semaforo:
            t0 = time.monotonic()
            try:
                r = await llm.generate(message=prompt, response_format=ResponseFormatObject(type=c.get("response_format") or "json_object"),
                                       system_prompt=c.get("system_prompt"), model_override=None, max_tokens=TOKENS.get(c["step"], 160))
                agora = r.text
            except Exception as exc:  # noqa: BLE001
                agora = f"ERRO {type(exc).__name__}"
            return c, agora, (time.monotonic() - t0) * 1000, antes_diz, agora_diz

    for passo, lista in sorted(por_passo.items(), key=lambda x: -len(x[1])):
        lista = lista[:maximo]
        resultados = await asyncio.gather(*(uma(c) for c in lista))
        iguais, invalidas, tempos, diferentes, refeitos = 0, 0, [], [], 0
        for c, agora, ms, antes_diz, agora_diz in resultados:
            tempos.append(ms)
            antes, depois = ler(c["response"]), ler(agora)
            invalidas += depois is None
            refeitos += antes_diz is not None
            if antes_diz is not None and isinstance(antes, dict) and isinstance(depois, dict):
                antes, depois = antes_diz(antes), agora_diz(depois)   # o que cada resposta diz, na forma de cada redação
            if depois is not None and canonico(antes) == canonico(depois):
                iguais += 1
            else:
                diferentes.append((c, agora))
        tempos.sort()
        antes_ms = sorted(c.get("ms") or 0 for c in lista)
        print(f"{passo:28} iguais {iguais:3}/{len(lista):<3} · sem JSON {invalidas} · mediana {tempos[len(tempos) // 2]:.0f} ms"
              f" (antes {antes_ms[len(antes_ms) // 2]:.0f} ms) · {'prompt de agora' if refeitos == len(lista) else 'prompt guardado'}")
        if "--ver" in sys.argv:
            for c, agora in diferentes[:12]:
                pergunta = re.findall(r"«([^»]{1,160})»", c["prompt"])
                print(f"     · {(pergunta[-1] if pergunta else c['prompt'][-120:])!r}\n       antes: {c['response'][:200]}\n       agora: {str(agora)[:200]}")


if len(sys.argv) > 1 and sys.argv[1] == "extrair":
    extrair()
elif len(sys.argv) > 2 and sys.argv[1] == "comparar":
    asyncio.run(comparar())
else:
    print(__doc__)
