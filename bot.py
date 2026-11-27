"""Бот @skyler_posts_bot: кнопка «Новый пост», статусы постов, архив и статистика.

Работает только с владельцем (OWNER_ID). Новый пост пишет облачная задача Claude:
бот лишь «будит» её запросом на ROUTINE_FIRE_URL, а готовый пост задача присылает сама.
Ещё бот тихо собирает новые сообщения владельца из группы «SkyLer Private» (бот должен быть
её админом) в базу привата — по ней облачная задача ищет способы для постов.
Только стандартная библиотека Python.
"""
import html
import json
import logging
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

import skyler
from skyler import CFG, MSK, STATUSES, STATUS_ICON, TgError, api

# ---------------------------------------------------------------- премиум-эмодзи
EMOJI = {
    "fly": ("5377676912929807731", "🦋"),
    "spark": ("5380050088519278681", "✨"),
    "bolt": ("5974327494742909351", "⚡️"),
    "warn": ("5327836016483010831", "❗️"),
    "gem": ("5314422459955447512", "💎"),
    "star": ("5380027046019735261", "⭐️"),
    "news": ("5434144690511290129", "📰"),
    "brain": ("5237889595894414384", "🧠"),
    "money": ("5974455450408591418", "💲"),
    "dot": ("4974588678807487349", "🛑"),
}


def e(name):
    eid, ch = EMOJI[name]
    return f'<tg-emoji emoji-id="{eid}">{ch}</tg-emoji>'


# ---------------------------------------------------------------- кнопки
BTN_NEW, BTN_ARCHIVE, BTN_STATS = "Новый пост", "Архив", "Статистика"
OLD_BTN_NEW, OLD_BTN_ARCHIVE = "📝 Новый пост", "🗂 Архив"     # кнопки старой версии
MAIN_KB = {
    "keyboard": [
        [{"text": BTN_NEW, "icon_custom_emoji_id": EMOJI["spark"][0], "style": "primary"}],
        [{"text": BTN_ARCHIVE, "icon_custom_emoji_id": EMOJI["news"][0]},
         {"text": BTN_STATS, "icon_custom_emoji_id": EMOJI["star"][0]}],
    ],
    "resize_keyboard": True, "is_persistent": True,
}
PAGE = 8
COOLDOWN = 90          # секунд между запусками, чтобы случайно не запустить дважды
FILTERS = {"all": "Все", "new": "🆕", "posted": "✅", "postponed": "⏸", "rejected": "❌"}
FLUSH_AFTER = 300      # через сколько секунд сохранять собранные сообщения привата

log = logging.getLogger("bot")
last_fire = 0.0
pending_items, pending_topics, pending_since = {}, {}, 0.0


def send(text, **kw):
    return api("sendMessage", {"chat_id": CFG["OWNER_ID"], "text": text,
                               "link_preview_options": {"is_disabled": True}, **kw})


def plural(n, one, few, many):
    n10, n100 = n % 10, n % 100
    word = one if n10 == 1 and n100 != 11 else few if 2 <= n10 <= 4 and not 12 <= n100 <= 14 else many
    return f"{n} {word}"


def short(text, n):
    return text if len(text) <= n else text[:n - 1] + "…"


# ---------------------------------------------------------------- запуск облачной задачи
def fire_routine(topic):
    global last_fire
    left = int(COOLDOWN - (time.time() - last_fire))
    if left > 0:
        send(f"{e('warn')} Предыдущий пост ещё пишется. Новый можно запросить через <b>{left} сек.</b>",
             parse_mode="HTML")
        return
    if not CFG.get("ROUTINE_FIRE_URL") or not CFG.get("ROUTINE_TOKEN"):
        send("⚠️ Облачная задача ещё не подключена (нет ROUTINE_FIRE_URL / ROUTINE_TOKEN).")
        return
    flush_private(force=True)       # чтобы облако видело самые свежие сообщения привата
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
    except urllib.error.HTTPError as ex:
        body = ex.read().decode("utf-8", "replace")[:300]
        log.warning("fire HTTP %s: %s", ex.code, body)
        if ex.code == 429:
            send(f"{e('warn')} Лимит запусков на этот час исчерпан. Попробуйте позже.", parse_mode="HTML")
        else:
            send(f"{e('warn')} Не удалось запустить облачную задачу (код {ex.code}).", parse_mode="HTML")
        return
    except Exception as ex:  # сеть
        log.warning("fire error: %s", ex)
        send(f"{e('warn')} Не удалось связаться с облаком Claude. Попробуйте ещё раз через минуту.",
             parse_mode="HTML")
        return
    last_fire = time.time()
    what = f" на тему «{html.escape(topic)}»" if topic else ""
    send(f"{e('bolt')} <b>Пишу пост{what}</b>\n\n"
         f"{e('dot')} Изучаю приват и прошлые посты\n"
         f"{e('dot')} Пришлю разбор: что взял и почему\n"
         f"{e('dot')} Затем — сам пост с кнопками статуса\n\n"
         "<i>Обычно это занимает 3–7 минут.</i>", parse_mode="HTML")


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

    text = (f"{e('news')} <b>Архив постов</b>\n\n"
            f"<blockquote>Всего: <b>{len(data['posts'])}</b>  ·  ✅ {counts['posted']}  ·  "
            f"⏸ {counts['postponed']}  ·  ❌ {counts['rejected']}  ·  🆕 {counts['new']}</blockquote>\n"
            f"Фильтр: <b>{FILTERS[flt]}</b>  ·  стр. {page + 1}/{pages}")
    if not chunk:
        text += "\n\n<i>Здесь пока пусто.</i>"
    else:
        text += "\n\nНажмите на пост, чтобы открыть его 👇"
    kb = [[dict({"text": name, "callback_data": f"ar:{f}:0"}, **({"style": "primary"} if f == flt else {}))
           for f, name in FILTERS.items()]]
    for p in chunk:
        kb.append([{"text": f"#{p['id']} {STATUS_ICON.get(p['status'], '?')} {short(p['title'], 45)}",
                    "callback_data": f"op:{p['id']}"}])
    nav = []
    if page > 0:
        nav.append({"text": "◀️ Назад", "callback_data": f"ar:{flt}:{page - 1}"})
    if page < pages - 1:
        nav.append({"text": "Вперёд ▶️", "callback_data": f"ar:{flt}:{page + 1}"})
    if nav:
        kb.append(nav)
    return text, {"inline_keyboard": kb}


def open_post(post_id):
    data, _ = skyler.load_archive()
    p = skyler.find_post(data, post_id)
    if not p:
        send("Пост не найден в архиве.")
        return
    head = (f"{e('news')} <b>Пост #{p['id']}</b>  ·  {p['created'][8:10]}.{p['created'][5:7]}.{p['created'][:4]}\n"
            f"Статус: {STATUSES.get(p['status'], p['status'])}")
    if p.get("topic"):
        head += f"\nЗапрос: <i>{html.escape(short(p['topic'], 80))}</i>"
    send(head, parse_mode="HTML")
    api("sendMessage", {"chat_id": CFG["OWNER_ID"], "text": p["html"], "parse_mode": "HTML",
                        "link_preview_options": {"is_disabled": True},
                        "reply_markup": skyler.status_keyboard(p["id"], p["status"])})


# ---------------------------------------------------------------- статистика
def bar(part, total, width=10):
    full = round(width * part / total) if total else 0
    return "▰" * full + "▱" * (width - full)


def stats_view():
    data, _ = skyler.load_archive()
    posts = data["posts"]
    total = len(posts)
    c = {s: sum(1 for p in posts if p.get("status") == s) for s in STATUSES}
    now = datetime.now(MSK)

    def since(days):
        sel = [p for p in posts if (now - datetime.fromisoformat(p["created"])).days < days]
        return len(sel), sum(1 for p in sel if p.get("status") == "posted")

    w, w_ok = since(7)
    m, m_ok = since(30)
    pct = round(100 * c["posted"] / total) if total else 0

    text = (f"{e('star')} <b>Статистика постов</b>\n\n"
            f"<blockquote>Всего: <b>{total}</b>\n"
            f"✅ Выложено: <b>{c['posted']}</b>\n"
            f"⏸ Отложено: <b>{c['postponed']}</b>\n"
            f"❌ Отклонено: <b>{c['rejected']}</b>\n"
            f"🆕 Без отметки: <b>{c['new']}</b></blockquote>\n"
            f"Выкладываете: <code>{bar(c['posted'], total)}</code> <b>{pct}%</b>\n\n"
            f"{e('bolt')} <b>Активность</b>\n"
            f"{e('dot')} За 7 дней: {plural(w, 'пост', 'поста', 'постов')} (выложено {w_ok})\n"
            f"{e('dot')} За 30 дней: {plural(m, 'пост', 'поста', 'постов')} (выложено {m_ok})\n")
    if posts:
        last = posts[-1]
        text += (f"{e('dot')} Последний: #{last['id']} · {last['created'][8:10]}.{last['created'][5:7]} · "
                 f"{html.escape(short(last['title'], 40))}\n")

    decided = [p for p in posts if p.get("status_at")]
    if decided:
        hours = sum((datetime.fromisoformat(p["status_at"]) - datetime.fromisoformat(p["created"])).total_seconds()
                    for p in decided) / len(decided) / 3600
        took = f"{hours:.0f} ч" if hours >= 1 else f"{hours * 60:.0f} мин"
        by_topic = sum(1 for p in posts if p.get("topic"))
        text += (f"\n{e('gem')} <b>Решения</b>\n"
                 f"{e('dot')} В среднем до отметки: {took}\n"
                 f"{e('dot')} По вашей теме: {by_topic} · тему выбрал бот: {total - by_topic}\n")

    ref = data.get("private_base") or {}
    used = {s for p in posts for s in p.get("sources") or []}
    text += f"\n{e('brain')} <b>База привата</b>\n"
    if ref.get("count"):
        upd = ref.get("updated", "")
        text += (f"{e('dot')} Записей: {ref['count']} · использовано в постах: {len(used)}\n"
                 f"{e('dot')} Обновлена: {upd[8:10]}.{upd[5:7]} {upd[11:16]}")
    else:
        text += f"{e('dot')} Пока пусто"
    kb = {"inline_keyboard": [[{"text": "🔄 Обновить", "callback_data": "stats"}]]}
    return text, kb


# ---------------------------------------------------------------- сбор сообщений привата
def on_private(msg):
    global pending_since
    tid = msg.get("message_thread_id")
    for key in ("forum_topic_created", "forum_topic_edited"):
        name = (msg.get(key) or {}).get("name")
        if name and tid:
            pending_topics[str(tid)] = name
    item = skyler.private_item(msg)
    if item:
        pending_items[item["id"]] = item
    if (item or pending_topics) and not pending_since:
        pending_since = time.time()


def flush_private(force=False):
    global pending_since
    if not (pending_items or pending_topics):
        return
    if not force and time.time() - pending_since < FLUSH_AFTER:
        return
    try:
        skyler.merge_private(list(pending_items.values()), dict(pending_topics))
        log.info("База привата: сохранено %d сообщ.", len(pending_items))
        pending_items.clear()
        pending_topics.clear()
        pending_since = 0.0
    except Exception:
        log.exception("Не удалось сохранить базу привата")


# ---------------------------------------------------------------- обработка событий
def on_message(msg):
    text = (msg.get("text") or "").strip()
    if text in ("/start", "/help"):
        send(f"{e('fly')} <b>SkyLer Posts</b> — помощник канала SkyLer FunPay\n\n"
             f"{e('spark')} <b>Новый пост</b> — изучу приват, пришлю разбор, затем пост\n"
             f"{e('gem')} <b>Своя тема</b> — просто напишите её, например: <i>заработок на Steam-ключах</i>\n"
             f"{e('news')} <b>Архив</b> — все посты с отметками\n"
             f"{e('star')} <b>Статистика</b> — сколько выложено, отложено и отклонено\n\n"
             "<blockquote>Под каждым постом: ✅ Выложил · ⏸ Отложил · ❌ Отклонил</blockquote>",
             parse_mode="HTML", reply_markup=MAIN_KB)
    elif text in (BTN_NEW, OLD_BTN_NEW):
        fire_routine("")
    elif text in (BTN_ARCHIVE, OLD_BTN_ARCHIVE):
        t, kb = archive_view()
        send(t, parse_mode="HTML", reply_markup=kb)
    elif text == BTN_STATS:
        t, kb = stats_view()
        send(t, parse_mode="HTML", reply_markup=kb)
    elif text and not text.startswith("/"):
        fire_routine(text[:300])


def edit_view(msg, text, kb):
    try:
        api("editMessageText", {"chat_id": msg["chat"]["id"], "message_id": msg["message_id"],
                                "text": text, "parse_mode": "HTML", "reply_markup": kb,
                                "link_preview_options": {"is_disabled": True}})
    except TgError as ex:
        if "not modified" not in str(ex):
            raise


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
            edit_view(msg, *archive_view(flt, int(page)))
        elif data.startswith("op:"):
            open_post(int(data.split(":")[1]))
        elif data == "stats":
            edit_view(msg, *stats_view())
            answer = "Обновлено"
    except TgError as ex:
        log.warning("callback error: %s", ex)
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
        flush_private()
        try:
            params = {"timeout": 50, "allowed_updates": ["message", "edited_message", "callback_query"]}
            if offset:
                params["offset"] = offset
            updates = api("getUpdates", params, timeout=70)
        except Exception as ex:
            log.warning("getUpdates: %s", ex)
            time.sleep(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                msg = u.get("message") or u.get("edited_message")
                if msg and str(msg["chat"]["id"]) == str(CFG["PRIVATE_CHAT_ID"]):
                    on_private(msg)        # группа привата: только собираем, ничего не отвечаем
                    continue
                if not is_owner(u) or "edited_message" in u:
                    continue               # чужим не отвечаем
                if "message" in u:
                    on_message(u["message"])
                elif "callback_query" in u:
                    on_callback(u["callback_query"])
            except Exception:
                log.exception("Ошибка при обработке")


if __name__ == "__main__":
    main()
