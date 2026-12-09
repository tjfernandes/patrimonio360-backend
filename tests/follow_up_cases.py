"""Seguimentos para medir o pedido completo (build_follow_up_request_prompt), com o modelo real:
scripts/medir_seguimentos.py. Não é um teste automático; docs/seguimentos.md tem a medição de 2026-12-09.

Três grupos: AFINACAO (os seguimentos com que o prompt foi escrito), CONTROLO (os mesmos tipos, escritos de
outra maneira) e SOZINHAS (mensagens que se percebem sozinhas, depois de uma conversa: têm de ficar como vêm).

Os 16 seguimentos de tests/request_reading_cases.py medem-se também, pelo script.

Cada caso: (id, tipo, conversa, mensagem, tem, nao_tem).
`conversa`: lista de (pedido do visitante, o que o guia mostrou). O pedido do visitante é o que ele escreveu
(cru) e, entre parênteses retos, o pedido completo que o backend teria guardado: [cru, completo].
`tem` / `nao_tem`: expressões regulares sobre o pedido reescrito, sem acentos e em minúsculas."""

def M(*titulos):
    n = len(titulos)
    return f"mostrou {n} {'peça' if n == 1 else 'peças'}: " + "; ".join(titulos)

ZURB = M("São Bartolomeu (Francisco de Zurbarán)", "São João Evangelista (Francisco de Zurbarán)", "São Judas Tadeu (Francisco de Zurbarán)", "São Pedro (Francisco de Zurbarán)")
NADA = "Não encontrei peças para este pedido."
ROTA = "criou um percurso de 20 paragens sobre «Virgem Maria»"

AFINACAO = [
    # época
    ("t1", "época", [("Encontra estátuas antes de cristo de religiosas", NADA)], "e depois de cristo?", [r"estatua", r"religios", r"depois de cristo"], [r"antes"]),
    ("t2", "época", [("Mostra-me retratos do século XVIII", M("Retrato de D. José I", "Retrato de Mulher"))], "e do século XIX?", [r"retrato", r"\bxix\b"], [r"\bxviii\b"]),
    ("t3", "época", [("pinturas portuguesas do século XVI", M("Anunciação (Gregório Lopes)", "Pentecostes (Jorge Afonso)"))], "e as do século XV?", [r"pintura", r"portugues", r"\bxv\b"], [r"\bxvi\b"]),
    ("t4", "época", [("Há tapeçarias flamengas?", M("Baptismo de Cristo", "Combate de Hércules com o Centauro"))], "e anteriores a 1600?", [r"tapecar", r"flameng", r"1600"], []),
    ("t5", "época", [("Mostra-me esculturas de anjos", M("Anjo", "Anjo tocheiro"))], "e barrocas?", [r"escultura", r"anjo", r"barroc"], []),
    # material
    ("m1", "material", [("Mostra-me esculturas do século XVII", M("São Miguel", "Virgem com o Menino"))], "e em bronze?", [r"escultura", r"bronze", r"\bxvii\b"], []),
    ("m2", "material", [("Mostra-me cálices de prata", M("Cálice", "Cálice"))], "e de ouro?", [r"calice", r"ouro"], [r"prata"]),
    ("m3", "material", [("crucifixos de madeira", M("Crucifixo", "Cristo crucificado"))], "e em marfim?", [r"crucifix", r"marfim"], [r"madeira"]),
    # tipo
    ("y1", "tipo", [("Tens pinturas de Domingos Sequeira?", M("Adoração dos Magos (Domingos António de Sequeira)"))], "e desenhos?", [r"desenho", r"sequeira"], [r"pintura"]),
    ("y2", "tipo", [("Mostra-me peças sobre São Jerónimo", M("São Jerónimo (Albrecht Dürer)", "São Jerónimo"))], "e em escultura?", [r"escultura", r"jeronimo"], []),
    ("y3", "tipo", [("retratos de D. João V", M("Retrato de D. João V"))], "e gravuras?", [r"gravura", r"joao v\b"], []),
    # autor
    ("a1", "autor", [("Quero ver naturezas-mortas", M("Natureza-morta com doces", "Natureza-morta"))], "e de Josefa de Óbidos?", [r"natureza", r"josefa"], []),
    ("a2", "autor", [("Mostra-me pinturas de Cristóvão de Figueiredo", M("Deposição no Túmulo (Cristóvão de Figueiredo)"))], "e do Gregório Lopes?", [r"pintura", r"gregorio"], [r"figueiredo"]),
    # juntar uma condição
    ("j1", "juntar", [("Mostra-me pratos de porcelana chinesa", M("Prato", "Prato"))], "só os que estão na visita", [r"prato", r"porcelana", r"visita"], []),
    ("j2", "juntar", [("Que peças de ourivesaria tens?", M("Porta-Paz", "Custódia", "Relicário"))], "só as de prata", [r"ourivesaria", r"prata"], []),
    ("j3", "juntar", [("Mostra-me faianças", M("Prato", "Jarro"))], "apenas as portuguesas", [r"faianc", r"portugues"], []),
    ("j4", "juntar", [("Mostra-me azulejos", M("Painel de azulejos", "Azulejo"))], "e com flores?", [r"azulej", r"flor"], []),
    # contagem
    ("c1", "contagem", [("Mostra-me cómodas", M("Cómoda", "Cómoda"))], "e quantas há?", [r"quant", r"comoda"], []),
    ("c2", "contagem", [("Mostra-me castiçais", M("Castiçal", "Castiçal"))], "quantos são de prata?", [r"quant", r"castica", r"prata"], []),
    # uma peça mostrada
    ("p1", "peça", [("Mostra-me a Custódia de Belém", M("Custódia (740 Our, Gil Vicente)"))], "Quem a fez?", [r"\bfez\b", r"custodia"], []),
    ("p2", "peça", [("Mostra-me o Retrato de D. Sebastião", M("Retrato do Rei D. Sebastião (Cristóvão de Morais)"))], "De quando é?", [r"quando", r"sebastiao"], []),
    ("p3", "peça", [("Mostra-me a Salva 1015 Our", M("Salva (1015 Our)"))], "e de que material é?", [r"material|feit", r"salva"], []),
    ("p4", "peça", [("Obras do Zurbarán", ZURB)], "fala-me mais da segunda", [r"joao evangelista"], [r"bartolomeu"]),
    ("p5", "peça", [("Obras do Zurbarán", ZURB)], "e a terceira, de quando é?", [r"judas tadeu", r"quando"], []),
    ("p6", "peça", [("Obras do Zurbarán", ZURB)], "quem pintou a primeira?", [r"bartolomeu", r"pint"], []),
    # o conjunto mostrado
    ("s1", "conjunto", [("Que obras de Gregório Lopes há?", M("Anunciação (Gregório Lopes)", "Casamento da Virgem (Gregório Lopes)"))], "qual delas é a mais antiga?", [r"antig", r"gregorio|anunciacao"], []),
    ("s2", "conjunto", [("Mostra-me biombos japoneses", M("Biombo (par)", "Biombo"))], "e quais estão na visita?", [r"biombo", r"visita"], []),
    ("s3", "conjunto", [("Obras do Zurbarán", ZURB)], "há mais?", [r"zurbaran"], []),
    ("s4", "conjunto", [("pinturas com barcos", M("Porto de Mar", "Naufrágio"))], "mostra-me mais", [r"barco"], []),
    # percurso
    ("r1", "percurso", [("Quero um percurso sobre a Virgem Maria", ROTA)], "encurta para 5 paragens", [r"percurso", r"virgem", r"\b5\b|cinco"], []),
    ("r2", "percurso", [("Quero um percurso sobre a Virgem Maria", ROTA)], "e só com pintura?", [r"percurso", r"virgem", r"pintura"], []),
    # pergunta sobre outra peça, à maneira da anterior
    ("o1", "outra peça", [("De que é feita a Custódia de Belém?", M("Custódia (740 Our, Gil Vicente)"))], "e a da Bemposta?", [r"bemposta", r"feit|material"], [r"belem"]),
    ("o2", "outra peça", [("Quem pintou o São Jerónimo?", M("São Jerónimo (Albrecht Dürer)"))], "e o Santo Agostinho?", [r"agostinho", r"pint|autor|quem"], [r"jeronimo"]),
    # encadeados: o pedido anterior já era um seguimento
    ("e1", "encadeado", [("Mostra-me brincos de prata", M("Brincos", "Par de brincos")), (["e em ouro, apenas", "Mostra-me brincos de ouro"], M("Brincos", "Par de brincos"))],
     "e do século XIX?", [r"brinco", r"ouro", r"\bxix\b"], [r"prata"]),
    ("e2", "encadeado", [("Mostra-me pinturas do século XV", M("Painel do Infante", "Painel dos Frades")), (["e do século XVI?", "Mostra-me pinturas do século XVI"], M("Anunciação", "Pentecostes"))],
     "só as portuguesas", [r"pintura", r"\bxvi\b", r"portugues"], [r"\bxv\b"]),
    ("e3", "encadeado", [("Mostra-me esculturas de santos", M("São Jorge", "Santa Margarida")), (["e góticas?", "Mostra-me esculturas góticas de santos"], M("São Jorge", "Santa Margarida"))],
     "e em pedra?", [r"escultura", r"sant", r"gotic", r"pedra"], []),
]

CONTROLO = [
    ("h1", "material", [("Mostra-me taças de vidro", M("Taça", "Taça"))], "e isso em prata, há?", [r"taca", r"prata"], [r"vidro"]),
    ("h2", "época", [("Mostra-me pinturas de paisagens", M("Paisagem", "Paisagem com ruínas"))], "mas do Renascimento", [r"paisage", r"renasc"], []),
    ("h3", "tipo", [("Mostra-me peças com leões", M("Prato", "Aquamanil"))], "agora em tecidos", [r"le[aoõ]", r"tecido|texte"], []),
    ("h4", "peça", [("Mostra-me o Ecce Homo", M("Ecce Homo (1735 Pint)"))], "e o autor dessa?", [r"ecce homo", r"autor|quem"], []),
    ("h5", "época", [("Mostra-me leques", M("Leque", "Leque"))], "e mais recentes que 1800?", [r"leque", r"1800"], []),
    ("h6", "tipo", [("Mostra-me pinturas de São Sebastião", M("Martírio de São Sebastião (Gregório Lopes)"))], "e esculturas com o mesmo tema?", [r"escultura", r"sebastiao"], [r"pintura"]),
    ("h7", "tipo", [("Mostra-me pinturas com cavalos", M("Cavaleiro", "Batalha"))], "o mesmo mas em desenho", [r"desenho", r"cavalo"], [r"pintura"]),
    ("h8", "peça", [("Mostra-me retratos de reis", M("Retrato de D. João V", "Retrato de D. José I", "Retrato de D. Maria I"))], "e quem é o autor do segundo?", [r"jose i", r"autor|quem"], [r"joao v"]),
    ("h9", "conjunto", [("Mostra-me cofres indianos", M("Cofre", "Cofre de gavetas"))], "qual é a mais recente dessas?", [r"recente", r"cofre"], []),
    ("h10", "contagem", [("Mostra-me pratos de faiança", M("Prato", "Prato"))], "e quantos existem no total?", [r"quant", r"prato", r"faianc"], []),
    ("h11", "peça", [("Mostra-me a Custódia de Belém", M("Custódia (740 Our, Gil Vicente)"))], "e do mesmo autor há mais?", [r"gil vicente"], []),
    ("h12", "material", [("Mostra-me jarros de prata", M("Jarro", "Jarro"))], "e os de estanho?", [r"jarro", r"estanho"], [r"prata"]),
    ("h13", "época", [("Mostra-me mobiliário português do século XVIII", M("Cómoda", "Contador"))], "e do anterior?", [r"mobili", r"portugues", r"\bxvii\b"], [r"\bxviii\b"]),
    ("h14", "juntar", [("Mostra-me peças da China", M("Prato", "Taça"))], "só porcelana", [r"china|chines", r"porcelana"], []),
    # «só» e «apenas» ficam: com um metal, a pesquisa tira as peças que também são de outro (2026-12-09)
    ("h15", "material só", [("Encontra cruzes de ouro", M("Cruz Processional", "Pendente")),
                            (["e de prata?", "Encontra cruzes de prata"], M("Cruz processional", "Cruz-relicário"))],
     "e apenas de prata", [r"cruz", r"prata", r"\b(so|apenas|somente)\b"], [r"ouro"]),
    ("h16", "material só", [("Mostra-me brincos de prata", M("Brincos", "Par de brincos"))], "e em ouro, apenas",
     [r"brinco", r"ouro", r"\b(so|apenas|somente)\b"], [r"prata"]),
    # «ou», «também», «sem» ficam: são ligações entre valores (docs/e-ou-so-sem.md)
    ("h17", "ligação", [("Mostra-me brincos de ouro", M("Brincos", "Par de brincos"))], "e também de prata?",
     [r"brinco", r"ouro", r"prata"], []),
    ("h18", "ligação", [("Mostra-me pinturas do século XVII", M("Adoração dos Pastores", "Natureza-morta"))], "mas sem as portuguesas",
     [r"pintura", r"\bxvii\b", r"\b(sem|exceto|nao)\b", r"portugues"], []),
    ("h19", "ligação", [("Mostra-me esculturas de madeira", M("São Miguel", "Santa Ana"))], "ou de pedra",
     [r"escultura", r"madeira", r"pedra", r"\bou\b"], []),
]

# não são seguimentos: a mensagem diz sozinha o que pede (o guia leu-a como seguimento por engano?)
SOZINHAS = [
    ("n1", "sozinha", [("Mostra-me brincos de prata", M("Brincos", "Par de brincos"))], "Mostra-me pinturas de Bosch", [r"pintura", r"bosch"], [r"brinco", r"prata"]),
    ("n2", "sozinha", [("Mostra-me a Custódia de Belém", M("Custódia (740 Our, Gil Vicente)"))], "Quem pintou os Painéis de São Vicente?", [r"paineis", r"vicente", r"pint"], [r"custodia"]),
    ("n3", "sozinha", [("Mostra-me retratos do século XVIII", M("Retrato de D. José I"))], "Há esculturas de marfim?", [r"escultura", r"marfim"], [r"retrato", r"xviii"]),
    ("n4", "sozinha", [("Obras do Zurbarán", M("São Bartolomeu (Francisco de Zurbarán)"))], "O que é um biombo?", [r"biombo"], [r"zurbaran", r"bartolomeu"]),
    ("n5", "sozinha", [("Mostra-me pratos de porcelana chinesa", M("Prato", "Prato"))], "Que horas abre o museu?", [r"hora|abre"], [r"prato", r"porcelana"]),
    ("n6", "sozinha", [("Mostra-me leques", M("Leque", "Leque"))], "Faz-me um percurso sobre azulejos", [r"percurso", r"azulej"], [r"leque"]),
    ("n7", "sozinha", [("Mostra-me cálices de prata", M("Cálice", "Cálice"))], "Quantas pinturas há no museu?", [r"quant", r"pintura"], [r"calice", r"prata"]),
    ("n8", "sozinha", [("Mostra-me retratos de reis", M("Retrato de D. João V", "Retrato de D. José I"))], "Fala-me das Tentações de Santo Antão", [r"tentacoes", r"antao"], [r"retrato", r"rei"]),
    ("n9", "sozinha", [("Mostra-me a Custódia de Belém", M("Custódia (740 Our, Gil Vicente)"))], "Mostra-me esculturas góticas", [r"escultura", r"gotic"], [r"custodia", r"gil vicente"]),
    ("n10", "sozinha", [("Mostra-me tapeçarias", M("Tapeçaria", "Tapeçaria"))], "obrigado, era isso", [r"obrigad"], [r"tapecar"]),
    ("n11", "sozinha", [("Obras do Zurbarán", M("São Bartolomeu (Francisco de Zurbarán)", "São Pedro (Francisco de Zurbarán)"))], "Há obras de Rafael?", [r"rafael"], [r"zurbaran"]),
    ("n12", "sozinha", [("Mostra-me mobiliário indiano", M("Arca", "Contador"))], "Quem foi D. Sebastião?", [r"sebastiao"], [r"mobili", r"indian"]),
    ("n13", "sozinha", [("pinturas do século XVI", M("Anunciação", "Pentecostes"))], "Mostra-me a Custódia de Belém", [r"custodia", r"belem"], [r"pintura", r"\bxvi\b"]),
    ("n14", "sozinha", [("Mostra-me biombos japoneses", M("Biombo (par)"))], "Onde fica o museu?", [r"onde|fica"], [r"biombo"]),
]

ALL = AFINACAO + CONTROLO + SOZINHAS
