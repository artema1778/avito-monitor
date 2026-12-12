"""
Парсер поиска Авито — АНОНИМНЫЙ РЕЖИМ (без бана аккаунта).

Гарантии безопасности аккаунта:
1. Никакого логина. Парсер НЕ отправляет Cookie, НЕ использует токены,
   НЕ заходит под твоим аккаунтом. Только публичная выдача, как случайный гость.
2. Нет хранения сессии/куки между запросами.
3. Случайные задержки, чтобы не долбить сайт (имитация человека).
"""
from __future__ import annotations

import asyncio
import random
import re
from dataclasses import dataclass

try:
    import httpx
except ImportError:  # httpx нужен только для сетевого режима
    httpx = None  # type: ignore


@dataclass(frozen=True)
class Listing:
    id: int
    title: str
    price: int
    url: str
    location: str
    delivery: bool


# Признак, что нас заблокировали / отдали капчу.
_CAPTCHA_MARKERS = (
    "Доступ ограничен",
    "проблема с IP",
    "captcha",
    "Подтвердите, что вы не робот",
    "firewall",
)

_DELIVERY_HINTS = ("авито доставк", "доставка", "отправлю")

# Набор обычных браузерных User-Agent'ов (случайный выбор = меньше палева).
_USER_AGENTS = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 12; SM-G991B) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/123.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
)


class CaptchaError(RuntimeError):
    """Авито отдал капчу/блок по IP. Аккаунт тут ни при чём — мы не логинимся."""


class AvitoParser:
    def __init__(self, region: str = "", proxy: str | None = None):
        self.region = region.strip()
        self._proxy = proxy or None
        if httpx is None:
            self._client = None
            return
        # ВАЖНО: никаких cookies. Полностью анонимный клиент.
        self._client = httpx.AsyncClient(
            timeout=25.0,
            follow_redirects=True,
            proxy=self._proxy,
            cookies=None,
            headers={
                "Accept-Language": "ru-RU,ru;q=0.9",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "DNT": "1",
            },
        )

    async def close(self):
        if self._client is not None:
            await self._client.aclose()

    def _build_url(self, query: str, min_price: int, max_price: int) -> str:
        host = f"https://www.avito.ru/{self.region}/telefony" if self.region \
            else "https://www.avito.ru/all/telefony"
        q = query.replace(" ", "+")
        # s=104 — сортировка «по дате», чтобы свежие всегда сверху
        return f"{host}?q={q}&pmin={min_price}&pmax={max_price}&s=104"

    async def fetch(self, query: str, min_price: int, max_price: int) -> list[Listing]:
        if self._client is None:
            raise RuntimeError("httpx не установлен: pip install -r requirements.txt")

        # Человеческая пауза перед запросом (антипалево).
        await asyncio.sleep(random.uniform(2.0, 6.0))

        headers = {"User-Agent": random.choice(_USER_AGENTS)}
        url = self._build_url(query, min_price, max_price)
        resp = await self._client.get(url, headers=headers)

        body = resp.text or ""
        if resp.status_code == 403 or resp.status_code == 429 or any(
            m.lower() in body.lower() for m in _CAPTCHA_MARKERS
        ):
            raise CaptchaError(
                f"Avito отдал блок/капчу (HTTP {resp.status_code}). "
                "Это блок IP, не аккаунта. Поможет прокси (PROXY_URL) или пауза."
            )
        if resp.status_code != 200:
            raise RuntimeError(f"Avito HTTP {resp.status_code}")

        return self._parse_html(body)

    def _parse_html(self, html: str) -> list[Listing]:
        """
        Достаём объявления из HTML.
        Авито меняет вёрстку, поэтому парсим по признакам, а не по CSS-классам.
        """
        listings: list[Listing] = []
        seen: set[int] = set()

        # Ссылки вида /.../..._1234567890 (ID в конце slug)
        for m in re.finditer(r'href="(https?://www\.avito\.ru/[^"]*?_(\d{8,}))"', html):
            url, raw_id = m.group(1), m.group(2)
            lid = int(raw_id)
            if lid in seen:
                continue
            seen.add(lid)

            tail = html[m.end(): m.end() + 2000]
            price_m = re.search(r'(\d[\d\s\u00a0]*)\s*₽', tail)
            if not price_m:
                continue
            price = int(re.sub(r"\D", "", price_m.group(1)))
            if price <= 0:
                continue

            title_m = re.search(r'<img[^>]+alt="([^"]+)"', tail)
            title = title_m.group(1).strip() if title_m else "Объявление"

            loc_m = re.search(r'"location"[:\s]*"([^"]{2,60})"', tail)
            location = loc_m.group(1) if loc_m else ""

            lower = (title + " " + tail[:800]).lower()
            delivery = any(h in lower for h in _DELIVERY_HINTS)

            listings.append(
                Listing(
                    id=lid,
                    title=title,
                    price=price,
                    url=url.split("?")[0],
                    location=location,
                    delivery=delivery,
                )
            )

        return listings


    def _parse_html(self, html: str) -> list[Listing]:
        """
        Достаём объявления из HTML.
        Авито меняет вёрстку, поэтому парсим по признакам, а не по CSS-классам.
        """
        listings: list[Listing] = []
        seen: set[int] = set()

        # Ссылки вида /.../..._1234567890 (ID в конце slug)
        for m in re.finditer(r'href="(https?://www\.avito\.ru/[^"]*?_(\d{8,}))"', html):
            url, raw_id = m.group(1), m.group(2)
            lid = int(raw_id)
            if lid in seen:
                continue
            seen.add(lid)

            # Цена: ближайший блок с ₽ после ссылки
            tail = html[m.end(): m.end() + 2000]
            price_m = re.search(r'(\d[\d\s\u00a0]*)\s*₽', tail)
            if not price_m:
                continue
            price = int(re.sub(r"\D", "", price_m.group(1)))
            if price <= 0:
                continue

            # Заголовок — текст ссылки или alt картинки
            title_m = re.search(r'<img[^>]+alt="([^"]+)"', tail)
            title = title_m.group(1).strip() if title_m else "Объявление"

            loc_m = re.search(r'"location"[:\s]*"([^"]{2,60})"', tail)
            location = loc_m.group(1) if loc_m else ""

            lower = (title + " " + tail[:800]).lower()
            delivery = any(h in lower for h in _DELIVERY_HINTS)

            listings.append(
                Listing(
                    id=lid,
                    title=title,
                    price=price,
                    url=url.split("?")[0],
                    location=location,
                    delivery=delivery,
                )
            )

        return listings
