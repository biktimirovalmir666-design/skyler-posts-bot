"""Бот @skyler_posts_bot: кнопка «Новый пост», статусы постов и архив.

Работает только с владельцем (OWNER_ID). Новый пост пишет облачная задача Claude:
бот лишь «будит» её запросом на ROUTINE_FIRE_URL, а готовый пост задача присылает сама.
Только стандартная библиотека Python.
"""
import html
import json
import logging
import sys
import time
import urllib.error
import urllib.request

import skyler
from skyler import CFG, STATUSES, STATUS_ICON, TgError, api

BTN_NEW = "📝 Новый пост"
BTN_ARCHIVE = "🗂 Архив"
MAIN_KB = {"keyboard": [[{"text": BTN_NEW}, {"text": BTN_ARCHIVE}]], "resize_keyboard": True, "is_persistent": True}
PAGE = 8
COOLDOWN = 90          # секунд между запусками, чтобы случайно не запустить дважды
FILTERS = {"all": "Все", "new": "🆕", "posted": "✅", "postponed": "⏸", "rejected": "❌"}

log = logging.getLogger("bot")
last_fire = 0.0


def send(text, **kw):
    return api("sendMessage", {"chat_id": CFG["OWNER_ID"], "text": text,
                               "link_preview_options": {"is_disabled": True}, **kw})


# ---------------------------------------------------------------- запуск облачной задачи
def fire_routine(topic):
    global last_fire
    left = int(COOLDOWN - (time.time() - last_fire))
    if left > 0:
        send(f"⏳ Предыдущий пост ещё пишется. Можно запросить новый через {left} сек.")
        return
    if not CFG.get("ROUTINE_FIRE_URL") or not CFG.get("ROUTINE_TOKEN"):
        send("⚠️ Облачная задача ещё не подключена (нет ROUTINE_FIRE_URL / ROUTINE_TOKEN).")
        return
    payload = {"text": f"Тема: {topic}" if topic else "Тема: любая (выбери сам)"}
    req = urllib.request.Request(
        CFG["ROUTINE_FIRE_URL"], data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={
            "Authorization": f"Bearer {CFG['ROUTINE_TOKEN']}",
            "anthropic-beta": "experimental-cc-routine-2026-04-01",
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        log.warning("fire HTTP %s: %s", e.code, body)
        if e.code == 429:
            send("⚠️ Лимит запусков на этот час исчерпан. Попробуйте позже.")
        else:
            send(f"⚠️ Не удалось запустить облачную задачу (код {e.code}).")
        return
    except Exception as e:  # сеть
        log.warning("fire error: %s", e)
        send("⚠️ Не удалось связаться с облаком Claude. Попробуйте ещё раз через минуту.")
        return
    last_fire = time.time()
    what = f" на тему «{html.escape(topic)}»" if topic else ""
    send(f"✍️ Пишу пост{what}. Обычно это занимает 2–5 минут.", parse_mode="HTML")


# ---------------------------------------------------------------- архив
def archive_view(flt="all", page=0):
    data, _ = skyler.load_archive()
    posts = list(reversed(data["posts"]))
    counts = {s: sum(1 for p in posts if p.get("status") == s) for s in STATUSES}
    if flt != "all":
        posts = [p for p in posts if p.get("status") == flt]
    pages = max(1, (len(posts) + PAGE - 1) // PAGE)
    page = min(max(page, 0), pages - 1)
    chunk = posts[page * PAGE:(page + 1) * PAGE]

    text = (f"🗂 <b>Архив постов</b>\nВсего: {len(data['posts'])} | ✅ {counts['posted']} | "
            f"⏸ {counts['postponed']} | ❌ {counts['rejected']} | 🆕 {counts['new']}\n"
            f"Фильтр: {FILTERS[flt]} · стр. {page + 1}/{pages}")
    if not chunk:
        text += "\n\nЗдесь пока пусто."
    kb = [[{"text": ("• " if f == flt else "") + name, "callback_data": f"ar:{f}:0"} for f, name in FILTERS.items()]]
    for p in chunk:
        title = p["title"] if len(p["title"]) <= 45 else p["title"][:44] + "…"
        kb.append([{"text": f"#{p['id']} {STATUS_ICON.get(p['status'], '?')} {title}", "callback_data": f"op:{p['id']}"}])
    nav = []
    if page > 0:
        nav.append({"text": "◀️", "callback_data": f"ar:{flt}:{page - 1}"})
    if page < pages - 1:
        nav.append({"text": "▶️", "callback_data": f"ar:{flt}:{page + 1}"})
    if nav:
        kb.append(nav)
    return text, {"inline_keyboard": kb}


def open_post(post_id):
    data, _ = skyler.load_archive()
    p = skyler.find_post(data, post_id)
    if not p:
        send("Пост не найден в архиве.")
        return
    send(f"Пост #{p['id']} от {p['created'][:10]} · {STATUSES.get(p['status'], p['status'])}")
    api("sendMessage", {"chat_id": CFG["OWNER_ID"], "text": p["html"], "parse_mode": "HTML",
                        "link_preview_options": {"is_disabled": True},
                        "reply_markup": skyler.status_keyboard(p["id"], p["status"])})


# ---------------------------------------------------------------- обработка событий
def on_message(msg):
    text = (msg.get("text") or "").strip()
    if text in ("/start", "/help"):
        send("Привет! Я пишу посты для SkyLer FunPay.\n\n"
             f"• <b>{BTN_NEW}</b> — пост на тему, которую я выберу сам.\n"
             "• Или просто напишите тему, например: <i>заработок на Steam-ключах</i>.\n"
             f"• <b>{BTN_ARCHIVE}</b> — все посты с отметками.\n\n"
             "Под каждым постом есть кнопки: ✅ Выложил / ⏸ Отложил / ❌ Отклонил.",
             parse_mode="HTML", reply_markup=MAIN_KB)
    elif text == BTN_NEW:
        fire_routine("")
    elif text == BTN_ARCHIVE:
        t, kb = archive_view()
        send(t, parse_mode="HTML", reply_markup=kb)
    elif text and not text.startswith("/"):
        fire_routine(text[:300])


def on_callback(cq):
    data = cq.get("data") or ""
    msg = cq.get("message") or {}
    answer = ""
    try:
        if data.startswith("st:"):
            _, pid, st = data.split(":")
            p = skyler.set_status(int(pid), st)
            if p:
                api("editMessageReplyMarkup", {"chat_id": msg["chat"]["id"], "message_id": msg["message_id"],
                                               "reply_markup": skyler.status_keyboard(p["id"], st)})
                answer = f"Пост #{pid}: {STATUSES[st]}"
            else:
                answer = "Пост не найден в архиве"
        elif data.startswith("ar:"):
            _, flt, page = data.split(":")
            t, kb = archive_view(flt, int(page))
            try:
                api("editMessageText", {"chat_id": msg["chat"]["id"], "message_id": msg["message_id"],
                                        "text": t, "parse_mode": "HTML", "reply_markup": kb})
            except TgError as e:
                if "not modified" not in str(e):
                    raise
        elif data.startswith("op:"):
            open_post(int(data.split(":")[1]))
    except TgError as e:
        log.warning("callback error: %s", e)
        answer = "Ошибка, попробуйте ещё раз"
    api("answerCallbackQuery", {"callback_query_id": cq["id"], "text": answer})


def is_owner(update):
    src = update.get("message") or update.get("callback_query") or {}
    return str((src.get("from") or {}).get("id")) == str(CFG["OWNER_ID"])


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for k in ("BOT_TOKEN", "OWNER_ID"):
        if not CFG.get(k):
            log.error("Не задан %s (config.env или переменные окружения)", k)
            sys.exit(1)
    me = api("getMe")
    log.info("Бот запущен: @%s", me["username"])
    api("setMyCommands", {"commands": [{"command": "start", "description": "Меню"}]})
    offset = None
    while True:
        try:
            params = {"timeout": 50, "allowed_updates": ["message", "callback_query"]}
            if offset:
                params["offset"] = offset
            updates = api("getUpdates", params, timeout=70)
        except Exception as e:
            log.warning("getUpdates: %s", e)
            time.sleep(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            if not is_owner(u):
                continue          # чужим не отвечаем
            try:
                if "message" in u:
                    on_message(u["message"])
                elif "callback_query" in u:
                    on_callback(u["callback_query"])
            except Exception:
                log.exception("Ошибка при обработке")


if __name__ == "__main__":
    main()
