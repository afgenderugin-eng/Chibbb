import os, sys, atexit
import telebot, random, time, threading
import requests as _requests
from collections import deque
from telebot import types
from telebot.handler_backends import BaseMiddleware, CancelUpdate
from tinydb import TinyDB, Query
from keep_alive import keep_alive

# ── PID lock: kill any previous instance before starting ──────────────────────
_PID_FILE = "/tmp/chibbot.pid"
def _cleanup_pid():
    try: os.remove(_PID_FILE)
    except OSError: pass
if os.path.exists(_PID_FILE):
    try:
        old_pid = int(open(_PID_FILE).read().strip())
        os.kill(old_pid, 15)   # SIGTERM
        time.sleep(1)
        try: os.kill(old_pid, 9)  # SIGKILL if still alive
        except OSError: pass
    except (OSError, ValueError):
        pass
with open(_PID_FILE, "w") as _f:
    _f.write(str(os.getpid()))
atexit.register(_cleanup_pid)
# ──────────────────────────────────────────────────────────────────────────────

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
OWNER_ID = 5905881961
IGNORE_ID = 7397229959
LS_CHAT_ID = -1002287272105

START_BALANCE = 5000
BONUS_AMOUNT = 5000
BONUS_TIME = 86400

bot = telebot.TeleBot(TOKEN, parse_mode="HTML", use_class_middlewares=True)
db = TinyDB("users.json")
User = Query()
db_clans = TinyDB("clans.json")
Clan = Query()
CLAN_PRICE = 10000

games_min = {}
games_joker = {}
games_jobmin = {}
duels = {}  # key: "chat_id:msg_id" -> {"creator": uid, "stake": int, "name": str}
shoots = {} # key: "chat_id:msg_id" -> shoot duel state
ore_events = {}  # gid -> {cells, claimed}
_event_game_id = 0
_next_event_ts = 0  # unix timestamp of next ore drop

# ===== Утилиты =====
def fmt(n): return "{:,}".format(n).replace(",", ".")

def get_user(uid, tg_user=None):
    u = db.get(User.id == uid)
    if not u:
        u = {"id": uid, "balance": START_BALANCE, "last_bonus": 0, "name": None}
        db.insert(u)
    if tg_user is not None:
        name = (tg_user.first_name or "").strip()
        if tg_user.last_name:
            name = (name + " " + tg_user.last_name).strip()
        if not name:
            name = tg_user.username or str(tg_user.id)
        if u.get("name") != name:
            db.update({"name": name}, User.id == uid)
            u["name"] = name
    return u

def bal(uid): return get_user(uid)["balance"]

def add(uid, a):
    u = get_user(uid)
    db.update({"balance": u["balance"] + a}, User.id == uid)

def nick(u):
    name = (u.first_name or "").strip()
    if u.last_name:
        name = (name + " " + u.last_name).strip()
    if not name:
        name = u.username or str(u.id)
    return f'<a href="tg://user?id={u.id}">{name}</a>'

# ===== BOT ON/OFF STATE =====
_bot_state = {"enabled": True, "off_until": ""}

def _load_bot_state():
    r = meta_tbl.get(Meta.key == "bot_state") if "meta_tbl" in dir() else None
    # meta_tbl not yet defined here — will be loaded after meta_tbl is created
    pass

def _save_bot_state():
    rec = {"key": "bot_state", "enabled": _bot_state["enabled"], "off_until": _bot_state["off_until"]}
    if meta_tbl.get(Meta.key == "bot_state"):
        meta_tbl.update(rec, Meta.key == "bot_state")
    else:
        meta_tbl.insert(rec)

def bot_is_on():
    return _bot_state["enabled"]

# ===== MIDDLEWARE: глушить всё когда бот выключен =====
class BotOffMiddleware(BaseMiddleware):
    update_types = ["message", "callback_query"]

    def pre_process(self, update, data):
        uid = getattr(update, "from_user", None)
        uid = uid.id if uid else None
        if not bot_is_on() and uid != OWNER_ID:
            return CancelUpdate()

    def post_process(self, update, data, exception=None):
        pass

bot.setup_middleware(BotOffMiddleware())

# ===== Игнор =====
@bot.message_handler(func=lambda m: m.from_user.id == IGNORE_ID)
def ignore(_): pass

# ===== Баланс =====
@bot.message_handler(commands=["б", "b", "balance", "bal"])
def balance(m):
    get_user(m.from_user.id, m.from_user)
    bot.send_message(m.chat.id, f"💰 Баланс: <b>{fmt(bal(m.from_user.id))}</b> ChibCoin")

# ===== Бонус =====
@bot.message_handler(commands=["bons", "bonus"])
def bonus(m):
    u = get_user(m.from_user.id, m.from_user)
    now = int(time.time())
    if now - u["last_bonus"] < BONUS_TIME:
        bot.send_message(m.chat.id, "⏳ Бонус ещё недоступен")
        return
    add(m.from_user.id, BONUS_AMOUNT)
    db.update({"last_bonus": now}, User.id == m.from_user.id)
    bot.send_message(m.chat.id, "🎁 +5000")

# ===== ДЕП (анимация) =====
@bot.message_handler(commands=["деп", "dep", "slots"])
def dep(m):
    try:
        stake = int(m.text.split()[1])
        uid = m.from_user.id
        user = m.from_user
        get_user(uid, user)
        if bal(uid) < stake: return

        symbols = ["🍒","🍋","🍊","7️⃣","💎","🥠"]
        msg = bot.send_message(m.chat.id, "🎰 Крутим...")

        def anim():
            for _ in range(6):
                a,b,c = random.choice(symbols), random.choice(symbols), random.choice(symbols)
                try:
                    bot.edit_message_text(f"🎰 [{a}] [{b}] [{c}]", m.chat.id, msg.message_id)
                except Exception:
                    pass
                time.sleep(0.3)

            a,b,c = random.choice(symbols), random.choice(symbols), random.choice(symbols)
            if a == b == c:
                mult = 5.0
            elif a == b or b == c or a == c:
                mult = 2.0
            else:
                mult = 0.0

            if mult > 0:
                profit = int(stake * mult) - stake
                add(uid, profit)
                profit_line = f"🎉 Чистый выигрыш: <b>+{fmt(profit)}</b> chibcoin"
            else:
                add(uid, -stake)
                profit_line = f"😢 Чистый проигрыш: <b>-{fmt(stake)}</b> chibcoin"

            text = (
                f"🎰 <b>ДЕП</b>\n\n"
                f"👤 Играл: {nick(user)}\n"
                f"🎯 Результат: {a} {b} {c}\n"
                f"{profit_line}\n"
                f"📈 Множитель: <b>x{mult:g}</b>\n"
                f"💳 Баланс {nick(user)}: <b>{fmt(bal(uid))}</b>"
            )
            try:
                bot.edit_message_text(text, m.chat.id, msg.message_id, disable_web_page_preview=True)
            except Exception:
                pass

        threading.Thread(target=anim).start()

    except Exception:
        bot.send_message(m.chat.id, "Использование: /slots <code>&lt;ставка&gt;</code>")

# ===== МИНЫ =====
def mines_kb(g, reveal=False):
    kb = types.InlineKeyboardMarkup()
    for r in range(5):
        row=[]
        for c in range(5):
            i=r*5+c
            if reveal:
                if i in g["mines"]: t="💣"
                elif i in g["open"]: t="💎"
                else: t="▫️"
                cb_data = "noop"
            else:
                if i in g["open"]:
                    t="💎"
                    cb_data = "noop"
                else:
                    t="🟩"
                    cb_data = f"m{i}"
            row.append(types.InlineKeyboardButton(t, callback_data=cb_data))
        kb.row(*row)
    if not reveal:
        if len(g["open"]) == 0:
            kb.add(types.InlineKeyboardButton("❌ Отменить", callback_data="mcancel"))
        else:
            kb.add(types.InlineKeyboardButton("💰 Забрать", callback_data="mcash"))
    return kb

def mines_text(g, user, status="playing"):
    stake = g["stake"]
    mult = g["x"]
    potential = int(stake * mult)
    header = "💣 <b>МИНЫ</b>"
    if status == "playing":
        return (
            f"{header}\n\n"
            f"👤 Играет: {nick(user)}\n"
            f"💰 Ставка: <b>{fmt(stake)}</b> chibcoin\n"
            f"💣 Мин на поле: <b>6</b>\n"
            f"💎 Открыто: <b>{len(g['open'])}</b>\n"
            f"📈 Множитель: <b>x{mult:.2f}</b>\n"
            f"🏦 Возможный забор: <b>{fmt(potential)}</b> chibcoin"
        )
    if status == "lose":
        return (
            f"{header}\n\n"
            f"👤 Играл: {nick(user)}\n"
            f"💥 <b>ПРОИГРЫШ</b> — попал на мину\n"
            f"😢 Чистый проигрыш: <b>-{fmt(stake)}</b> chibcoin\n"
            f"💎 Открыто до взрыва: <b>{len(g['open'])}</b>\n"
            f"📈 Множитель был: <b>x{mult:.2f}</b>\n"
            f"💳 Баланс {nick(user)}: <b>{fmt(bal(user.id))}</b>"
        )
    if status == "cash":
        win = potential
        profit = win - stake
        return (
            f"{header}\n\n"
            f"👤 Играл: {nick(user)}\n"
            f"🎉 Забрал: <b>{fmt(win)}</b> chibcoin\n"
            f"💚 Чистый выигрыш: <b>+{fmt(profit)}</b> chibcoin\n"
            f"💎 Открыто: <b>{len(g['open'])}</b>\n"
            f"📈 Множитель: <b>x{mult:.2f}</b>\n"
            f"💳 Баланс {nick(user)}: <b>{fmt(bal(user.id))}</b>"
        )
    return header

@bot.message_handler(commands=["мин", "min", "mines"])
def min_game(m):
    try:
        s=int(m.text.split()[1])
        uid=m.from_user.id
        get_user(uid, m.from_user)
        if bal(uid)<s: return
        games_min[uid] = {
            "stake": s,
            "x": 1.0,
            "open": [],
            "mines": random.sample(range(25),6),
            "user": m.from_user
        }
        bot.send_message(
            m.chat.id,
            mines_text(games_min[uid], m.from_user, "playing"),
            reply_markup=mines_kb(games_min[uid]),
            disable_web_page_preview=True
        )
    except Exception:
        bot.send_message(m.chat.id, "Использование: /mines <code>&lt;ставка&gt;</code>")

# ===== ДЖ =====
JOKER_CARDS = 5  # 1 mine out of 5 -> 80% safe (раньше было 33% проигрыша)
JOKER_STEP = 0.4

def joker_kb():
    kb = types.InlineKeyboardMarkup()
    kb.row(*[types.InlineKeyboardButton("🃏", callback_data=f"j{i}") for i in range(JOKER_CARDS)])
    kb.add(types.InlineKeyboardButton("💰 Забрать", callback_data="jcash"))
    return kb

def joker_text(g, user, status="playing"):
    stake = g["stake"]
    mult = g["x"]
    potential = int(stake * mult)
    head = "🃏 <b>ДЖ</b>"
    if status == "playing":
        return (
            f"{head}\n\n"
            f"👤 Играет: {nick(user)}\n"
            f"💰 Ставка: <b>{fmt(stake)}</b> chibcoin\n"
            f"🎴 Карт: <b>{JOKER_CARDS}</b> (1 джокер)\n"
            f"📈 Множитель: <b>x{mult:.2f}</b>\n"
            f"🏦 Возможный забор: <b>{fmt(potential)}</b> chibcoin"
        )
    return head

@bot.message_handler(commands=["дж", "dj", "joker"])
def joker(m):
    try:
        s = int(m.text.split()[1])
        uid = m.from_user.id
        get_user(uid, m.from_user)
        if bal(uid) < s:
            bot.send_message(m.chat.id, "Недостаточно ChibCoin для такой ставки.")
            return
        games_joker[uid] = {"stake": s, "x": 1.0, "mine": random.randint(0, JOKER_CARDS - 1)}
        bot.send_message(
            m.chat.id, joker_text(games_joker[uid], m.from_user, "playing"),
            reply_markup=joker_kb(), disable_web_page_preview=True
        )
    except Exception:
        bot.send_message(m.chat.id, "Использование: /joker <code>&lt;ставка&gt;</code>")

# ===== BOT ON/OFF COMMANDS =====
@bot.message_handler(commands=["boton", "включить"])
def boton(m):
    if m.from_user.id != OWNER_ID:
        return
    _bot_state["enabled"] = True
    _bot_state["off_until"] = ""
    _save_bot_state()
    bot.reply_to(m, "✅ <b>Бот включён</b>")

@bot.message_handler(commands=["botoff", "выключить"])
def botoff(m):
    if m.from_user.id != OWNER_ID:
        return
    parts = m.text.split(maxsplit=1)
    until = parts[1].strip() if len(parts) > 1 else ""
    _bot_state["enabled"] = False
    _bot_state["off_until"] = until
    _save_bot_state()
    msg = "🔴 <b>Бот выключен</b>"
    if until:
        msg += f"\n🕐 Вернётся: <b>{until}</b>"
    bot.reply_to(m, msg)

# ===== АДМИН: выдать/забрать =====
def _admin_grant(m, sign):
    if m.from_user.id != OWNER_ID:
        return
    parts = m.text.split()
    target = None
    amount = None
    try:
        if m.reply_to_message:
            target = m.reply_to_message.from_user.id
            amount = int(parts[1])
        else:
            target = int(parts[1])
            amount = int(parts[2])
    except (IndexError, ValueError):
        bot.send_message(
            m.chat.id,
            "Использование:\n"
            "• Ответом на сообщение: /выдать сумма  (или /забрать сумма)\n"
            "• По ID: /выдать user_id сумма  (или /забрать user_id сумма)"
        )
        return

    if amount <= 0:
        bot.send_message(m.chat.id, "Сумма должна быть положительной.")
        return

    add(target, sign * amount)
    action = "выдано" if sign > 0 else "снято"
    bot.send_message(
        m.chat.id,
        f"✅ {action.capitalize()} <b>{fmt(amount)}</b> ChibCoin для <code>{target}</code>\n"
        f"💳 Новый баланс: <b>{fmt(bal(target))}</b>"
    )

# ===== Перевод между игроками =====
@bot.message_handler(commands=["p", "pay", "перевод"])
def transfer(m):
    sender = m.from_user
    get_user(sender.id, sender)
    parts = m.text.split()
    try:
        if m.reply_to_message:
            target_user = m.reply_to_message.from_user
            target_id = target_user.id
            amount = int(parts[1])
        else:
            target_id = int(parts[1])
            amount = int(parts[2])
            target_user = None
    except (IndexError, ValueError):
        bot.send_message(
            m.chat.id,
            "Использование:\n"
            "• Ответом: /p <сумма>\n"
            "• По ID: /p <user_id> <сумма>"
        )
        return

    if amount <= 0:
        bot.send_message(m.chat.id, "Сумма должна быть положительной.")
        return
    if target_id == sender.id:
        bot.send_message(m.chat.id, "Нельзя перевести самому себе.")
        return
    if bal(sender.id) < amount:
        bot.send_message(m.chat.id, "Недостаточно ChibCoin для перевода.")
        return

    add(sender.id, -amount)
    add(target_id, amount)
    target_record = get_user(target_id, target_user)
    target_label = target_record.get("name") or str(target_id)
    target_link = f'<a href="tg://user?id={target_id}">{target_label}</a>'

    _transfer_log.append({
        "ts": int(time.time()),
        "from_id": sender.id,
        "from_name": nick(sender),
        "to_id": target_id,
        "to_name": target_label,
        "amount": amount,
    })

    bot.send_message(
        m.chat.id,
        f"💸 <b>Перевод</b>\n\n"
        f"👤 От: {nick(sender)}\n"
        f"👤 Кому: {target_link} (<code>{target_id}</code>)\n"
        f"💰 Сумма: <b>{fmt(amount)}</b> chibcoin\n"
        f"💳 Твой баланс: <b>{fmt(bal(sender.id))}</b>",
        disable_web_page_preview=True
    )

# ===== ИСТОРИЯ ПЕРЕВОДОВ =====
_transfer_log: deque = deque(maxlen=100)

@bot.message_handler(commands=["hist", "история"])
def hist_cmd(m):
    if m.from_user.id != OWNER_ID:
        return
    if not _transfer_log:
        bot.reply_to(m, "📋 История переводов пуста.")
        return
    parts = m.text.split()
    limit = 20
    if len(parts) > 1 and parts[1].isdigit():
        limit = min(int(parts[1]), 50)
    entries = list(_transfer_log)[-limit:][::-1]
    lines = ["📋 <b>История переводов</b>\n"]
    for e in entries:
        t = time.strftime("%d.%m %H:%M", time.localtime(e["ts"]))
        lines.append(
            f"<code>{t}</code> {e['from_name']} → {e['to_name']} "
            f"<b>{fmt(e['amount'])}</b>"
        )
    bot.reply_to(m, "\n".join(lines), disable_web_page_preview=True)

# ===== Топ =====
@bot.message_handler(commands=["top", "топ"])
def top(m):
    get_user(m.from_user.id, m.from_user)
    users = sorted(db.all(), key=lambda u: u.get("balance", 0), reverse=True)[:10]
    if not users:
        bot.send_message(m.chat.id, "Пока никого нет в топе.")
        return
    medals = ["🥇", "🥈", "🥉"] + ["🔹"] * 7
    lines = ["🏆 <b>ТОП-10 по балансу</b>\n"]
    for i, u in enumerate(users):
        name = u.get("name") or str(u["id"])
        lines.append(f"{medals[i]} <b>{i+1}.</b> {name} — <b>{fmt(u.get('balance', 0))}</b> chibcoin")
    bot.send_message(m.chat.id, "\n".join(lines), disable_web_page_preview=True)

@bot.message_handler(commands=["выдать", "give"])
def admin_give(m):
    _admin_grant(m, 1)

@bot.message_handler(commands=["забрать", "take"])
def admin_take(m):
    _admin_grant(m, -1)

# ===== ПРОМОКОДЫ =====
@bot.message_handler(commands=["promocreate", "промосоздать"])
def promo_create(m):
    if m.from_user.id != OWNER_ID:
        return
    parts = m.text.split()
    if len(parts) < 4 or not parts[2].lstrip("-").isdigit() or not parts[3].isdigit():
        bot.reply_to(m,
            "Использование: /promocreate <code>&lt;код&gt; &lt;награда&gt; &lt;кол-во активаций&gt;</code>\n"
            "Пример: <code>/promocreate SALE2025 1000 50</code>")
        return
    code    = parts[1].upper()
    reward  = int(parts[2])
    max_uses = int(parts[3])
    if reward <= 0 or max_uses <= 0:
        bot.reply_to(m, "Награда и кол-во активаций должны быть больше 0.")
        return
    if promo_tbl.get(Promo.code == code):
        bot.reply_to(m, f"Промокод <b>{code}</b> уже существует.")
        return
    promo_tbl.insert({"code": code, "reward": reward,
                      "max_uses": max_uses, "uses": 0, "used_by": []})
    bot.reply_to(m,
        f"✅ <b>Промокод создан</b>\n\n"
        f"🎟 Код: <code>{code}</code>\n"
        f"💰 Награда: <b>{fmt(reward)}</b> ChibCoin\n"
        f"🔢 Активаций: <b>{max_uses}</b>")

@bot.message_handler(commands=["promo", "промо"])
def promo_use(m):
    uid = m.from_user.id
    get_user(uid, m.from_user)
    parts = m.text.split()
    if len(parts) < 2:
        bot.reply_to(m, "Использование: /promo <code>&lt;код&gt;</code>")
        return
    code = parts[1].upper()
    rec  = promo_tbl.get(Promo.code == code)
    if not rec:
        bot.reply_to(m, "❌ Промокод не найден.")
        return
    if uid in rec["used_by"]:
        bot.reply_to(m, "❌ Ты уже использовал этот промокод.")
        return
    if rec["uses"] >= rec["max_uses"]:
        bot.reply_to(m, "❌ Промокод исчерпан.")
        return
    new_used = rec["used_by"] + [uid]
    promo_tbl.update({"uses": rec["uses"] + 1, "used_by": new_used}, Promo.code == code)
    add(uid, rec["reward"])
    bot.reply_to(m,
        f"✅ <b>Промокод активирован!</b>\n\n"
        f"🎟 <code>{code}</code>\n"
        f"💰 +<b>{fmt(rec['reward'])}</b> ChibCoin\n"
        f"💳 Баланс: <b>{fmt(bal(uid))}</b>\n"
        f"🔢 Осталось активаций: <b>{rec['max_uses'] - rec['uses'] - 1}</b>")


@bot.message_handler(commands=["promodelete", "промоудалить"])
def promo_delete(m):
    if m.from_user.id != OWNER_ID:
        return
    parts = m.text.split()
    if len(parts) < 2:
        bot.reply_to(m, "Использование: /promodelete <code>&lt;код&gt;</code>")
        return
    code = parts[1].upper()
    if not promo_tbl.get(Promo.code == code):
        bot.reply_to(m, f"Промокод <b>{code}</b> не найден.")
        return
    promo_tbl.remove(Promo.code == code)
    bot.reply_to(m, f"🗑 Промокод <code>{code}</code> удалён.")

# ===== ONL (1v1 duel) =====
@bot.message_handler(commands=["onl"])
def onl(m):
    get_user(m.from_user.id, m.from_user)
    parts = m.text.split()
    if len(parts) < 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
        bot.reply_to(m, "Использование: /onl <code>&lt;ставка&gt;</code>")
        return
    stake = int(parts[1])
    uid = m.from_user.id
    if bal(uid) < stake:
        bot.reply_to(m, "💸 Не хватает монет")
        return
    add(uid, -stake)
    kb = types.InlineKeyboardMarkup()
    kb.add(
        types.InlineKeyboardButton("⚔️ Принять", callback_data="onl_join"),
        types.InlineKeyboardButton("❌ Отмена", callback_data="onl_cancel"),
    )
    text = (
        f"⚔️ <b>ДУЭЛЬ 1 на 1</b>\n\n"
        f"👤 Бросил вызов: {nick(m.from_user)}\n"
        f"💰 Ставка: <b>{fmt(stake)}</b> ChibCoin\n"
        f"🏆 Банк: <b>{fmt(stake * 2)}</b> ChibCoin\n\n"
        f"Шанс победы 50/50. Кто примет?"
    )
    sent = bot.send_message(m.chat.id, text)
    duels[f"{sent.chat.id}:{sent.message_id}"] = {
        "creator": uid, "stake": stake, "name": nick(m.from_user),
    }
    bot.edit_message_reply_markup(sent.chat.id, sent.message_id, reply_markup=kb)

# ===== DUEL (стрелковая дуэль) =====
SHOT_BASE = 15      # базовый шанс попадания
AIM_BONUS = 25      # +25% за прицел

def shoot_kb(phase):
    kb = types.InlineKeyboardMarkup()
    if phase == "pending":
        kb.add(
            types.InlineKeyboardButton("✔️ Принять", callback_data="dl_accept"),
            types.InlineKeyboardButton("❌ Отказаться", callback_data="dl_decline"),
        )
    else:
        kb.row(
            types.InlineKeyboardButton("💥 Выстрел", callback_data="dl_shot"),
            types.InlineKeyboardButton("🎯 Прицелиться", callback_data="dl_aim"),
        )
        kb.row(
            types.InlineKeyboardButton("🌀 Сбить прицел", callback_data="dl_disrupt"),
            types.InlineKeyboardButton("❌ Отказаться", callback_data="dl_forfeit"),
        )
    return kb

def shoot_text(s):
    if s["phase"] == "pending":
        return (
            f"🔫 <b>СТРЕЛКОВАЯ ДУЭЛЬ</b>\n\n"
            f"👤 Бросил вызов: {s['name_a']}\n"
            f"💰 Ставка: <b>{fmt(s['stake'])}</b> ChibCoin\n"
            f"🏆 Банк: <b>{fmt(s['stake'] * 2)}</b>\n\n"
            f"Кто примет?"
        )
    turn_name = s["name_a"] if s["turn"] == s["a"] else s["name_b"]
    chance_a = SHOT_BASE + s["aim_a"]
    chance_b = SHOT_BASE + s["aim_b"]
    return (
        f"🔫 <b>СТРЕЛКОВАЯ ДУЭЛЬ</b>\n\n"
        f"⚔️ {s['name_a']} vs {s['name_b']}\n"
        f"💰 Ставка: <b>{fmt(s['stake'])}</b> | Банк: <b>{fmt(s['stake']*2)}</b>\n\n"
        f"🎯 {s['name_a']}: прицел <b>+{s['aim_a']}%</b> (шанс {chance_a}%)\n"
        f"🎯 {s['name_b']}: прицел <b>+{s['aim_b']}%</b> (шанс {chance_b}%)\n\n"
        f"➡️ Ход: {turn_name}"
    )

@bot.message_handler(commands=["duel", "дуэль"])
def duel(m):
    get_user(m.from_user.id, m.from_user)
    parts = m.text.split()
    if len(parts) < 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
        bot.reply_to(m, "Использование: /duel <code>&lt;ставка&gt;</code>")
        return
    stake = int(parts[1])
    uid = m.from_user.id
    if bal(uid) < stake:
        bot.reply_to(m, "💸 Не хватает монет")
        return
    add(uid, -stake)
    state = {
        "phase": "pending",
        "a": uid, "name_a": nick(m.from_user),
        "b": None, "name_b": None,
        "stake": stake,
        "aim_a": 0, "aim_b": 0,
        "turn": uid,
    }
    sent = bot.send_message(m.chat.id, shoot_text(state), reply_markup=shoot_kb("pending"))
    shoots[f"{sent.chat.id}:{sent.message_id}"] = state

# ===== CUB (кубик) =====
@bot.message_handler(commands=["cub", "куб", "dice"])
def cub(m):
    get_user(m.from_user.id, m.from_user)
    parts = m.text.split()
    if len(parts) < 3 or not parts[1].isdigit() or not parts[2].isdigit():
        bot.reply_to(m, "Использование: /cub <code>&lt;число 1-6&gt; &lt;ставка&gt;</code>")
        return
    pick = int(parts[1])
    stake = int(parts[2])
    if pick < 1 or pick > 6:
        bot.reply_to(m, "Число должно быть от 1 до 6")
        return
    if stake <= 0:
        bot.reply_to(m, "Ставка должна быть больше 0")
        return
    uid = m.from_user.id
    if bal(uid) < stake:
        bot.reply_to(m, "💸 Не хватает монет")
        return

    add(uid, -stake)
    sent = bot.send_dice(m.chat.id, emoji="🎲")
    rolled = sent.dice.value

    def finish():
        time.sleep(4)
        if rolled == pick:
            win = int(stake * 2.5)
            add(uid, win)
            bot.send_message(
                m.chat.id,
                f"🎲 <b>КУБ</b>\n\n"
                f"👤 Играл: {nick(m.from_user)}\n"
                f"🎯 Ставил на: <b>{pick}</b>\n"
                f"🎲 Выпало: <b>{rolled}</b>\n"
                f"🏆 Выигрыш: <b>+{fmt(win - stake)}</b> ChibCoin (x2.5)\n"
                f"💳 Баланс: <b>{fmt(bal(uid))}</b>",
                disable_web_page_preview=True,
            )
        else:
            bot.send_message(
                m.chat.id,
                f"🎲 <b>КУБ</b>\n\n"
                f"👤 Играл: {nick(m.from_user)}\n"
                f"🎯 Ставил на: <b>{pick}</b>\n"
                f"🎲 Выпало: <b>{rolled}</b>\n"
                f"💀 Проигрыш: <b>-{fmt(stake)}</b> ChibCoin\n"
                f"💳 Баланс: <b>{fmt(bal(uid))}</b>",
                disable_web_page_preview=True,
            )

    threading.Thread(target=finish).start()

# ===== RUL (рулетка 0-100) =====
@bot.message_handler(commands=["rul", "рул"])
def rul(m):
    get_user(m.from_user.id, m.from_user)
    parts = m.text.split()
    if len(parts) < 3 or not parts[1].isdigit() or not parts[2].isdigit():
        bot.reply_to(m, "Использование: /rul <code>&lt;число 0-100&gt; &lt;ставка&gt;</code>")
        return
    pick = int(parts[1])
    stake = int(parts[2])
    if pick < 0 or pick > 100:
        bot.reply_to(m, "Число должно быть от 0 до 100")
        return
    if stake <= 0:
        bot.reply_to(m, "Ставка должна быть больше 0")
        return
    uid = m.from_user.id
    if bal(uid) < stake:
        bot.reply_to(m, "💸 Не хватает монет")
        return

    add(uid, -stake)
    rolled = random.randint(0, 100)

    if rolled == pick:
        win = stake * 79
        add(uid, win)
        bot.reply_to(
            m,
            f"🎯 <b>РУЛЕТКА</b>\n\n"
            f"👤 Играл: {nick(m.from_user)}\n"
            f"🎯 Ставил на: <b>{pick}</b>\n"
            f"🎰 Выпало: <b>{rolled}</b>\n"
            f"🏆 Выигрыш: <b>+{fmt(win - stake)}</b> ChibCoin (x79)\n"
            f"💳 Баланс: <b>{fmt(bal(uid))}</b>",
            disable_web_page_preview=True,
        )
    else:
        bot.reply_to(
            m,
            f"🎯 <b>РУЛЕТКА</b>\n\n"
            f"👤 Играл: {nick(m.from_user)}\n"
            f"🎯 Ставил на: <b>{pick}</b>\n"
            f"🎰 Выпало: <b>{rolled}</b>\n"
            f"💀 Проигрыш: <b>-{fmt(stake)}</b> ChibCoin\n"
            f"💳 Баланс: <b>{fmt(bal(uid))}</b>",
            disable_web_page_preview=True,
        )

# ===== GPT (Pollinations AI) =====
_POLLINATIONS_URL = "https://text.pollinations.ai/"

@bot.message_handler(commands=["gpt", "гпт"])
def gpt_cmd(m):
    parts = m.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        bot.reply_to(m, "Использование: /gpt <code>&lt;вопрос&gt;</code>")
        return
    question = parts[1].strip()
    wait_msg = bot.reply_to(m, "🤖 Думаю...")
    def _ask():
        try:
            resp = _requests.post(
                _POLLINATIONS_URL,
                json={
                    "messages": [{"role": "user", "content": question}],
                    "model": "openai",
                    "private": True,
                },
                timeout=30,
            )
            resp.raise_for_status()
            answer = resp.text.strip() or "Пустой ответ от AI"
        except Exception as e:
            answer = f"⚠️ Ошибка: {e}"
        try:
            bot.delete_message(m.chat.id, wait_msg.message_id)
        except Exception:
            pass
        # Telegram message limit is 4096 chars
        if len(answer) > 4000:
            answer = answer[:4000] + "…"
        bot.reply_to(m, f"🤖 <b>AI:</b>\n\n{answer}")
    threading.Thread(target=_ask).start()

# ===== CLR (цветная рулетка 1-36) =====
_CLR_RED   = {1,3,5,7,9,12,14,16,18,19,21,23,25,27,30,32,34,36}
_CLR_BLACK = {2,4,6,8,10,11,13,15,17,20,22,24,26,28,29,31,33,35}
_clr_bets: dict = {}  # uid -> [{"kind": "color"|"number", "val": str|int, "stake": int}]

def _clr_bet_line(b):
    if b["kind"] == "color":
        e = "🔴" if b["val"] == "к" else "⚫"
        n = "Красное" if b["val"] == "к" else "Чёрное"
        return f"{e} {n} — {fmt(b['stake'])}"
    else:
        return f"🔢 {b['val']} — {fmt(b['stake'])}"

@bot.message_handler(commands=["clr", "клр"])
def clr(m):
    get_user(m.from_user.id, m.from_user)
    parts = m.text.split()
    uid = m.from_user.id
    if len(parts) < 3:
        cur = _clr_bets.get(uid, [])
        cur_txt = ""
        if cur:
            lines = "\n".join(f"  {i+1}. {_clr_bet_line(b)}" for i, b in enumerate(cur))
            total_locked = fmt(sum(b["stake"] for b in cur))
            cur_txt = f"\n\n📋 <b>Текущие ставки ({total_locked} заблокировано):</b>\n{lines}\n▶️ /clrgo — крутить | ❌ /clrcancel — отменить"
        bot.reply_to(
            m,
            "🎡 <b>РУЛЕТКА 1-36</b>\n\n"
            "Добавить ставку:\n"
            "<code>/clr к &lt;ставка&gt;</code> — красное (×2)\n"
            "<code>/clr ч &lt;ставка&gt;</code> — чёрное (×2)\n"
            "<code>/clr 7 &lt;ставка&gt;</code> — одно число (×36)\n"
            "<code>/clr 1-7 &lt;ставка&gt;</code> — диапазон чисел (×36 каждое, ставка за каждое)"
            + cur_txt
        )
        return

    bet_raw = parts[1].lower()
    if not parts[2].isdigit() or int(parts[2]) <= 0:
        bot.reply_to(m, "Укажи корректную ставку")
        return
    stake = int(parts[2])

    new_bets = []
    if bet_raw in ("к", "r", "red"):
        new_bets = [{"kind": "color", "val": "к", "stake": stake}]
    elif bet_raw in ("ч", "b", "black"):
        new_bets = [{"kind": "color", "val": "ч", "stake": stake}]
    elif bet_raw.isdigit() and 1 <= int(bet_raw) <= 36:
        new_bets = [{"kind": "number", "val": int(bet_raw), "stake": stake}]
    elif "-" in bet_raw:
        rng = bet_raw.split("-")
        if len(rng) == 2 and rng[0].isdigit() and rng[1].isdigit():
            lo, hi = int(rng[0]), int(rng[1])
            if 1 <= lo < hi <= 36:
                new_bets = [{"kind": "number", "val": n, "stake": stake} for n in range(lo, hi + 1)]
            else:
                bot.reply_to(m, "Диапазон должен быть в пределах 1–36 и lo &lt; hi")
                return
        else:
            bot.reply_to(m, "Ставка: <code>к</code>, <code>ч</code>, число или диапазон <code>X-Y</code>")
            return
    else:
        bot.reply_to(m, "Ставка: <code>к</code>, <code>ч</code>, число или диапазон <code>X-Y</code>")
        return

    total_cost = sum(b["stake"] for b in new_bets)
    if bal(uid) < total_cost:
        bot.reply_to(m, f"💸 Не хватает монет (нужно <b>{fmt(total_cost)}</b>)")
        return

    add(uid, -total_cost)
    _clr_bets.setdefault(uid, []).extend(new_bets)

    all_bets = _clr_bets[uid]
    preview = "\n".join(f"  {i+1}. {_clr_bet_line(b)}" for i, b in enumerate(all_bets))
    total_locked = fmt(sum(b["stake"] for b in all_bets))
    label = f"{len(new_bets)} чисел" if len(new_bets) > 1 else "ставка"
    bot.reply_to(
        m,
        f"✅ {label.capitalize()} добавлена! Снято: <b>{fmt(total_cost)}</b>\n\n"
        f"📋 <b>Все ставки ({total_locked} заблокировано):</b>\n{preview}\n\n"
        f"▶️ /clrgo — крутить  |  ❌ /clrcancel — отменить"
    )


@bot.message_handler(commands=["clrgo", "клрго"])
def clr_go(m):
    uid = m.from_user.id
    get_user(uid, m.from_user)
    bets = _clr_bets.get(uid)
    if not bets:
        bot.reply_to(m, "Сначала сделай ставку: /clr")
        return

    result = random.randint(1, 36)
    res_color = "к" if result in _CLR_RED else "ч"
    res_emoji  = "🔴" if res_color == "к" else "⚫"

    total_profit = 0
    lines = []
    for b in bets:
        if b["kind"] == "color":
            c_e = "🔴" if b["val"] == "к" else "⚫"
            c_n = "Красное" if b["val"] == "к" else "Чёрное"
            if b["val"] == res_color:
                add(uid, b["stake"] * 2)
                total_profit += b["stake"]
                lines.append(f"✅ {c_e} {c_n} {b['stake']} → <b>+{fmt(b['stake'])}</b>")
            else:
                total_profit -= b["stake"]
                lines.append(f"❌ {c_e} {c_n} {b['stake']}")
        else:
            if b["val"] == result:
                profit = b["stake"] * 35
                add(uid, b["stake"] * 36)
                total_profit += profit
                lines.append(f"✅ 🔢 {b['val']} {b['stake']} → <b>+{fmt(profit)}</b> (×36)")
            else:
                total_profit -= b["stake"]
                lines.append(f"❌ 🔢 {b['val']} {b['stake']}")

    del _clr_bets[uid]
    net_str = f"+{fmt(total_profit)}" if total_profit >= 0 else fmt(total_profit)
    bot.reply_to(
        m,
        f"🎡 <b>РУЛЕТКА</b>\n\n"
        f"👤 {nick(m.from_user)}\n"
        f"🎰 Выпало: {res_emoji} <b>{result}</b>\n\n"
        + "\n".join(lines) +
        f"\n\n{'💚' if total_profit >= 0 else '🔴'} Итог: <b>{net_str}</b> ChibCoin\n"
        f"💳 Баланс: <b>{fmt(bal(uid))}</b>",
        disable_web_page_preview=True,
    )


@bot.message_handler(commands=["clrcancel", "клрканцел"])
def clr_cancel(m):
    uid = m.from_user.id
    bets = _clr_bets.pop(uid, None)
    if not bets:
        bot.reply_to(m, "Нет активных ставок")
        return
    refund = sum(b["stake"] for b in bets)
    add(uid, refund)
    bot.reply_to(m, f"↩️ Все ставки отменены. Возвращено: <b>{fmt(refund)}</b> ChibCoin")

# ===== КЛАНЫ =====
def user_clan(uid):
    u = db.get(User.id == uid)
    return (u or {}).get("clan")

def set_user_clan(uid, name):
    db.update({"clan": name}, User.id == uid)

@bot.message_handler(commands=["clan", "клан"])
def clans_list(m):
    get_user(m.from_user.id, m.from_user)
    all_clans = db_clans.all()
    if not all_clans:
        bot.send_message(
            m.chat.id,
            "📜 Кланов пока нет.\n\n"
            "Создай первый: <code>+clan НазваниеКлана</code>\n"
            f"Стоимость: <b>{fmt(CLAN_PRICE)}</b> ChibCoin"
        )
        return
    text = "📜 <b>КЛАНЫ</b>\n\n"
    for c in sorted(all_clans, key=lambda x: -x["treasury"]):
        leader_user = db.get(User.id == c["leader"])
        leader_name = (leader_user or {}).get("name") or str(c["leader"])
        text += (
            f"🛡 <b>{c['name']}</b>\n"
            f"   👑 Лидер: {leader_name}\n"
            f"   👥 Участников: <b>{len(c['members'])}</b>\n"
            f"   💰 Казна: <b>{fmt(c['treasury'])}</b> ChibCoin\n\n"
        )
    text += (
        "Команды:\n"
        "<code>+clan &lt;имя&gt;</code> — создать клан\n"
        "<code>/clanjoin &lt;имя&gt;</code> — вступить\n"
        "<code>/clanleave</code> — покинуть\n"
        "<code>/clandep &lt;сумма&gt;</code> — внести в казну\n"
        "<code>/clanw &lt;сумма&gt;</code> — снять (лидер)"
    )
    bot.send_message(m.chat.id, text)

@bot.message_handler(func=lambda m: bool(m.text) and m.text.split()[0].lower() == "+clan")
def clan_create(m):
    parts = m.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        bot.reply_to(m, "Использование: <code>+clan &lt;название&gt;</code>")
        return
    name = parts[1].strip()
    if len(name) > 32:
        bot.reply_to(m, "Название слишком длинное (макс 32 символа)")
        return
    uid = m.from_user.id
    get_user(uid, m.from_user)
    if user_clan(uid):
        bot.reply_to(m, "Ты уже состоишь в клане")
        return
    if db_clans.get(Clan.name == name):
        bot.reply_to(m, "Клан с таким названием уже существует")
        return
    if bal(uid) < CLAN_PRICE:
        bot.reply_to(m, f"💸 Создание клана стоит <b>{fmt(CLAN_PRICE)}</b> ChibCoin")
        return
    add(uid, -CLAN_PRICE)
    db_clans.insert({
        "name": name,
        "leader": uid,
        "members": [uid],
        "treasury": CLAN_PRICE,
    })
    set_user_clan(uid, name)
    bot.reply_to(
        m,
        f"🛡 Клан <b>{name}</b> создан!\n"
        f"👑 Лидер: {nick(m.from_user)}\n"
        f"💰 В казне: <b>{fmt(CLAN_PRICE)}</b> ChibCoin"
    )

@bot.message_handler(commands=["clandep"])
def clan_dep(m):
    parts = m.text.split()
    if len(parts) < 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
        bot.reply_to(m, "Использование: /clandep &lt;сумма&gt;")
        return
    amount = int(parts[1])
    uid = m.from_user.id
    get_user(uid, m.from_user)
    name = user_clan(uid)
    if not name:
        bot.reply_to(m, "Ты не состоишь в клане")
        return
    if bal(uid) < amount:
        bot.reply_to(m, "💸 Не хватает монет")
        return
    c = db_clans.get(Clan.name == name)
    if not c:
        bot.reply_to(m, "Клан не найден")
        return
    add(uid, -amount)
    db_clans.update({"treasury": c["treasury"] + amount}, Clan.name == name)
    bot.reply_to(
        m,
        f"💰 Внесено в казну <b>{name}</b>: <b>+{fmt(amount)}</b>\n"
        f"💼 В казне: <b>{fmt(c['treasury'] + amount)}</b>"
    )

@bot.message_handler(commands=["clanw"])
def clan_w(m):
    parts = m.text.split()
    if len(parts) < 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
        bot.reply_to(m, "Использование: /clanw &lt;сумма&gt;")
        return
    amount = int(parts[1])
    uid = m.from_user.id
    get_user(uid, m.from_user)
    name = user_clan(uid)
    if not name:
        bot.reply_to(m, "Ты не состоишь в клане")
        return
    c = db_clans.get(Clan.name == name)
    if not c:
        bot.reply_to(m, "Клан не найден")
        return
    if c["leader"] != uid:
        bot.reply_to(m, "Снимать из казны может только лидер клана")
        return
    if c["treasury"] < amount:
        bot.reply_to(m, "💸 В казне недостаточно монет")
        return
    add(uid, amount)
    db_clans.update({"treasury": c["treasury"] - amount}, Clan.name == name)
    bot.reply_to(
        m,
        f"💰 Снято из казны <b>{name}</b>: <b>+{fmt(amount)}</b>\n"
        f"💼 В казне: <b>{fmt(c['treasury'] - amount)}</b>"
    )

@bot.message_handler(commands=["clandel"])
def clan_del(m):
    uid = m.from_user.id
    get_user(uid, m.from_user)
    name = user_clan(uid)
    if not name:
        bot.reply_to(m, "Ты не состоишь в клане")
        return
    c = db_clans.get(Clan.name == name)
    if not c:
        set_user_clan(uid, None)
        bot.reply_to(m, "Клан не найден")
        return
    if c["leader"] != uid:
        bot.reply_to(m, "Удалить клан может только лидер")
        return
    treasury = c["treasury"]
    members = list(c["members"])
    add(uid, treasury)
    db_clans.remove(Clan.name == name)
    for mid in members:
        set_user_clan(mid, None)
    bot.reply_to(
        m,
        f"🗑 Клан <b>{name}</b> распущен.\n"
        f"💰 Лидеру возвращена казна: <b>+{fmt(treasury)}</b> ChibCoin"
    )

@bot.message_handler(commands=["clanjoin"])
def clan_join(m):
    parts = m.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        bot.reply_to(m, "Использование: /clanjoin &lt;название&gt;")
        return
    name = parts[1].strip()
    uid = m.from_user.id
    get_user(uid, m.from_user)
    if user_clan(uid):
        bot.reply_to(m, "Ты уже состоишь в клане")
        return
    c = db_clans.get(Clan.name == name)
    if not c:
        bot.reply_to(m, "Клан не найден")
        return
    members = c["members"] + [uid]
    db_clans.update({"members": members}, Clan.name == name)
    set_user_clan(uid, name)
    bot.reply_to(m, f"🛡 Ты вступил в клан <b>{name}</b>")

@bot.message_handler(commands=["clanlist", "членыклана"])
def clan_list_members(m):
    uid = m.from_user.id
    get_user(uid, m.from_user)
    name = user_clan(uid)
    if not name:
        bot.reply_to(m, "Ты не состоишь в клане")
        return
    c = db_clans.get(Clan.name == name)
    if not c:
        bot.reply_to(m, "Клан не найден")
        return
    lines = [f"🛡 <b>Клан: {name}</b>\n💰 Казна: <b>{fmt(c['treasury'])}</b>\n"]
    for mid in c["members"]:
        mu = db.get(User.id == mid)
        mname = (mu or {}).get("name") or str(mid)
        role = "👑" if mid == c["leader"] else "👤"
        lines.append(f"{role} {mname} (<code>{mid}</code>)")
    bot.send_message(m.chat.id, "\n".join(lines))

@bot.message_handler(commands=["clankick"])
def clan_kick(m):
    uid = m.from_user.id
    get_user(uid, m.from_user)
    name = user_clan(uid)
    if not name:
        bot.reply_to(m, "Ты не состоишь в клане")
        return
    c = db_clans.get(Clan.name == name)
    if not c or c["leader"] != uid:
        bot.reply_to(m, "Кикать участников может только лидер клана")
        return
    parts = m.text.split()
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        bot.reply_to(m, "Использование: /clankick <code>&lt;ID&gt;</code>")
        return
    target_id = int(parts[1])
    if target_id == uid:
        bot.reply_to(m, "Нельзя кикнуть себя")
        return
    if target_id not in c["members"]:
        bot.reply_to(m, "Этот пользователь не в клане")
        return
    new_members = [x for x in c["members"] if x != target_id]
    db_clans.update({"members": new_members}, Clan.name == name)
    set_user_clan(target_id, None)
    tu = db.get(User.id == target_id)
    tname = (tu or {}).get("name") or str(target_id)
    bot.reply_to(m, f"🦵 <b>{tname}</b> исключён из клана <b>{name}</b>")

@bot.message_handler(commands=["clanleave"])
def clan_leave(m):
    uid = m.from_user.id
    get_user(uid, m.from_user)
    name = user_clan(uid)
    if not name:
        bot.reply_to(m, "Ты не состоишь в клане")
        return
    c = db_clans.get(Clan.name == name)
    if c and c["leader"] == uid:
        bot.reply_to(m, "Лидер не может покинуть клан")
        return
    if c:
        members = [x for x in c["members"] if x != uid]
        db_clans.update({"members": members}, Clan.name == name)
    set_user_clan(uid, None)
    bot.reply_to(m, f"Ты покинул клан <b>{name}</b>")

# ===== BIT (Bitcoin) =====
BTC_BASE_PRICE = 10000
BTC_STEP_SEC = 60
BTC_MIN = 1000
BTC_MAX = 10_000_000

meta_tbl  = db.table("meta")
promo_tbl = db.table("promos")
Meta  = Query()
Promo = Query()

# Load bot on/off state from DB now that meta_tbl is ready
def _load_bot_state():
    r = meta_tbl.get(Meta.key == "bot_state")
    if r:
        _bot_state["enabled"] = r.get("enabled", True)
        _bot_state["off_until"] = r.get("off_until", "")
_load_bot_state()

def btc_state():
    r = meta_tbl.get(Meta.key == "btc")
    if not r:
        r = {"key": "btc", "price": float(BTC_BASE_PRICE), "ts": int(time.time())}
        meta_tbl.insert(r)
    return r

def btc_price():
    r = btc_state()
    now = int(time.time())
    steps = (now - r["ts"]) // BTC_STEP_SEC
    if steps > 0:
        steps = min(steps, 1000)
        price = r["price"]
        for _ in range(steps):
            change = random.uniform(-0.05, 0.05)
            price *= (1 + change)
            price = max(BTC_MIN, min(BTC_MAX, price))
        new_ts = r["ts"] + steps * BTC_STEP_SEC
        meta_tbl.update({"price": price, "ts": new_ts}, Meta.key == "btc")
        return int(round(price))
    return int(round(r["price"]))

def user_btc(uid):
    u = db.get(User.id == uid)
    return (u or {}).get("btc", 0)

@bot.message_handler(commands=["takeb", "забратьбтк"])
def take_btc(m):
    if m.from_user.id != OWNER_ID:
        return
    if not m.reply_to_message:
        bot.reply_to(m, "Ответь на сообщение пользователя, у которого хочешь забрать BTC.")
        return
    parts = m.text.split()
    if len(parts) < 2:
        bot.reply_to(m, "Использование: /takeb <code>&lt;количество&gt;</code> (ответом на сообщение)")
        return
    try:
        qty = float(parts[1])
        if qty <= 0:
            raise ValueError
    except ValueError:
        bot.reply_to(m, "Укажи корректное количество BTC")
        return
    target = m.reply_to_message.from_user
    current = user_btc(target.id)
    if current < qty:
        qty = current
    new_btc = round(current - qty, 8)
    db.update({"btc": new_btc}, User.id == target.id)
    bot.reply_to(
        m,
        f"₿ <b>BTC изъят</b>\n\n"
        f"👤 У: {nick(target)}\n"
        f"➖ Забрано: <b>{qty:.8g} BTC</b>\n"
        f"💼 Остаток: <b>{new_btc:.8g} BTC</b>"
    )

@bot.message_handler(commands=["bit", "бит"])
def bit_cmd(m):
    get_user(m.from_user.id, m.from_user)
    p = btc_price()
    holdings = user_btc(m.from_user.id)
    bot.reply_to(
        m,
        f"₿ <b>BITCOIN</b>\n\n"
        f"💱 Курс: <b>{fmt(p)}</b> ChibCoin / 1 BTC\n"
        f"👜 У тебя: <b>{fmt(holdings)}</b> BTC\n"
        f"💼 Стоимость: <b>{fmt(holdings * p)}</b> ChibCoin\n\n"
        f"<code>bitp &lt;кол-во&gt;</code> — купить\n"
        f"<code>bits &lt;кол-во&gt;</code> — продать"
    )

@bot.message_handler(commands=["bitp"])
def bit_buy(m):
    parts = m.text.split()
    if len(parts) < 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
        bot.reply_to(m, "Использование: /bitp &lt;количество&gt;")
        return
    qty = int(parts[1])
    uid = m.from_user.id
    get_user(uid, m.from_user)
    p = btc_price()
    cost = qty * p
    if bal(uid) < cost:
        bot.reply_to(m, f"💸 Не хватает монет (нужно {fmt(cost)})")
        return
    add(uid, -cost)
    new_balance = user_btc(uid) + qty
    db.update({"btc": new_balance}, User.id == uid)
    bot.reply_to(
        m,
        f"₿ Куплено: <b>{fmt(qty)}</b> BTC\n"
        f"💸 Потрачено: <b>{fmt(cost)}</b> ChibCoin (по {fmt(p)})\n"
        f"👜 Теперь у тебя: <b>{fmt(new_balance)}</b> BTC\n"
        f"💳 Баланс: <b>{fmt(bal(uid))}</b>"
    )

@bot.message_handler(commands=["bits"])
def bit_sell(m):
    parts = m.text.split()
    if len(parts) < 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
        bot.reply_to(m, "Использование: /bits &lt;количество&gt;")
        return
    qty = int(parts[1])
    uid = m.from_user.id
    get_user(uid, m.from_user)
    holdings = user_btc(uid)
    if holdings < qty:
        bot.reply_to(m, f"📉 У тебя только {fmt(holdings)} BTC")
        return
    p = btc_price()
    revenue = qty * p
    add(uid, revenue)
    new_balance = holdings - qty
    db.update({"btc": new_balance}, User.id == uid)
    bot.reply_to(
        m,
        f"₿ Продано: <b>{fmt(qty)}</b> BTC\n"
        f"💰 Получено: <b>{fmt(revenue)}</b> ChibCoin (по {fmt(p)})\n"
        f"👜 Осталось: <b>{fmt(new_balance)}</b> BTC\n"
        f"💳 Баланс: <b>{fmt(bal(uid))}</b>"
    )

# ===== MINER (ферма) =====
FARM_PRICE = 82500
FARM_BASE_HOURS = 14
FARM_UPGRADE_PRICE = 50000
FARM_UPGRADE_STEP_MIN = 30
FARM_MIN_HOURS = 3
MAX_UPGRADES = (FARM_BASE_HOURS - FARM_MIN_HOURS) * 60 // FARM_UPGRADE_STEP_MIN

def farm_cycle_sec(upgrades):
    minutes = max(FARM_MIN_HOURS * 60, FARM_BASE_HOURS * 60 - upgrades * FARM_UPGRADE_STEP_MIN)
    return minutes * 60

def farm_state(uid):
    u = db.get(User.id == uid) or {}
    return {
        "owned": u.get("farm_owned", False),
        "last": u.get("farm_last", 0),
        "upgrades": u.get("farm_upgrades", 0),
    }

def farm_pending(state):
    if not state["owned"]:
        return 0, 0
    cycle = farm_cycle_sec(state["upgrades"])
    elapsed = int(time.time()) - state["last"]
    minted = max(0, elapsed // cycle)
    next_in = cycle - (elapsed % cycle) if cycle else 0
    return minted, next_in

def farm_kb(state):
    kb = types.InlineKeyboardMarkup()
    if not state["owned"]:
        kb.add(types.InlineKeyboardButton(
            f"🛠 Купить ферму ({fmt(FARM_PRICE)})", callback_data="farm_buy"))
        return kb
    minted, _ = farm_pending(state)
    if minted > 0:
        kb.add(types.InlineKeyboardButton(
            f"⛏ Собрать ({minted} BTC)", callback_data="farm_collect"))
    if state["upgrades"] < MAX_UPGRADES:
        kb.add(types.InlineKeyboardButton(
            f"⬆️ Улучшить (-30 мин, {fmt(FARM_UPGRADE_PRICE)})", callback_data="farm_up"))
    kb.add(types.InlineKeyboardButton("💸 Продать ферму", callback_data="farm_sell"))
    return kb

def farm_text(state, user):
    if not state["owned"]:
        return (
            f"⛏ <b>МАЙНЕР</b>\n\n"
            f"У тебя нет фермы.\n\n"
            f"💰 Цена: <b>{fmt(FARM_PRICE)}</b> ChibCoin\n"
            f"📈 Добыча: <b>1 BTC</b> каждые <b>{FARM_BASE_HOURS} часов</b>\n"
            f"⬆️ Улучшение: -30 мин за <b>{fmt(FARM_UPGRADE_PRICE)}</b> (мин. цикл 3ч)"
        )
    cycle = farm_cycle_sec(state["upgrades"])
    minted, next_in = farm_pending(state)
    h = cycle // 3600
    mm = (cycle % 3600) // 60
    next_h = next_in // 3600
    next_m = (next_in % 3600) // 60
    return (
        f"⛏ <b>МАЙНЕР</b>\n\n"
        f"👤 {nick(user)}\n"
        f"🏭 Цикл: <b>{h}ч {mm:02d}мин</b>\n"
        f"⬆️ Улучшений: <b>{state['upgrades']}/{MAX_UPGRADES}</b>\n"
        f"₿ Готово к сбору: <b>{fmt(minted)}</b> BTC\n"
        f"⏳ Следующий BTC через: <b>{next_h}ч {next_m:02d}мин</b>"
    )

@bot.message_handler(commands=["miner", "майнер"])
def miner(m):
    get_user(m.from_user.id, m.from_user)
    s = farm_state(m.from_user.id)
    bot.send_message(
        m.chat.id, farm_text(s, m.from_user),
        reply_markup=farm_kb(s), disable_web_page_preview=True
    )

# ===== РАБОТЫ =====
ORE_PRICE = 350
JOBMIN_ATTEMPTS = 5

def jobmin_kb(g, reveal=False):
    kb = types.InlineKeyboardMarkup()
    for r in range(5):
        row = []
        for c in range(5):
            i = r * 5 + c
            if i in g["opened"]:
                t = "⛏" if i in g["ores"] else "▫️"
                cb_data = "noop"
            elif reveal:
                t = "⛏" if i in g["ores"] else "▫️"
                cb_data = "noop"
            else:
                t = "🟫"
                cb_data = f"jm{i}"
            row.append(types.InlineKeyboardButton(t, callback_data=cb_data))
        kb.row(*row)
    if not reveal:
        kb.add(types.InlineKeyboardButton("❌ Завершить", callback_data="jm_stop"))
    return kb

def jobmin_text(g, user, status="playing"):
    head = "⛏ <b>ШАХТА</b>"
    left = JOBMIN_ATTEMPTS - len(g["opened"])
    if status == "playing":
        return (
            f"{head}\n\n"
            f"👤 Шахтёр: {nick(user)}\n"
            f"🪨 Руды на поле: <b>{len(g['ores'])}</b>\n"
            f"🎯 Попыток осталось: <b>{left}</b>\n"
            f"⛏ Найдено: <b>{g['found']}</b>"
        )
    return (
        f"{head}\n\n"
        f"👤 Шахтёр: {nick(user)}\n"
        f"🪨 Руды было: <b>{len(g['ores'])}</b>\n"
        f"⛏ Найдено: <b>+{g['found']}</b> руды\n"
        f"🎒 Всего у тебя: <b>{g['total_ore']}</b> руды"
    )

@bot.message_handler(commands=["jobs", "работы"])
def jobs_list(m):
    get_user(m.from_user.id, m.from_user)
    bot.send_message(
        m.chat.id,
        "💼 <b>ДОСТУПНЫЕ РАБОТЫ</b>\n\n"
        "⛏ <b>Шахтёр</b> — /jobmin\n"
        "   Поле 5×5, 1–5 руды, 5 попыток.\n\n"
        "💰 <b>Сдать руду</b> — /sellore\n"
        f"   Каждая руда: <b>{fmt(ORE_PRICE)}</b> ChibCoin"
    )

@bot.message_handler(commands=["jobmin", "шахта"])
def jobmin_start(m):
    uid = m.from_user.id
    get_user(uid, m.from_user)
    if uid in games_jobmin:
        bot.reply_to(m, "У тебя уже идёт смена в шахте")
        return
    ore_count = random.randint(1, 5)
    ores = random.sample(range(25), ore_count)
    games_jobmin[uid] = {
        "ores": ores,
        "opened": [],
        "found": 0,
        "user": m.from_user,
    }
    bot.send_message(
        m.chat.id,
        jobmin_text(games_jobmin[uid], m.from_user, "playing"),
        reply_markup=jobmin_kb(games_jobmin[uid]),
        disable_web_page_preview=True,
    )

@bot.message_handler(commands=["sellore", "сдать"])
def sell_ore(m):
    uid = m.from_user.id
    get_user(uid, m.from_user)
    u = db.get(User.id == uid) or {}
    ore = u.get("ore", 0)
    if ore <= 0:
        bot.reply_to(m, "🎒 У тебя нет руды")
        return
    revenue = ore * ORE_PRICE
    add(uid, revenue)
    db.update({"ore": 0}, User.id == uid)
    bot.reply_to(
        m,
        f"💰 Сдано: <b>{fmt(ore)}</b> руды × {fmt(ORE_PRICE)} = "
        f"<b>+{fmt(revenue)}</b> ChibCoin\n"
        f"💳 Баланс: <b>{fmt(bal(uid))}</b>"
    )

# ===== КЕЙСЫ =====
CASES = {
    "c5k":   {"price": 5_000,     "emoji": "🟤", "label": "5.000",
              "tiers": [(60, 200,  2_500), (28, 2_500,  6_000), (10, 6_000, 9_000), (2, 9_000, 12_000)]},
    "c10k":  {"price": 10_000,    "emoji": "⚪", "label": "10.000",
              "tiers": [(60, 500,  4_000), (28, 4_000,  12_000), (10, 12_000, 18_000), (2, 18_000, 22_000)]},
    "c25k":  {"price": 25_000,    "emoji": "🟢", "label": "25.000",
              "tiers": [(60, 1_000, 10_000), (28, 10_000, 30_000), (10, 30_000, 45_000), (2, 45_000, 55_000)]},
    "c50k":  {"price": 50_000,    "emoji": "🔵", "label": "50.000",
              "tiers": [(60, 2_000, 20_000), (28, 20_000, 60_000), (10, 60_000, 90_000), (2, 90_000, 110_000)]},
    "c100k": {"price": 100_000,   "emoji": "🟣", "label": "100.000",
              "tiers": [(60, 5_000, 40_000), (28, 40_000, 120_000), (10, 120_000, 180_000), (2, 180_000, 220_000)]},
    "c1m":   {"price": 1_000_000, "emoji": "🟡", "label": "1.000.000",
              "tiers": [(60, 50_000, 400_000), (28, 400_000, 1_200_000), (10, 1_200_000, 2_000_000), (2, 2_000_000, 3_000_000)]},
}

def _roll_case(case):
    weights = [t[0] for t in case["tiers"]]
    tier = random.choices(case["tiers"], weights=weights, k=1)[0]
    return random.randint(tier[1], tier[2])

def _case_menu_text():
    lines = ["💼 <b>КЕЙСЫ</b>\n"]
    for cid, c in CASES.items():
        t = c["tiers"]
        lo, hi = t[0][1], t[-1][2]
        lines.append(
            f"{c['emoji']} <b>{c['label']}</b> — "
            f"приз: {fmt(lo)}–{fmt(hi)} ChibCoin"
        )
    lines.append("\nВыбери кейс и нажми кнопку чтобы открыть!")
    return "\n".join(lines)

def _case_menu_kb():
    kb = types.InlineKeyboardMarkup(row_width=2)
    btns = [
        types.InlineKeyboardButton(
            f"{c['emoji']} {c['label']}", callback_data=f"case_{cid}"
        )
        for cid, c in CASES.items()
    ]
    kb.add(*btns)
    return kb

@bot.message_handler(commands=["case", "кейс"])
def case_menu(m):
    get_user(m.from_user.id, m.from_user)
    bot.send_message(
        m.chat.id, _case_menu_text(),
        reply_markup=_case_menu_kb(), disable_web_page_preview=True
    )

# ===== СОБЫТИЕ: руда =====
ORE_EVENT_INTERVAL = 30 * 60  # 30 минут

def _ore_kb(gid, g):
    kb = types.InlineKeyboardMarkup()
    for r in range(5):
        row = []
        for c in range(5):
            i = r * 5 + c
            if i in g["claimed"]:
                row.append(types.InlineKeyboardButton("✅", callback_data="noop"))
            else:
                row.append(types.InlineKeyboardButton("💎", callback_data=f"ore{gid}_{i}"))
        kb.row(*row)
    return kb

def _ore_text(g):
    claimed = len(g["claimed"])
    total_given = sum(g["cells"][i] for i in g["claimed"])
    return (
        "💎 <b>СОБЫТИЕ: РУДА!</b>\n\n"
        "На поле появилась руда! Нажимай на ячейки — первый кто кликнул, тот забрал!\n"
        "⚡ Каждая ячейка: <b>50–10,000</b> ChibCoin\n\n"
        f"✅ Забрано: <b>{claimed}/25</b>\n"
        f"💰 Выдано всего: <b>{fmt(total_given)}</b> ChibCoin"
    )

def _send_ore_event():
    global _event_game_id, _next_event_ts
    _event_game_id += 1
    gid = _event_game_id
    _ore_tiers = [(60, 50, 500), (30, 500, 3_000), (9, 3_000, 7_000), (1, 7_000, 10_000)]
    def _roll_ore():
        t = random.choices(_ore_tiers, weights=[x[0] for x in _ore_tiers], k=1)[0]
        return random.randint(t[1], t[2])
    cells = [_roll_ore() for _ in range(25)]
    ore_events[gid] = {"cells": cells, "claimed": {}}
    try:
        msg = bot.send_message(LS_CHAT_ID, _ore_text(ore_events[gid]),
                               reply_markup=_ore_kb(gid, ore_events[gid]))
        def _expire():
            if gid in ore_events:
                try:
                    bot.edit_message_reply_markup(LS_CHAT_ID, msg.message_id, reply_markup=None)
                except Exception:
                    pass
                ore_events.pop(gid, None)
        threading.Timer(30 * 60, _expire).start()
    except Exception as e:
        print("ore event error:", e)
    _next_event_ts = int(time.time()) + ORE_EVENT_INTERVAL
    threading.Timer(ORE_EVENT_INTERVAL, _send_ore_event).start()

# Запустить первое событие через 10 минут после старта
_next_event_ts = int(time.time()) + ORE_EVENT_INTERVAL
threading.Timer(ORE_EVENT_INTERVAL, _send_ore_event).start()

@bot.message_handler(commands=["event", "событие"])
def event_cmd(m):
    get_user(m.from_user.id, m.from_user)
    now = int(time.time())
    left = max(0, _next_event_ts - now)
    mins = left // 60
    secs = left % 60
    bot.send_message(
        m.chat.id,
        "📅 <b>СОБЫТИЯ</b>\n\n"
        "⛏ <b>Руда на поле</b>\n"
        f"🕐 Следующее событие через: <b>{mins}м {secs:02d}с</b>\n\n"
        "Поле 5×5 появляется в чате каждые <b>10 минут</b>.\n"
        "Каждая ячейка скрывает <b>50–10,000</b> ChibCoin.\n"
        "Первый кликнувший забирает монеты!"
    )

# ===== LS (broadcast в LS чат) =====
LS_PASSWORD = "13977"

@bot.message_handler(commands=["ls"])
def ls_send(m):
    if m.from_user.id != OWNER_ID:
        return
    parts = m.text.split(maxsplit=2)
    if len(parts) < 3:
        bot.reply_to(m, "Использование: /ls <code>&lt;пароль&gt; &lt;сообщение&gt;</code>")
        return
    if parts[1] != LS_PASSWORD:
        bot.reply_to(m, "❌ Неверный пароль")
        return
    text = parts[2]
    try:
        bot.send_message(LS_CHAT_ID, text)
        bot.reply_to(m, "✅ Отправлено")
    except Exception as e:
        bot.reply_to(m, f"❌ Ошибка: {e}")

# ===== HENTAI =====
@bot.message_handler(commands=["hentai"])
def hentai(m):
    bot.reply_to(m, "ты долбаёб?")

# ===== TAMI =====
@bot.message_handler(commands=["tami"])
def tami(m):
    photo="https://i.ibb.co/rRcqJzf7/IMG-20260205-193451-740.jpg"
    text="MEGAKNIGHT..."

    bot.send_photo(m.chat.id, photo)
    msg = bot.send_message(m.chat.id, "▌")

    def anim():
        out=""
        for ch in text:
            out+=ch
            try:
                bot.edit_message_text(out + "▌", m.chat.id, msg.message_id)
            except Exception:
                pass
            time.sleep(0.05)
        try:
            bot.edit_message_text(out, m.chat.id, msg.message_id)
        except Exception:
            pass

    threading.Thread(target=anim).start()

# ===== МАТЕМАТИКА =====
_math_games: dict = {}  # uid -> {answer, reward, chat_id, timer}

def _gen_math():
    """Returns (question_str, answer, is_hard)"""
    op = random.choice(['+', '-', '×', '÷'])
    if op == '+':
        a, b = random.randint(1, 999), random.randint(1, 999)
        answer = a + b
        hard = a > 99 and b > 99
    elif op == '-':
        a = random.randint(1, 999)
        b = random.randint(1, a)       # always positive result
        answer = a - b
        hard = a > 99 and b > 99
    elif op == '×':
        a = random.randint(2, 99)
        b = random.randint(2, 99)
        answer = a * b
        hard = a > 9 and b > 9
    else:  # ÷ — generate clean integer result
        answer = random.randint(2, 99)
        b = random.randint(2, 99)
        a = answer * b                 # a ÷ b = answer exactly
        hard = a > 99
    return f"{a} {op} {b} = ?", answer, hard

@bot.message_handler(commands=["math", "матем", "задача"])
def math_cmd(m):
    uid = m.from_user.id
    get_user(uid, m.from_user)
    if uid in _math_games:
        bot.reply_to(m, "⏳ У тебя уже есть активное задание! Реши его сначала.")
        return
    question, answer, is_hard = _gen_math()
    reward = 5000 if is_hard else 900
    sent = bot.reply_to(
        m,
        f"🧮 <b>МАТЕМАТИКА</b>\n\n"
        f"{'🔥 <b>Сложный пример!</b>' if is_hard else '📝 Пример:'}\n\n"
        f"<code>{question}</code>\n\n"
        f"⏱ <b>20 секунд</b>  |  💰 Награда: <b>{fmt(reward)}</b>\n"
        f"Напиши ответ числом в чат!"
    )
    def _timeout():
        if _math_games.pop(uid, None) is not None:
            try:
                bot.reply_to(
                    m,
                    f"⏰ Время вышло, {nick(m.from_user)}!\n"
                    f"Правильный ответ: <b>{answer}</b>",
                )
            except Exception:
                pass
    t = threading.Timer(20.0, _timeout)
    _math_games[uid] = {"answer": answer, "reward": reward,
                        "chat_id": m.chat.id, "timer": t}
    t.start()

@bot.message_handler(func=lambda m: (
    bool(m.text) and
    m.from_user.id in _math_games and
    m.text.strip().lstrip('-').isdigit()
))
def math_answer(m):
    uid = m.from_user.id
    game = _math_games.get(uid)
    if not game:
        return
    try:
        given = int(m.text.strip())
    except ValueError:
        return
    if given == game["answer"]:
        game["timer"].cancel()
        _math_games.pop(uid, None)
        add(uid, game["reward"])
        bot.reply_to(
            m,
            f"✅ <b>Правильно!</b>\n"
            f"👤 {nick(m.from_user)}\n"
            f"🎯 Ответ: <b>{game['answer']}</b>\n"
            f"💰 +<b>{fmt(game['reward'])}</b> ChibCoin\n"
            f"💳 Баланс: <b>{fmt(bal(uid))}</b>"
        )
    else:
        bot.reply_to(m, f"❌ Неверно! Попробуй ещё раз, время ещё есть.")

# ===== Без / =====
NOSLASH_MAP = {
    "b": balance, "б": balance, "bal": balance, "balance": balance,
    "p": transfer, "pay": transfer, "перевод": transfer,
    "мин": min_game, "min": min_game, "mines": min_game,
    "деп": dep, "dep": dep, "slots": dep,
    "дж": joker, "dj": joker, "joker": joker,
    "onl": onl,
    "duel": duel, "дуэль": duel,
    "cub": cub, "куб": cub, "dice": cub,
    "rul": rul, "рул": rul,
    "gpt": gpt_cmd, "гпт": gpt_cmd,
    "clr": clr, "клр": clr,
    "clrgo": clr_go, "клрго": clr_go,
    "clrcancel": clr_cancel, "клрканцел": clr_cancel,
    "clan": clans_list, "клан": clans_list,
    "clandep": clan_dep, "clanw": clan_w,
    "clanjoin": clan_join, "clanleave": clan_leave, "clandel": clan_del,
    "clanlist": clan_list_members, "clankick": clan_kick,
    "hist": hist_cmd, "история": hist_cmd,
    "takeb": take_btc, "забратьбтк": take_btc,
    "promo": promo_use, "промо": promo_use,
    "promocreate": promo_create, "промосоздать": promo_create,
    "promodelete": promo_delete, "промоудалить": promo_delete,
    "bit": bit_cmd, "бит": bit_cmd, "bitp": bit_buy, "bits": bit_sell,
    "miner": miner, "майнер": miner,
    "jobs": jobs_list, "работы": jobs_list,
    "jobmin": jobmin_start, "шахта": jobmin_start,
    "sellore": sell_ore, "сдать": sell_ore,
    "math": math_cmd, "матем": math_cmd, "задача": math_cmd,
    "event": event_cmd, "событие": event_cmd,
    "boton": boton, "включить": boton,
    "botoff": botoff, "выключить": botoff,
    "case": case_menu, "кейс": case_menu,
}

@bot.message_handler(func=lambda m: bool(m.text) and not m.text.startswith("/")
                     and m.text.split()[0].lower() in NOSLASH_MAP)
def noslash(m):
    word = m.text.split()[0].lower()
    rest = m.text[len(m.text.split()[0]):]
    m.text = "/" + word + rest
    NOSLASH_MAP[word](m)

# ===== CALLBACK =====
@bot.callback_query_handler(func=lambda c: True)
def cb(c):
    uid = c.from_user.id
    user = c.from_user

    if c.data == "noop":
        bot.answer_callback_query(c.id)
        return

    if uid in games_jobmin and (c.data.startswith("jm") or c.data == "jm_stop"):
        g = games_jobmin[uid]

        def finish_jobmin(reveal):
            u = db.get(User.id == uid) or {}
            new_ore = u.get("ore", 0) + g["found"]
            db.update({"ore": new_ore}, User.id == uid)
            g["total_ore"] = new_ore
            try:
                bot.edit_message_text(
                    jobmin_text(g, user, "done"),
                    c.message.chat.id, c.message.message_id,
                    reply_markup=jobmin_kb(g, reveal=reveal),
                    disable_web_page_preview=True,
                )
            except Exception:
                pass
            del games_jobmin[uid]

        if c.data == "jm_stop":
            finish_jobmin(reveal=True)
            bot.answer_callback_query(c.id, "Смена завершена")
            return

        i = int(c.data[2:])
        if i in g["opened"]:
            bot.answer_callback_query(c.id)
            return
        g["opened"].append(i)
        hit = i in g["ores"]
        if hit:
            g["found"] += 1

        if len(g["opened"]) >= JOBMIN_ATTEMPTS:
            finish_jobmin(reveal=True)
            bot.answer_callback_query(c.id, "⛏ +1 руда" if hit else "Пусто")
            return

        bot.edit_message_text(
            jobmin_text(g, user, "playing"),
            c.message.chat.id, c.message.message_id,
            reply_markup=jobmin_kb(g),
            disable_web_page_preview=True,
        )
        bot.answer_callback_query(c.id, "⛏ +1 руда" if hit else "Пусто")
        return

    if c.data.startswith("farm_"):
        get_user(uid, user)
        s = farm_state(uid)

        if c.data == "farm_buy":
            if s["owned"]:
                bot.answer_callback_query(c.id, "У тебя уже есть ферма")
                return
            if bal(uid) < FARM_PRICE:
                bot.answer_callback_query(c.id, "💸 Не хватает монет")
                return
            add(uid, -FARM_PRICE)
            db.update({
                "farm_owned": True,
                "farm_last": int(time.time()),
                "farm_upgrades": 0,
            }, User.id == uid)
            s = farm_state(uid)
            bot.edit_message_text(
                farm_text(s, user), c.message.chat.id, c.message.message_id,
                reply_markup=farm_kb(s), disable_web_page_preview=True
            )
            bot.answer_callback_query(c.id, "🛠 Ферма куплена!")
            return

        if not s["owned"]:
            bot.answer_callback_query(c.id, "У тебя нет фермы")
            return

        if c.data == "farm_collect":
            minted, _ = farm_pending(s)
            if minted == 0:
                bot.answer_callback_query(c.id, "Пока нечего собирать")
                return
            cycle = farm_cycle_sec(s["upgrades"])
            new_last = s["last"] + minted * cycle
            new_btc = user_btc(uid) + minted
            db.update({"btc": new_btc, "farm_last": new_last}, User.id == uid)
            s = farm_state(uid)
            bot.edit_message_text(
                farm_text(s, user), c.message.chat.id, c.message.message_id,
                reply_markup=farm_kb(s), disable_web_page_preview=True
            )
            bot.answer_callback_query(c.id, f"₿ Собрано {minted} BTC")
            return

        if c.data == "farm_up":
            if s["upgrades"] >= MAX_UPGRADES:
                bot.answer_callback_query(c.id, "Максимальный уровень")
                return
            if bal(uid) < FARM_UPGRADE_PRICE:
                bot.answer_callback_query(c.id, "💸 Не хватает монет")
                return
            add(uid, -FARM_UPGRADE_PRICE)
            db.update({"farm_upgrades": s["upgrades"] + 1}, User.id == uid)
            s = farm_state(uid)
            bot.edit_message_text(
                farm_text(s, user), c.message.chat.id, c.message.message_id,
                reply_markup=farm_kb(s), disable_web_page_preview=True
            )
            bot.answer_callback_query(c.id, "⬆️ Улучшено!")
            return

        if c.data == "farm_sell":
            minted, _ = farm_pending(s)
            new_btc = user_btc(uid) + minted
            refund = (FARM_PRICE + s["upgrades"] * FARM_UPGRADE_PRICE) // 2
            add(uid, refund)
            db.update({
                "btc": new_btc,
                "farm_owned": False,
                "farm_last": 0,
                "farm_upgrades": 0,
            }, User.id == uid)
            extra = f"\n₿ Несобранное: <b>+{fmt(minted)}</b> BTC" if minted else ""
            bot.edit_message_text(
                f"⛏ <b>Ферма продана</b>\n"
                f"💰 Возврат: <b>+{fmt(refund)}</b> ChibCoin{extra}\n"
                f"💳 Баланс: <b>{fmt(bal(uid))}</b>",
                c.message.chat.id, c.message.message_id, reply_markup=None
            )
            bot.answer_callback_query(c.id, f"💸 +{fmt(refund)}")
            return
        return

    if c.data.startswith("dl_"):
        key = f"{c.message.chat.id}:{c.message.message_id}"
        s = shoots.get(key)
        if not s:
            bot.answer_callback_query(c.id, "Дуэль завершена")
            try:
                bot.edit_message_reply_markup(c.message.chat.id, c.message.message_id, reply_markup=None)
            except Exception:
                pass
            return

        # === Pending phase ===
        if s["phase"] == "pending":
            if c.data == "dl_decline":
                if uid == s["a"]:
                    add(s["a"], s["stake"])
                    del shoots[key]
                    bot.edit_message_text(
                        f"🔫 <b>ДУЭЛЬ ОТМЕНЕНА</b>\n\n👤 {s['name_a']} забрал ставку.",
                        c.message.chat.id, c.message.message_id, disable_web_page_preview=True
                    )
                    bot.answer_callback_query(c.id, "Отменено")
                else:
                    bot.answer_callback_query(c.id, "Отменить может только создатель")
                return

            if c.data == "dl_accept":
                if uid == s["a"]:
                    bot.answer_callback_query(c.id, "Нельзя принять свой вызов")
                    return
                get_user(uid, user)
                if bal(uid) < s["stake"]:
                    bot.answer_callback_query(c.id, "💸 Не хватает монет")
                    return
                add(uid, -s["stake"])
                s["b"] = uid
                s["name_b"] = nick(user)
                s["phase"] = "active"
                s["turn"] = s["a"]
                bot.edit_message_text(
                    shoot_text(s), c.message.chat.id, c.message.message_id,
                    reply_markup=shoot_kb("active"), disable_web_page_preview=True
                )
                bot.answer_callback_query(c.id, "Бой начался!")
                return
            return

        # === Active phase ===
        if uid != s["a"] and uid != s["b"]:
            bot.answer_callback_query(c.id, "Это не твоя дуэль")
            return
        if uid != s["turn"]:
            bot.answer_callback_query(c.id, "Не твой ход")
            return

        is_a = (uid == s["a"])
        my_name = s["name_a"] if is_a else s["name_b"]
        opp_id = s["b"] if is_a else s["a"]
        opp_name = s["name_b"] if is_a else s["name_a"]
        my_aim_key = "aim_a" if is_a else "aim_b"
        opp_aim_key = "aim_b" if is_a else "aim_a"

        def end_duel(winner_id, winner_name, loser_name, log):
            pot = s["stake"] * 2
            add(winner_id, pot)
            del shoots[key]
            bot.edit_message_text(
                f"🔫 <b>ДУЭЛЬ ОКОНЧЕНА</b>\n\n"
                f"⚔️ {s['name_a']} vs {s['name_b']}\n"
                f"💰 Ставка: <b>{fmt(s['stake'])}</b> × 2\n\n"
                f"{log}\n"
                f"🏆 Победил: {winner_name} (+<b>{fmt(s['stake'])}</b>)\n"
                f"💀 Проиграл: {loser_name} (-<b>{fmt(s['stake'])}</b>)\n"
                f"💳 Баланс победителя: <b>{fmt(bal(winner_id))}</b>",
                c.message.chat.id, c.message.message_id, disable_web_page_preview=True
            )

        if c.data == "dl_forfeit":
            end_duel(opp_id, opp_name, my_name, f"🏳️ {my_name} сдался.")
            bot.answer_callback_query(c.id, "Сдался")
            return

        if c.data == "dl_aim":
            s[my_aim_key] += AIM_BONUS
            s["turn"] = opp_id
            bot.edit_message_text(
                shoot_text(s), c.message.chat.id, c.message.message_id,
                reply_markup=shoot_kb("active"), disable_web_page_preview=True
            )
            bot.answer_callback_query(c.id, f"🎯 Прицел +{AIM_BONUS}%")
            return

        if c.data == "dl_disrupt":
            s[opp_aim_key] = 0
            s["turn"] = opp_id
            bot.edit_message_text(
                shoot_text(s), c.message.chat.id, c.message.message_id,
                reply_markup=shoot_kb("active"), disable_web_page_preview=True
            )
            bot.answer_callback_query(c.id, "🌀 Прицел сбит")
            return

        if c.data == "dl_shot":
            chance = SHOT_BASE + s[my_aim_key]
            roll = random.randint(1, 100)
            hit = roll <= chance
            s[my_aim_key] = 0  # прицел сбрасывается после выстрела
            if hit:
                end_duel(uid, my_name, opp_name,
                         f"💥 {my_name} выстрелил (шанс {chance}%, выпало {roll}) — ПОПАЛ!")
                bot.answer_callback_query(c.id, "💥 ПОПАЛ!")
            else:
                s["turn"] = opp_id
                bot.edit_message_text(
                    shoot_text(s) + f"\n\n💨 {my_name} промахнулся (шанс {chance}%, выпало {roll})",
                    c.message.chat.id, c.message.message_id,
                    reply_markup=shoot_kb("active"), disable_web_page_preview=True
                )
                bot.answer_callback_query(c.id, "💨 Мимо")
            return
        return

    if c.data in ("onl_join", "onl_cancel"):
        key = f"{c.message.chat.id}:{c.message.message_id}"
        d = duels.get(key)
        if not d:
            bot.answer_callback_query(c.id, "Дуэль уже завершена")
            try:
                bot.edit_message_reply_markup(c.message.chat.id, c.message.message_id, reply_markup=None)
            except Exception:
                pass
            return

        if c.data == "onl_cancel":
            if uid != d["creator"]:
                bot.answer_callback_query(c.id, "Только создатель может отменить")
                return
            add(d["creator"], d["stake"])
            del duels[key]
            bot.edit_message_text(
                f"⚔️ <b>ДУЭЛЬ ОТМЕНЕНА</b>\n\n"
                f"👤 {d['name']} забрал ставку обратно",
                c.message.chat.id, c.message.message_id, disable_web_page_preview=True
            )
            bot.answer_callback_query(c.id, "Отменено")
            return

        # join
        if uid == d["creator"]:
            bot.answer_callback_query(c.id, "Нельзя принять свой вызов")
            return
        get_user(uid, user)
        if bal(uid) < d["stake"]:
            bot.answer_callback_query(c.id, "💸 Не хватает монет")
            return
        add(uid, -d["stake"])
        del duels[key]

        creator_id = d["creator"]
        winner_id = random.choice([creator_id, uid])
        loser_id  = uid if winner_id == creator_id else creator_id
        pot = d["stake"] * 2
        add(winner_id, pot)

        winner_name = d["name"] if winner_id == creator_id else nick(user)
        loser_name  = nick(user) if winner_id == creator_id else d["name"]

        bot.edit_message_text(
            f"⚔️ <b>ДУЭЛЬ ЗАВЕРШЕНА</b>\n\n"
            f"💰 Ставка: <b>{fmt(d['stake'])}</b> × 2\n"
            f"🏆 Победил: {winner_name} (+<b>{fmt(d['stake'])}</b>)\n"
            f"💀 Проиграл: {loser_name} (-<b>{fmt(d['stake'])}</b>)\n\n"
            f"💳 Баланс победителя: <b>{fmt(bal(winner_id))}</b>",
            c.message.chat.id, c.message.message_id, disable_web_page_preview=True
        )
        bot.answer_callback_query(c.id, "🎲 Бросок!")
        return

    if uid in games_min and c.data.startswith("m"):
        g = games_min[uid]
        if c.data == "mcancel":
            del games_min[uid]
            try:
                bot.edit_message_text(
                    "💣 <b>МИНЫ</b>\n\n❌ Игра отменена",
                    c.message.chat.id, c.message.message_id, reply_markup=None
                )
            except Exception:
                pass
            bot.answer_callback_query(c.id, "Отменено")
            return
        if c.data == "mcash":
            profit = int(g["stake"] * g["x"]) - g["stake"]
            add(uid, profit)
            text = mines_text(g, user, "cash")
            del games_min[uid]
            bot.edit_message_text(
                text, c.message.chat.id, c.message.message_id,
                reply_markup=mines_kb(g, reveal=True), disable_web_page_preview=True
            )
            bot.answer_callback_query(c.id, "💰 Забрано!")
            return

        i = int(c.data[1:])
        if i in g["mines"]:
            add(uid, -g["stake"])
            text = mines_text(g, user, "lose")
            del games_min[uid]
            bot.edit_message_text(
                text, c.message.chat.id, c.message.message_id,
                reply_markup=mines_kb(g, reveal=True), disable_web_page_preview=True
            )
            bot.answer_callback_query(c.id, "💥 БУМ!")
            return

        if i in g["open"]:
            bot.answer_callback_query(c.id)
            return

        g["open"].append(i)
        g["x"] += 0.28
        bot.edit_message_text(
            mines_text(g, user, "playing"), c.message.chat.id, c.message.message_id,
            reply_markup=mines_kb(g), disable_web_page_preview=True
        )
        bot.answer_callback_query(c.id)
        return

    if uid in games_joker and c.data.startswith("j"):
        g = games_joker[uid]
        if c.data == "jcash":
            w = int(g["stake"] * g["x"])
            profit = w - g["stake"]
            add(uid, profit)
            del games_joker[uid]
            bot.edit_message_text(
                f"🃏 <b>ДЖ</b>\n\n"
                f"👤 Играл: {nick(user)}\n"
                f"💚 Чистый выигрыш: <b>+{fmt(profit)}</b> chibcoin\n"
                f"📈 Множитель: <b>x{g['x']:.2f}</b>\n"
                f"💳 Баланс {nick(user)}: <b>{fmt(bal(uid))}</b>",
                c.message.chat.id, c.message.message_id, disable_web_page_preview=True
            )
            bot.answer_callback_query(c.id, "💰 Забрано!")
            return

        i = int(c.data[1:])
        if i == g["mine"]:
            add(uid, -g["stake"])
            del games_joker[uid]
            bot.edit_message_text(
                f"🃏 <b>ДЖ</b>\n\n"
                f"👤 Играл: {nick(user)}\n"
                f"💥 <b>ПРОИГРЫШ</b>\n"
                f"😢 Чистый проигрыш: <b>-{fmt(g['stake'])}</b> chibcoin\n"
                f"📈 Множитель был: <b>x{g['x']:.2f}</b>\n"
                f"💳 Баланс {nick(user)}: <b>{fmt(bal(uid))}</b>",
                c.message.chat.id, c.message.message_id, disable_web_page_preview=True
            )
            bot.answer_callback_query(c.id, "💥")
        else:
            g["x"] += JOKER_STEP
            g["mine"] = random.randint(0, JOKER_CARDS - 1)
            bot.edit_message_text(
                joker_text(g, user, "playing"),
                c.message.chat.id, c.message.message_id,
                reply_markup=joker_kb(), disable_web_page_preview=True
            )
            bot.answer_callback_query(c.id, f"x{g['x']:.2f}")
        return

    if c.data.startswith("case_"):
        cid = c.data[5:]
        if cid not in CASES:
            bot.answer_callback_query(c.id)
            return
        case = CASES[cid]
        get_user(uid, user)
        if bal(uid) < case["price"]:
            bot.answer_callback_query(c.id, "💸 Не хватает монет")
            return
        prize = _roll_case(case)
        profit = prize - case["price"]
        add(uid, -case["price"])
        add(uid, prize)
        sign = "+" if profit >= 0 else ""
        result_txt = (
            f"{case['emoji']} <b>КЕЙС {case['label']}</b>\n\n"
            f"👤 {nick(user)}\n"
            f"💼 Цена: <b>{fmt(case['price'])}</b> ChibCoin\n"
            f"🎁 Приз: <b>{fmt(prize)}</b> ChibCoin\n"
            f"{'💚' if profit >= 0 else '🔴'} Итог: <b>{sign}{fmt(profit)}</b> ChibCoin\n"
            f"💳 Баланс: <b>{fmt(bal(uid))}</b>"
        )
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton("🔄 Открыть ещё", callback_data=f"case_{cid}"))
        kb.add(types.InlineKeyboardButton("◀️ К кейсам", callback_data="case_menu"))
        try:
            bot.edit_message_text(
                result_txt, c.message.chat.id, c.message.message_id,
                reply_markup=kb, disable_web_page_preview=True
            )
        except Exception:
            pass
        bot.answer_callback_query(c.id, f"🎁 {fmt(prize)} ChibCoin!")
        return

    if c.data == "case_menu":
        try:
            bot.edit_message_text(
                _case_menu_text(), c.message.chat.id, c.message.message_id,
                reply_markup=_case_menu_kb(), disable_web_page_preview=True
            )
        except Exception:
            pass
        bot.answer_callback_query(c.id)
        return

    if c.data.startswith("ore"):
        try:
            rest = c.data[3:]  # e.g. "5_12"
            gid_s, cell_s = rest.split("_")
            gid = int(gid_s)
            cell = int(cell_s)
        except Exception:
            bot.answer_callback_query(c.id)
            return
        if gid not in ore_events:
            bot.answer_callback_query(c.id, "⌛ Событие уже закончилось")
            return
        g = ore_events[gid]
        if cell in g["claimed"]:
            bot.answer_callback_query(c.id, "Уже забрато")
            return
        get_user(uid, user)
        val = g["cells"][cell]
        add(uid, val)
        g["claimed"][cell] = nick(user)
        try:
            bot.edit_message_text(
                _ore_text(g), c.message.chat.id, c.message.message_id,
                reply_markup=_ore_kb(gid, g)
            )
        except Exception:
            pass
        bot.answer_callback_query(c.id, f"💰 +{fmt(val)} ChibCoin!")
        return

    bot.answer_callback_query(c.id, "Это не твоя игра")

def register_commands():
    public_cmds = [
        types.BotCommand("b",       "Показать баланс"),
        types.BotCommand("bonus",   "Ежедневный бонус (5000)"),
        types.BotCommand("p",       "Перевод: /p <id> <сумма> или ответом /p <сумма>"),
        types.BotCommand("top",     "Топ-10 по балансу"),
        types.BotCommand("slots",   "Слоты — /slots <ставка>"),
        types.BotCommand("mines",   "Мины — /mines <ставка>"),
        types.BotCommand("joker",   "Джокер — /joker <ставка>"),
        types.BotCommand("tami",    "TAMI"),
        types.BotCommand("onl",     "Дуэль 1 на 1 — /onl <ставка>"),
        types.BotCommand("duel",    "Стрелковая дуэль — /duel <ставка>"),
        types.BotCommand("cub",     "Кубик — /cub <1-6> <ставка>"),
        types.BotCommand("rul",     "Рулетка — /rul <0-100> <ставка>"),
        types.BotCommand("clr",       "Поставить на рулетку — /clr к|ч|7|1-7 <ставка>"),
        types.BotCommand("clrgo",     "Крутить рулетку"),
        types.BotCommand("clrcancel", "Отменить ставки рулетки (возврат монет)"),
        types.BotCommand("gpt",       "Спросить AI — /gpt <вопрос>"),
        types.BotCommand("math",      "Математика — реши пример за 20 сек"),
        types.BotCommand("clan",    "Список кланов"),
        types.BotCommand("clandep", "Внести в казну клана"),
        types.BotCommand("clanw",   "Снять из казны клана (лидер)"),
        types.BotCommand("clanjoin","Вступить в клан"),
        types.BotCommand("clanleave","Покинуть клан"),
        types.BotCommand("clandel",  "Распустить клан (лидер)"),
        types.BotCommand("clanlist", "Участники твоего клана"),
        types.BotCommand("clankick", "Исключить из клана — /clankick <ID>"),
        types.BotCommand("hist",         "История переводов — /hist [кол-во]"),
        types.BotCommand("takeb",        "Забрать BTC у пользователя — /takeb <кол-во>"),
        types.BotCommand("promocreate",  "Создать промокод — /promocreate <код> <награда> <кол-во>"),
        types.BotCommand("promodelete",  "Удалить промокод — /promodelete <код>"),
        types.BotCommand("bit",     "Курс биткоина"),
        types.BotCommand("bitp",    "Купить BTC — /bitp <кол-во>"),
        types.BotCommand("bits",    "Продать BTC — /bits <кол-во>"),
        types.BotCommand("miner",   "Майнинг ферма"),
        types.BotCommand("jobs",    "Список работ"),
        types.BotCommand("jobmin",  "Работа: шахтёр"),
        types.BotCommand("sellore", "Сдать всю руду"),
        types.BotCommand("hentai",  "🍙"),
        types.BotCommand("event",   "Следующее событие"),
        types.BotCommand("case",    "Открыть кейс"),
    ]
    owner_cmds = public_cmds + [
        types.BotCommand("give",    "Выдать монеты пользователю"),
        types.BotCommand("take",    "Забрать монеты у пользователя"),
        types.BotCommand("ls",      "Отправить сообщение в LS чат"),
        types.BotCommand("boton",   "Включить бота"),
        types.BotCommand("botoff",  "Выключить бота — /botoff <время>"),
    ]
    try:
        bot.set_my_commands(public_cmds, scope=types.BotCommandScopeDefault())
        bot.set_my_commands(owner_cmds,  scope=types.BotCommandScopeChat(OWNER_ID))
    except Exception as e:
        print("set_my_commands failed:", e)

register_commands()
keep_alive()
print("Бот запущен...")
bot.infinity_polling()
