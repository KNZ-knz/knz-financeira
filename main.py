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

def buscar_ofertas_brasil(query: str, max_items: int = 12) -> List[Dict]:
    resultados = list()
    if DDGS is not None:
        try:
            q_loja = f"{query} promocao menor preco site:pelando.com.br OR site:promobit.com.br OR site:gatry.com OR site:buscape.com.br OR site:zoom.com.br"
            with DDGS() as ddgs:
                for r in ddgs.text(q_loja, region="br-pt", timelimit="w", max_results=max_items):
                    href = r.get("href", "")
                    partes_url = href.split("/")
                    dominio = partes_url[2].replace("www.", "") if len(partes_url) > 2 else "Oferta BR"
                    resultados.append({
                        "titulo": r.get("title", ""),
                        "fonte": dominio.upper(),
                        "link": href,
                        "tag": "OFERTA VERIFICADA"
                    })
        except Exception:
            pass
    return resultados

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
            ofertas.append({
                "titulo": partes[0],
                "fonte": partes[-1] if len(partes) > 1 else "Monitor BR",
                "link": i["link"],
                "tag": "DESTAQUE DO DIA"
            })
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
            ofertas.append({
                "titulo": partes[0],
                "fonte": partes[-1] if len(partes) > 1 else "Busca Web BR",
                "link": i["link"],
                "tag": "PRECO ENCONTRADO"
            })
    return {"ofertas": ofertas[:12], "timestamp": datetime.now().strftime("%d/%m %H:%M")}
