import asyncio
import re
import time
import unicodedata
from urllib.parse import urljoin, urlparse

from playwright.async_api import async_playwright

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

CHROMIUM_ARGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
]

ALLOWED_PHOTO_HOSTS = {
    "olx.pt",
    "www.olx.pt",
    "casa.sapo.pt",
}

_FOTOS_CACHE: dict[str, tuple[float, list[str]]] = {}
_FOTOS_CACHE_TTL = 600  # 10 minutos

_INVALID_IMG_KEYWORDS = (
    "placeholder",
    "no-photo",
    "no_photo",
    "noimage",
    "nophoto",
    "sem-foto",
    "sem_foto",
    "default-image",
    "logo",
    "favicon",
    "sprite",
    "avatar",
    "pixel",
    "icon",
    "loading",
    "spinner",
    "blank.",
    "badge",
    "banner",
    "flag",
    "1x1",
)


def slugify(texto: str) -> str:
    normalizado = unicodedata.normalize("NFKD", texto or "")
    sem_acentos = "".join(ch for ch in normalizado if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "-", sem_acentos.lower()).strip("-")


def extrair_preco_numero(texto: str) -> int | None:
    if not texto:
        return None
    limpo = re.sub(r"[^\d]", "", texto.split(",")[0])
    return int(limpo) if limpo else None


def corresponde_tipologia(titulo: str, tipologia: str) -> bool:
    if not tipologia:
        return True
    tip = tipologia.strip().lower()
    if tip in ("todos", "any", "todas", ""):
        return True

    match_req = re.match(r"t(\d+)", tip)
    if not match_req:
        return True
    req_num = int(match_req.group(1))

    encontrados = [int(n) for n in re.findall(r"\bt(\d+)\b", (titulo or "").lower())]
    if not encontrados:
        return True

    if req_num >= 3:
        return any(n >= 3 for n in encontrados)
    return req_num in encontrados


def url_permitida_fotos(url: str) -> bool:
    try:
        parsed = urlparse(url)
        return parsed.scheme in ("http", "https") and parsed.netloc.lower() in ALLOWED_PHOTO_HOSTS
    except Exception:
        return False


def _normalizar_url_imagem(raw: str, base_url: str) -> str | None:
    if not raw:
        return None
    url = raw.strip()
    if not url or url.startswith("data:") or url.startswith("blob:"):
        return None
    if url.startswith("//"):
        url = f"https:{url}"
    elif url.startswith("/"):
        url = urljoin(base_url, url)

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None

    low = url.lower()
    if low.endswith(".svg") or low.endswith(".gif"):
        return None
    if any(k in low for k in _INVALID_IMG_KEYWORDS):
        return None
    return url


def _chave_dedupe_imagem(url: str) -> str:
    low = url.lower()
    if "olxcdn.com" in low:
        return low.replace("olxcdn.com:443/", "olxcdn.com/").split(";")[0]
    if "media.casasapo.pt/z" in low:
        return re.sub(r"/z\d+x\d+/", "/", low)
    return low


def _adicionar_unico(destino: list[str], vistos: set[str], raw: str, base_url: str):
    url = _normalizar_url_imagem(raw, base_url)
    if not url:
        return
    chave = _chave_dedupe_imagem(url)
    if chave not in vistos:
        vistos.add(chave)
        destino.append(url)


def _melhor_src_de_srcset(srcset: str) -> str | None:
    if not srcset:
        return None
    candidatos = []
    for parte in srcset.split(","):
        pedacos = parte.strip().split()
        if not pedacos:
            continue
        url = pedacos[0]
        peso = 0
        if len(pedacos) > 1:
            m = re.match(r"(\d+)", pedacos[1])
            if m:
                peso = int(m.group(1))
        candidatos.append((peso, url))
    if not candidatos:
        return None
    candidatos.sort(key=lambda x: x[0], reverse=True)
    return candidatos[0][1]


_NON_HOUSING_KEYWORDS = (
    "garagem",
    "estacionamento",
    "box ",
    "parqueamento",
    "arrecadação",
    "arrecadacao",
    "armazém",
    "armazem",
    "loja",
    "escritório",
    "escritorio",
    "terreno",
    "prédio",
    "predio",
)


def _limpar_texto(texto: str) -> str:
    return " ".join((texto or "").split()).strip()


def _eh_habitacao(titulo: str, link: str) -> bool:
    alvo = f"{titulo} {link}".lower()
    return not any(k in alvo for k in _NON_HOUSING_KEYWORDS)


def _upgrade_casasapo_img_size(url: str) -> str:
    if "media.casasapo.pt/Z" in url:
        return re.sub(r"/Z\d+x\d+/", "/Z720x540/", url)
    return url


def _upgrade_olx_img_size(url: str) -> str:
    # Normaliza :443 e melhora resolução/qualidade das imagens do CDN do OLX
    if "olxcdn.com" in url:
        url = url.replace("olxcdn.com:443/", "olxcdn.com/")
        if ";s=" in url:
            url = re.sub(r";s=\d+x\d+", ";s=1000x700", url)
        if ";q=" in url:
            url = re.sub(r";q=\d+", ";q=85", url)
    return url


async def _rolar_para_carregar_imagens(page):
    try:
        for y in (600, 1400, 2200, 3000, 3800):
            await page.evaluate(f"window.scrollTo(0, {y})")
            await page.wait_for_timeout(250)
        await page.evaluate("window.scrollTo(0, 0)")
    except Exception:
        pass


async def _extrair_imagens_card(card, base_url: str) -> list[str]:
    imagens: list[str] = []
    vistos: set[str] = set()
    try:
        brutos = await card.evaluate(
            """(el) => {
                const urls = [];
                el.querySelectorAll('img').forEach(img => {
                    const ds = img.getAttribute('data-src') || img.getAttribute('data-original') || img.getAttribute('data-lazy') || img.getAttribute('data-lazy-src');
                    const ss = img.getAttribute('data-srcset') || img.getAttribute('srcset');
                    const s = img.getAttribute('src');
                    if (ss) urls.push({ kind: 'srcset', val: ss });
                    if (ds) urls.push({ kind: 'url', val: ds });
                    if (s) urls.push({ kind: 'url', val: s });
                });
                el.querySelectorAll('[data-background], [style*="background-image"]').forEach(node => {
                    const bgAttr = node.getAttribute('data-background');
                    if (bgAttr) urls.push({ kind: 'url', val: bgAttr });
                    const st = node.getAttribute('style') || '';
                    const m = st.match(/background-image\\s*:\\s*url\\(['"]?([^'")]+)['"]?\\)/i);
                    if (m && m[1]) urls.push({ kind: 'url', val: m[1] });
                });
                return urls;
            }"""
        )
        for item in brutos:
            val = _melhor_src_de_srcset(item["val"]) if item["kind"] == "srcset" else item["val"]
            if val:
                if "olx.pt" in base_url:
                    val = _upgrade_olx_img_size(val)
                elif "casa.sapo.pt" in base_url:
                    val = _upgrade_casasapo_img_size(val)
                _adicionar_unico(imagens, vistos, val, base_url)
    except Exception:
        pass
    return imagens


async def _fechar_cookies(page):
    seletores = [
        "#onetrust-accept-btn-handler",
        "button:has-text('Aceitar')",
        "button:has-text('Aceitar todos')",
        "button:has-text('Concordo')",
    ]
    for sel in seletores:
        try:
            btn = page.locator(sel).first
            if await btn.count():
                await btn.click(timeout=1500)
                await page.wait_for_timeout(300)
                break
        except Exception:
            pass


async def buscar_olx(
    page,
    cidade: str,
    tipologia: str,
    max_preco: int,
    tipo: str = "all",
) -> list[dict]:
    resultados = []
    slug_cidade = slugify(cidade)
    tip = (tipologia or "todos").strip().lower()

    cat_map = {
        "apartamento": "apartamentos-arrenda",
        "moradia": "casas-moradias-arrenda",
        "quarto": "quartos-para-aluguer",
        "all": "apartamentos-arrenda",
    }
    cat = cat_map.get((tipo or "all").lower(), "apartamentos-arrenda")

    params = []
    if max_preco > 0:
        params.append(f"search%5Bfilter_float_price%3Ato%5D={max_preco}")
    if tip in ("t0", "t1", "t2", "t3") and cat != "quartos-para-aluguer":
        params.append(f"search%5Bfilter_enum_tipologia%5D%5B0%5D={tip}")
    qs = f"?{'&'.join(params)}" if params else ""

    # Usa a rota oficial da cidade (ex: apartamentos-arrenda/aveiro/)
    candidatas = []
    if slug_cidade:
        candidatas.append(
            (f"https://www.olx.pt/imoveis/apartamento-casa-a-venda/{cat}/{slug_cidade}/{qs}", False)
        )
        candidatas.append(
            (f"https://www.olx.pt/imoveis/apartamento-casa-a-venda/{cat}/q-{slug_cidade}/{qs}", True)
        )
    else:
        candidatas.append(
            (f"https://www.olx.pt/imoveis/apartamento-casa-a-venda/{cat}/{qs}", False)
        )

    url_usada = candidatas[0][0]
    usou_fallback_q = False
    try:
        total_cards = 0
        for u, is_q in candidatas:
            url_usada = u
            usou_fallback_q = is_q
            await page.goto(u, wait_until="domcontentloaded", timeout=25000)
            await page.wait_for_timeout(2000)
            await _fechar_cookies(page)
            total_cards = await page.locator('[data-cy="l-card"]').count()
            print(f"[OLX] URL: {u} | cards encontrados: {total_cards}")
            if total_cards > 0:
                break

        # Rola progressivamente para disparar lazy-load das miniaturas em todos os cards
        await _rolar_para_carregar_imagens(page)

        cards = page.locator('[data-cy="l-card"]')
        count = min(total_cards, 20)

        for i in range(count):
            card = cards.nth(i)
            titulo = _limpar_texto(
                await card.locator("h4, h6").first.inner_text()
                if await card.locator("h4, h6").count()
                else "Sem título"
            )
            preco_txt = _limpar_texto(
                await card.locator('[data-testid="ad-price"]').first.inner_text()
                if await card.locator('[data-testid="ad-price"]').count()
                else "Sob consulta"
            )
            local_txt = _limpar_texto(
                await card.locator('[data-testid="location-date"]').first.inner_text()
                if await card.locator('[data-testid="location-date"]').count()
                else cidade
            )
            local_limpo = local_txt.split("-")[0].strip()
            href = await card.locator("a").first.get_attribute("href") if await card.locator("a").count() else None

            link = f"https://www.olx.pt{href}" if href and href.startswith("/") else (href or url_usada)
            preco_num = extrair_preco_numero(preco_txt)

            if max_preco > 0 and preco_num and preco_num > max_preco:
                continue
            if not corresponde_tipologia(titulo, tipologia):
                continue
            if tipo != "quarto" and not _eh_habitacao(titulo, link):
                continue
            # Na busca por palavra-chave (/q-...), evita anúncios de outras cidades
            if usou_fallback_q and slug_cidade and slug_cidade not in slugify(local_limpo):
                continue

            imagens = await _extrair_imagens_card(card, "https://www.olx.pt")

            resultados.append({
                "portal": "OLX",
                "titulo": titulo,
                "preco_texto": preco_txt,
                "preco_num": preco_num or 999999,
                "local": local_limpo,
                "link": link,
                "imagem": imagens[0] if imagens else "",
                "imagens": imagens,
            })
    except Exception as e:
        print(f"[OLX] Erro ({url_usada}): {e}")

    return resultados


async def buscar_casasapo(
    page,
    cidade: str,
    tipologia: str,
    max_preco: int,
    tipo: str = "all",
) -> list[dict]:
    resultados = []
    slug_cidade = slugify(cidade)
    prop_map = {
        "apartamento": "apartamentos",
        "moradia": "moradias",
        "quarto": "quartos",
        "all": "apartamentos",
    }
    prop = prop_map.get((tipo or "all").lower(), "apartamentos")

    # Rota oficial do Casa Sapo que traz imóveis residenciais reais (1 requisição só)
    url_usada = f"https://casa.sapo.pt/alugar-{prop}/{slug_cidade}/"
    try:
        await page.goto(url_usada, wait_until="domcontentloaded", timeout=25000)
        await page.wait_for_timeout(2000)
        await _fechar_cookies(page)
        total_cards = await page.locator(".property").count()
        print(f"[Casa Sapo] URL: {url_usada} | cards encontrados: {total_cards}")

        # Rola progressivamente para disparar lazy-load das miniaturas
        await _rolar_para_carregar_imagens(page)

        cards = page.locator(".property")
        count = min(total_cards, 25)

        for i in range(count):
            card = cards.nth(i)
            titulo = _limpar_texto(
                await card.locator(".property-type").first.inner_text()
                if await card.locator(".property-type").count()
                else "Imóvel"
            )
            preco_txt = _limpar_texto(
                await card.locator(".property-price-value").first.inner_text()
                if await card.locator(".property-price-value").count()
                else "Sob consulta"
            )
            local_txt = _limpar_texto(
                await card.locator(".property-location").first.inner_text()
                if await card.locator(".property-location").count()
                else cidade
            )
            href = await card.locator("a").first.get_attribute("href") if await card.locator("a").count() else None

            link = f"https://casa.sapo.pt{href}" if href and href.startswith("/") else (href or url_usada)
            preco_num = extrair_preco_numero(preco_txt)

            if max_preco > 0 and preco_num and preco_num > max_preco:
                continue
            if not corresponde_tipologia(titulo, tipologia):
                continue
            if tipo != "quarto" and not _eh_habitacao(titulo, link):
                continue

            imagens = await _extrair_imagens_card(card, "https://casa.sapo.pt")

            resultados.append({
                "portal": "Casa Sapo",
                "titulo": titulo,
                "preco_texto": preco_txt,
                "preco_num": preco_num or 999999,
                "local": local_txt,
                "link": link,
                "imagem": imagens[0] if imagens else "",
                "imagens": imagens,
            })
    except Exception as e:
        print(f"[Casa Sapo] Erro ({url_usada}): {e}")

    return resultados


async def executar_busca(
    cidade: str,
    tipologia: str = "todos",
    max_preco: int = 0,
    tipo: str = "all",
) -> list[dict]:
    async with async_playwright() as p:
        # Dica: se algum site pedir captcha localmente, troque headless=True para headless=False
        browser = await p.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        context = await browser.new_context(
            user_agent=USER_AGENT,
            locale="pt-PT",
            viewport={"width": 1280, "height": 800},
        )
        page1 = await context.new_page()
        page2 = await context.new_page()

        olx_res, sapo_res = await asyncio.gather(
            buscar_olx(page1, cidade, tipologia, max_preco, tipo),
            buscar_casasapo(page2, cidade, tipologia, max_preco, tipo),
        )

        await browser.close()

    tudo = olx_res + sapo_res
    tudo.sort(key=lambda x: x["preco_num"])
    return tudo


async def buscar_fotos_anuncio(url: str) -> list[str]:
    if not url_permitida_fotos(url):
        return []

    agora = time.time()
    cached = _FOTOS_CACHE.get(url)
    if cached and (agora - cached[0]) < _FOTOS_CACHE_TTL:
        return cached[1]

    parsed = urlparse(url)
    host = parsed.netloc.lower()
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    fotos: list[str] = []
    vistos: set[str] = set()

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=CHROMIUM_ARGS)
        context = await browser.new_context(
            user_agent=USER_AGENT,
            locale="pt-PT",
            viewport={"width": 1280, "height": 800},
        )
        page = await context.new_page()

        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=25000)
            await page.wait_for_timeout(2000)
            await _fechar_cookies(page)

            # Tenta clicar na galeria para disparar carregamento dos slides
            if "casa.sapo.pt" in host:
                try:
                    await page.locator(".detail-media-gallery, .property-photos, .swiper").first.scroll_into_view_if_needed(timeout=1500)
                except Exception:
                    pass

            html = await page.content()
            dados = await page.evaluate(
                """() => {
                    const out = [];
                    const og = document.querySelector('meta[property="og:image"]');
                    if (og && og.content) out.push({ kind: 'url', val: og.content });

                    const seletores = [
                        '[data-testid="ad-photo"] img',
                        '.swiper-slide img',
                        '.detail-media-gallery img',
                        '.gallery img',
                        '.carousel-item img',
                        '.property-photos img',
                        '.photo-gallery img',
                        'picture source',
                        'img'
                    ];
                    const seen = new Set();
                    for (const sel of seletores) {
                        document.querySelectorAll(sel).forEach(el => {
                            if (seen.has(el)) return;
                            seen.add(el);
                            // Evita pegar fotos de anúncios recomendados no rodapé se já houver galeria
                            if (el.closest('footer, .similar-properties, [data-testid="similar-ads"]')) return;
                            const ds = el.getAttribute('data-src') || el.getAttribute('data-original') || el.getAttribute('data-lazy') || el.getAttribute('data-lazy-src');
                            const ss = el.getAttribute('data-srcset') || el.getAttribute('srcset');
                            const s = el.getAttribute('src');
                            if (ss) out.push({ kind: 'srcset', val: ss });
                            if (ds) out.push({ kind: 'url', val: ds });
                            if (s) out.push({ kind: 'url', val: s });
                        });
                    }
                    document.querySelectorAll('.swiper-slide [data-background], .swiper-slide [style*="background-image"], .detail-media-gallery [style*="background-image"]').forEach(el => {
                        const bg = el.getAttribute('data-background');
                        if (bg) out.push({ kind: 'url', val: bg });
                        const st = el.getAttribute('style') || '';
                        const m = st.match(/background-image\\s*:\\s*url\\(['"]?([^'")]+)['"]?\\)/i);
                        if (m && m[1]) out.push({ kind: 'url', val: m[1] });
                    });
                    return out;
                }"""
            )

            # Extração extra a partir do HTML/JSON embutido
            if "olx.pt" in host:
                for m in re.findall(r"https://ireland\.apollo\.olxcdn\.com(?::443)?/v1/files/[A-Za-z0-9_-]+/image(?:;s=\d+x\d+)?(?:;q=\d+)?", html):
                    _adicionar_unico(fotos, vistos, _upgrade_olx_img_size(m), base_url)
            elif "casa.sapo.pt" in host:
                for m in re.findall(r"https://[a-z0-9.-]*(?:casasapo\.pt|casa\.sapo\.pt|imgs\.sapo\.pt|imoclick\.pt)[^\"'\s)<>]+", html, re.I):
                    if any(seg in m.lower() for seg in ("thumb", "_sm", "64x", "100x", "120x", "logo")):
                        continue
                    if re.search(r"\.(?:jpg|jpeg|webp)", m, re.I) or "/Tphoto/" in m:
                        _adicionar_unico(fotos, vistos, m, base_url)

            for item in dados:
                val = _melhor_src_de_srcset(item["val"]) if item["kind"] == "srcset" else item["val"]
                if not val:
                    continue
                if "olx.pt" in host:
                    # Prioriza imagens do CDN do OLX
                    if "olxcdn.com" not in val:
                        continue
                    val = _upgrade_olx_img_size(val)
                elif "casa.sapo.pt" in host:
                    low = val.lower()
                    if any(seg in low for seg in ("logo", "avatar", "agency", "agencia", "icon", "badge")):
                        continue
                    if not any(d in low for d in ("casasapo.pt", "sapo.pt", "imoclick", "cdn", "media", "img")):
                        continue
                _adicionar_unico(fotos, vistos, val, base_url)
        except Exception as e:
            print(f"[FOTOS] Erro ({url}): {e}")
        finally:
            await browser.close()

    # Limita a 25 fotos para manter resposta leve
    fotos = fotos[:25]
    _FOTOS_CACHE[url] = (agora, fotos)
    return fotos
