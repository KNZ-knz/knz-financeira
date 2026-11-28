import time, os, json, re, aiohttp, feedparser
from datetime import datetime
from typing import List, Dict
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
import yfinance as yf
from openai import OpenAI
from dotenv import load_dotenv

try:
    from duckduckgo_search import DDGS
except ImportError:
    DDGS = None

load_dotenv()
CACHE_MEM = dict()
REQ_LOG = dict()

app = FastAPI(title="Knz Financeira e Sucesso", docs_url=None, redoc_url=None)
templates = Jinja2Templates(directory="templates")

@app.middleware("http")
async def seguranca_middleware(request: Request, call_next):
    ip = request.client.host if request.client else "0.0.0.0"
    if request.url.path.startswith("/api/"):
        now = time.time()
        hist = [t for t in REQ_LOG.get(ip, list()) if now - t < 60]
        if len(hist) >= 25:
            return JSONResponse(status_code=429, content={"detail": "Muitas requisicoes. Aguarde 1 minuto."})
        hist.append(now)
        REQ_LOG[ip] = hist
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response

url_groq = "https://" + "://groq.com"
client = OpenAI(api_key=os.getenv("FREELLM_API_KEY") or "freellmapi", base_url=os.getenv("OPENAI_BASE_URL", url_groq))
AI_MODEL = os.getenv("AI_MODEL", "llama-3.3-70b-versatile")

class PesquisaRequest(BaseModel):
    termo: str = ""

SETORES = {
    "Bancos & Financeiro": ["ITUB4.SA", "BBAS3.SA", "BBDC4.SA", "BPAC11.SA", "SANB11.SA", "B3SA3.SA"],
    "Energia & Saneamento": ["PETR4.SA", "AXIA3.SA", "TAEE11.SA", "CMIG4.SA", "SBSP3.SA", "CPLE3.SA"],
    "Industria & Commodities": ["VALE3.SA", "WEGE3.SA", "SUZB3.SA", "GGBR4.SA", "EMBJ3.SA", "PRIO3.SA"],
    "Varejo & Consumo": ["MGLU3.SA", "LREN3.SA", "ABEV3.SA", "RADL3.SA", "ASAI3.SA", "VIVT3.SA"],
    "Fundos Imobiliarios (FIIs)": ["MXRF11.SA", "HGLG11.SA", "KNCR11.SA", "XPML11.SA", "BTLG11.SA", "VISC11.SA"]
}

GNEWS = "https://" + "://google.com"
RSS_PROMOCOES = {
    "Monitores & PC": GNEWS + "(monitor+gamer+OR+notebook+OR+ssd+OR+placa+de+video)+(promocao+OR+desconto+OR+menor+preco)+when:7d",
    "Smartphones & Tech": GNEWS + "(iphone+OR+samsung+galaxy+OR+motorola+OR+fone+bluetooth)+(promocao+OR+desconto+OR+oferta)+when:7d",
    "Eletrodomesticos": GNEWS + "(geladeira+OR+air+fryer+OR+maquina+de+lavar+OR+microondas+OR+ar+condicionado)+(promocao+OR+desconto)+when:7d",
    "Casa & Cozinha": GNEWS + "(cafeteira+OR+aspirador+robo+OR+panela+OR+liquidificador)+(promocao+OR+desconto+OR+oferta)+when:7d",
    "Games & Consoles": GNEWS + "(ps5+OR+xbox+OR+nintendo+switch+OR+controle+gamer)+(promocao+OR+desconto)+when:7d",
    "Mercado & Casa": GNEWS + "(supermercado+OR+cafe+OR+azeite+OR+limpeza+OR+cashback)+(promocao+OR+desconto)+when:7d",
    "Moda & Tenis": GNEWS + "(tenis+nike+OR+adidas+OR+roupas+OR+perfume)+(promocao+OR+desconto+OR+cupom)+when:7d",
    "Livros & Cursos": GNEWS + "(kindle+OR+livros+amazon+OR+curso+online)+(promocao+OR+desconto)+when:7d"
}

def pesquisar_web(query: str, max_results: int = 8) -> List[Dict]:
    if DDGS is None:
        return list()
    try:
        with DDGS() as ddgs:
            res = list(ddgs.text(query, region="br-pt", timelimit="w", max_results=max_results))
            out = list()
            for r in res:
                href = r.get("href", "")
                p = href.split("/")
                fonte = p if len(p) > 2 else "Web"
                out.append({"titulo": r.get("title", ""), "link": href, "resumo": r.get("body", "")[:220], "fonte": fonte})
            return out
    except Exception:
        return list()

def buscar_ofertas_brasil(query: str, max_items: int = 12) -> List[Dict]:
    resultados = list()
    if DDGS is not None:
        try:
            q_loja = f"{query} promocao menor preco site:pelando.com.br OR site:promobit.com.br OR site:gatry.com OR site:buscape.com.br OR site:zoom.com.br"
            with DDGS() as ddgs:
                for r in ddgs.text(q_loja, region="br-pt", timelimit="w", max_results=max_items):
                    href = r.get("href", "")
                    p = href.split("/")
                    dominio = p.replace("www.", "") if len(p) > 2 else "Oferta BR"
                    resultados.append({"titulo": r.get("title", ""), "fonte": dominio.upper(), "link": href, "tag": "OFERTA VERIFICADA"})
        except Exception:
            pass
    return resultados

async def buscar_rss(url: str, max_items: int = 12) -> List[Dict]:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                txt = await resp.text()
        feed = feedparser.parse(txt)
        return [{"title": e.get("title", ""), "link": e.get("link", ""), "summary": re.sub(r"<[^>]+>", "", e.get("summary", ""))[:220]} for e in feed.entries[:max_items]]
    except Exception:
        return list()

async def obter_macro_bcb() -> Dict:
    if "macro" in CACHE_MEM and (time.time() - CACHE_MEM["macro"]["ts"] < 600):
        return CACHE_MEM["macro"]["data"]
    series = {"selic": "432", "ipca": "13522", "igpm": "189"}
    res = {"selic": 14.00, "cdi": 13.90, "ipca": 4.80, "igpm": 5.20}
    try:
        async with aiohttp.ClientSession() as session:
            for k, cod in series.items():
                url = "https://" + f"api.bcb.gov.br/dados/serie/bcdata.sgs.{cod}/dados/ultimos/1?formato=json"
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=4)) as r:
                    if r.status == 200:
                        d = await r.json()
                        if d:
                            res[k] = round(float(d[-1]["valor"]), 2)
        res["cdi"] = round(max(res["selic"] - 0.10, 0), 2)
    except Exception:
        pass
    CACHE_MEM["macro"] = {"ts": time.time(), "data": res}
    return res

def obter_cotacoes(symbols: List[str]) -> Dict:
    key = ",".join(sorted(symbols))
    now = time.time()
    if key in CACHE_MEM and (now - CACHE_MEM[key]["ts"] < 300):
        return CACHE_MEM[key]["data"]
    dados = dict()
    try:
        df = yf.download(symbols, period="1mo", group_by="ticker", progress=False, threads=True)
        for sym in symbols:
            try:
                sub = df[sym] if len(symbols) > 1 else df
                sub = sub.dropna(subset=["Close"])
                if not sub.empty:
                    closes = [round(float(x), 2) for x in sub["Close"].tolist()]
                    datas = [d.strftime("%d/%m") for d in sub.index]
                    atual = closes[-1]
                    ant = closes[-2] if len(closes) >= 2 else atual
                    var = ((atual - ant) / ant) * 100 if ant else 0.0
                    dados[sym] = {"nome": sym.replace(".SA", "").replace("^", ""), "atual": atual, "variacao": round(var, 2), "moeda": "USD" if sym in ["^GSPC", "BTC-USD"] else "BRL", "historico": closes[-20:], "datas": datas[-20:]}
            except Exception:
                pass
    except Exception:
        pass
    if dados:
        CACHE_MEM[key] = {"ts": now, "data": dados}
    return dados

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(request, "index.html", dict())

@app.get("/financeiro", response_class=HTMLResponse)
async def financeiro_page(request: Request):
    return templates.TemplateResponse(request, "financeiro.html", {"setores": list(SETORES.keys())})

@app.get("/promocoes", response_class=HTMLResponse)
async def promocoes_page(request: Request):
    return templates.TemplateResponse(request, "promocoes.html", {"categorias": list(RSS_PROMOCOES.keys())})

@app.get("/api/mercado-completo")
async def api_mercado():
    macro = await obter_macro_bcb()
    todos = ["^BVSP", "BRL=X", "^GSPC", "BTC-USD"] + [t for lst in SETORES.values() for t in lst]
    cotacoes_all = obter_cotacoes(todos)
    indices = {k: cotacoes_all[k] for k in ["^BVSP", "BRL=X", "^GSPC", "BTC-USD"] if k in cotacoes_all}
    setores_dados = {s: {t: cotacoes_all[t] for t in lst if t in cotacoes_all} for s, lst in SETORES.items()}
    return {"macro": macro, "indices": indices, "setores": setores_dados, "atualizado_em": datetime.now().strftime("%d/%m/%Y %H:%M")}

@app.get("/api/estrategia-momento")
async def api_estrategia():
    if "est" in CACHE_MEM and (time.time() - CACHE_MEM["est"]["ts"] < 600):
        return CACHE_MEM["est"]["data"]
    macro = await obter_macro_bcb()
    noticias = pesquisar_web("onde investir agora selic bolsa acoes fiis renda fixa brasil", 5)
    prompt = f"Comite Knz Financeira e Sucesso (Selic {macro['selic']}%, CDI {macro['cdi']}%, IPCA {macro['ipca']}%). Recomende de forma executiva o que avaliar agora para: 1) Perfil Conservador, 2) Perfil Moderado, 3) Perfil Arrojado. Noticias: {json.dumps([n['titulo'] for n in noticias], ensure_ascii=False)}"
    try:
        resp = client.chat.completions.create(model=AI_MODEL, messages=[{"role": "user", "content": prompt}], temperature=0.3, max_tokens=900)
        texto = resp.choices.message.content
    except Exception:
        texto = f"CENARIO ATUAL (Selic {macro['selic']}% | IPCA {macro['ipca']}%):\n\n? CONSERVADOR: Priorize Tesouro Selic, CDBs 100-115% CDI com liquidez e LCI/LCA isentas de IR.\n? MODERADO: Combine 60% pos-fixado/IPCA+ com 25% Fundos Imobiliarios (HGLG11, KNCR11, MXRF11) e 15% acoes pagadoras de dividendos.\n? ARROJADO: Bancos solidos (ITUB4, BBAS3), energia/saneamento (AXIA3, TAEE11, SBSP3) e exportadoras (VALE3, WEGE3)."
    res_est = {"macro": macro, "estrategia": texto}
    CACHE_MEM["est"] = {"ts": time.time(), "data": res_est}
    return res_est

@app.post("/api/pesquisa-financeira")
async def api_pesquisa_fin(req: PesquisaRequest):
    termo = re.sub(r"[^\w\s-]", "", req.termo.strip())[:120]
    noticias = pesquisar_web(f"{termo} mercado financeiro investimentos brasil", 6)
    tm = re.search(r"\b([A-Z]{4}[0-9]{1,2})\b", termo.upper())
    cotacao = obter_cotacoes([tm.group(1) + ".SA"]).get(tm.group(1) + ".SA") if tm else None
    try:
        resp = client.chat.completions.create(model=AI_MODEL, messages=[{"role": "user", "content": f"Analise executiva Knz sobre '{termo}' com base em: {json.dumps(noticias[:4], ensure_ascii=False)}"}], temperature=0.3, max_tokens=700)
        resumo = resp.choices.message.content
    except Exception:
        resumo = "Fontes e dados em tempo real carregados abaixo."
    return {"cotacao": cotacao, "resumo": resumo, "noticias": noticias}

@app.get("/api/analise-setor/{setor}")
async def api_analise_setor(setor: str):
    if setor not in SETORES:
        raise HTTPException(status_code=404, detail="Setor nao encontrado")
    noticias = pesquisar_web(f"{setor} acoes bolsa brasil perspectivas", 5)
    cotacoes = obter_cotacoes(SETORES.get(setor, list()))
    try:
        resp = client.chat.completions.create(model=AI_MODEL, messages=[{"role": "user", "content": f"Relatorio institucional Knz sobre '{setor}'. Cotacoes: {json.dumps(cotacoes, ensure_ascii=False)}. Noticias: {json.dumps([n['titulo'] for n in noticias], ensure_ascii=False)}"}], temperature=0.3, max_tokens=800)
        analise = resp.choices.message.content
    except Exception:
        analise = f"Analise {setor}: Acompanhe multiplos P/L, Dividend Yield e sensibilidade a juros."
    return {"analise": analise}

@app.get("/api/promocoes/{categoria}")
async def api_promocoes(categoria: str):
    key = f"promo_{categoria}"
    if key in CACHE_MEM and (time.time() - CACHE_MEM[key]["ts"] < 300):
        return CACHE_MEM[key]["data"]
    ofertas = buscar_ofertas_brasil(categoria, 12)
    if len(ofertas) < 4:
        rss_url = RSS_PROMOCOES.get(categoria, GNEWS + f"{categoria.replace(' ', '+')}+promocao+desconto+when:7d")
        brutos = await buscar_rss(rss_url, 12)
        for i in brutos:
            partes = i["title"].split(" - ")
            ofertas.append({"titulo": partes, "fonte": partes[-1] if len(partes) > 1 else "Monitor BR", "link": i["link"], "tag": "DESTAQUE DO DIA"})
    res = {"ofertas": ofertas[:12], "timestamp": datetime.now().strftime("%d/%m %H:%M")}
    if ofertas:
        CACHE_MEM[key] = {"ts": time.time(), "data": res}
    return res

@app.post("/api/pesquisa-promocao")
async def api_pesquisa_promo(req: PesquisaRequest):
    termo = re.sub(r"[^\w\s-]", "", req.termo.strip())[:120]
    ofertas = buscar_ofertas_brasil(termo, 12)
    if len(ofertas) < 4:
        q_enc = termo.replace(" ", "+")
        brutos = await buscar_rss(GNEWS + f"{q_enc}+(promocao+OR+desconto+OR+menor+preco+OR+oferta)+when:14d", 12)
        for i in brutos:
            partes = i["title"].split(" - ")
            ofertas.append({"titulo": partes, "fonte": partes[-1] if len(partes) > 1 else "Busca Web BR", "link": i["link"], "tag": "PRECO ENCONTRADO"})
    return {"ofertas": ofertas[:12], "timestamp": datetime.now().strftime("%d/%m %H:%M")}
