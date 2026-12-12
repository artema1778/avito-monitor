"""
Telegram-бот-монитор Авито (режим «без бана аккаунта»).

Принципы:
- Парсим ПУБЛИЧНУЮ выдачу Авито АНОНИМНО. Твой аккаунт НЕ используется,
  cookie/логин/пароль не отправляются → бан аккаунта невозможен.
- Случайные интервалы между проверками + пауза при капче (блокируется IP, не аккаунт).
- Новые объявления в диапазоне цены → сообщение в Telegram с кнопкой «Открыть».
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import sqlite3
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CommandHandler, ContextTypes

from avito_parser import AvitoParser, CaptchaError, Listing

# `.env` нужен только для локального запуска. На Bothost настройки приходят
# из «Переменных окружения» панели, поэтому python-dotenv не обязателен.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO
)
log = logging.getLogger("avito_bot")


def _int_env(name: str, default: int) -> int:
    try:
        return int((os.getenv(name) or "").strip())
    except ValueError:
        return default


# BOT_TOKEN на Bothost подставляется автоматически из настроек бота.
BOT_TOKEN = (os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
OWNER_CHAT_ID = _int_env("OWNER_CHAT_ID", 0)

# --- Настройки поиска -------------------------------------------------------
# Значения по умолчанию заданы В КОДЕ, т.к. на бесплатном тарифе Bothost
# переменные окружения недоступны. Меняешь тут и заливаешь новый код на GitHub.
# Если переменная окружения задана — она важнее этих значений.
QUERY = (os.getenv("QUERY") or "iphone 11").strip()
MIN_PRICE = _int_env("MIN_PRICE", 2000)
MAX_PRICE = _int_env("MAX_PRICE", 7000)
REGION = (os.getenv("REGION") or "").strip()
POLL_SECONDS = max(15, _int_env("POLL_SECONDS", 30))
PROXY_URL = (os.getenv("PROXY_URL") or "").strip() or None
# Рыночная цена такого же телефона: чтобы писать «выгодно, +5500 ₽».
MARKET_PRICE = _int_env("MARKET_PRICE", 8500)


def _db_path() -> Path:
    """Постоянный каталог /app/data на Bothost — иначе база теряется на рестарте."""
    data_dir = os.getenv("DATA_DIR") or "/app/data"
    path = Path(data_dir)
    try:
        path.mkdir(parents=True, exist_ok=True)
        return path / "seen.db"
    except OSError:
        # Локальный запуск без прав: кладём рядом со скриптом.
        return Path(__file__).with_name("seen.db")


DB_PATH = _db_path()


# --- Хранилище увиденных объявлений -----------------------------------------
def _init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE IF NOT EXISTS seen (id INTEGER PRIMARY KEY)")
    # Кому слать уведомления: чат регистрируется сам при /start.
    conn.execute("CREATE TABLE IF NOT EXISTS chats (id INTEGER PRIMARY KEY)")
    if OWNER_CHAT_ID:
        conn.execute("INSERT OR IGNORE INTO chats (id) VALUES (?)", (OWNER_CHAT_ID,))
    conn.commit()
    return conn


_conn = _init_db()


def add_chat(chat_id: int) -> None:
    _conn.execute("INSERT OR IGNORE INTO chats (id) VALUES (?)", (chat_id,))
    _conn.commit()


def all_chats() -> list[int]:
    return [row[0] for row in _conn.execute("SELECT id FROM chats")]


async def notify_all(bot, text: str, reply_markup=None) -> None:
    """Разослать сообщение всем подписанным чатам (обычно один — владелец)."""
    for chat_id in all_chats():
        try:
            await bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup)
            await asyncio.sleep(1.0)  # лимит Telegram ~1 сообщение/сек в один чат
        except Exception as e:  # noqa: BLE001
            log.warning("Не смог отправить в %s: %s", chat_id, e)


def is_seen(listing_id: int) -> bool:
    cur = _conn.execute("SELECT 1 FROM seen WHERE id=?", (listing_id,))
    return cur.fetchone() is not None


def mark_seen(listing_id: int) -> None:
    _conn.execute("INSERT OR IGNORE INTO seen (id) VALUES (?)", (listing_id,))
    _conn.commit()


# --- Отправка объявления ----------------------------------------------------
async def send_listing(bot, listing: Listing, hot: bool = False) -> None:
    prefix = "ГОРЯЧАЯ НАХОДКА" if hot else "Новое объявление"
    delivery = "Есть Авито Доставка" if listing.delivery else "Доставка не указана"
    loc = f"\n{listing.location}" if listing.location else ""

    profit_line = ""
    if MARKET_PRICE > 0:
        profit = MARKET_PRICE - listing.price
        pct = round(profit * 100 / MARKET_PRICE) if MARKET_PRICE else 0
        if profit > 0:
            profit_line = f"\nВыгода ~ +{profit} ₽ ({pct}% ниже рынка) — ВЫГОДНО"
        else:
            profit_line = f"\nДороже рынка на {-profit} ₽ — не выгодно"

    text = (
        f"{prefix}\n\n"
        f"{listing.title}\n"
        f"Цена: {listing.price} ₽"
        f"{profit_line}\n"
        f"{delivery}{loc}"
    )
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("Открыть объявление →", url=listing.url)]]
    )
    await notify_all(bot, text, reply_markup=kb)


# --- Цикл мониторинга -------------------------------------------------------
async def monitor_loop(app: Application) -> None:
    parser = AvitoParser(region=REGION, proxy=PROXY_URL)
    log.info(
        "Старт (анонимно, без аккаунта): '%s', %s–%s ₽, регион=%s, ~%s сек",
        QUERY, MIN_PRICE, MAX_PRICE, REGION or "вся Россия", POLL_SECONDS,
    )
    if all_chats():
        await notify_all(
            app.bot,
            "Монитор запущен.\n"
            f"Поиск: {QUERY}\nЦена: {MIN_PRICE}–{MAX_PRICE} ₽\n"
            f"Регион: {REGION or 'вся Россия'}\n"
            f"Проверка примерно каждые {POLL_SECONDS} сек.\n\n"
            "Работаю анонимно: аккаунт Авито не используется, бан аккаунта невозможен.",
        )
    else:
        log.warning("Нет подписанных чатов. Напиши боту /start в Telegram.")

    avg = (MIN_PRICE + MAX_PRICE) // 2
    captcha_streak = 0
    block_notified = False

    while True:
        try:
            listings = await parser.fetch(QUERY, MIN_PRICE, MAX_PRICE)
            fresh = [x for x in listings if not is_seen(x.id)]
            fresh.sort(key=lambda x: x.price)

            for item in fresh:
                hot = item.price <= avg * 0.8
                await send_listing(app.bot, item, hot=hot)
                mark_seen(item.id)

            captcha_streak = 0
            block_notified = False
            log.info("Проверка ок: %s объявлений, новых %s", len(listings), len(fresh))

        except CaptchaError:
            captcha_streak += 1
            # Нарастающая пауза, чтобы не усугублять блок IP.
            pause = min(POLL_SECONDS * (2 ** captcha_streak), 30 * 60)
            log.warning("Блок IP (серия %s) — пауза %s сек", captcha_streak, pause)
            if not block_notified:
                await notify_all(
                    app.bot,
                    "Авито временно ограничил доступ по IP "
                    "(это НЕ бан аккаунта — аккаунт не используется).\n"
                    f"Делаю паузу ~{max(1, pause // 60)} мин и продолжаю. "
                    "Для стабильности добавьте прокси в переменную PROXY_URL.",
                )
                block_notified = True
            await asyncio.sleep(pause)
            continue

        except Exception as e:  # noqa: BLE001
            log.warning("Ошибка: %s", e)

        # Небольшой случайный разброс, чтобы не бить в одну и ту же секунду.
        await asyncio.sleep(POLL_SECONDS + random.uniform(0, 10))


# --- Команды бота -----------------------------------------------------------
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    add_chat(chat_id)  # подписываем этот чат на уведомления
    market = f"\nРынок: {MARKET_PRICE} ₽" if MARKET_PRICE else ""
    await update.message.reply_text(
        "Готово! Теперь я буду присылать сюда новые объявления.\n"
        "Работаю анонимно — аккаунт Авито не используется, бан аккаунта невозможен.\n\n"
        f"Поиск: {QUERY}\nЦена: {MIN_PRICE}–{MAX_PRICE} ₽{market}\n"
        f"Регион: {REGION or 'вся Россия'}\n\n"
        "Проверка примерно каждые "
        f"{POLL_SECONDS} сек. /status — настройки."
    )


async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    add_chat(update.effective_chat.id)
    market = f"\nРынок: {MARKET_PRICE} ₽" if MARKET_PRICE else ""
    await update.message.reply_text(
        f"Поиск: {QUERY}\nЦена: {MIN_PRICE}–{MAX_PRICE} ₽{market}\n"
        f"Регион: {REGION or 'вся Россия'}\n"
        f"Интервал: ~{POLL_SECONDS} сек\n"
        "Режим: анонимный (аккаунт не используется)\n"
        f"Прокси: {'да' if PROXY_URL else 'нет'}"
    )


async def on_startup(app: Application) -> None:
    app.create_task(monitor_loop(app))


def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit(
            "Нет токена. На Bothost он подставляется из настроек бота, "
            "локально — задай переменную BOT_TOKEN."
        )

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(on_startup)
        .build()
    )
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("status", cmd_status))
    log.info("Бот запущен (анонимный режим).")
    app.run_polling()


if __name__ == "__main__":
    main()
