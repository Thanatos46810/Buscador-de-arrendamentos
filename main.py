import asyncio
import sys
from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from scraper import buscar_fotos_anuncio, executar_busca, url_permitida_fotos

app = FastAPI(title="Radar de Arrendamentos API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

executor = ThreadPoolExecutor(max_workers=2)


def _rodar_async_isolado(coro_fn, *args):
    # Cria um ProactorEventLoop isolado para o Playwright no Windows
    if sys.platform == "win32":
        loop = asyncio.ProactorEventLoop()
    else:
        loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro_fn(*args))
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
    tipo: str = Query("all"),
):
    loop = asyncio.get_running_loop()
    anuncios = await loop.run_in_executor(
        executor, _rodar_async_isolado, executar_busca, cidade, tipologia, max_preco, tipo
    )
    precos_validos = [a["preco_num"] for a in anuncios if a["preco_num"] < 999999]
    media = round(sum(precos_validos) / len(precos_validos)) if precos_validos else 0

    return {
        "total": len(anuncios),
        "media_preco": media,
        "anuncios": anuncios,
    }


@app.get("/api/fotos")
async def obter_fotos_anuncio(url: str = Query(...)):
    if not url_permitida_fotos(url):
        raise HTTPException(status_code=400, detail="Domínio não permitido.")

    loop = asyncio.get_running_loop()
    fotos = await loop.run_in_executor(
        executor, _rodar_async_isolado, buscar_fotos_anuncio, url
    )

    return {
        "url": url,
        "total": len(fotos),
        "fotos": fotos,
    }
