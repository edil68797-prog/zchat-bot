#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Z CHAT — Telegram магазин-бот + веб-админка с паролем (/admin).
Товары/цены/заказы/настройки хранятся в базе (store.py) и правятся в админке,
без перезапуска и без правки кода.
Запуск:  python bot.py     (BOT_TOKEN, ADMIN_ID, ADMIN_PASSWORD — переменные окружения)
"""
import asyncio, html, logging, os, threading, time
from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
    ReplyKeyboardMarkup, InputMediaPhoto, Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler,
    ContextTypes, MessageHandler, filters,
)
import config, store, doccheck
import admin_web, admin_tg

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("zchat_bot")
BASE = os.path.dirname(os.path.abspath(__file__))
IMG = os.path.join(BASE, "images")

store.init_db()

PLATFORM_EMOJI = {"android": "🤖", "ios": "🍎", "gmail": "✉️", "cert": "🍎"}

# ---------- клавиатуры (динамические: товары берутся из базы/админки) ----------
def main_reply_kb():
    return ReplyKeyboardMarkup([
        [KeyboardButton("🔍 Каталог")],
        [KeyboardButton("👤 Профиль"), KeyboardButton("📣 Наш канал")],
        [KeyboardButton("⭐ Отзывы"), KeyboardButton("💬 Тех-поддержка")],
    ], resize_keyboard=True)

def catalog_kb():
    rows = [[InlineKeyboardButton("🖼  Читы Pubg Mobile", callback_data="cat_cheats")]]
    for p in store.list_products(active_only=True):
        if p["platform"] in ("gmail", "cert"):
            rows.append([InlineKeyboardButton(
                f"{PLATFORM_EMOJI.get(p['platform'],'🛒')}  {p['name'].upper()[:36]}",
                callback_data=f"prod_{p['code']}")])
    return InlineKeyboardMarkup(rows)

def device_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🤖  ANDROID", callback_data="dev_android")],
        [InlineKeyboardButton("🍎  IOS", callback_data="dev_ios")],
        [InlineKeyboardButton("↩  Назад", callback_data="back_main")],
    ])

def platform_kb(platform):
    rows = []
    for p in store.products_by_platform(platform):
        rows.append([InlineKeyboardButton(f"🎮  {p['name'][:36]}", callback_data=f"prod_{p['code']}")])
    if platform == "ios":
        cert_url = store.get_setting("cert_url")
        certs = store.products_by_platform("cert")
        if cert_url:
            rows.append([InlineKeyboardButton("🍎  Купить сертификат IOS ↗", url=cert_url)])
        elif certs:
            rows.append([InlineKeyboardButton("🍎  Купить сертификат IOS", callback_data=f"prod_{certs[0]['code']}")])
    rows.append([InlineKeyboardButton("↩  Назад", callback_data="back_dev")])
    return InlineKeyboardMarkup(rows)

def product_kb(code, p):
    rows = []
    for period, price in p["prices"].items():
        rows.append([InlineKeyboardButton(f"🛒 {period} — {price} ₽  •  Купить",
                                          callback_data=f"buy|{code}|{period}")])
    back = {"android": "dev_android", "ios": "dev_ios"}.get(p["platform"], "back_main")
    rows.append([InlineKeyboardButton("↩  Назад", callback_data=back)])
    return InlineKeyboardMarkup(rows)

# ---------- показ экранов с фото ----------
_PHOTO_BYTES = {}
_PHOTO_IDS = {}

def _photo_media(image_name):
    """Свой баннер из админки → кэш Telegram file_id → встроенный файл (images/ или корень)."""
    _key = image_name[:-4] if image_name.endswith(".jpg") else image_name
    try:
        _custom = store.get_setting(f"banner_{_key}")
        if _custom: return _custom
    except Exception: pass
    for _p in (os.path.join(IMG, f"custom_{_key}.jpg"), os.path.join(BASE, f"custom_{_key}.jpg")):
        try:
            with open(_p, "rb") as f: return f.read()
        except Exception: continue
    if image_name in _PHOTO_IDS: return _PHOTO_IDS[image_name]
    if image_name not in _PHOTO_BYTES:
        _PHOTO_BYTES[image_name] = None
        for _p in (os.path.join(IMG, image_name), os.path.join(BASE, image_name)):
            try:
                with open(_p, "rb") as f: _PHOTO_BYTES[image_name] = f.read(); break
            except FileNotFoundError:
                continue
    return _PHOTO_BYTES.get(image_name)

def _remember_photo(image_name, msg):
    try:
        if msg is not None and getattr(msg, "photo", None):
            _PHOTO_IDS[image_name] = msg.photo[-1].file_id
    except Exception:
        pass

def _qr_media():
    """QR-код СБП из админки (file_id или файл custom_qr.jpg), либо None."""
    try:
        fid = store.get_setting("qr_file_id")
        if fid: return fid
    except Exception: pass
    for _p in (os.path.join(BASE, "custom_qr.jpg"), os.path.join(IMG, "custom_qr.jpg")):
        try:
            with open(_p, "rb") as f: return f.read()
        except Exception: continue
    return None

async def show_payment(q, text, keyboard):
    """Экран оплаты: QR-код СБП (если задан) вместо обычной картинки."""
    qr = _qr_media()
    if qr:
        try:
            await q.edit_message_media(media=InputMediaPhoto(media=qr, caption=text, parse_mode=ParseMode.HTML),
                                       reply_markup=keyboard)
            return
        except Exception:
            pass
        try: await q.message.delete()
        except Exception: pass
        await q.message.chat.send_photo(photo=qr, caption=text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        return
    await show_photo(q, "catalog.jpg", text, keyboard)

async def show_photo(target, image_name, text, keyboard, caption_prefix=None):
    full_text = (caption_prefix + "\n\n" if caption_prefix else "") + text
    photo = _photo_media(image_name)
    if hasattr(target, "edit_message_media"):  # CallbackQuery
        q = target
        if photo:
            try:
                res = await q.edit_message_media(
                    media=InputMediaPhoto(media=photo, caption=full_text, parse_mode=ParseMode.HTML),
                    reply_markup=keyboard)
                _remember_photo(image_name, res)
                return
            except Exception:
                pass
        try: await q.message.delete()
        except Exception: pass
        chat = q.message.chat
        if photo:
            res = await chat.send_photo(photo=photo, caption=full_text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
            _remember_photo(image_name, res)
        else: await chat.send_message(full_text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
    else:
        if photo:
            res = await target.reply_photo(photo=photo, caption=full_text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
            _remember_photo(image_name, res)
        else: await target.reply_text(full_text, parse_mode=ParseMode.HTML, reply_markup=keyboard)

async def show_catalog(target, prefix=None):
    await show_photo(target, "catalog.jpg", config.TEXT_CATALOG, catalog_kb(), prefix)
async def show_device(target):
    await show_photo(target, "device.jpg", config.TEXT_DEVICE, device_kb())
async def show_android(target):
    await show_photo(target, "android.jpg", store.get_setting("text_android") or config.TEXT_ANDROID, platform_kb("android"))
async def show_ios(target):
    await show_photo(target, "ios.jpg", store.get_setting("text_ios") or config.TEXT_IOS, platform_kb("ios"))

# ---------- обычные команды ----------
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data.pop("pending_proof", None)
    ctx.user_data.pop("support_wait", None)
    store.save_user(update.effective_user)
    await show_catalog(update.effective_message, prefix=config.START_TEXT)
    await update.effective_message.reply_text("Меню внизу 👇", reply_markup=main_reply_kb())

async def help_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text("Команды: /start — каталог, /profile — профиль.", reply_markup=main_reply_kb())

async def profile(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    store.save_user(u)
    total, rows = store.user_orders(u.id)
    txt = (f"👤 <b>Профиль</b>\n\nID: <code>{u.id}</code>\nUsername: @{u.username or '—'}\nЗаказов: <b>{total}</b>")
    if rows:
        txt += "\n\n<b>Последние заказы:</b>\n" + "\n".join(
            f"• {r['product']} ({r['period']}) — {r['price']} ₽ — {store.STATUS_LABELS.get(r.get('status') or 'new','')}"
            for r in rows)
    if getattr(update, "callback_query", None):
        await update.callback_query.answer()
        await update.callback_query.message.reply_text(txt, parse_mode=ParseMode.HTML)
    else:
        await update.effective_message.reply_text(txt, parse_mode=ParseMode.HTML, reply_markup=main_reply_kb())

# ---------- АДМИНКА В TELEGRAM ----------
def is_admin(uid):
    return bool(config.ADMIN_ID) and uid == config.ADMIN_ID

def admin_home():
    s = store.stats()
    txt = (f"🛠 <b>Админ панель Z CHAT</b>\n\n"
           f"🧾 Заказов: <b>{s['orders_total']}</b> (новых: {s['orders_new']})\n"
           f"💰 Выручка: <b>{s['revenue']} ₽</b>\n📦 Товаров: <b>{s['products']}</b>\n\n"
           f"🌐 Полная веб-админка с паролем — открой <b>https://адрес-твоего-бота/admin</b>\n"
           f"(адрес сервиса смотри на Render). Там добавляются товары, меняются цены, "
           f"статусы заказов, реквизиты и пароль.\n"
           f"🔐 Пароль меняется только в панели /admin: сначала текущий, потом новый.")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📦 Товары", callback_data="adm_products"),
         InlineKeyboardButton("🧾 Заказы", callback_data="adm_orders")],
        [InlineKeyboardButton("📊 Статистика", callback_data="adm_stats")],
    ])
    return txt, kb

async def admin_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Нет доступа. Админка только для владельца (ADMIN_ID).")
        return
    txt, kb = admin_home()
    await update.effective_message.reply_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)

async def adminpass_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    # Смена пароля — ТОЛЬКО через /admin после ввода ТЕКУЩЕГО пароля (без обходов).
    await update.effective_message.reply_text(
        "🔐 Пароль меняется только так: отправь /admin → вход по текущему паролю → кнопка «🔐 Пароль» → сначала текущий, потом новый.\n"
        "Командой без пароля пароль не поменять.")

async def _admin_products_view():
    ps = store.list_products()
    txt = "📦 <b>Товары</b> (нажми, чтобы вкл/выкл):\n\n" + "\n".join(
        f"{'✅' if p['active'] else '🚫'} <b>{p['name']}</b> ({p['code']}) — " +
        ", ".join(f"{k}: {v}₽" for k, v in p["prices"].items()) for p in ps) or "Товаров нет"
    rows = [[InlineKeyboardButton(f"{'✅' if p['active'] else '🚫'} {p['name']}"[:40],
                                  callback_data=f"adm_toggle|{p['code']}")] for p in ps]
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return txt, InlineKeyboardMarkup(rows)

async def _admin_orders_view():
    orders = store.list_orders(limit=10)
    txt = "🧾 <b>Последние заказы</b> (нажми на заказ — сменить статус по кругу):\n" + (
        "\n".join(f"#{o['id']} @{o['username'] or o['user_id']} — {o['product']} ({o['period']}) {o['price']}₽ — {store.STATUS_LABELS.get(o.get('status') or 'new','')}"
                  for o in orders) or "\nЗаказов пока нет")
    rows = [[InlineKeyboardButton(f"🧾 #{o['id']} {o['product'][:18]} — {store.STATUS_LABELS.get(o.get('status') or 'new','')}"[:48],
                                  callback_data=f"adm_order|{o['id']}")] for o in orders]
    rows.append([InlineKeyboardButton("↩ В админку", callback_data="adm_menu")])
    return txt, InlineKeyboardMarkup(rows)

async def _notify_customer(ctx, order):
    if not order or (order.get("status") or "new") not in ("paid", "done"): return
    text = ("💰 Оплата по заказу <b>#%s</b> подтверждена! Ожидай товар." % order["id"]
            if order["status"] == "paid" else
            "✅ Товар по заказу <b>#%s</b> выдан! Приятной игры 🎮" % order["id"])
    try: await ctx.bot.send_message(order["user_id"], text, parse_mode=ParseMode.HTML)
    except Exception: pass

# ---------- приём чека оплаты (скрин перевода / документ) ----------
def _pending_proof(ctx):
    pend = ctx.user_data.get("pending_proof")
    if not pend: return None
    if time.time() - pend.get("created", 0) > 900:  # 15 минут на отправку чека
        ctx.user_data.pop("pending_proof", None)
        return None
    return pend

def _ticket_kb(tid):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✉️ Ответить покупателю", callback_data=f"sup_reply|{tid}"),
         InlineKeyboardButton("✅ Закрыть", callback_data=f"sup_close|{tid}")]])

async def _support_media(update, ctx):
    """Фото/документ от покупателя в режиме «техподдержка» -> уходит админу как тикет."""
    msg = update.effective_message
    u = update.effective_user
    ticket = store.get_or_open_ticket(u)
    tid = ticket["id"]
    cap = (msg.caption or "").strip()
    who = f"@{u.username or u.id}"
    if getattr(msg, "photo", None):
        label = cap or "📷 Фото от покупателя"
        store.add_ticket_message(tid, False, label)
        if config.ADMIN_ID:
            await ctx.bot.send_photo(config.ADMIN_ID, photo=msg.photo[-1].file_id,
                caption=f"🎧 Обращение #{tid} от {who}\n{label[:500]}", reply_markup=_ticket_kb(tid))
    elif getattr(msg, "document", None):
        label = cap or f"📎 {msg.document.file_name or 'файл'}"
        store.add_ticket_message(tid, False, label)
        if config.ADMIN_ID:
            await ctx.bot.send_document(config.ADMIN_ID, document=msg.document.file_id,
                caption=f"🎧 Обращение #{tid} от {who}\n{label[:500]}", reply_markup=_ticket_kb(tid))
    else:
        return
    ctx.user_data.pop("support_wait", None)
    await msg.reply_text("✅ Отправил в поддержку. Ответ админа придёт сюда же 👇", reply_markup=main_reply_kb())

async def proof_media_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Покупатель обязан прислать именно ДОКУМЕНТ. Бот проверяет его и пишет вердикт."""
    if ctx.user_data.get("support_wait"):
        await _support_media(update, ctx); return
    pend = _pending_proof(ctx)
    if not pend: return  # не в режиме чека — игнорируем медиа
    msg = update.effective_message
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Документ отправлен — на проверку", callback_data="proof_done")],
        [InlineKeyboardButton("❌ Отмена", callback_data="proof_cancel")],
    ])
    if getattr(msg, "photo", None):
        await msg.reply_text(
            "❌ Это фото, а нужен <b>именно документ</b>.\n"
            "Отправь чек ещё раз кнопкой 📎 → «Файл» (PDF или картинка как файл), а не из галереи.",
            parse_mode=ParseMode.HTML, reply_markup=kb)
        return
    if not getattr(msg, "document", None): return
    doc = msg.document
    pf = {"file_id": doc.file_id, "type": "document", "name": doc.file_name or "чек-документ",
          "unique": getattr(doc, "file_unique_id", "") or ""}
    try:
        tg_file = await ctx.bot.get_file(doc.file_id)
        data = bytes(await tg_file.download_as_bytearray())
    except Exception:
        await msg.reply_text("⚠️ Не смог прочитать файл. Отправь документ ещё раз кнопкой 📎 → «Файл».", parse_mode=ParseMode.HTML, reply_markup=kb)
        return
    import doccheck as _dc
    analysis = _dc.analyze_document(data, pf["name"], getattr(doc, "mime_type", "") or "",
                                    expected_price=pend.get("price"))
    # защита от повторного использования одного и того же чека в двух заказах
    _dup = store.find_proof_order(pf.get("unique", ""))
    if _dup:
        analysis["duplicate_of"] = _dup
        analysis["label"] = f"🔴 ДУБЛЬ ЧЕКА — уже был в заказе #{_dup}"
        analysis["level"] = "red"
        analysis["score"] = min(int(analysis.get("score", 0) or 0), 15)
        analysis.setdefault("reasons", []).append(f"этот документ уже прикреплён к заказу #{_dup}")
    if not analysis.get("valid_format"):
        reasons = "; ".join(analysis.get("reasons") or ["неподходящий файл"])
        await msg.reply_text(
            f"❌ <b>Этот файл не похож на платёжный документ.</b>\n{reasons}\n\n"
            f"Нужен чек/квитанция именно <b>документом</b> (PDF или JPG/PNG файл из банка). Пришли правильный документ.",
            parse_mode=ParseMode.HTML, reply_markup=kb)
        return
    pend["files"] = [pf]
    pend["analysis"] = analysis
    reasons = "; ".join(analysis.get("reasons") or [])
    _amt = analysis.get("amount")
    _amt_line = (f"\n💵 Сумма в чеке: <b>{_amt:.0f} ₽</b> — цена заказа {pend.get('price')} ₽ "
                 f"{'✅ совпадает' if analysis.get('amount_match') else '⚠️ НЕ совпадает!'}" if _amt is not None else "")
    await msg.reply_text(
        f"✅ <b>Документ принят: {html.escape(pf['name'])}</b>\n"
        f"🔍 Проверка бота: <b>{analysis.get('label','')}</b> ({analysis.get('score',0)}/100){_amt_line}\n"
        f"{html.escape(reasons)}\n\n"
        f"Нажми «✅ Документ отправлен» — документ уйдёт админу с этой проверкой. "
        f"Админ сверит поступление денег и только потом отправит файл товара.",
        parse_mode=ParseMode.HTML, reply_markup=kb)

_MENU_KWS = ("Каталог", "Профиль", "Наш канал", "Отзывы", "Тех-поддержка")

async def proof_text_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    _u = update.effective_user
    _text = (update.effective_message.text or "").strip()
    # админ отвечает на обращение поддержки (после кнопки «✉️ Ответить»)
    if ctx.user_data.get("support_reply_to") and _u and _u.id == config.ADMIN_ID:
        tid = int(ctx.user_data.pop("support_reply_to"))
        ticket = store.get_ticket(tid)
        if not ticket or ticket.get("status") == "closed":
            await update.effective_message.reply_text("⚠️ Это обращение уже закрыто.")
            return
        store.add_ticket_message(tid, True, _text)
        try:
            await ctx.bot.send_message(ticket["user_id"],
                f"💬 <b>Ответ поддержки</b> (обращение #{tid}):\n\n{html.escape(_text)}",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✉️ Написать ещё", callback_data="sup_write")]]))
            await update.effective_message.reply_text(f"✅ Ответ по обращению #{tid} отправлен покупателю.")
        except Exception:
            await update.effective_message.reply_text("⚠️ Не смог отправить покупателю (он заблокировал бота?).")
        return
    # покупатель ввёл промокод следующим сообщением
    if ctx.user_data.get("promo_wait"):
        _pw = ctx.user_data["promo_wait"]
        if any(k in _text for k in _MENU_KWS):
            ctx.user_data.pop("promo_wait", None)
            await reply_buttons(update, ctx); return
        _code_in = _text.strip().upper()
        _promo = store.get_promo(_code_in) if _code_in else None
        if not _promo or not _promo.get("active"):
            await update.effective_message.reply_text(
                "❌ Такой промокод не найден или он выключен. Попробуй ещё раз 👇 или «🔍 Каталог» внизу для отмены.")
            return
        ctx.user_data.pop("promo_wait", None)
        _prod = store.get_product(_pw["code"])
        if not _prod or _pw["period"] not in _prod["prices"]:
            await update.effective_message.reply_text("⚠️ Товар не найден. Начни покупку заново: «🔍 Каталог» 👇")
            return
        _base = int(_prod["prices"][_pw["period"]])
        _pct = int(_promo["percent"])
        _price = round(_base * (100 - _pct) / 100)
        ctx.user_data["pending_proof"] = {"code": _pw["code"], "period": _pw["period"], "price": _price,
            "base_price": _base, "promo": _promo["code"], "promo_percent": _pct,
            "files": [], "created": time.time()}
        _pay = store.get_setting("payment_text") or config.PAYMENT_TEXT
        _kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Документ отправлен — на проверку", callback_data="proof_done")],
            [InlineKeyboardButton("❌ Отмена", callback_data="proof_cancel")],
        ])
        await update.effective_message.reply_text(
            f"🏷 <b>Промокод применён: −{_pct}%!</b>\n"
            f"{html.escape(_prod['name'])} ({html.escape(_pw['period'])}): {html.escape(str(_base))} → <b>{_price} ₽</b>\n\n"
            f"{_pay}\n\n"
            f"Оплати <b>{_price} ₽</b> и отправь сюда чек <b>документом</b> (📎 → «Файл»), затем нажми «✅ Документ отправлен».",
            parse_mode=ParseMode.HTML, reply_markup=_kb)
        return
    # покупатель пишет в поддержку следующим сообщением
    if ctx.user_data.get("support_wait"):
        if any(k in _text for k in _MENU_KWS):
            ctx.user_data.pop("support_wait", None)
            await reply_buttons(update, ctx); return
        ctx.user_data.pop("support_wait", None)
        ticket = store.get_or_open_ticket(_u)
        tid = ticket["id"]
        store.add_ticket_message(tid, False, _text)
        if config.ADMIN_ID:
            try:
                await ctx.bot.send_message(config.ADMIN_ID,
                    f"🎧 <b>Новое сообщение в поддержку</b> — обращение #{tid}\n"
                    f"От: @{_u.username or _u.id} (id {_u.id})\n\n{html.escape(_text)}",
                    parse_mode=ParseMode.HTML, reply_markup=_ticket_kb(tid))
            except Exception as e:
                log.warning("support notify: %s", e)
        await update.effective_message.reply_text(
            "✅ Сообщение отправлено в поддержку. Ответ придёт сюда же 👇", reply_markup=main_reply_kb())
        return
    pend = _pending_proof(ctx)
    if not pend:
        await reply_buttons(update, ctx); return
    text = (update.effective_message.text or "").strip()
    if any(k in text for k in ("Каталог", "Профиль", "Наш канал", "Отзывы", "Тех-поддержка")):
        ctx.user_data.pop("pending_proof", None)
        await reply_buttons(update, ctx); return
    await update.effective_message.reply_text(
        "🧾 Жду именно <b>документ</b>: чек/квитанцию кнопкой 📎 → «Файл» (PDF или JPG/PNG как файл).\n"
        "Фото из галереи не подходит. Затем нажми «✅ Документ отправлен».\n"
        "Или нажми «❌ Отмена» / внизу «Каталог».",
        parse_mode=ParseMode.HTML)

# ---------- кнопки нижнего меню ----------
async def reply_buttons(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.effective_message.text or ""
    store.save_user(update.effective_user)
    if "Каталог" in text:
        await show_catalog(update.effective_message)
    elif "Профиль" in text:
        await profile(update, ctx)
    elif "Наш канал" in text:
        url = store.get_setting("channel_url")
        if url:
            await update.effective_message.reply_text("📣 Наш канал:", reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("📣 Перейти в канал ↗", url=url)]]))
        else: await update.effective_message.reply_text("📣 Канал скоро появится.")
    elif "Отзывы" in text:
        url = store.get_setting("reviews_url")
        if url:
            await update.effective_message.reply_text("⭐ Отзывы наших покупателей:", reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("⭐ Смотреть отзывы ↗", url=url)]]))
        else: await update.effective_message.reply_text("⭐ Отзывы скоро появятся.")
    elif "Тех-поддержка" in text or "Тех- поддержка" in text:
        ctx.user_data["support_wait"] = True
        _url = store.get_setting("support_url")
        _extra = f"\nИли вне бота: {_url}" if _url else ""
        await update.effective_message.reply_text(
            "💬 <b>Тех-поддержка Z CHAT</b>\n\n"
            "Напиши сообщение <b>следующим сообщением</b> — админ ответит прямо здесь в боте.\n"
            "Можно прислать текст, фото или файл. Кнопка «🔍 Каталог» внизу — отмена." + _extra,
            parse_mode=ParseMode.HTML)
    else:
        await update.effective_message.reply_text("Выбери пункт в меню внизу 👇", reply_markup=main_reply_kb())

# ---------- инлайн-колбэки магазина и админки ----------
async def callbacks(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    u = update.effective_user
    data = q.data or ""
    store.save_user(u)
    # любая кнопка магазина (кроме самого чека) отменяет ожидание чека
    if data != "proof_done" and not data.startswith("paid|") and not data.startswith("adm_") and not data.startswith("aprod_") and not data.startswith("aorder_") and not data.startswith("aplatform|") and not data.startswith("aset_") and not data.startswith("abanner_"):
        ctx.user_data.pop("pending_proof", None)

    # поддержка: sup_reply/sup_close — только админ; sup_write — покупатель дописывает
    if data.startswith("sup_"):
        _parts = data.split("|")
        try: _tid = int(_parts[1]) if len(_parts) > 1 else 0
        except Exception: _tid = 0
        if _parts[0] == "sup_reply":
            if u.id != config.ADMIN_ID:
                await q.answer("🔒 Это кнопка админа", show_alert=True); return
            ctx.user_data["support_reply_to"] = _tid
            await q.answer("✉️ Теперь отправь текст ответа следующим сообщением", show_alert=True)
        elif _parts[0] == "sup_close":
            if u.id != config.ADMIN_ID:
                await q.answer("🔒 Это кнопка админа", show_alert=True); return
            _t = store.close_ticket(_tid)
            await q.answer("✅ Обращение закрыто", show_alert=True)
            if _t:
                try:
                    await ctx.bot.send_message(_t["user_id"],
                        f"✅ Обращение #{_tid} в поддержку закрыто. Если вопрос ещё актуален — нажми «💬 Тех-поддержка» внизу 👇")
                except Exception: pass
        elif _parts[0] == "sup_write":
            ctx.user_data["support_wait"] = True
            try:
                await q.edit_message_text("💬 Напиши сообщение в поддержку следующим сообщением 👇\nКнопка «🔍 Каталог» внизу — отмена.")
            except Exception:
                await q.message.reply_text("💬 Напиши сообщение в поддержку следующим сообщением 👇")
        return

    # легаси-кнопки админки: работают только после входа по паролю через /admin
    if data.startswith("adm_"):
        if not admin_tg.has_session(u.id):
            await q.answer("🔒 Откройте /admin и введите пароль", show_alert=True); return
        if data == "adm_menu":
            txt, kb = admin_home(); await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        elif data == "adm_products":
            txt, kb = await _admin_products_view(); await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        elif data == "adm_orders":
            txt, kb = await _admin_orders_view(); await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        elif data == "adm_stats":
            s = store.stats()
            txt = (f"📊 <b>Статистика</b>\n🧾 Заказов: {s['orders_total']} (новых {s['orders_new']})\n"
                   f"💰 Выручка: {s['revenue']} ₽\n📦 Товаров: {s['products']}\n👤 Пользователей: {s['users']}")
            await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("↩ В админку", callback_data="adm_menu")]]))
        elif data.startswith("adm_toggle|"):
            code = data.split("|", 1)[1]
            p = store.get_product(code)
            if p: store.set_product_active(code, not p["active"])
            txt, kb = await _admin_products_view(); await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        elif data.startswith("adm_order|"):
            try: oid = int(data.split("|", 1)[1])
            except Exception: return
            cur = next((o for o in store.list_orders(limit=500) if o["id"] == oid), None)
            if cur:
                nxt = {"new": "paid", "paid": "done", "done": "done", "cancelled": "new"}.get(cur.get("status") or "new", "new")
                order = store.set_order_status(oid, nxt)
                await _notify_customer(ctx, order)
            txt, kb = await _admin_orders_view(); await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if data == "back_main":
        await show_catalog(q)
    elif data == "back_dev":
        await show_device(q)
    elif data == "cat_cheats":
        await show_device(q)
    elif data == "dev_android":
        await show_android(q)
    elif data == "dev_ios":
        await show_ios(q)
    elif data.startswith("prod_"):
        code = data[5:]
        p = store.get_product(code)
        if not p or not p["active"]:
            await q.answer("Товар недоступен", show_alert=True); return
        prices = "\n".join(f"• {per} — <b>{price} ₽</b>" for per, price in p["prices"].items())
        desc = p.get("description") or f"{PLATFORM_EMOJI.get(p['platform'],'🛒')} <b>{p['name']}</b>"
        await show_photo(q, "catalog.jpg", f"{desc}\n\n<b>Цены:</b>\n{prices}\n\nВыбери срок 👇", product_kb(code, p))
    elif data.startswith("buy|"):
        try: _, code, period = data.split("|", 2)
        except ValueError: return
        p = store.get_product(code)
        if not p or not p["active"] or period not in p["prices"]: return
        price = p["prices"][period]
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Я оплатил — отправить чек", callback_data=f"paid|{code}|{period}")],
            [InlineKeyboardButton("🏷 Ввести промокод", callback_data=f"promo|{code}|{period}")],
            [InlineKeyboardButton("↩ Назад", callback_data=f"prod_{code}")],
        ])
        payment = store.get_setting("payment_text") or config.PAYMENT_TEXT
        await show_payment(q,
                         f"🛒 <b>{p['name']}</b> — {period}: <b>{price} ₽</b>\n\n{payment}", kb)
    elif data.startswith("paid|"):
        # НЕ создаём заказ сразу: сначала покупатель обязан прислать чек (скрин/документ)
        try: _, code, period = data.split("|", 2)
        except ValueError: return
        p = store.get_product(code)
        if not p or not p["active"] or period not in p["prices"]: return
        price = p["prices"][period]
        _keep = ctx.user_data.get("pending_proof") or {}
        _pend = {"code": code, "period": period, "price": price, "files": [], "created": time.time()}
        # если промокод уже применён к этому товару — не теряем скидку
        if _keep.get("code") == code and _keep.get("period") == period and _keep.get("promo"):
            _pend.update({k: _keep[k] for k in ("promo", "promo_percent", "base_price") if _keep.get(k)})
            _pend["price"] = _keep.get("price", price)
        ctx.user_data["pending_proof"] = _pend
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Документ отправлен — на проверку", callback_data="proof_done")],
            [InlineKeyboardButton("❌ Отмена", callback_data="proof_cancel")],
        ])
        await show_photo(q, "catalog.jpg",
            f"🧾 <b>Проверка оплаты по документу</b>\n\n{p['name']} ({period}) — <b>{price} ₽</b>\n\n"
            f"Оплати по реквизитам выше, затем отправь сюда следующим сообщением "
            f"<b>именно документ файлом</b> (кнопка 📎 → «Файл»): чек/квитанцию из банка в PDF "
            f"или картинку-чека как файл (JPG/PNG).\n\n"
            f"⚠️ Фото из галереи не принимается — нужен именно <b>документ</b>.\n"
            f"Бот проверит документ и отправит его админу с вердиктом. Когда отправил — нажми «✅ Документ отправлен».\n"
            f"Файл товара придёт только после того, как админ проверит поступление денег.",
            kb)
    elif data.startswith("promo|"):
        try: _, code, period = data.split("|", 2)
        except ValueError: return
        _p = store.get_product(code)
        if not _p or period not in _p["prices"]:
            await q.answer("Товар не найден", show_alert=True); return
        ctx.user_data["promo_wait"] = {"code": code, "period": period}
        await q.message.reply_text("🏷 Введи промокод следующим сообщением 👇\nОтмена — кнопка «🔍 Каталог» внизу.")
    elif data.startswith("reproof|"):
        try: _oid = int(data.split("|", 1)[1])
        except Exception: return
        _o = store.get_order(_oid)
        if not _o or _o.get("user_id") != u.id:
            await q.answer("Заказ не найден", show_alert=True); return
        ctx.user_data.pop("support_wait", None)
        ctx.user_data.pop("promo_wait", None)
        ctx.user_data["pending_proof"] = {"code": _o.get("product_code") or "", "period": _o.get("period"),
            "price": _o.get("price", 0), "files": [], "created": time.time(), "order_id": _oid}
        _kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Документ отправлен — на проверку", callback_data="proof_done")],
            [InlineKeyboardButton("❌ Отмена", callback_data="proof_cancel")],
        ])
        await q.message.reply_text(
            f"📎 <b>Заказ #{_oid}</b> — {_o.get('product')} ({_o.get('period')}), { _o.get('price')} ₽\n\n"
            f"Пришли <b>правильный чек-документ</b> кнопкой 📎 → «Файл» (PDF или JPG/PNG как файл), "
            f"затем нажми «✅ Документ отправлен». Админ проверит его ещё раз.",
            parse_mode=ParseMode.HTML, reply_markup=_kb)
    elif data == "proof_cancel":
        ctx.user_data.pop("pending_proof", None)
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("↩ В каталог", callback_data="back_main")]])
        try: await q.edit_message_text("❌ Отправка чека отменена. Заказ не создан.", reply_markup=kb)
        except Exception: await q.message.reply_text("❌ Отправка чека отменена. Заказ не создан.", reply_markup=kb)
    elif data == "proof_done":
        pend = ctx.user_data.get("pending_proof") or {}
        files = pend.get("files") or []
        if not files:
            await q.answer("⚠️ Сначала отправь именно ДОКУМЕНТ-чек файлом (📎 «Файл») сообщением выше", show_alert=True); return
        code, period, price = pend.get("code"), pend.get("period"), pend.get("price", 0)
        p = store.get_product(code or "")
        analysis = pend.get("analysis") or {}
        ctx.user_data.pop("pending_proof", None)
        if not p:
            await q.answer("Товар не найден", show_alert=True); return
        _existing_oid = pend.get("order_id")
        if _existing_oid:
            # повторный правильный чек по существующему заказу (запрос админа)
            store.update_order_proof(int(_existing_oid), files, analysis)
            oid = int(_existing_oid)
        else:
            oid = store.save_order(u, p["name"], period, price, code=code, proof_files=files,
                                   proof_analysis=analysis, promo=pend.get("promo"))
            if pend.get("promo"): store.use_promo(pend["promo"])
        if config.ADMIN_ID:
            try:
                _reasons = "; ".join(analysis.get("reasons") or [])[:350]
                _amt = analysis.get("amount")
                _amt_line = ""
                if _amt is not None:
                    _m = "✅ совпадает с ценой" if analysis.get("amount_match") else ("⚠️ НЕ совпадает с ценой!" if analysis.get("amount_match") is False else "")
                    _amt_line = f"\n💵 Сумма в чеке: {_amt:.0f} ₽ {_m}"
                _dup_line = f"\n🔴 ВНИМАНИЕ: этот чек уже был в заказе #{analysis['duplicate_of']}!" if analysis.get("duplicate_of") else ""
                _promo_line = (f"\n🏷 Промокод: <b>{pend.get('promo')}</b> (−{pend.get('promo_percent')}%) — цена {pend.get('base_price')} → {price} ₽"
                               if pend.get("promo") else "")
                _hdr = (f"🧾 <b>Новый документ по заказу #{oid} — на проверку!</b>" if _existing_oid
                        else f"🧾 <b>Новый заказ #{oid} — документ на проверку!</b>")
                await ctx.bot.send_message(config.ADMIN_ID,
                    f"{_hdr}\n@{u.username or u.id} (id {u.id})\n"
                    f"Товар: {p['name']} ({period}) — {price} ₽{_amt_line}{_dup_line}{_promo_line}\n"
                    f"🔍 Проверка бота: <b>{analysis.get('label','')}</b> ({analysis.get('score',0)}/100)\n"
                    f"{_reasons}\n\n"
                    f"Документ ниже 👇 Сверь сумму/карту и поступление денег в банке. Дальше в /admin по этому заказу: 💰 Оплачен → 📤 отправить файл покупателю",
                    parse_mode=ParseMode.HTML)
                for i, pf in enumerate(files[:5]):
                    _cap = f"🧾 ДОКУМЕНТ к заказу #{oid} ({p['name']}, {price} ₽) — {analysis.get('label','')}"
                    if pf.get("type") == "photo":
                        await ctx.bot.send_photo(config.ADMIN_ID, photo=pf["file_id"], caption=_cap)
                    else:
                        await ctx.bot.send_document(config.ADMIN_ID, document=pf["file_id"], caption=_cap)
            except Exception as e:
                log.warning("Не удалось уведомить админа/отправить документ: %s", e)
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("↩ В каталог", callback_data="back_main")]])
        _hdr_txt = (f"✅ <b>Новый чек по заказу #{oid} отправлен админу на проверку!</b>" if _existing_oid
                    else f"✅ <b>Документ по заказу #{oid} отправлен админу на проверку!</b>")
        _promo_txt = (f"🏷 Промокод {pend.get('promo')} применён (−{pend.get('promo_percent')}%): {pend.get('base_price')} → {price} ₽\n"
                      if pend.get("promo") else "")
        _txt = (f"{_hdr_txt}\n{p['name']} ({period}) — {price} ₽\n"
                f"{_promo_txt}"
                f"🔍 Предварительно: {analysis.get('label','')} ({analysis.get('score',0)}/100)\n\n"
                "Админ сверит документ и поступление денег. Файл товара придёт только после подтверждения оплаты. Статус — в профиле.")
        try: await q.edit_message_text(_txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception:
            try: await q.edit_message_caption(caption=_txt, parse_mode=ParseMode.HTML, reply_markup=kb)
            except Exception: await q.message.reply_text("✅ Чек отправлен на проверку! Файл придёт после подтверждения оплаты.", reply_markup=kb)

# ---------- уведомления из веб-админки ----------
_LOOP = {}

async def _send_status(order):
    if (order.get("status") or "") not in ("paid", "done", "cancelled"): return
    try:
        if order["status"] == "cancelled":
            text = "❌ Платёж по заказу <b>#%s</b> не подтверждён. Если ты оплатил — напиши в поддержку и пришли чек ещё раз." % order["id"]
            await _LOOP["bot"].send_message(order["user_id"], text, parse_mode=ParseMode.HTML); return
        if order["status"] == "done":
            # выдача: сначала прикреплённый файл товара, если есть
            if await admin_tg.send_order_file(_LOOP["bot"], order):
                return
            text = "✅ Товар по заказу <b>#%s</b> выдан! Приятной игры 🎮" % order["id"]
        else:
            text = "💰 Оплата по заказу <b>#%s</b> подтверждена! Ожидай товар." % order["id"]
        await _LOOP["bot"].send_message(order["user_id"], text, parse_mode=ParseMode.HTML)
    except Exception: pass

def _notify_status(order):
    loop = _LOOP.get("loop")
    if loop:
        asyncio.run_coroutine_threadsafe(_send_status(order), loop)

async def _reminder_loop(application):
    """Каждую минуту проверяем новые заказы: если заказ висит без проверки >= 5 минут —
    пингуем админа, и дальше каждые 5 минут, пока заказ не переведут из статуса «новый»."""
    last_sent = {}
    while True:
        await asyncio.sleep(60)
        try:
            if not config.ADMIN_ID: continue
            for o in store.orders_waiting(300):
                oid = o["id"]
                now = time.time()
                if now - last_sent.get(oid, 0) < 300: continue
                last_sent[oid] = now
                await application.bot.send_message(int(config.ADMIN_ID),
                    f"⏰ <b>Заказ #{oid} ждёт проверки уже {o.get('age_minutes', 5)} мин!</b>\n"
                    f"@{o.get('username') or o.get('user_id')} — {o.get('product')} ({o.get('period')}) {o.get('price')} ₽\n"
                    f"Зайди в /admin → 🧾 Заказы → проверь чек. Напоминаю каждые 5 минут, пока не обработаешь.",
                    parse_mode=ParseMode.HTML)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("order reminder: %s", e)

async def _post_init(application):
    _LOOP["loop"] = asyncio.get_running_loop()
    _LOOP["bot"] = application.bot
    admin_web.set_notifier(_notify_status)
    asyncio.create_task(_reminder_loop(application))

# ---------- запуск ----------
def main():
    threading.Thread(target=admin_web.run_web_server, daemon=True).start()
    if os.getenv("WEB_ONLY") == "1":
        log.info("WEB_ONLY: работает только веб-админка на порту %s", os.getenv("PORT", "8080"))
        threading.Event().wait(); return
    if not config.BOT_TOKEN:
        raise SystemExit("❌ Не задан BOT_TOKEN. См. README.md (.env / переменные окружения хостинга)")
    app = Application.builder().token(config.BOT_TOKEN).post_init(_post_init).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("profile", profile))
    app.add_handler(CommandHandler("adminpass", adminpass_cmd))
    # /admin в боте: пароль -> панель (товары/заказы/настройки). ДО общих хэндлеров!
    app.add_handler(admin_tg.conversation())
    app.add_handler(CommandHandler("adminlogout", admin_tg.logout_cmd))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL, proof_media_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, proof_text_handler))  # внутри: без чека -> reply_buttons
    log.info("Z CHAT bot + админка запущены. ADMIN_ID=%s", config.ADMIN_ID or "не задан")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
