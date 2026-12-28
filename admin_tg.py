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
 SETTING_INPUT, CHANGE_PASS, FILE_INPUT, BANNER_INPUT) = range(18)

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
        [InlineKeyboardButton("⚙️ Настройки магазина", callback_data="adm_settings"),
         InlineKeyboardButton("🖼 Баннеры", callback_data="adm_banners")],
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
    rows = [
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
    ]
    if p.get("file_id"):
        rows.append([InlineKeyboardButton(f"📎 Файл: {(p.get('file_name') or 'прикреплён')[:24]}", callback_data=f"aprod_file|{code}"),
                     InlineKeyboardButton("❌ Убрать файл", callback_data=f"aprod_file_del|{code}")])
    else:
        rows.append([InlineKeyboardButton("📎 Прикрепить файл софта", callback_data=f"aprod_file|{code}")])
    return InlineKeyboardMarkup(rows)

def product_text(p):
    file_line = (f"\n📎 Файл: <b>{_esc(p.get('file_name') or 'прикреплён')}</b> (отправится покупателю при выдаче)"
                 if p.get("file_id") else "\n📎 Файл: <b>нет</b> — нажми «📎 Прикрепить файл софта»")
    return (f"{'✅' if p['active'] else '🚫'} <b>{_esc(p['name'])}</b> (<code>{_esc(p['code'])}</code>)\n"
            f"Раздел: {_esc(store.PLATFORMS.get(p['platform'], p['platform']))}{file_line}\n\n"
            f"{_esc(p.get('description') or '— без описания —')}\n\n"
            f"<b>Цены:</b>\n" + "\n".join(f"• {_esc(k)} — <b>{v} ₽</b>" for k, v in p["prices"].items()))

def orders_kb():
    rows = [[InlineKeyboardButton(
        f"#{o['id']} {o['product'][:18]} — {store.STATUS_LABELS.get(o.get('status') or 'new','')}"[:44],
        callback_data=f"aorder_view|{o['id']}"),
        InlineKeyboardButton("📤 Файл", callback_data=f"aorder_sendfile|{o['id']}")] for o in store.list_orders(limit=15)]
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
    rows = [
        [InlineKeyboardButton("🆕 Новый", callback_data=f"aorder_status|{oid}|new"),
         InlineKeyboardButton("💰 Оплачен", callback_data=f"aorder_status|{oid}|paid")],
        [InlineKeyboardButton("✅ Выдан", callback_data=f"aorder_status|{oid}|done"),
         InlineKeyboardButton("❌ Отменён", callback_data=f"aorder_status|{oid}|cancelled")],
    ]
    if order_proofs(o):
        rows.append([InlineKeyboardButton("👁 Посмотреть чек перевода", callback_data=f"aorder_proof|{oid}")])
    rows.append([InlineKeyboardButton(f"📤 Отправить файл @{o.get('username') or o.get('user_id')}"[:42], callback_data=f"aorder_sendfile|{oid}")])
    rows.append([InlineKeyboardButton("↩ К заказам", callback_data="adm_orders")])
    return InlineKeyboardMarkup(rows)

def order_text(o):
    p = store.get_product_by_name(o.get("product", ""))
    file_line = (f"📎 Файл товара: <b>{_esc(p.get('file_name') or 'прикреплён')}</b> ✅"
                 if p and p.get("file_id") else "📎 Файл товара: <b>нет</b> (прикрепи в 📦 Товары → товар → 📎)")
    _proofs = order_proofs(o)
    _verdict = f" • {_esc(o.get('proof_verdict') or '')} ({o.get('proof_score') or 0}/100)" if o.get("proof_verdict") else ""
    proof_line = (f"🧾 Документ чека: <b>✅ есть ({len(_proofs)} файл.)</b>{_verdict} — сверь документ и деньги, затем «👁 Посмотреть чек»"
                  if _proofs else "🧾 Документ чека: <b>нет</b>")
    return (f"🧾 <b>Заказ #{o['id']}</b>\n\n"
            f"Покупатель: @{_esc(o['username'] or o['user_id'])} (id {o['user_id']})\n"
            f"Товар: <b>{_esc(o['product'])}</b> ({_esc(o['period'])})\n"
            f"Цена: <b>{o['price']} ₽</b>\nДата: {_esc(o.get('created'))}\n"
            f"Статус: {store.STATUS_LABELS.get(o.get('status') or 'new','')}\n{proof_line}\n{file_line}\n\n"
            f"Порядок: 👁 чек → 💰 Оплачен → 📤 файл покупателю")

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

BANNERS = [("catalog", "🏪 Каталог (главный экран)"), ("device", "📱 Выбор устройства"),
           ("android", "🤖 Android"), ("ios", "🍎 iOS")]

def _banner_custom_status(key):
    if store.get_setting(f"banner_{key}"): return "✅ свой"
    _base = os.path.dirname(os.path.abspath(__file__))
    for _p in (os.path.join(IMG_DIR, f"custom_{key}.jpg"), os.path.join(_base, f"custom_{key}.jpg")):
        if os.path.isfile(_p): return "✅ свой"
    return "🏞 встроенный"

def banners_kb():
    rows = []
    for key, label in BANNERS:
        rows.append([InlineKeyboardButton(f"{label}: {_banner_custom_status(key)}", callback_data=f"abanner_edit|{key}")])
        if _banner_custom_status(key).startswith("✅"):
            rows.append([InlineKeyboardButton(f"↩ Вернуть встроенный: {label}", callback_data=f"abanner_del|{key}")])
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return InlineKeyboardMarkup(rows)

def banners_text():
    return ("🖼 <b>Баннеры магазина</b>\n\n"
            "Нажми на экран — бот попросит прислать картинку.\n"
            "Отправь фото следующим сообщением (лучше широкую картинку).\n"
            "Новый баннер сразу появится в боте у покупателей и в админке.\n\n"
            + "\n".join(f"• {label}: <b>{_banner_custom_status(k)}</b>" for k, label in BANNERS))

# ---------- утилиты ответов (баннер сверху на экранах админки) ----------
IMG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "images")

_PHOTO_BYTES = {}
_PHOTO_IDS = {}

def _photo_media(name):
    """Свой баннер из админки (file_id/файл) → кэш Telegram → встроенный файл."""
    _key = name[:-4] if name.endswith(".jpg") else name
    try:
        _custom = store.get_setting(f"banner_{_key}")
        if _custom: return _custom
    except Exception: pass
    _base = os.path.dirname(os.path.abspath(__file__))
    for _p in (os.path.join(IMG_DIR, f"custom_{_key}.jpg"), os.path.join(_base, f"custom_{_key}.jpg")):
        try:
            with open(_p, "rb") as f: return f.read()
        except Exception: continue
    if name in _PHOTO_IDS: return _PHOTO_IDS[name]
    if name not in _PHOTO_BYTES:
        _PHOTO_BYTES[name] = None
        _base = os.path.dirname(os.path.abspath(__file__))
        for _p in (os.path.join(IMG_DIR, name), os.path.join(_base, name)):
            try:
                with open(_p, "rb") as f: _PHOTO_BYTES[name] = f.read(); break
            except Exception:
                continue
    return _PHOTO_BYTES.get(name)

def _remember_photo(name, msg):
    try:
        if msg is not None and getattr(msg, "photo", None):
            _PHOTO_IDS[name] = msg.photo[-1].file_id
    except Exception:
        pass

def _banner_for_product(p):
    return {"android": "android.jpg", "ios": "ios.jpg"}.get((p or {}).get("platform"), "catalog.jpg")

async def _edit(q, text, kb=None, photo="catalog.jpg"):
    """Экран админки: сверху баннер (если подпись влезает), иначе текст. При неудаче — переслать заново."""
    if photo and len(text) <= 1000:
        data = _photo_media(photo)
        if data:
            try:
                res = await q.edit_message_media(
                    media=InputMediaPhoto(media=data, caption=text, parse_mode=ParseMode.HTML),
                    reply_markup=kb)
                _remember_photo(photo, res)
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
        data = _photo_media(photo)
        if data:
            res = await update.effective_message.reply_photo(
                photo=data, caption=text, parse_mode=ParseMode.HTML, reply_markup=kb)
            _remember_photo(photo, res)
            return
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

async def _expired(q):
    await q.answer("🔒 Сессия истекла. Введи /admin и пароль заново", show_alert=True)
    await _edit(q, "🔒 <b>Сессия админки истекла.</b>\nНапиши /admin и введи пароль.")
    return ConversationHandler.END

async def send_order_file(bot_obj, order):
    """Отправляет покупателю прикреплённый файл товара. True — отправилось."""
    if not order: return False
    p = store.get_product(order.get("product_code") or "") if order.get("product_code") else None
    if not p or not p.get("file_id"):
        p = store.get_product_by_name(order.get("product", ""))
    if not p or not p.get("file_id"): return False
    desc = re.sub(r"</?[a-zA-Z][^>]*>", "", p.get("description") or "").strip()
    caption = (f"📦 Твой товар по заказу #{order['id']}\n{p['name']} ({order.get('period','')})"
               + (f"\n\n{desc}" if desc else "") + "\n\nПриятной игры! 🎮")[:1000]
    try:
        ft = p.get("file_type") or "document"
        if ft == "photo":
            await bot_obj.send_photo(order["user_id"], photo=p["file_id"], caption=caption)
        elif ft == "video":
            await bot_obj.send_video(order["user_id"], video=p["file_id"], caption=caption)
        elif ft == "animation":
            await bot_obj.send_animation(order["user_id"], animation=p["file_id"], caption=caption)
        elif ft == "audio":
            await bot_obj.send_audio(order["user_id"], audio=p["file_id"], caption=caption)
        else:
            await bot_obj.send_document(order["user_id"], document=p["file_id"], caption=caption)
        return True
    except Exception:
        return False

def order_proofs(order):
    """Список чеков заказа: [{'file_id','type','name'}, ...]"""
    import json as _json
    try:
        files = _json.loads(order.get("proof_files_json") or "[]")
        if files: return files
    except Exception: pass
    if order.get("proof_file_id"):
        return [{"file_id": order["proof_file_id"], "type": order.get("proof_type") or "photo", "name": order.get("proof_name") or "чек"}]
    return []

async def send_proof_files(bot_obj, chat_id, order):
    """Отправляет копии чеков в указанный чат (админу для проверки)."""
    files = order_proofs(order)
    sent = 0
    for i, pf in enumerate(files[:5]):
        _v = f" • {order.get('proof_verdict') or ''} ({order.get('proof_score') or 0}/100)" if order.get("proof_verdict") else ""
        cap = f"🧾 ДОКУМЕНТ к заказу #{order.get('id')} — {pf.get('name','файл')} ({i+1}/{len(files)}){_v}"
        try:
            if pf.get("type") == "photo":
                await bot_obj.send_photo(chat_id, photo=pf["file_id"], caption=cap)
            else:
                await bot_obj.send_document(chat_id, document=pf["file_id"], caption=cap)
            sent += 1
        except Exception: pass
    return sent

async def _notify(ctx, order):
    if not order or (order.get("status") or "") not in ("paid", "done", "cancelled"): return
    try:
        if order["status"] == "cancelled":
            await ctx.bot.send_message(order["user_id"],
                "❌ Платёж по заказу <b>#%s</b> не подтверждён. Если ты оплатил — напиши в поддержку и пришли чек ещё раз." % order["id"],
                parse_mode=ParseMode.HTML)
        elif order["status"] == "paid":
            await ctx.bot.send_message(order["user_id"],
                "💰 Оплата по заказу <b>#%s</b> подтверждена! Товар скоро будет выдан." % order["id"],
                parse_mode=ParseMode.HTML)
        else:  # done — выдаём файл (если прикреплён), иначе просто текст
            if not await send_order_file(ctx.bot, order):
                await ctx.bot.send_message(order["user_id"],
                    "✅ Товар по заказу <b>#%s</b> выдан! Админ отправит файл вручную, если ещё не отправил." % order["id"],
                    parse_mode=ParseMode.HTML)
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
    if data == "adm_banners":
        await _edit(q, banners_text(), banners_kb()); return _set(ctx, SETTINGS)
    if parts[0] == "abanner_edit" and len(parts) == 2:
        key = parts[1]
        label = dict(BANNERS).get(key, key)
        ctx.user_data["pending"] = {"action": "banner", "key": key}
        await _edit(q, f"🖼 <b>Баннер: {label}</b>\n\nОтправь картинку <b>следующим сообщением</b> (фото — лучше всего).\n<i>/cancel — отмена</i>")
        return _set(ctx, BANNER_INPUT)
    if parts[0] == "abanner_del" and len(parts) == 2:
        key = parts[1]
        store.set_setting(f"banner_{key}", "")
        _base = os.path.dirname(os.path.abspath(__file__))
        for _p in (os.path.join(IMG_DIR, f"custom_{key}.jpg"), os.path.join(_base, f"custom_{key}.jpg")):
            try: os.remove(_p)
            except Exception: pass
        _PHOTO_IDS.pop(f"{key}.jpg", None); _PHOTO_BYTES.pop(f"{key}.jpg", None)
        await q.answer("Вернул встроенный баннер 🏞")
        await _edit(q, banners_text(), banners_kb()); return _set(ctx, SETTINGS)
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
    if parts[0] == "aprod_file" and len(parts) == 2:
        p = store.get_product(parts[1])
        if not p: return _set(ctx, PROD_LIST)
        ctx.user_data["pending"] = {"action": "file", "code": p["code"]}
        cur = f"\nСейчас прикреплён: <b>{_esc(p.get('file_name') or 'файл')}</b> — отправь новый, чтобы заменить." if p.get("file_id") else ""
        await _edit(q, f"📎 <b>Файл товара «{_esc(p['name'])}»</b>{cur}\n\n"
                       f"Отправь файл <b>следующим сообщением</b>:\n"
                       f"• софт (APK/ZIP/IPA и др.) — кнопкой 📎 «Файл» (документом), так качество не потеряется;\n"
                       f"• можно также фото/видео.\n\n"
                       f"Файл отправится покупателю, когда заказ будет выдан.\n<i>/cancel — отмена</i>")
        return _set(ctx, FILE_INPUT)
    if parts[0] == "aprod_file_del" and len(parts) == 2:
        store.clear_product_file(parts[1])
        p = store.get_product(parts[1])
        await q.answer("Файл убран 🗑")
        if p: await _edit(q, "Файл товара убран 🗑\n\n" + product_text(p), product_kb(p), photo=_banner_for_product(p))
        return _set(ctx, PROD_FIELD)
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
    if parts[0] == "aorder_proof" and len(parts) == 2:
        try: oid = int(parts[1])
        except Exception: return _set(ctx, ORDER_VIEW)
        order = next((x for x in store.list_orders(limit=500) if x["id"] == oid), None)
        if not order: return _set(ctx, ORDERS)
        sent = await send_proof_files(ctx.bot, q.message.chat.id, order)
        if sent: await q.answer(f"🧾 Чеков отправлено: {sent}")
        else: await q.answer("⚠️ У этого заказа чека нет", show_alert=True)
        return _set(ctx, ORDER_VIEW)
    if parts[0] == "aorder_status" and len(parts) == 3:
        try: oid = int(parts[1])
        except Exception: return _set(ctx, ORDER_VIEW)
        order = store.set_order_status(oid, parts[2])
        if order:
            await _notify(ctx, order)
            await _edit(q, order_text(order), order_kb(order))
        return _set(ctx, ORDER_VIEW)
    if parts[0] == "aorder_sendfile" and len(parts) == 2:
        try: oid = int(parts[1])
        except Exception: return _set(ctx, ORDER_VIEW)
        order = next((x for x in store.list_orders(limit=500) if x["id"] == oid), None)
        if not order: return _set(ctx, ORDER_VIEW)
        if (order.get("status") or "new") not in ("paid", "done"):
            await q.answer("⚠️ Сначала отметь заказ «💰 Оплачен» — файл уходит только оплатившему покупателю", show_alert=True)
            await _edit(q, order_text(order), order_kb(order))
            return _set(ctx, ORDER_VIEW)
        if await send_order_file(ctx.bot, order):
            if (order.get("status") or "new") != "done":
                order = store.set_order_status(oid, "done") or order
            await q.answer("📤 Файл отправлен покупателю", show_alert=True)
        else:
            await q.answer("⚠️ У товара нет файла. Прикрепи его: 📦 Товары → товар → 📎 Файл", show_alert=True)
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

# ---------- приём баннера ----------
async def banner_input(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not has_session(update.effective_user.id):
        await _say(update, "🔒 Сессия истекла. Напиши /admin и введи пароль.")
        return ConversationHandler.END
    pend = ctx.user_data.get("pending") or {}
    key = pend.get("key") or "catalog"
    label = dict(BANNERS).get(key, key)
    msg = update.effective_message
    try:
        if getattr(msg, "photo", None):
            fid = msg.photo[-1].file_id
            store.set_setting(f"banner_{key}", fid)
            _base = os.path.dirname(os.path.abspath(__file__))
            for _p in (os.path.join(IMG_DIR, f"custom_{key}.jpg"), os.path.join(_base, f"custom_{key}.jpg")):
                try: os.remove(_p)
                except Exception: pass
        elif getattr(msg, "document", None):
            # картинка документом: скачиваем байты на сервер как custom_<key>.jpg
            tg_file = await ctx.bot.get_file(msg.document.file_id)
            data = await tg_file.download_as_bytearray()
            os.makedirs(IMG_DIR, exist_ok=True)
            with open(os.path.join(IMG_DIR, f"custom_{key}.jpg"), "wb") as f: f.write(bytes(data))
            store.set_setting(f"banner_{key}", "")
        else:
            await _say(update, "⚠️ Это не картинка. Отправь БАННЕР фото или картинку-документ следующим сообщением (или /cancel).")
            return _set(ctx, BANNER_INPUT)
    except Exception as e:
        await _say(update, f"⚠️ Не удалось поставить баннер: {e}\nПопробуй прислать картинку ещё раз (или /cancel).")
        return _set(ctx, BANNER_INPUT)
    _PHOTO_IDS.pop(f"{key}.jpg", None); _PHOTO_BYTES.pop(f"{key}.jpg", None)
    ctx.user_data["pending"] = {}
    await _say(update, f"✅ <b>Баннер «{label}» поставлен!</b>\nОн уже сверху в боте у покупателей.\n\n" + banners_text(), banners_kb(), photo=f"{key}.jpg")
    return _set(ctx, SETTINGS)

# ---------- приём файла товара ----------
async def file_input(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not has_session(uid):
        await _say(update, "🔒 Сессия истекла. Напиши /admin и введи пароль.")
        return ConversationHandler.END
    pend = ctx.user_data.get("pending") or {}
    code = pend.get("code")
    msg = update.effective_message
    file_id = file_type = file_name = None
    if getattr(msg, "document", None):
        file_id, file_type, file_name = msg.document.file_id, "document", (msg.document.file_name or "файл")
    elif getattr(msg, "photo", None):
        file_id, file_type, file_name = msg.photo[-1].file_id, "photo", "фото"
    elif getattr(msg, "video", None):
        file_id, file_type, file_name = msg.video.file_id, "video", (msg.video.file_name or "видео")
    elif getattr(msg, "animation", None):
        file_id, file_type, file_name = msg.animation.file_id, "animation", (msg.animation.file_name or "анимация")
    elif getattr(msg, "audio", None):
        file_id, file_type, file_name = msg.audio.file_id, "audio", (msg.audio.file_name or "аудио")
    if not file_id or not code:
        await _say(update, "⚠️ Это не файл. Отправь файл кнопкой 📎 («Файл»/документ) следующим сообщением, или /cancel.")
        return _set(ctx, FILE_INPUT)
    store.set_product_file(code, file_id, file_type, file_name)
    ctx.user_data["pending"] = {}
    p = store.get_product(code)
    await _say(update, f"✅ <b>Файл прикреплён к товару!</b>\nИмя: {_esc(file_name)}\n"
                       f"Покупатель получит его при выдаче заказа (статус «✅ Выдан» или кнопка «📤 Отправить файл»).\n\n"
                       + product_text(p), product_kb(p), photo=_banner_for_product(p))
    return _set(ctx, PROD_FIELD)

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

    if action == "banner":
        await _say(update, "⚠️ Нужна именно КАРТИНКА. Отправь баннер фото следующим сообщением, или /cancel.")
        return _set(ctx, BANNER_INPUT)

    if action == "file":
        await _say(update, "⚠️ Нужен именно ФАЙЛ, а не текст. Нажми 📎 и отправь софт как «Файл» (документ), или /cancel.")
        return _set(ctx, FILE_INPUT)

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
            FILE_INPUT: [MessageHandler(filters.Document.ALL | filters.PHOTO | filters.VIDEO | filters.ANIMATION | filters.AUDIO, file_input), tx],
            BANNER_INPUT: [MessageHandler(filters.PHOTO | filters.Document.ALL, banner_input), tx],
        },
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("adminlogout", logout_cmd)],
        allow_reentry=True,
    )
