import asyncio
import logging
import os
import json
import base64
import threading
import random
import requests
from datetime import datetime, time
from pathlib import Path
from collections import defaultdict

from flask import Flask, render_template, jsonify, request
from telethon import TelegramClient, events, functions, errors
from telethon.sessions import StringSession, SQLiteSession

# ======================= НАСТРОЙКИ ======================
API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
SESSION_STRING = os.environ.get("SESSION_STRING", "")
PHONE = os.environ.get("PHONE")
OWNER_ID = int(os.environ["OWNER_ID"])

NOTIFY_CHANNEL = os.environ.get("NOTIFY_CHANNEL")
if NOTIFY_CHANNEL and str(NOTIFY_CHANNEL).strip():
    NOTIFY_CHANNEL = int(NOTIFY_CHANNEL)
else:
    NOTIFY_CHANNEL = None

# ----- GitHub -----
GITHUB_TOKEN = os.environ["GITHUB_TOKEN"]
GITHUB_REPO = os.environ["GITHUB_REPO"]                  # username/repo
GITHUB_BRANCH = os.environ.get("GITHUB_BRANCH", "main")

# ----- Динамические URL для ответов -----
URL1 = os.environ.get("URL1", "https://aleksviphoto.ru/portfolio_reportazh")
URL2 = os.environ.get("URL2", "https://aleksviphoto.ru/portfolio_semeynaya")
URL3 = os.environ.get("URL3", "https://aleksviphoto.ru/")

# Пути файлов на GitHub
MATCHES_PATH = "data/matches.json"
CHANNEL_STATS_PATH = "data/channel_stats.json"
KEYWORDS_PATH = "data/keywords.txt"          # основные ключевые слова для детекции
KEYWORD1_PATH = "data/keyword1.txt"          # группа → URL1
KEYWORD2_PATH = "data/keyword2.txt"          # группа → URL2

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

CHANNELS_FILE = BASE_DIR / "channels.txt"
RIGHTS_CHECK_FILE = DATA_DIR / "проверка_прав.txt"
# =========================================================

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(message)s")
app = Flask(__name__)

HEADERS = {
    "Authorization": f"token {GITHUB_TOKEN}",
    "Accept": "application/vnd.github.v3+json"
}

# ======================= GITHUB STORAGE =======================

def github_get_file(path: str):
    """Получить содержимое файла + sha"""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{path}"
    r = requests.get(url, headers=HEADERS, params={"ref": GITHUB_BRANCH})
    if r.status_code == 404:
        return None, None
    r.raise_for_status()
    data = r.json()
    content = base64.b64decode(data["content"]).decode("utf-8")
    return content, data["sha"]


def github_put_file(path: str, content: str, message: str, sha: str = None):
    """Создать/обновить файл"""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{path}"
    payload = {
        "message": message,
        "content": base64.b64encode(content.encode("utf-8")).decode("utf-8"),
        "branch": GITHUB_BRANCH
    }
    if sha:
        payload["sha"] = sha
    r = requests.put(url, headers=HEADERS, json=payload)
    r.raise_for_status()
    return r.json()


def load_matches() -> list:
    content, _ = github_get_file(MATCHES_PATH)
    if content is None:
        return []
    try:
        return json.loads(content)
    except:
        return []


def save_matches(matches: list):
    _, sha = github_get_file(MATCHES_PATH)
    github_put_file(
        MATCHES_PATH,
        json.dumps(matches, ensure_ascii=False, indent=2),
        f"Update matches {datetime.now():%Y-%m-%d %H:%M}",
        sha
    )


def load_channel_stats() -> dict:
    content, _ = github_get_file(CHANNEL_STATS_PATH)
    if content is None:
        return {}
    try:
        return json.loads(content)
    except:
        return {}


def save_channel_stats(stats: dict):
    _, sha = github_get_file(CHANNEL_STATS_PATH)
    github_put_file(
        CHANNEL_STATS_PATH,
        json.dumps(stats, ensure_ascii=False, indent=2),
        f"Update channel_stats {datetime.now():%Y-%m-%d %H:%M}",
        sha
    )


def add_match_record(record: dict):
    """Добавить срабатывание + обновить статистику каналов"""
    matches = load_matches()
    matches.append(record)
    if len(matches) > 5000:                     # ограничение размера
        matches = matches[-5000:]
    save_matches(matches)

    chat_id = record.get("chat_id")
    if chat_id and chat_id < 0:
        stats = load_channel_stats()
        key = str(chat_id)
        if key not in stats:
            stats[key] = {
                "chat_title": record.get("chat", "Неизвестно"),
                "total_hits": 0,
                "last_hit": None
            }
        stats[key]["total_hits"] += 1
        stats[key]["last_hit"] = record.get("time")
        stats[key]["chat_title"] = record.get("chat", stats[key]["chat_title"])
        save_channel_stats(stats)


# ======================= КЛЮЧЕВЫЕ СЛОВА =======================

EXCLUDE_WORDS = {"фуд", "интерьерный", "фуд-фото", "интерьерная", "обзвон базы", "фудсъемка"}

RESPONSE_TEMPLATES = [
    "Добрый день! Я фотограф из Москвы (Мытищи/Королёв/Пушкино). Работаю по всему Подмосковью.\n"
    "Примеры работ: {url}\n"
    "Буду рад обсудить вашу съёмку — пишите прямо здесь!",

    "Привет! Вижу, вы ищете фотографа. Я из Подмосковья, снимаю свадьбы, репортажи, семейные съёмки.\n"
    "Портфолио: {url}\n"
    "Напишите, что нужно — подберу удобное время и бюджет",

    "Здравствуйте! Я фотограф-репортажник из Москвы. Готов приехать в любой район.\n"
    "Работы: {url}\n"
    "Пишите — всё обсудим!"
]


def load_keywords() -> set:
    """Основные ключевые слова для детекции"""
    content, _ = github_get_file(KEYWORDS_PATH)
    if content:
        return {line.strip().lower() for line in content.splitlines() if line.strip()}

    default = {
        "ищу фотографа", "нужен фотограф", "требуется фотограф", "ищу съемку",
        "нужна съемка", "фотосессия", "фотограф репортажный", "фотограф в москве",
        "фотограф москва", "фотограф мытищи", "фотограф королев", "фотограф пушкино",
        "фотограф подмосковье", "цена договорная", "ищу исполнителя"
    }
    text = "\n".join(sorted(default)) + "\n"
    try:
        github_put_file(KEYWORDS_PATH, text, "Create keywords.txt")
    except Exception as e:
        logging.warning(f"Не удалось создать keywords.txt: {e}")
    return default


def load_keyword_group(path: str) -> set:
    content, _ = github_get_file(path)
    if content:
        return {line.strip().lower() for line in content.splitlines() if line.strip()}
    return set()


def load_all_response_keywords():
    return load_keyword_group(KEYWORD1_PATH), load_keyword_group(KEYWORD2_PATH)


def get_response_data(matched_keyword: str, kw1: set, kw2: set) -> tuple[str, str]:
    if matched_keyword in kw1:
        return URL1, RESPONSE_TEMPLATES[0]
    if matched_keyword in kw2:
        return URL2, RESPONSE_TEMPLATES[1]
    return URL3, RESPONSE_TEMPLATES[2]



def is_working_time() -> bool:
    now = datetime.now().time()
    return time(8, 0) <= now < time(22, 0)


# ======================= FLASK + API =======================

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/ping")
def ping():
    return "ok", 200


@app.route("/api/matches")
def api_matches():
    try:
        limit = min(int(request.args.get("limit", 50)), 100)
    except:
        limit = 50

    matches = load_matches()
    matches = sorted(matches, key=lambda x: x.get("time", ""), reverse=True)[:limit]

    return jsonify([{
        "time": (m.get("time") or "")[-8:-3],
        "keyword": m.get("keyword", ""),
        "user": (m.get("user") or "")[:40],
        "chat": (m.get("chat") or "")[:50],
        "text": ((m.get("text") or "")[:100] + "…") if m.get("text") and len(m.get("text", "")) > 100 else (m.get("text") or ""),
        "link": m.get("link")
    } for m in matches])


@app.route("/api/channel_stats")
def api_channel_stats():
    stats = load_channel_stats()
    rows = sorted(stats.values(), key=lambda x: x.get("total_hits", 0), reverse=True)
    return jsonify([{
        "title": r.get("chat_title") or "Неизвестно",
        "hits": r.get("total_hits", 0),
        "last_hit": (r.get("last_hit") or "")[-8:-3] if r.get("last_hit") else "Никогда"
    } for r in rows])


@app.route("/api/total_stats")
def api_total_stats():
    matches = load_matches()
    stats = load_channel_stats()

    total_matches = len(matches)
    active_channels = len({m.get("chat_id") for m in matches if m.get("chat_id") and m.get("chat_id") < 0})
    channels_with_hits = len([s for s in stats.values() if s.get("total_hits", 0) > 0])

    return jsonify({
        "total_matches": total_matches,
        "active_channels": active_channels,
        "channels_with_hits": channels_with_hits
    })


@app.route("/api/monthly_stats")
def api_monthly_stats():
    matches = load_matches()
    monthly = defaultdict(int)
    for m in matches:
        try:
            dt = datetime.strptime(m["time"], "%Y-%m-%d %H:%M")
            key = dt.strftime("%Y-%m")
            monthly[key] += 1
        except:
            continue
    return jsonify(dict(sorted(monthly.items(), reverse=True)))


def run_web():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


# ======================= ОСНОВНАЯ ЛОГИКА =======================

async def main():
    logging.info("Фото-бот запускается (данные на GitHub + динамические ответы)...")

    if SESSION_STRING:
        client = TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH)
    else:
        client = TelegramClient(SQLiteSession(str(DATA_DIR / "session")), API_ID, API_HASH)

    # ---------- Проверка прав ----------
    async def check_bot_rights():
        logging.info("Проверка прав в каналах...")
        report = [f"ПРОВЕРКА ПРАВ — {datetime.now():%d.%m.%Y %H:%M}\n", "=" * 70 + "\n"]
        ok_count = 0
        problem_count = 0

        if not CHANNELS_FILE.exists():
            report.append("channels.txt не найден\n")
            with open(RIGHTS_CHECK_FILE, "w", encoding="utf-8") as f:
                f.write("".join(report))
            return

        with open(CHANNELS_FILE, "r", encoding="utf-8") as f:
            links = [l.strip() for l in f if l.strip() and not l.startswith("#")]

        for link in links:
            try:
                entity = await client.get_entity(link)
                async for _ in client.iter_messages(entity, limit=1):
                    report.append(f"ОК — вижу сообщения: {link}\n")
                    ok_count += 1
                    break
                else:
                    report.append(f"ОК — канал пустой: {link}\n")
                    ok_count += 1
            except errors.ChatAdminRequiredError:
                report.append(f"НЕТ ПРАВ ЧИТАТЬ: {link}\n")
                problem_count += 1
            except errors.ChannelPrivateError:
                report.append(f"ПРИВАТНЫЙ: {link}\n")
                problem_count += 1
            except (errors.UsernameInvalidError, errors.ChannelInvalidError):
                report.append(f"КАНАЛ УДАЛЁН: {link}\n")
                problem_count += 1
            except Exception as e:
                report.append(f"ОШИБКА: {link} → {str(e)[:50]}\n")
                problem_count += 1
            await asyncio.sleep(1)

        report.append("=" * 70 + "\n")
        report.append(f"Работает: {ok_count} | Проблем: {problem_count}\n")

        with open(RIGHTS_CHECK_FILE, "w", encoding="utf-8") as f:
            f.write("".join(report))

        logging.info(f"Проверка завершена: {ok_count} OK, {problem_count} проблем")

        if problem_count > 0:
            try:
                await client.send_message(
                    OWNER_ID,
                    f"Проверка прав завершена\nРаботает: {ok_count} | Проблем: {problem_count}"
                )
            except Exception as e:
                logging.warning(f"Не удалось отправить уведомление: {e}")

    # ---------- Команда /list ----------
    @client.on(events.NewMessage(pattern=r"^/list$", from_users=OWNER_ID))
    async def cmd_list(event):
        if not CHANNELS_FILE.exists():
            await event.reply("channels.txt не найден")
            return

        await event.reply("Начинаю подписку по списку...")

        with open(CHANNELS_FILE, "r", encoding="utf-8") as f:
            all_links = [line.strip() for line in f if line.strip() and not line.startswith("#")]

        remaining = []
        joined = 0
        processed = 0

        for link in all_links:
            try:
                await asyncio.wait_for(
                    client(functions.channels.JoinChannelRequest(channel=link)),
                    timeout=15.0
                )
                joined += 1
                processed += 1
                logging.info(f"Подписан ({joined}): {link}")

                if processed % 30 == 0:
                    pause = random.randint(300, 900)
                    logging.info(f"Большая пауза {pause // 60} мин...")
                    await asyncio.sleep(pause)

                await asyncio.sleep(random.randint(40, 90))

            except (errors.UsernameInvalidError, errors.ChannelInvalidError,
                    errors.ChatWriteForbiddenError, errors.ChannelPrivateError,
                    errors.UserAlreadyParticipantError):
                logging.info(f"Пропускаю: {link}")
                continue
            except asyncio.TimeoutError:
                logging.info(f"Таймаут: {link}")
                continue
            except errors.FloodWaitError as e:
                await event.reply(f"Флуд! Жду {e.seconds} сек. Подписано: {joined}")
                await asyncio.sleep(e.seconds + 5)
                remaining.append(link)
            except Exception as e:
                logging.warning(f"Ошибка {link}: {e}")
                remaining.append(link)

        with open(CHANNELS_FILE, "w", encoding="utf-8") as f:
            for link in remaining:
                f.write(link + "\n")

        await event.reply(f"Готово! Подписано: {joined}. Осталось в списке: {len(remaining)}")

    # ---------- Основной обработчик ----------
    @client.on(events.NewMessage)
    async def handler(event):
        if not event.message or not event.message.message:
            return
        if event.message.message.startswith("/"):
            return

        text = event.message.message.lower()
        current_keywords = load_keywords()
        kw1, kw2 = load_all_response_keywords()

        if any(ex in text for ex in EXCLUDE_WORDS):
            return

        matched_keyword = None
        for kw in current_keywords:
            if kw in text:
                matched_keyword = kw
                break

        if not matched_keyword:
            return

        sender = await event.get_sender()
        if not sender or getattr(sender, "bot", False):
            return

        chat = await event.get_chat()
        chat_id = getattr(chat, "id", None)
        chat_title = getattr(chat, "title", "Личка")
        user_name = f"{sender.first_name or ''} {sender.last_name or ''}".strip() or "Аноним"

        link = "Личка"
        if chat_id and chat_id < 0:
            link = f"https://t.me/c/{abs(chat_id)}/{event.message.id}"

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

        record = {
            "time": now_str,
            "keyword": matched_keyword,
            "user": user_name,
            "chat": chat_title,
            "chat_id": chat_id,
            "text": text,
            "link": link
        }

        try:
            add_match_record(record)
            logging.info(f"Сохранено: {chat_title} | {user_name} | {matched_keyword}")
        except Exception as e:
            logging.error(f"Ошибка сохранения в GitHub: {e}")

        try:
            await client.forward_messages(OWNER_ID, event.message)
            if NOTIFY_CHANNEL:
                await client.send_message(
                    NOTIFY_CHANNEL,
                    f"Найдено в {chat_title}!\nОт: {user_name}\nКлюч: `{matched_keyword}`\n[Перейти]({link})",
                    parse_mode="md"
                )
        except Exception as e:
            logging.error(f"Ошибка уведомления: {e}")

             # Динамический ответ
        if event.is_private and is_working_time():
            try:
                selected_url, template = get_response_data(matched_keyword, kw1, kw2)
                reply_text = template.format(url=selected_url)

                await asyncio.sleep(random.uniform(7, 18))
                await event.reply(reply_text)
                logging.info(f"Ответил URL: {selected_url} (keyword: {matched_keyword})")
            except Exception as e:
                logging.warning(f"Не ответил: {e}")


    # ---------- Запуск ----------
    load_keywords()

    if SESSION_STRING:
        await client.start()
    else:
        await client.start(phone=PHONE)

    await check_bot_rights()

    threading.Thread(target=run_web, daemon=True).start()
    logging.info("Бот успешно запущен")
    await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
