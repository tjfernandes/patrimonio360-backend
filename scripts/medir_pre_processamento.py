"""Mede os passos de pré-processamento que têm casos anotados, com o modelo de agora e os prompts do repositório.

  python scripts/medir_pre_processamento.py [leitura] [listagens] [autor] [visual] [--ver]

Corre da raiz do repositório, com o .env de produção. Sem argumentos mede tudo. Casos:

  leitura     tests/request_reading_cases.py: seguimento, língua e as palavras que o pedido reescrito tem de ter
  listagens   tests/listing_request_cases.py: a letra da listagem, os pedidos normais que não o são, e a salvaguarda
  autor       tests/author_card_cases.py: as palavras são o nome de um artista? o visitante quer só as obras dele?
              (os casos «sem autor» e «não só do autor» que dizem um nome levam aqui esse nome à mão)
  visual      tests/visual_intent_cases.py: o pedido é pelo aspeto?

O autor da peça em foco, a peça implícita e a escolha pelo aspeto têm scripts próprios (medir_autor_da_peca.py,
medir_peca_implicita.py, medir_escolha_visual.py); os passos sem casos anotados medem-se com os pedidos reais
(medir_passos_com_pedidos_reais.py). Serve para repetir a medição quando muda o modelo ou a redação de um prompt
(docs/pre-processamento-na-amalia.md). Não escreve nos registos de produção.
"""
import asyncio, os, re, sys, time, unicodedata

sys.path.insert(0, os.getcwd())
import logging  # noqa: E402

logging.disable(logging.CRITICAL)
from app.prompts.query_planner_prompts import (  # noqa: E402
    build_author_name_prompt, build_author_only_prompt, build_listing_guard_prompt, build_listing_request_prompt,
    build_request_completion_prompt, build_request_reading_prompt, build_visual_request_prompt,
)
from app.schemas.chat import ResponseFormatObject  # noqa: E402
from app.services.chat_service import ChatService  # noqa: E402
from app.services.llm_service import get_preprocess_llm_service  # noqa: E402
from tests import author_card_cases, listing_request_cases, request_reading_cases, visual_intent_cases  # noqa: E402

VER = "--ver" in sys.argv
PARTES = [a for a in sys.argv[1:] if not a.startswith("--")] or ["leitura", "listagens", "autor", "visual"]
# (mensagem, palavras): a mensagem diz este nome, que não é o de um artista do museu
NOMES_QUE_NAO_SAO_DE_ARTISTAS = [
    ("Quem pintou o São Jerónimo?", "Jerónimo"), ("Há retratos de D. Sebastião?", "Sebastião"), ("Quem foi São Francisco?", "Francisco"),
    ("Quem foi D. João V?", "João"), ("Quem foi Santo António?", "António"), ("Há alguma pintura de Lisboa?", "Lisboa"),
    ("Quem foi Vasco da Gama?", "Vasco"), ("Há um retrato de São Carlos Borromeu?", "Carlos"), ("Quem era o rei D. Manuel?", "Manuel"),
    ("Quem foi Luís de Camões?", "Luís"), ("Quem foi a rainha D. Amélia?", "Amélia"), ("Mostra-me pinturas do Douro", "Douro"),
    ("Há paisagens do Porto?", "Porto"), ("O São Jerónimo é de quem?", "Jerónimo"), ("Há pinturas da Virgem com o Menino?", "Virgem"),
    ("Mostra-me a sala dos painéis de São Vicente", "Vicente"), ("Há peças do Convento da Madre de Deus?", "Madre de Deus"),
    ("Quero ver o tríptico das Tentações de Santo Antão", "Antão"),
]
# (mensagem, palavras): diz o nome de um artista do museu, mas o visitante não quer só as obras dele
NAO_SO_DO_AUTOR = [
    ("Mostra-me obras de Gregório Lopes e de Garcia Fernandes", "Gregório Lopes"), ("Compara o Bosch com o Dürer", "Bosch"),
    ("Que pintores são da mesma época de Gregório Lopes?", "Gregório Lopes"), ("Há obras parecidas com as de Zurbarán?", "Zurbarán"),
    ("Além do Nuno Gonçalves, que outros pintores do século XV há?", "Nuno Gonçalves"),
]


def dobrar(texto) -> str:
    texto = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"[^a-z0-9]+", " ", texto).strip()


class Medidor:
    def __init__(self):
        self.llm, self.tempos, self.semaforo = get_preprocess_llm_service(), [], asyncio.Semaphore(4)

    async def perguntar(self, prompt, max_tokens=200):
        async with self.semaforo:
            t0 = time.monotonic()
            try:
                r = await self.llm.generate(message=prompt, response_format=ResponseFormatObject(type="json_object"),
                                            system_prompt=None, model_override=None, max_tokens=max_tokens)
                dados = r.parsed_json if isinstance(r.parsed_json, dict) else {}
            except Exception:  # noqa: BLE001 — conta como resposta errada
                dados = {}
            self.tempos.append((time.monotonic() - t0) * 1000)
            return dados

    def tempo(self) -> str:
        t = sorted(self.tempos)
        self.tempos = []
        return f"mediana {t[len(t) // 2]:.0f} ms, máximo {t[-1]:.0f} ms" if t else ""


def linha(nome, certos, erros):
    print(f"  {nome:44} {certos}/{certos + len(erros)}")
    if VER:
        for erro in erros[:25]:
            print(f"      · {erro}")


async def leitura(m):
    print("LEITURA DO PEDIDO")

    async def um(caso):
        _id, mensagem, conversa, _intencoes, seguimento, lingua, tem, nao_tem = caso
        d = await m.perguntar(build_request_reading_prompt(museum_name="Museu Nacional de Arte Antiga", history_lines=conversa, message=mensagem))
        if d.get("seguimento") is True and dobrar(d.get("pedido")) in ("", dobrar(mensagem)):
            # como no serviço: um seguimento que veio por completar leva a segunda pergunta
            completo = (await m.perguntar(build_request_completion_prompt(history_lines=conversa, message=mensagem), 120)).get("pedido")
            d = dict(d, pedido=ChatService._bare_rewritten_request(completo) or d.get("pedido"), segunda_pergunta=True)
        pedido = dobrar(d.get("pedido"))
        return (caso, d,
                seguimento is None or d.get("seguimento") is seguimento,
                str(d.get("lingua") or "").lower() == lingua,
                seguimento is not True or (all(dobrar(p) in pedido for p in tem) and not any(dobrar(p) in pedido for p in nao_tem)))

    res = await asyncio.gather(*(um(c) for c in request_reading_cases.CASES))
    for nome, i in (("seguimento", 2), ("língua", 3), ("pedido reescrito (nos seguimentos)", 4)):
        linha(nome, sum(1 for r in res if r[i]), [f"{r[0][1]!r} → {r[1]}" for r in res if not r[i]])
    com = [r for r in res if r[0][4] is True]
    sem = [r for r in res if r[0][4] is False]
    print(f"  seguimentos reconhecidos {sum(1 for r in com if r[2])}/{len(com)} · mensagens completas reconhecidas {sum(1 for r in sem if r[2])}/{len(sem)}")
    print("  " + m.tempo())


async def listagens(m):
    print("LISTAGENS DO ACERVO")
    c = listing_request_cases

    async def letra(mensagem):
        return str((await m.perguntar(build_listing_request_prompt(message=mensagem))).get("resposta") or "").strip().upper()[:1]

    async def guarda(mensagem):
        # «sim»: a mensagem só pergunta em geral o que existe; conta aqui como a letra B da redação anterior
        return "B" if dobrar((await m.perguntar(build_listing_guard_prompt(message=mensagem))).get("geral")) == "sim" else "A"

    for nome, lista in (("listagens (afinação): letra certa", c.LISTAGENS), ("listagens (novas): letra certa", c.LISTAGENS_NOVAS)):
        res = await asyncio.gather(*(letra(msg) for msg, _ in lista))
        linha(nome, sum(1 for (msg, esperada), r in zip(lista, res) if r == esperada),
              [f"{msg!r} → {r} (esperada {esperada})" for (msg, esperada), r in zip(lista, res) if r != esperada])
        res = await asyncio.gather(*(guarda(msg) for msg, _ in lista))
        linha(nome.split(":")[0] + ": salvaguarda diz B", sum(1 for r in res if r == "B"), [f"{msg!r} → {r}" for (msg, _), r in zip(lista, res) if r != "B"])
    for nome, lista in (("pedidos normais (afinação): não são listagem", c.PEDIDOS_NORMAIS), ("pedidos normais (novos): não são listagem", c.PEDIDOS_NORMAIS_NOVOS)):
        primeira = await asyncio.gather(*(letra(msg) for msg in lista))
        segunda = await asyncio.gather(*(guarda(msg) for msg in lista))
        apanhadas = [(msg, a, b) for msg, a, b in zip(lista, primeira, segunda) if a in "BCDEFGH" and a and b == "B"]
        linha(nome, len(lista) - len(apanhadas), [f"{msg!r} → {a} e salvaguarda {b}" for msg, a, b in apanhadas])
        print(f"      (só a primeira pergunta: {sum(1 for a in primeira if a in ('A', 'I'))}/{len(lista)} dizem A ou I)")
    print("  " + m.tempo())


async def autor(m):
    print("NOME DE AUTOR E SÓ PEÇAS DO AUTOR")
    c = author_card_cases
    com = [(msg, palavras) for _museu, msg, palavras in c.COM_AUTOR]

    async def nome(msg, palavras):
        return str((await m.perguntar(build_author_name_prompt(message=msg, words=palavras))).get("resposta") or "").strip().upper()[:1]

    async def so(msg, palavras):
        return str((await m.perguntar(build_author_only_prompt(message=msg, words=palavras))).get("resposta") or "").strip().upper()[:1]

    res = await asyncio.gather(*(nome(*x) for x in com))
    linha("nome de um artista: diz A", sum(r == "A" for r in res), [f"{x[0]!r} «{x[1]}» → {r}" for x, r in zip(com, res) if r != "A"])
    res = await asyncio.gather(*(nome(*x) for x in NOMES_QUE_NAO_SAO_DE_ARTISTAS))
    linha("nome que não é de artista: não diz A", sum(r != "A" and bool(r) for r in res),
          [f"{x[0]!r} «{x[1]}» → {r}" for x, r in zip(NOMES_QUE_NAO_SAO_DE_ARTISTAS, res) if r == "A" or not r])
    res = await asyncio.gather(*(so(*x) for x in com))
    linha("pede as obras do autor: diz A", sum(r == "A" for r in res), [f"{x[0]!r} «{x[1]}» → {r}" for x, r in zip(com, res) if r != "A"])
    res = await asyncio.gather(*(so(*x) for x in NAO_SO_DO_AUTOR))
    linha("não quer só as dele: não diz A", sum(r != "A" and bool(r) for r in res),
          [f"{x[0]!r} «{x[1]}» → {r}" for x, r in zip(NAO_SO_DO_AUTOR, res) if r == "A" or not r])
    print("  " + m.tempo())


async def visual(m):
    print("INTENÇÃO VISUAL")
    c = visual_intent_cases

    async def letra(msg):
        disse = dobrar((await m.perguntar(build_visual_request_prompt(message=msg))).get("resposta"))
        return "A" if disse in ("sim", "a") else ("B" if disse else "")   # «sim» é o pedido pelo aspeto

    for nome, lista, pelo_aspeto in (("pedidos pelo aspeto: diz A", c.VISUAIS, True), ("pedidos que não são pelo aspeto: não diz A", c.NAO_VISUAIS, False)):
        res = await asyncio.gather(*(letra(msg) for msg in lista))
        linha(nome, sum((r == "A") is pelo_aspeto and bool(r) for r in res), [f"{msg!r} → {r}" for msg, r in zip(lista, res) if (r == "A") is not pelo_aspeto or not r])
    print("  " + m.tempo())


async def principal():
    m = Medidor()
    print(f"modelo: {m.llm.settings.llm_model_resolved}")
    for parte in PARTES:
        await {"leitura": leitura, "listagens": listagens, "autor": autor, "visual": visual}[parte](m)


asyncio.run(principal())
