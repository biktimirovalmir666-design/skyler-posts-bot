"""Общая часть бота @skyler_posts_bot: работа с Telegram Bot API и архив постов.

Используется в двух местах:
  * bot.py на хостинге (кнопки, статусы, архив);
  * облачная задача Claude (отправка нового поста) — как командная строка:
        python skyler.py titles                       — список уже написанных постов (чтобы не повторяться)
        python skyler.py send post.html "Заголовок" ["тема"]  — отправить пост и добавить в архив
        python skyler.py note "текст"                  — короткая служебная заметка к последнему посту
        python skyler.py private-upload base.json      — (локально) загрузить выгрузку привата в базу

Архив хранится в самом Telegram: закреплённый файл archive.json в чате бота с владельцем.
При каждом изменении бот заменяет файл в том же сообщении (сообщений не становится больше).
Только стандартная библиотека Python — ничего не нужно устанавливать.

Настройки берутся из переменных окружения или из файла config.env рядом со скриптом:
  BOT_TOKEN — токен бота;  CHAT_ID (или OWNER_ID) — id владельца.
"""
import base64
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path

MSK = timezone(timedelta(hours=3))
DEFAULT_OWNER_ID = "7190774473"
DEFAULT_FIRE_URL = "https://api.anthropic.com/v1/claude_code/routines/trig_011qvaeGQFDMheeAdJBKxEUR/fire"
ARCHIVE_TAG = "#архив_постов"
STATUSES = {
    "new": "🆕 Без отметки",
    "posted": "✅ Выложил",
    "postponed": "⏸ Отложил",
    "rejected": "❌ Отклонил",
}
STATUS_ICON = {"new": "🆕", "posted": "✅", "postponed": "⏸", "rejected": "❌"}
STATUS_STYLE = {"posted": "success", "postponed": "primary", "rejected": "danger"}   # цвет кнопок

# ---- база привата «SkyLer Private» (группа с темами)
PRIVATE_TAG = "#приват_база"
DEFAULT_PRIVATE_CHAT_ID = "-1003939129598"
# Темы, которые не берём в базу: переписка, служебные и «серые» темы (названия — в private_export).
PRIVATE_SKIP_TOPICS = {906, 3177, 353, 2996, 2569, 3226, 2422, 61, 919, 2812}


# ---------------------------------------------------------------- настройки
def load_config():
    cfg = {}
    f = Path(__file__).resolve().parent / "config.env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip()
    for k in ("BOT_TOKEN", "CHAT_ID", "OWNER_ID", "ROUTINE_FIRE_URL", "ROUTINE_TOKEN", "PRIVATE_CHAT_ID"):
        if os.environ.get(k):
            cfg[k] = os.environ[k]
    cfg.setdefault("OWNER_ID", cfg.get("CHAT_ID") or DEFAULT_OWNER_ID)
    cfg.setdefault("CHAT_ID", cfg["OWNER_ID"])
    cfg.setdefault("PRIVATE_CHAT_ID", DEFAULT_PRIVATE_CHAT_ID)
    if not cfg.get("ROUTINE_FIRE_URL"):
        cfg["ROUTINE_FIRE_URL"] = DEFAULT_FIRE_URL
    enc = Path(__file__).resolve().parent / "routine.enc"
    if not cfg.get("ROUTINE_TOKEN") and cfg.get("BOT_TOKEN") and enc.exists():
        cfg["ROUTINE_TOKEN"] = crypt(base64.b64decode(enc.read_text().strip()), cfg["BOT_TOKEN"]).decode()
    return cfg


def crypt(data, key):
    """Шифрование XOR-потоком из SHA-256 от токена бота (туда и обратно одной функцией).
    Без токена бота файл routine.enc прочитать нельзя."""
    out = bytearray()
    for i in range(0, len(data), 32):
        block = hashlib.sha256(f"{key}:{i // 32}".encode()).digest()
        out += bytes(a ^ b for a, b in zip(data[i:i + 32], block))
    return bytes(out)


CFG = load_config()


# ---------------------------------------------------------------- Bot API
class TgError(Exception):
    pass


def api(method, params=None, files=None, timeout=60):
    """Вызов Bot API. files = {"имя_поля": (имя_файла, bytes)} — тогда отправка multipart."""
    url = f"https://api.telegram.org/bot{CFG['BOT_TOKEN']}/{method}"
    params = params or {}
    if files:
        boundary = uuid.uuid4().hex
        body = bytearray()
        for k, v in params.items():
            if isinstance(v, (dict, list)):
                v = json.dumps(v, ensure_ascii=False)
            body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        for field, (fname, data) in files.items():
            body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{fname}\"\r\n"
                     f"Content-Type: application/octet-stream\r\n\r\n").encode() + data + b"\r\n"
        body += f"--{boundary}--\r\n".encode()
        req = urllib.request.Request(url, data=bytes(body),
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    else:
        req = urllib.request.Request(url, data=json.dumps(params, ensure_ascii=False).encode(),
                                     headers={"Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                res = json.load(r)
            break
        except urllib.error.HTTPError as e:
            res = json.load(e)
            retry = (res.get("parameters") or {}).get("retry_after")
            if retry and attempt < 2:
                time.sleep(int(retry) + 1)
                continue
            break
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(3)
    if not res.get("ok"):
        raise TgError(f"{method}: {res.get('description')}")
    return res["result"]


def download_file(file_id):
    info = api("getFile", {"file_id": file_id})
    url = f"https://api.telegram.org/file/bot{CFG['BOT_TOKEN']}/{info['file_path']}"
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


def now_iso():
    return datetime.now(MSK).isoformat(timespec="seconds")


# ---------------------------------------------------------------- архив
def _find_archive_message():
    chat = api("getChat", {"chat_id": CFG["CHAT_ID"]})
    pm = chat.get("pinned_message")
    if pm and pm.get("document") and ARCHIVE_TAG in (pm.get("caption") or ""):
        return pm
    return None


def load_archive():
    """Возвращает (данные, id сообщения с архивом или None)."""
    pm = _find_archive_message()
    if not pm:
        return {"version": 1, "posts": []}, None
    data = json.loads(download_file(pm["document"]["file_id"]).decode("utf-8"))
    return data, pm["message_id"]


def _caption(data):
    c = {s: 0 for s in STATUSES}
    for p in data["posts"]:
        c[p.get("status", "new")] = c.get(p.get("status", "new"), 0) + 1
    return (f"🗂 Архив постов {ARCHIVE_TAG}\nСлужебный файл: не удаляйте и не открепляйте.\n"
            f"Всего: {len(data['posts'])} | ✅ {c['posted']} | ⏸ {c['postponed']} | ❌ {c['rejected']} | 🆕 {c['new']}\n"
            f"Обновлён: {datetime.now(MSK):%d.%m.%Y %H:%M} МСК")


def save_archive(data, msg_id):
    raw = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
    files = {"f": ("archive.json", raw)}
    if msg_id:
        try:
            api("editMessageMedia", {
                "chat_id": CFG["CHAT_ID"], "message_id": msg_id,
                "media": {"type": "document", "media": "attach://f", "caption": _caption(data)},
            }, files=files)
            return msg_id
        except TgError as e:
            if "not modified" in str(e):
                return msg_id
            print("Не удалось заменить архив, создаю новый:", e, file=sys.stderr)
    m = api("sendDocument", {"chat_id": CFG["CHAT_ID"], "caption": _caption(data),
                             "disable_notification": True}, files={"document": ("archive.json", raw)})
    api("pinChatMessage", {"chat_id": CFG["CHAT_ID"], "message_id": m["message_id"], "disable_notification": True})
    return m["message_id"]


def status_keyboard(post_id, current="new"):
    """Кнопки статуса. Выбранный статус — цветная кнопка с точками, остальные — обычные."""
    row = []
    for st in ("posted", "postponed", "rejected"):
        btn = {"text": STATUSES[st], "callback_data": f"st:{post_id}:{st}"}
        if st == current:
            btn["text"] = "• " + btn["text"] + " •"
            btn["style"] = STATUS_STYLE[st]
        row.append(btn)
    return {"inline_keyboard": [row]}


def find_post(data, post_id):
    for p in data["posts"]:
        if p["id"] == post_id:
            return p
    return None


def set_status(post_id, status):
    data, mid = load_archive()
    p = find_post(data, post_id)
    if not p:
        return None
    p["status"] = status
    p["status_at"] = now_iso()
    save_archive(data, mid)
    return p


# ---------------------------------------------------------------- база привата
# Файл private.json лежит отдельным сообщением в чате бота (подпись #приват_база).
# Где он лежит, записано в archive.json -> "private_base": {message_id, file_id, updated, count}.
# В GitHub база не попадает: репозиторий публичный.
def empty_private():
    return {"version": 1, "chat_id": CFG["PRIVATE_CHAT_ID"], "topics": {}, "items": []}


def load_private(data=None):
    if data is None:
        data, _ = load_archive()
    ref = data.get("private_base") or {}
    if not ref.get("file_id"):
        return empty_private()
    return json.loads(download_file(ref["file_id"]).decode("utf-8"))


def _private_caption(base):
    return (f"📚 База привата {PRIVATE_TAG}\nСлужебный файл: не удаляйте.\n"
            f"Записей: {len(base['items'])} | тем: {len(base['topics'])}\n"
            f"Обновлена: {datetime.now(MSK):%d.%m.%Y %H:%M} МСК")


def save_private(base):
    """Загружает базу в чат (заменяя старый файл) и записывает, где она лежит, в архив."""
    base["items"].sort(key=lambda it: it["id"])
    raw = json.dumps(base, ensure_ascii=False, indent=0).encode("utf-8")
    data, mid = load_archive()
    ref = data.get("private_base") or {}
    m = None
    if ref.get("message_id"):
        try:
            m = api("editMessageMedia", {
                "chat_id": CFG["CHAT_ID"], "message_id": ref["message_id"],
                "media": {"type": "document", "media": "attach://f", "caption": _private_caption(base)},
            }, files={"f": ("private.json", raw)})
        except TgError as e:
            if "not modified" in str(e):
                return
            print("Не удалось заменить базу привата, создаю новую:", e, file=sys.stderr)
    if not isinstance(m, dict):
        m = api("sendDocument", {"chat_id": CFG["CHAT_ID"], "caption": _private_caption(base),
                                 "disable_notification": True}, files={"document": ("private.json", raw)})
    data["private_base"] = {"message_id": m["message_id"], "file_id": m["document"]["file_id"],
                            "updated": now_iso(), "count": len(base["items"])}
    save_archive(data, mid)


def private_item(msg):
    """Запись базы из сообщения группы (Bot API). None — если сообщение не берём."""
    topic = msg.get("message_thread_id") if msg.get("is_topic_message") else 1
    if topic in PRIVATE_SKIP_TOPICS:
        return None
    sender = (msg.get("from") or {}).get("id")
    sender_chat = (msg.get("sender_chat") or {}).get("id")
    if str(sender) != str(CFG["OWNER_ID"]) and str(sender_chat) != str(CFG["PRIVATE_CHAT_ID"]):
        return None          # берём только сообщения владельца (и анонимного админа)
    text = msg.get("text") or msg.get("caption") or ""
    urls = [e["url"] for e in (msg.get("entities") or msg.get("caption_entities") or []) if e.get("url")]
    for row in (msg.get("reply_markup") or {}).get("inline_keyboard", []):
        urls += [b["url"] for b in row if b.get("url")]
    if len(text.strip()) < 15 and not urls:
        return None          # пустые и служебные («.», «ок») не берём
    media = next((k for k in ("photo", "video", "document", "animation", "audio", "voice") if k in msg), "")
    return {"id": msg["message_id"], "topic": topic,
            "date": datetime.fromtimestamp(msg["date"], MSK).isoformat(timespec="seconds"),
            "text": text, "urls": list(dict.fromkeys(urls)), "media": media}


def merge_private(items, topics=None):
    """Добавляет/обновляет записи в базе и сохраняет её. items — список private_item."""
    data, _ = load_archive()
    base = load_private(data)
    if topics:
        base["topics"].update({str(k): v for k, v in topics.items()})
    by_id = {it["id"]: it for it in base["items"]}
    for it in items:
        by_id[it["id"]] = it
    base["items"] = list(by_id.values())
    save_private(base)
    return base


# ---------------------------------------------------------------- отправка поста
def send_post(html, title, topic=""):
    data, mid = load_archive()
    post_id = max((p["id"] for p in data["posts"]), default=0) + 1
    m = api("sendMessage", {
        "chat_id": CFG["CHAT_ID"], "text": html, "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
        "reply_markup": status_keyboard(post_id),
    })
    data["posts"].append({
        "id": post_id, "created": now_iso(), "title": title.strip(), "topic": topic.strip(),
        "html": html, "message_id": m["message_id"], "status": "new", "status_at": None,
    })
    save_archive(data, mid)
    return post_id, m["message_id"]


def send_note(text):
    data, _ = load_archive()
    params = {"chat_id": CFG["CHAT_ID"], "text": text[:4000], "link_preview_options": {"is_disabled": True}}
    if data["posts"]:
        last = data["posts"][-1]
        params["reply_parameters"] = {"message_id": last["message_id"], "allow_sending_without_reply": True}
    api("sendMessage", params)


def main(argv):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if not CFG.get("BOT_TOKEN") or not CFG.get("CHAT_ID"):
        print("Нет BOT_TOKEN или CHAT_ID (переменные окружения или config.env)")
        return 2
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "titles":
        data, _ = load_archive()
        if not data["posts"]:
            print("Архив пуст.")
        for p in data["posts"][-60:]:
            print(f"#{p['id']} {p['created'][:10]} {STATUS_ICON.get(p['status'], '?')} {p['title']}")
        return 0
    if cmd == "send" and len(argv) >= 4:
        html = Path(argv[2]).read_text(encoding="utf-8").strip()
        try:
            pid, mid = send_post(html, argv[3], argv[4] if len(argv) > 4 else "")
        except TgError as e:
            print("ОШИБКА ОТПРАВКИ:", e)
            return 1
        print(f"OK: пост #{pid} отправлен (message_id {mid})")
        return 0
    if cmd == "note" and len(argv) >= 3:
        send_note(argv[2])
        print("OK: заметка отправлена")
        return 0
    if cmd == "private-upload" and len(argv) >= 3:
        # локально: загрузить выгруженную базу привата (заменяет базу целиком)
        base = json.loads(Path(argv[2]).read_text(encoding="utf-8"))
        save_private(base)
        print(f"OK: база привата загружена, записей: {len(base['items'])}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
