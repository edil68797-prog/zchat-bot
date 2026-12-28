# -*- coding: utf-8 -*-
"""
Админ панель ВНУТРИ Telegram-бота:
  /admin  ->  бот просит пароль  ->  ввёл верно  ->  панель (товары, цены, заказы, настройки)
Сессия после входа живёт 1 час. Неверный пароль 3 раза подряд = блокировка на 5 минут.
Пароль тот же, что и у веб-админки (store.set_password / ADMIN_PASSWORD / стартовый admin123).
Выход: кнопка «🔒 Выйти», /adminlogout или /cancel. Отмена ввода: /cancel.
"""
import html, os, re, time
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
from telegram.constants import ParseMode
from telegram.ext import (
    CallbackQueryHandler, CommandHandler, ContextTypes,
    ConversationHandler, MessageHandler, filters,
)
import store

store.init_db()

# состояния диалога
(PW, MENU, PROD_LIST, PROD_FIELD, ADD_CODE, ADD_NAME, ADD_PLATFORM, ADD_DESC,
 ADD_PRICES, EDIT_FIELD, EDIT_PRICES, ORDERS, ORDER_VIEW, SETTINGS,
 SETTING_INPUT, CHANGE_PASS) = range(16)

SESSION_TTL = 3600          # час после ввода пароля
LOCK_TTL = 300              # блокировка после 3 неверных попыток
_sessions = {}              # user_id -> expires_at
_fails = {}                 # user_id -> {"n": int, "until": float}

def has_session(uid):
    exp = _sessions.get(uid, 0)
    if exp and exp > time.time(): return True
    _sessions.pop(uid, None)
    return False

def _blocked(uid):
    return _fails.get(uid, {}).get("until", 0) > time.time()

def _fail(uid):
    f = _fails.setdefault(uid, {"n": 0, "until": 0})
    f["n"] += 1
    left = 3 - f["n"]
    if f["n"] >= 3:
        f["until"] = time.time() + LOCK_TTL; f["n"] = 0; left = 0
    return left

def _set(ctx, state):
    ctx.user_data["_state"] = state
    return state

def _esc(x): return html.escape(str(x or ""))

def parse_prices(text):
    prices = {}
    for line in str(text).splitlines():
        parts = re.split(r"[=:=]", line)
        if len(parts) < 2: continue
        name = parts[0].strip()[:30]
        price = int(re.sub(r"[^\d]", "", "=".join(parts[1:]))) if re.sub(r"[^\d]", "", "=".join(parts[1:])) else 0
        if name and price > 0: prices[name] = price
    if not prices:
        raise ValueError("Не нашёл цены. Формат построчно:\n7 дней = 170\n30 дней = 450")
    return prices

# ---------- клавиатуры и тексты ----------
def menu_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📦 Товары", callback_data="adm_products"),
         InlineKeyboardButton("🧾 Заказы", callback_data="adm_orders")],
        [InlineKeyboardButton("⚙️ Настройки магазина", callback_data="adm_settings")],
        [InlineKeyboardButton("📊 Статистика", callback_data="adm_stats"),
         InlineKeyboardButton("🔐 Пароль", callback_data="adm_changepass")],
        [InlineKeyboardButton("🔒 Выйти из админки", callback_data="adm_logout")],
    ])

def menu_text():
    s = store.stats()
    return (f"🛠 <b>Админ панель Z CHAT</b>\n\n"
            f"🧾 Заказов: <b>{s['orders_total']}</b> (новых: {s['orders_new']})\n"
            f"💰 Выручка: <b>{s['revenue']} ₽</b>\n📦 Товаров: <b>{s['products']}</b>\n👤 Пользователей: <b>{s['users']}</b>\n\n"
            f"Выбери, что делать 👇")

def products_kb():
    rows = [[InlineKeyboardButton(f"{'✅' if p['active'] else '🚫'} {p['name']}"[:40],
                                  callback_data=f"aprod_view|{p['code']}")]
            for p in store.list_products()]
    rows.append([InlineKeyboardButton("➕ Добавить товар", callback_data="aprod_add")])
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return InlineKeyboardMarkup(rows)

def products_text():
    ps = store.list_products()
    if not ps: return "📦 <b>Товаров пока нет.</b>\nНажми «➕ Добавить товар» 👇"
    return "📦 <b>Товары</b> — нажми на товар, чтобы изменить 👇\n\n" + "\n".join(
        f"{'✅' if p['active'] else '🚫'} <b>{_esc(p['name'])}</b> — " +
        ", ".join(f"{_esc(k)}: {v}₽" for k, v in p["prices"].items()) for p in ps)

def product_kb(p):
    code = p["code"]
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Название", callback_data=f"aprod_edit|{code}|name"),
         InlineKeyboardButton("✏️ Описание", callback_data=f"aprod_edit|{code}|desc")],
        [InlineKeyboardButton("💰 Цены", callback_data=f"aprod_edit|{code}|prices")],
        [InlineKeyboardButton("🔄 Раздел: 🤖 Android", callback_data=f"aprod_platform|{code}|android"),
         InlineKeyboardButton("🍎 iOS", callback_data=f"aprod_platform|{code}|ios")],
        [InlineKeyboardButton("✉️ Gmail", callback_data=f"aprod_platform|{code}|gmail"),
         InlineKeyboardButton("🎫 Сертификат", callback_data=f"aprod_platform|{code}|cert")],
        [InlineKeyboardButton("🚫 Скрыть" if p["active"] else "✅ Показать", callback_data=f"aprod_toggle|{p['code']}"),
         InlineKeyboardButton("🗑 Удалить", callback_data=f"aprod_delete|{code}")],
        [InlineKeyboardButton("↩ К списку товаров", callback_data="aprod_list")],
    ])

def product_text(p):
    return (f"{'✅' if p['active'] else '🚫'} <b>{_esc(p['name'])}</b> (<code>{_esc(p['code'])}</code>)\n"
            f"Раздел: {_esc(store.PLATFORMS.get(p['platform'], p['platform']))}\n\n"
            f"{_esc(p.get('description') or '— без описания —')}\n\n"
            f"<b>Цены:</b>\n" + "\n".join(f"• {_esc(k)} — <b>{v} ₽</b>" for k, v in p["prices"].items()))

def orders_kb():
    rows = [[InlineKeyboardButton(
        f"#{o['id']} {o['product'][:20]} — {store.STATUS_LABELS.get(o.get('status') or 'new','')}"[:48],
        callback_data=f"aorder_view|{o['id']}")] for o in store.list_orders(limit=15)]
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return InlineKeyboardMarkup(rows)

def orders_text():
    os_ = store.list_orders(limit=15)
    if not os_: return "🧾 <b>Заказов пока нет.</b>"
    return "🧾 <b>Последние заказы</b> — нажми на заказ, чтобы сменить статус 👇\n\n" + "\n".join(
        f"#{o['id']} @{_esc(o['username'] or o['user_id'])} — {_esc(o['product'])} ({_esc(o['period'])}) {o['price']}₽ — "
        f"{store.STATUS_LABELS.get(o.get('status') or 'new','')}" for o in os_)

def order_kb(o):
    oid = o["id"]
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🆕 Новый", callback_data=f"aorder_status|{oid}|new"),
         InlineKeyboardButton("💰 Оплачен", callback_data=f"aorder_status|{oid}|paid")],
        [InlineKeyboardButton("✅ Выдан", callback_data=f"aorder_status|{oid}|done"),
         InlineKeyboardButton("❌ Отменён", callback_data=f"aorder_status|{oid}|cancelled")],
        [InlineKeyboardButton("↩ К заказам", callback_data="adm_orders")],
    ])

def order_text(o):
    return (f"🧾 <b>Заказ #{o['id']}</b>\n\n"
            f"Покупатель: @{_esc(o['username'] or o['user_id'])} (id {o['user_id']})\n"
            f"Товар: <b>{_esc(o['product'])}</b> ({_esc(o['period'])})\n"
            f"Цена: <b>{o['price']} ₽</b>\nДата: {_esc(o.get('created'))}\n"
            f"Статус: {store.STATUS_LABELS.get(o.get('status') or 'new','')}\n\n"
            f"Сменить статус 👇 (при «Оплачен/Выдан» бот напишет покупателю)")

SETTING_LABELS = {
    "payment_text": "💳 Реквизиты оплаты", "channel_url": "📣 Ссылка на канал",
    "reviews_url": "⭐ Ссылка на отзывы", "support_url": "💬 Ссылка на поддержку",
    "cert_url": "🍎 Ссылка сертификата iOS", "text_android": "🤖 Текст экрана Android",
    "text_ios": "🍎 Текст экрана iOS",
}

def settings_kb():
    rows = [[InlineKeyboardButton(label, callback_data=f"aset_edit|{key}")]
            for key, label in SETTING_LABELS.items()]
    rows.append([InlineKeyboardButton("🔐 Сменить пароль админки", callback_data="adm_changepass")])
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return InlineKeyboardMarkup(rows)

def settings_text():
    s = store.get_settings()
    def short(v, n=90): return _esc((v or "— не заполнено —")[:n])
    return ("⚙️ <b>Настройки магазина</b>\n\n"
            f"📣 Канал: {short(s['channel_url'])}\n⭐ Отзывы: {short(s['reviews_url'])}\n"
            f"💬 Поддержка: {short(s['support_url'])}\n🍎 Сертификат: {short(s['cert_url'])}\n"
            f"💳 Реквизиты: {short(s['payment_text'], 120)}…\n\n"
            f"Нажми на пункт, чтобы изменить 👇")

def platform_add_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🤖 Android", callback_data="aplatform|android"),
         InlineKeyboardButton("🍎 iOS", callback_data="aplatform|ios")],
        [InlineKeyboardButton("✉️ Gmail", callback_data="aplatform|gmail"),
         InlineKeyboardButton("🎫 Сертификат iOS", callback_data="aplatform|cert")],
    ])

# ---------- утилиты ответов (баннер сверху на экранах админки) ----------
IMG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "images")

def _photo_bytes(name):
    try:
        with open(os.path.join(IMG_DIR, name), "rb") as f: return f.read()
    except Exception: return None

def _banner_for_product(p):
    return {"android": "android.jpg", "ios": "ios.jpg"}.get((p or {}).get("platform"), "catalog.jpg")

async def _edit(q, text, kb=None, photo="catalog.jpg"):
    """Экран админки: сверху баннер (если подпись влезает), иначе текст. При неудаче — переслать заново."""
    if photo and len(text) <= 1000:
        data = _photo_bytes(photo)
        if data:
            try:
                await q.edit_message_media(
                    media=InputMediaPhoto(media=data, caption=text, parse_mode=ParseMode.HTML),
                    reply_markup=kb)
                return
            except Exception:
                pass
    try:
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return
    except Exception:
        pass
    try: await q.message.delete()
    except Exception: pass
    try: await q.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except Exception: pass

async def _say(update, text, kb=None, photo=None):
    if photo and len(text) <= 1000:
        data = _photo_bytes(photo)
        if data:
            await update.effective_message.reply_photo(
                photo=data, caption=text, parse_mode=ParseMode.HTML, reply_markup=kb)
            return
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

async def _expired(q):
    await q.answer("🔒 Сессия истекла. Введи /admin и пароль заново", show_alert=True)
    await _edit(q, "🔒 <b>Сессия админки истекла.</b>\nНапиши /admin и введи пароль.")
    return ConversationHandler.END

async def _notify(ctx, order):
    if not order or (order.get("status") or "") not in ("paid", "done"): return
    text = ("💰 Оплата по заказу <b>#%s</b> подтверждена! Ожидай товар." % order["id"]
            if order["status"] == "paid" else
            "✅ Товар по заказу <b>#%s</b> выдан! Приятной игры 🎮" % order["id"])
    try: await ctx.bot.send_message(order["user_id"], text, parse_mode=ParseMode.HTML)
    except Exception: pass

# ---------- вход по паролю ----------
async def admin_entry(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    store.save_user(update.effective_user)
    if _blocked(uid):
        left = int(_fails[uid]["until"] - time.time()) // 60 + 1
        await _say(update, f"⛔ Слишком много неверных паролей. Подожди ~{left} мин и пробуй снова.")
        return ConversationHandler.END
    if has_session(uid):
        await _say(update, menu_text(), menu_kb())
        return _set(ctx, MENU)
    ctx.user_data["pending"] = {}
    await _say(update, "🔐 <b>Админ панель Z CHAT</b>\n\nВведи пароль админки 👇\n<i>(/cancel — отмена)</i>")
    return _set(ctx, PW)

async def password_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    text = (update.effective_message.text or "").strip()
    if store.check_password(text):
        _sessions[uid] = time.time() + SESSION_TTL
        _fails.pop(uid, None)
        ctx.user_data["pending"] = {}
        await _say(update, "✅ <b>Пароль верный, вход выполнен!</b> Сессия — 1 час.\n\n" + menu_text(), menu_kb(), photo="catalog.jpg")
        return _set(ctx, MENU)
    left = _fail(uid)
    if left <= 0:
        await _say(update, "⛔ Неверный пароль 3 раза подряд. Вход заблокирован на 5 минут.")
        return ConversationHandler.END
    await _say(update, f"❌ Неверный пароль. Осталось попыток: {left}")
    return _set(ctx, PW)

async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["pending"] = {}
    if has_session(update.effective_user.id):
        await _say(update, "Отменено. Ты в админке 👇\n\n" + menu_text(), menu_kb(), photo="catalog.jpg")
        return _set(ctx, MENU)
    await _say(update, "Отменено. Напиши /admin, когда будешь готов.")
    return ConversationHandler.END

async def logout_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    _sessions.pop(update.effective_user.id, None)
    ctx.user_data["pending"] = {}
    await _say(update, "🔒 Ты вышел из админки. Напиши /admin и пароль, чтобы войти снова.")
    return ConversationHandler.END

# ---------- кнопки панели ----------
async def route(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = update.effective_user.id
    if not has_session(uid):
        return await _expired(q)
    data = q.data or ""
    parts = data.split("|")

    if data == "adm_logout":
        _sessions.pop(uid, None); ctx.user_data["pending"] = {}
        await _edit(q, "🔒 <b>Ты вышел из админки.</b>\nНапиши /admin и введи пароль.")
        return ConversationHandler.END
    if data == "adm_menu":
        await _edit(q, menu_text(), menu_kb()); return _set(ctx, MENU)
    if data == "adm_products" or data == "aprod_list":
        await _edit(q, products_text(), products_kb()); return _set(ctx, PROD_LIST)
    if data == "adm_orders":
        await _edit(q, orders_text(), orders_kb()); return _set(ctx, ORDERS)
    if data == "adm_stats":
        s = store.stats()
        await _edit(q, f"📊 <b>Статистика</b>\n\n🧾 Заказов: {s['orders_total']} (новых {s['orders_new']})\n"
                       f"💰 Выручка: {s['revenue']} ₽\n📦 Товаров: {s['products']}\n👤 Пользователей: {s['users']}",
                    InlineKeyboardMarkup([[InlineKeyboardButton("↩ В админку", callback_data="adm_menu")]]))
        return _set(ctx, MENU)
    if data == "adm_settings":
        await _edit(q, settings_text(), settings_kb()); return _set(ctx, SETTINGS)
    if data == "adm_changepass":
        ctx.user_data["pending"] = {"action": "change_pass_old"}
        await _edit(q, "🔐 <b>Смена пароля админки</b>\n\nШаг 1/2. Введи ТЕКУЩИЙ пароль:\n<i>/cancel — отмена</i>")
        return _set(ctx, CHANGE_PASS)

    if data == "aprod_add":
        ctx.user_data["pending"] = {"action": "add", "new": {}}
        await _edit(q, "➕ <b>Новый товар</b>\n\nШаг 1/5. Введи КОД товара — только латиница, цифры, _ или -.\nПример: <code>zolo2</code>\n<i>/cancel — отмена</i>")
        return _set(ctx, ADD_CODE)
    if parts[0] == "aprod_view" and len(parts) == 2:
        p = store.get_product(parts[1])
        if not p: await q.answer("Товар не найден", show_alert=True); return _set(ctx, PROD_LIST)
        await _edit(q, product_text(p), product_kb(p), photo=_banner_for_product(p)); return _set(ctx, PROD_FIELD)
    if parts[0] == "aprod_toggle" and len(parts) == 2:
        p = store.get_product(parts[1])
        if p: store.set_product_active(p["code"], not p["active"])
        p = store.get_product(parts[1])
        if p: await _edit(q, product_text(p), product_kb(p), photo=_banner_for_product(p))
        return _set(ctx, PROD_FIELD)
    if parts[0] == "aprod_platform" and len(parts) == 3:
        p = store.get_product(parts[1])
        if p:
            store.save_product(p["code"], p["name"], parts[2], p.get("description") or "", p["prices"], p["active"])
            p = store.get_product(p["code"])
            await _edit(q, product_text(p), product_kb(p), photo=_banner_for_product(p))
        return _set(ctx, PROD_FIELD)
    if parts[0] == "aprod_edit" and len(parts) == 3:
        code, field = parts[1], parts[2]
        p = store.get_product(code)
        if not p: return _set(ctx, PROD_LIST)
        ctx.user_data["pending"] = {"action": "edit", "code": code, "field": field}
        prompts = {
            "name": f"✏️ Новое НАЗВАНИЕ товара:\nСейчас: <b>{_esc(p['name'])}</b>",
            "desc": f"✏️ Новое ОПИСАНИЕ товара (или - для пустого):\nСейчас: {_esc(p.get('description') or '—')}",
            "prices": "💰 <b>Цены товара</b> — построчно: срок = цена\nПример:\n<code>7 дней = 170\n30 дней = 450</code>",
        }
        await _edit(q, prompts.get(field, "Введи новое значение:") + "\n<i>/cancel — отмена</i>")
        return _set(ctx, EDIT_PRICES if field == "prices" else EDIT_FIELD)
    if parts[0] == "aprod_delete" and len(parts) == 2:
        p = store.get_product(parts[1])
        if not p: return _set(ctx, PROD_LIST)
        await _edit(q, f"🗑 <b>Удалить «{_esc(p['name'])}»?</b>\nТовар исчезнет из бота. Действие нельзя отменить.",
                    InlineKeyboardMarkup([
                        [InlineKeyboardButton("🗑 Да, удалить", callback_data=f"aprod_delconfirm|{p['code']}")],
                        [InlineKeyboardButton("↩ Не удалять", callback_data=f"aprod_view|{p['code']}")]]))
        return _set(ctx, PROD_FIELD)
    if parts[0] == "aprod_delconfirm" and len(parts) == 2:
        store.delete_product(parts[1])
        ctx.user_data["pending"] = {}
        await q.answer("Удалено 🗑")
        await _edit(q, "Товар удалён 🗑\n\n" + products_text(), products_kb())
        return _set(ctx, PROD_LIST)

    if parts[0] == "aplatform" and len(parts) == 2:
        pend = ctx.user_data.setdefault("pending", {"action": "add", "new": {}})
        pend.setdefault("new", {})["platform"] = parts[1]
        await _edit(q, "Шаг 4/5. Введи ОПИСАНИЕ товара (или - чтобы пропустить):\n<i>/cancel — отмена</i>")
        return _set(ctx, ADD_DESC)

    if parts[0] == "aorder_view" and len(parts) == 2:
        try: oid = int(parts[1])
        except Exception: return _set(ctx, ORDERS)
        o = next((x for x in store.list_orders(limit=500) if x["id"] == oid), None)
        if not o: await q.answer("Заказ не найден", show_alert=True); return _set(ctx, ORDERS)
        await _edit(q, order_text(o), order_kb(o)); return _set(ctx, ORDER_VIEW)
    if parts[0] == "aorder_status" and len(parts) == 3:
        try: oid = int(parts[1])
        except Exception: return _set(ctx, ORDER_VIEW)
        order = store.set_order_status(oid, parts[2])
        if order:
            await _notify(ctx, order)
            await _edit(q, order_text(order), order_kb(order))
        return _set(ctx, ORDER_VIEW)

    if parts[0] == "aset_edit" and len(parts) == 2:
        key = parts[1]
        if key not in SETTING_LABELS: return _set(ctx, SETTINGS)
        ctx.user_data["pending"] = {"action": "setting", "key": key}
        cur = store.get_setting(key)
        await _edit(q, f"✏️ <b>{SETTING_LABELS[key]}</b>\n\nСейчас:\n<code>{_esc(cur[:400] or '— пусто —')}</code>\n\n"
                       f"Введи новое значение одним сообщением (или - чтобы очистить):\n<i>/cancel — отмена</i>")
        return _set(ctx, SETTING_INPUT)

    return _set(ctx, ctx.user_data.get("_state", MENU))

# ---------- текстовый ввод (добавление / правки / настройки / пароль) ----------
async def handle_input(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not has_session(uid):
        await _say(update, "🔒 Сессия истекла. Напиши /admin и введи пароль.")
        return ConversationHandler.END
    text = (update.effective_message.text or "").strip()
    if text == "/cancel":
        return await cancel(update, ctx)
    pend = ctx.user_data.get("pending") or {}
    action = pend.get("action")

    if action == "add":
        new = pend.setdefault("new", {})
        if "code" not in new:
            code = text.lower()
            if not re.fullmatch(r"[a-z0-9_-]{1,32}", code):
                await _say(update, "⚠️ Код — только латиница/цифры/_/- и без пробелов. Попробуй ещё раз:")
                return _set(ctx, ADD_CODE)
            if store.get_product(code):
                await _say(update, "⚠️ Такой код уже есть. Придумай другой:")
                return _set(ctx, ADD_CODE)
            new["code"] = code
            await _say(update, "Шаг 2/5. Введи НАЗВАНИЕ товара (как увидит покупатель):")
            return _set(ctx, ADD_NAME)
        if "name" not in new:
            new["name"] = text[:80]
            await _say(update, "Шаг 3/5. В какой раздел положить товар? 👇", platform_add_kb())
            return _set(ctx, ADD_PLATFORM)
        if "platform" in new and "description" not in new:
            new["description"] = "" if text == "-" else text[:2000]
            await _say(update, "Шаг 5/5. Цены — построчно: срок = цена\nПример:\n7 дней = 170\n30 дней = 450")
            return _set(ctx, ADD_PRICES)
        if "description" in new:
            try: prices = parse_prices(text)
            except Exception as e:
                await _say(update, f"⚠️ {e}"); return _set(ctx, ADD_PRICES)
            p = store.save_product(new["code"], new["name"], new.get("platform", "android"),
                                   new.get("description", ""), prices, True)
            ctx.user_data["pending"] = {}
            await _say(update, "✅ <b>Товар добавлен и уже в боте!</b>\n\n" + product_text(p), product_kb(p), photo=_banner_for_product(p))
            return _set(ctx, PROD_FIELD)
        return _set(ctx, MENU)

    if action == "edit":
        p = store.get_product(pend.get("code", ""))
        if not p:
            await _say(update, "Товар не найден. Открой список товаров: /admin")
            return _set(ctx, MENU)
        field = pend.get("field")
        name, desc, prices = p["name"], p.get("description") or "", p["prices"]
        if field == "name":
            if not text: await _say(update, "Название не может быть пустым:"); return _set(ctx, EDIT_FIELD)
            name = text[:80]
        elif field == "desc":
            desc = "" if text == "-" else text[:2000]
        elif field == "prices":
            try: prices = parse_prices(text)
            except Exception as e:
                await _say(update, f"⚠️ {e}"); return _set(ctx, EDIT_PRICES)
        store.save_product(p["code"], name, p["platform"], desc, prices, p["active"])
        ctx.user_data["pending"] = {}
        p = store.get_product(p["code"])
        await _say(update, "✅ <b>Сохранено!</b>\n\n" + product_text(p), product_kb(p), photo=_banner_for_product(p))
        return _set(ctx, PROD_FIELD)

    if action == "setting":
        key = pend.get("key")
        value = "" if text == "-" else text
        store.save_settings({key: value})
        ctx.user_data["pending"] = {}
        await _say(update, "✅ <b>Сохранено!</b>\n\n" + settings_text(), settings_kb(), photo="catalog.jpg")
        return _set(ctx, SETTINGS)

    if action == "change_pass_old":
        # пароль меняет ТОЛЬКО после ввода текущего правильного пароля
        if not store.check_password(text):
            await _say(update, "❌ Текущий пароль неверный. Смена отменена.\nВведи ТЕКУЩИЙ пароль ещё раз (или /cancel):")
            return _set(ctx, CHANGE_PASS)
        pend["action"] = "change_pass_new"
        await _say(update, "✅ Текущий пароль верный.\nШаг 2/2. Введи НОВЫЙ пароль (минимум 6 символов):\n<i>/cancel — отмена</i>")
        return _set(ctx, CHANGE_PASS)

    if action == "change_pass_new":
        try:
            store.set_password(text)
        except Exception as e:
            await _say(update, f"⚠️ {e}\nПопробуй ещё раз (или /cancel):")
            return _set(ctx, CHANGE_PASS)
        ctx.user_data["pending"] = {}
        await _say(update, "🔐 <b>Пароль админки изменён!</b>\nЗапомни его и удали это сообщение.\n\n" + menu_text(), menu_kb(), photo="catalog.jpg")
        return _set(ctx, MENU)

    await _say(update, "Выбери пункт в меню 👇\n\n" + menu_text(), menu_kb(), photo="catalog.jpg")
    return _set(ctx, MENU)

TEXT = filters.TEXT & ~filters.COMMAND

def conversation():
    cb = CallbackQueryHandler(route)
    tx = MessageHandler(TEXT, handle_input)
    return ConversationHandler(
        entry_points=[CommandHandler("admin", admin_entry)],
        states={
            PW: [MessageHandler(TEXT, password_text)],
            MENU: [cb],
            PROD_LIST: [cb],
            PROD_FIELD: [cb],
            ADD_CODE: [tx], ADD_NAME: [tx], ADD_PLATFORM: [cb], ADD_DESC: [tx], ADD_PRICES: [tx],
            EDIT_FIELD: [tx], EDIT_PRICES: [tx],
            ORDERS: [cb], ORDER_VIEW: [cb],
            SETTINGS: [cb], SETTING_INPUT: [tx],
            CHANGE_PASS: [tx],
        },
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("adminlogout", logout_cmd)],
        allow_reentry=True,
    )
