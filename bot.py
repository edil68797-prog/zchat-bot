#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Z CHAT — Telegram магазин-бот + веб-админка с паролем (/admin).
Товары/цены/заказы/настройки хранятся в базе (store.py) и правятся в админке,
без перезапуска и без правки кода.
Запуск:  python bot.py     (BOT_TOKEN, ADMIN_ID, ADMIN_PASSWORD — переменные окружения)
"""
import asyncio, logging, os, threading
from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
    ReplyKeyboardMarkup, InputMediaPhoto, Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler,
    ContextTypes, MessageHandler, filters,
)
import config, store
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
async def show_photo(target, image_name, text, keyboard, caption_prefix=None):
    path = os.path.join(IMG, image_name)
    full_text = (caption_prefix + "\n\n" if caption_prefix else "") + text
    try:
        with open(path, "rb") as f: photo = f.read()
    except FileNotFoundError: photo = None
    if hasattr(target, "edit_message_media"):  # CallbackQuery
        q = target
        if photo:
            try:
                await q.edit_message_media(
                    media=InputMediaPhoto(media=photo, caption=full_text, parse_mode=ParseMode.HTML),
                    reply_markup=keyboard)
                return
            except Exception:
                pass
        try: await q.message.delete()
        except Exception: pass
        chat = q.message.chat
        if photo: await chat.send_photo(photo=photo, caption=full_text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        else: await chat.send_message(full_text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
    else:
        if photo: await target.reply_photo(photo=photo, caption=full_text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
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
           f"🔐 Сменить пароль веб-админки из Telegram: <code>/adminpass новый_пароль</code>")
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
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Нет доступа.")
        return
    new = " ".join(ctx.args or []).strip()
    try:
        store.set_password(new)
    except Exception as e:
        await update.effective_message.reply_text(f"⚠️ {e}\nПример: /adminpass moy_parol_2026")
        return
    await update.effective_message.reply_text(
        "🔐 Пароль веб-админки обновлён. Вход: https://адрес-твоего-бота/admin\n"
        "Удали это сообщение с паролем, чтобы оно не светилось в чате.")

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
        url = store.get_setting("support_url")
        if url:
            await update.effective_message.reply_text("💬 Тех-поддержка на связи:", reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("💬 Написать в поддержку ↗", url=url)]]))
        else: await update.effective_message.reply_text("💬 Тех-поддержка скоро появится.")
    else:
        await update.effective_message.reply_text("Выбери пункт в меню внизу 👇", reply_markup=main_reply_kb())

# ---------- инлайн-колбэки магазина и админки ----------
async def callbacks(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    u = update.effective_user
    data = q.data or ""
    store.save_user(u)

    # админка в Telegram — только владельцу
    if data.startswith("adm_"):
        if not is_admin(u.id):
            await q.answer("⛔ Нет доступа", show_alert=True); return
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
            [InlineKeyboardButton("✅ Я оплатил", callback_data=f"paid|{code}|{period}")],
            [InlineKeyboardButton("↩ Назад", callback_data=f"prod_{code}")],
        ])
        payment = store.get_setting("payment_text") or config.PAYMENT_TEXT
        await show_photo(q, "catalog.jpg",
                         f"🛒 <b>{p['name']}</b> — {period}: <b>{price} ₽</b>\n\n{payment}", kb)
    elif data.startswith("paid|"):
        try: _, code, period = data.split("|", 2)
        except ValueError: return
        p = store.get_product(code)
        if not p: return
        price = p["prices"].get(period, 0)
        oid = store.save_order(u, p["name"], period, price)
        if config.ADMIN_ID:
            try:
                await ctx.bot.send_message(config.ADMIN_ID,
                    f"🧾 <b>Новый заказ #{oid}</b>\n@{u.username or u.id} (id {u.id})\n"
                    f"Товар: {p['name']} ({period}) — {price} ₽\nПроверь оплату, выдай товар и поменяй статус в /admin",
                    parse_mode=ParseMode.HTML)
            except Exception as e:
                log.warning("Не удалось уведомить админа: %s", e)
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("↩ В каталог", callback_data="back_main")]])
        try:
            await q.edit_message_caption(
                caption=f"✅ Заказ <b>#{oid}</b> принят!\n{p['name']} ({period}) — {price} ₽\n\n"
                        "Админ проверит оплату и пришлёт товар. Статус обновится в профиле.",
                parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception:
            await q.message.reply_text("✅ Заказ принят! Админ скоро выдаст товар.", reply_markup=kb)

# ---------- уведомления из веб-админки ----------
_LOOP = {}

async def _send_status(order):
    if (order.get("status") or "") not in ("paid", "done"): return
    text = ("💰 Оплата по заказу <b>#%s</b> подтверждена! Ожидай товар." % order["id"]
            if order["status"] == "paid" else
            "✅ Товар по заказу <b>#%s</b> выдан! Приятной игры 🎮" % order["id"])
    try: await _LOOP["bot"].send_message(order["user_id"], text, parse_mode=ParseMode.HTML)
    except Exception: pass

def _notify_status(order):
    loop = _LOOP.get("loop")
    if loop:
        asyncio.run_coroutine_threadsafe(_send_status(order), loop)

async def _post_init(application):
    _LOOP["loop"] = asyncio.get_running_loop()
    _LOOP["bot"] = application.bot
    admin_web.set_notifier(_notify_status)

# ---------- запуск ----------
def main():
    threading.Thread(target=admin_web.run_web_server, daemon=True).start()
    if os.getenv("WEB_ONLY") == "1":
        log.info("WEB_ONLY: работает только веб-админка на порту %s", os.getenv("PORT", "8080"))
        threading.Event().wait(); return
    if not config.BOT_TOKEN:
        raise SystemExit("❌ Не задан BOT_TOKEN. См. README.md (.env / переменные окружения хостинга)")
    app = Application.builder().token(config.BOT_TOKEN).post_init(_post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("profile", profile))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("adminpass", adminpass_cmd))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, reply_buttons))
    log.info("Z CHAT bot + админка запущены. ADMIN_ID=%s", config.ADMIN_ID or "не задан")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
