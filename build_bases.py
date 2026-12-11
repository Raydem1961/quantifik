#!/usr/bin/env python3
"""Quantifik: monta as bases ORSE-SE e SICRO-BA a partir das bases oficiais já tratadas no repositório
obratop-bases (as mesmas que o ObraTop usa) e grava bases/orse.json e bases/sicro.json no formato do app.

Uso:
  python build_bases.py                 # baixa o catálogo do obratop-bases no GitHub
  python build_bases.py --local DIR     # usa uma cópia local de obratop-bases/docs

Formato gravado (o mesmo da base SINAPI embutida, com preço por insumo):
  {"meta":{...}, "dict":[[chave, descrição, unidade, tipo, preço, preço desonerado]],
   "comps":[[código, descrição, unidade, grupo, [[índice, coeficiente]], custo, custo desonerado, atividade]]}

SICRO (Manual de Custos de Infraestrutura de Transportes, DNIT), por unidade do serviço:
  equipamento, hora produtiva:   qtd × utilização operativa ÷ produção        × custo produtivo
  equipamento, hora improdutiva: qtd × (utilização improdutiva + FIC) ÷ produção × custo improdutivo
  mão de obra:                   qtd × (1 + FIC) ÷ produção                   × salário-hora
  materiais, auxiliares e tempo fixo: quantidade por unidade
  O momento de transporte depende da DMT da obra e não entra (como no custo unitário publicado).
Nada é gravado se a conferência com o custo oficial não passar.
"""
import argparse, gzip, json, os, re, sys, urllib.request

RAW = "https://raw.githubusercontent.com/Raydem1961/obratop-bases/main/docs/"
OUT = "bases"


class Falha(Exception):
    pass


def carregar(fonte, rel):
    if fonte:
        p = os.path.join(fonte, rel)
        data = open(p, "rb").read()
    else:
        req = urllib.request.Request(RAW + rel, headers={"User-Agent": "Quantifik-bot"})
        data = urllib.request.urlopen(req, timeout=120).read()
    if rel.endswith(".gz"):
        data = gzip.decompress(data)
    return json.loads(data.decode("utf-8"))


class Dic:
    def __init__(self):
        self.lst, self.idx = [], {}

    def get(self, k, desc, un, t, p, pd):
        if k not in self.idx:
            self.idx[k] = len(self.lst)
            self.lst.append([k, desc, un, t, round(p or 0, 4), round(pd or 0, 4)])
        return self.idx[k]


# ------------------------------------------------------------------ ORSE
T_ORSE = {"MO": "mo", "MAT": "mat", "EQ": "eqp", "OUT": "srv", "COMP": "aux"}


def orse(fonte, cat):
    b = max((x for x in cat["bases"] if x["source"] == "ORSE-SE" and x.get("status") == "ready" and x.get("analiticoFile")),
            key=lambda x: x["reference"], default=None)
    if not b:
        raise Falha("ORSE-SE pronto não encontrado no catálogo")
    base, ana = carregar(fonte, b["file"]), carregar(fonte, b["analiticoFile"])
    comp = {r["code"]: r for r in base["rows"] if r["sheet"] == "Composições"}
    ins = {r["code"]: r for r in base["rows"] if r["sheet"] != "Composições"}
    D, comps, ativs, canon = Dic(), [], set(), {}
    for code, r in comp.items():
        its = []
        for it in ana.get(code, []):
            isc, ic, coef, tp, pu = it[0], str(it[1]), float(it[2]), it[3], float(it[4] or 0)
            src = (comp if isc else ins).get(ic)
            desc = it[5] if len(it) > 5 and it[5] else (src["description"] if src else ic)
            un = it[6] if len(it) > 6 and it[6] else (src["unit"] if src else "")
            t = "aux" if isc else T_ORSE.get(tp, "mat")
            if coef <= 0:
                continue
            # preço do insumo como entra nesta composição (o analítico do ORSE pode usar custo horário
            # de equipamento diferente do preço de aquisição da tabela); variações de arredondamento
            # até 2% usam a mesma entrada, acima disso vira uma entrada própria
            k = ("C" if isc else "I") + ic
            base_p = canon.setdefault(k, pu if pu > 0 else (float(src["price"]) if src and src.get("price") else 0))
            if base_p and pu > 0 and abs(pu - base_p) > 0.02 * base_p:
                k = k + "~" + f"{pu:.4f}"
                base_p = pu
            its.append([D.get(k, desc, un, t, base_p, base_p), coef])
        if not its:
            continue
        g = [x.strip() for x in r["group"].split("/") if x.strip()]
        ativ = g[1] if len(g) > 1 else (g[0] if g else "Outros")
        if ativ.upper() == "SINAPI":
            ativ = "Composições SINAPI no ORSE"
        grupo = g[-1] if len(g) > 2 else ""
        ativs.add(ativ)
        comps.append([code, r["description"], r["unit"], grupo, its, r["price"], r["price"], ativ])
    # conferência: soma dos insumos × custo publicado
    ok = conferir(D.lst, comps)
    if len(comps) < 8000 or ok < 0.9 * len(comps):
        raise Falha(f"ORSE: {len(comps)} composições, só {ok} conferem com o preço publicado")
    m, a = b["reference"][5:], b["reference"][:4]
    meta = {"nome": f"ORSE-SE {m}/{a} · composições analíticas (Sergipe)", "ref": b["reference"], "fonte": "ORSE-SE",
            "conferencia": f"{ok}/{len(comps)}", "ativs": sorted(ativs, key=lambda s: s.lower())}
    return {"meta": meta, "dict": D.lst, "comps": comps}


# ------------------------------------------------------------------ SICRO
ATIV_SICRO = [
    ("Ferrovias", r"\bAMV\b|TRILHO|DORMENTE|BITOLA|\bTLS\b|SOCARIA|LASTRO FERROV|\bVIA\b.*(BITOLA|FERRE)|CARRO CONTROLE"),
    ("Hidrovias, portos e dragagem", r"DRAGAGEM|DERROCAGEM|BATIMETR|HIDROMETR|\bPOITA|MOLHE|FUNDEIO|\bBOIA|COMBOIO|\bADCP\b|ENROCAMENTO|ESTALEIRO|ACO NAVAL|EMBARCA"),
    ("Túneis", r"TUNEL|TUNEIS"),
    ("Pavimentação", r"ASFALT|PAVIMENT|IMPRIMA|PINTURA DE LIGACAO|MICRORREVEST|LAMA ASF|TRATAMENTO SUPERFICIAL|\bBASE\b|SUB-BASE|SUBBASE|MACADAME|REVESTIMENTO PRIMARIO|FRESAGEM|RECICLAGEM|\bCBUQ|\bPMF\b|PAVER|PARALELEP|USINAGEM"),
    ("Sinalização e segurança viária", r"SINALIZ|\bPLACA|DEFENSA|BALIZADOR|TACHA|TACHAO|PINTURA DE FAIXA|FAIXA|LEGENDA|BARREIRA|PORTICO|SEMI-PORTICO|SEMIPORTICO|ATENUADOR|CERCA|MOURAO|DELINEADOR|MARCO QUILOMET"),
    ("Drenagem e obras de arte correntes", r"BUEIRO|\bBSTC|\bBDTC|\bBTTC|\bBSCC|\bBDCC|\bBTCC|DRENO|DRENANTE|SARJETA|VALETA|MEIO-FIO|MEIO FIO|DESCIDA D|CAIXA COLETORA|BOCA DE LOBO|BOCA |ENTRADA D.AGUA|DISSIPADOR|CANALETA|CAIXA DE PASSAGEM|POCO DE VISITA|TUBO DE CONCRETO|GALERIA|AQUEDUTO"),
    ("Contenções e reforço de solos", r"GABIAO|GABIOES|CORTINA|TIRANTE|CHUMBADOR|GRAMPO|SOLO REFORCADO|SOLO GRAMPEADO|CONTENCAO|GEOCELULA|GEOGRELHA|GEOTEXTIL|MURO|TERRA ARMADA|ESCAMA|CRIB"),
    ("Obras de arte especiais (pontes e viadutos)", r"\bOAE\b|APARELHO DE APOIO|NEOPRENE|PROTENS|CORDOALHA|ESTAI|LONGARINA|TRANSVERSINA|\bVIGA|TABULEIRO|JUNTA DE DILAT|PASSARELA|LANCAMENTO DE SUPERESTRUTURA|LAJE"),
    ("Fundações", r"ESTACA|TUBULAO|TUBULOES|BARRETE|PERFURATRIZ|SAPATA|BLOCO DE COROAMENTO|ARRASAMENTO|CRAVACAO"),
    ("Terraplenagem", r"ESCAVA|ATERRO|COMPACTA|CORTE|DESMATAMENTO|DESTOCAMENTO|LIMPEZA DA CAMADA|REMOCAO DE SOLO|EXPURGO|REGULARIZACAO|TERRAPLEN|CAMADA DRENANTE|RACHAO|BOTA-FORA|EMPRESTIMO|JAZIDA|CATEGORIA"),
    ("Meio ambiente e paisagismo", r"PLANTIO|HIDROSSEMEAD|ADUBA|GRAMA|ENLEIVAMENTO|MUDA|SEMEADURA|REVEGETA|RECUPERACAO AMBIENTAL|ROCADA|CAPINA|PODA"),
    ("Concreto, fôrmas e armação", r"CONCRETO|ARMACAO|ACO CA|FORMA|FORMAS|ESCORAMENTO|CIMBRAMENTO|ADENSAMENTO|LANCAMENTO|CURA|GROUT|ARGAMASSA|ALVENARIA"),
    ("Estruturas metálicas e serralheria", r"METALIC|PERFIL DE ACO|CHAPA|SOLDA|CORTE A PLASMA|MACARICO|GALVANIZ|ALUMINIO|PINTURA DE ACABAMENTO|JATEAMENTO"),
    ("Demolições, recuperação e reparos", r"DEMOLI|RECOMPOS|RECUPERA|REPARO|INJECAO|EPOXI|RESINA|ABERTURA|PERFURACAO EM|FURO|LIMPEZA"),
    ("Transportes e cargas", r"TRANSPORTE|CARGA|DESCARGA|MANOBRA|CAMINHAO|CARRETA"),
]
ATIV_SICRO = [(n, re.compile(p)) for n, p in ATIV_SICRO]
SEM_ACENTO = str.maketrans("ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇáàâãäéèêëíìîïóòôõöúùûüç", "AAAAAEEEEIIIIOOOOOUUUUCaaaaaeeeeiiiiooooouuuuc")


def ativ_sicro(desc):
    d = desc.translate(SEM_ACENTO).upper()
    for nome, rx in ATIV_SICRO:
        if rx.search(d):
            return nome
    return "Outros serviços"


def grupo_sicro(desc):
    """Grupo = o tipo do serviço: o começo da descrição, sem medidas, classes e números."""
    g = desc.split(" - ")[0]
    g = re.split(r",|\(| com | em | para | de \d| D = | fck| tipo | classe | faixa ", g, maxsplit=1)[0]
    g = re.sub(r"\s+\d.*$", "", g).strip(" -")
    return g[:60]


def sicro(fonte, cat):
    cand = [x for x in cat["bases"] if x["source"] == "SICRO3" and x.get("uf") == "BA" and x.get("status") == "ready" and x.get("analiticoFile")]
    if not cand:
        raise Falha("SICRO-BA pronto não encontrado no catálogo")
    ref = max(x["reference"] for x in cand)
    nd = next(x for x in cand if x["reference"] == ref and x["regime"] == "Não desonerado")
    ana = carregar(fonte, nd["analiticoFile"])
    ins, pr, custos, C = ana["insumos"], ana["precos"], ana["custos"], ana["comps"]
    pu_nd, pu_ds = pr["nd"]["pu"], pr["ds"]["pu"]
    eq_nd, eq_ds = pr["nd"]["eq"], pr["ds"]["eq"]
    D, comps, faltam = Dic(), [], 0
    for code, c in C.items():
        desc, un, fic, prod, eq, mo, mat, aux, tf = c[0], c[1], float(c[2] or 0), float(c[3] or 0), c[4], c[5], c[6], c[7], c[8]
        if prod <= 0:
            continue
        its = []
        for k, q, op, imp in eq:
            d0, u0 = (ins.get(k) or [k, "h"])
            pn, pdd = eq_nd.get(k), eq_ds.get(k)
            if pn is None:
                faltam += 1
                pn = pdd = [0, 0]
            pdd = pdd or pn
            if q * op > 0:
                its.append([D.get("I" + k + "#P", d0 + " (hora produtiva)", "h", "eqp", pn[0], pdd[0]), q * op / prod])
            if q * (imp + fic) > 0:
                its.append([D.get("I" + k + "#I", d0 + " (hora improdutiva)", "h", "eqp", pn[1], pdd[1]), q * (imp + fic) / prod])
        for k, q in mo:
            d0, u0 = (ins.get(k) or [k, "h"])
            its.append([D.get("I" + k, d0, u0 or "h", "mo", pu_nd.get(k, 0), pu_ds.get(k, pu_nd.get(k, 0))), q * (1 + fic) / prod])
        for k, q in mat:
            d0, u0 = (ins.get(k) or [k, ""])
            its.append([D.get("I" + k, d0, u0, "mat", pu_nd.get(k, 0), pu_ds.get(k, pu_nd.get(k, 0))), q])
        for lst in (aux, [[x[0], x[1]] for x in tf]):
            for k, q in lst:
                sub = C.get(k)
                cs = custos.get(k, [0, 0])
                its.append([D.get("C" + k, sub[0] if sub else k, sub[1] if sub else "", "aux", cs[0], cs[1] or cs[0]), q])
        its = [x for x in its if x[1] > 0]
        if not its:
            continue
        cs = custos.get(code, [0, 0])
        comps.append([code, desc, un, grupo_sicro(desc), its, cs[0] or 0, cs[1] or 0, ativ_sicro(desc)])
    ok = conferir(D.lst, comps)
    if len(comps) < 6000 or ok < 0.9 * len(comps):
        raise Falha(f"SICRO: {len(comps)} composições, só {ok} conferem com o custo publicado")
    m, a = ref[5:], ref[:4]
    ativs = sorted({c[7] for c in comps}, key=lambda s: (s == "Outros serviços", s.lower()))
    meta = {"nome": f"SICRO-BA {m}/{a} · DNIT, composições analíticas (Bahia)", "ref": ref, "fonte": "SICRO",
            "conferencia": f"{ok}/{len(comps)}", "ativs": ativs,
            "nota": "Custo unitário sem o momento de transporte (depende da DMT da obra). Desonerado recalculado pelo relatório analítico."}
    return {"meta": meta, "dict": D.lst, "comps": comps}


def conferir(dic, comps):
    """Quantas composições têm Σ coeficiente × preço igual ao custo publicado (sem desoneração), com folga
    de 1 centavo por insumo para os arredondamentos do relatório."""
    ok = 0
    for c in comps:
        if not c[5]:
            continue
        s = sum(dic[i][4] * q for i, q in c[4])
        if abs(s - c[5]) <= max(0.02 + 0.01 * len(c[4]), 0.005 * c[5]):
            ok += 1
    return ok


def principal():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", help="pasta docs/ de uma cópia do obratop-bases")
    a = ap.parse_args()
    cat = carregar(a.local, "catalog.json")
    os.makedirs(OUT, exist_ok=True)
    for nome, fn in (("orse", orse), ("sicro", sicro)):
        try:
            d = fn(a.local, cat)
        except Falha as e:
            print(f"{nome}: mantida a versão anterior ({e})", file=sys.stderr)
            continue
        p = os.path.join(OUT, nome + ".json")
        antigo = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None
        if antigo and antigo["meta"].get("ref", "") > d["meta"]["ref"]:
            print(f"{nome}: o arquivo atual é mais novo; nada alterado")
            continue
        js = json.dumps(d, ensure_ascii=False, separators=(",", ":"))
        open(p, "w", encoding="utf-8").write(js)
        print(f"{nome}: {d['meta']['nome']} · {len(d['comps'])} composições · {len(d['dict'])} insumos · conferência {d['meta']['conferencia']} · {len(js)//1024} KB")
    return 0


if __name__ == "__main__":
    sys.exit(principal())
