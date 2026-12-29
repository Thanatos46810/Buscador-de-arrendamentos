import asyncio
import sys
from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from scraper import executar_busca

app = FastAPI(title="Radar de Arrendamentos API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

executor = ThreadPoolExecutor(max_workers=2)


def _rodar_scraper_windows(cidade: str, tipologia: str, max_preco: int):
    # Cria um ProactorEventLoop isolado para o Playwright no Windows
    if sys.platform == "win32":
        loop = asyncio.ProactorEventLoop()
    else:
        loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(executar_busca(cidade, tipologia, max_preco))
    finally:
        loop.close()


@app.get("/")
async def home():
    return FileResponse("index.html")


@app.get("/api/buscar")
async def buscar_imoveis(
    cidade: str = Query("aveiro"),
    tipologia: str = Query("todos"),
    max_preco: int = Query(900),
):
    loop = asyncio.get_running_loop()
    anuncios = await loop.run_in_executor(
        executor, _rodar_scraper_windows, cidade, tipologia, max_preco
    )
    precos_validos = [a["preco_num"] for a in anuncios if a["preco_num"] < 999999]
    media = round(sum(precos_validos) / len(precos_validos)) if precos_validos else 0

    return {
        "total": len(anuncios),
        "media_preco": media,
        "anuncios": anuncios,
    }