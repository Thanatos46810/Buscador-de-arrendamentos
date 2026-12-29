import asyncio
import re
from playwright.async_api import async_playwright

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def extrair_preco_numero(texto: str) -> int | None:
    if not texto:
        return None
    limpo = re.sub(r"[^\d]", "", texto.split(",")[0])
    return int(limpo) if limpo else None


async def buscar_olx(page, cidade: str, tipologia: str, max_preco: int) -> list[dict]:
    resultados = []
    termo_tipo = f"{tipologia.lower()}-" if tipologia != "todos" else ""
    url = f"https://www.olx.pt/imoveis/apartamento-casa-a-venda/arrendar/{termo_tipo}{cidade.lower().replace(' ', '-')}/"

    if max_preco > 0:
        url += f"?search%5Bfilter_float_price:to%5D={max_preco}"

    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=25000)
        await page.wait_for_timeout(2500)

        # Tenta fechar banner de cookies se aparecer
        try:
            await page.locator("#onetrust-accept-btn-handler").click(timeout=2000)
        except Exception:
            pass

        cards = page.locator('[data-cy="l-card"]')
        count = min(await cards.count(), 15)

        for i in range(count):
            card = cards.nth(i)
            titulo = (await card.locator("h4, h6").first.inner_text()).strip() if await card.locator("h4, h6").count() else "Sem título"
            preco_txt = (await card.locator('[data-testid="ad-price"]').first.inner_text()).strip() if await card.locator('[data-testid="ad-price"]').count() else "Sob consulta"
            local_txt = (await card.locator('[data-testid="location-date"]').first.inner_text()).strip() if await card.locator('[data-testid="location-date"]').count() else cidade
            href = await card.locator("a").first.get_attribute("href")

            link = f"https://www.olx.pt{href}" if href and href.startswith("/") else (href or url)
            preco_num = extrair_preco_numero(preco_txt)

            if max_preco > 0 and preco_num and preco_num > max_preco:
                continue

            resultados.append({
                "portal": "OLX",
                "titulo": titulo,
                "preco_texto": preco_txt,
                "preco_num": preco_num or 999999,
                "local": local_txt.split("-")[0].strip(),
                "link": link,
            })
    except Exception as e:
        print(f"[OLX] Erro: {e}")

    return resultados


async def buscar_casasapo(page, cidade: str, tipologia: str, max_preco: int) -> list[dict]:
    resultados = []
    slug_cidade = cidade.lower().replace(" ", "-")
    url = f"https://casa.sapo.pt/arrendar-apartamentos/{slug_cidade}/"

    if max_preco > 0:
        url += f"?pm={max_preco}"

    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=25000)
        await page.wait_for_timeout(2500)

        cards = page.locator(".property")
        count = min(await cards.count(), 15)

        for i in range(count):
            card = cards.nth(i)
            titulo = (await card.locator(".property-type").first.inner_text()).strip() if await card.locator(".property-type").count() else "Imóvel"
            preco_txt = (await card.locator(".property-price-value").first.inner_text()).strip() if await card.locator(".property-price-value").count() else "Sob consulta"
            local_txt = (await card.locator(".property-location").first.inner_text()).strip() if await card.locator(".property-location").count() else cidade
            href = await card.locator("a").first.get_attribute("href")

            link = f"https://casa.sapo.pt{href}" if href and href.startswith("/") else (href or url)
            preco_num = extrair_preco_numero(preco_txt)

            if max_preco > 0 and preco_num and preco_num > max_preco:
                continue

            resultados.append({
                "portal": "Casa Sapo",
                "titulo": titulo,
                "preco_texto": preco_txt,
                "preco_num": preco_num or 999999,
                "local": local_txt,
                "link": link,
            })
    except Exception as e:
        print(f"[Casa Sapo] Erro: {e}")

    return resultados


async def executar_busca(cidade: str, tipologia: str = "todos", max_preco: int = 0) -> list[dict]:
    async with async_playwright() as p:
        # Dica: se algum site pedir captcha localmente, troque headless=True para headless=False
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            user_agent=USER_AGENT,
            locale="pt-PT",
            viewport={"width": 1280, "height": 800},
        )
        page1 = await context.new_page()
        page2 = await context.new_page()

        olx_res, sapo_res = await asyncio.gather(
            buscar_olx(page1, cidade, tipologia, max_preco),
            buscar_casasapo(page2, cidade, tipologia, max_preco),
        )

        await browser.close()

    tudo = olx_res + sapo_res
    tudo.sort(key=lambda x: x["preco_num"])
    return tudo