import random
import re
from datetime import date, timedelta

import telebot
from apscheduler.schedulers.background import BackgroundScheduler
from telebot import types

import db
from nlp import lemma

TOKEN = "9122522145:AAELDbhjZJCqcy3kUSQnKCMkaI7F9pJfjvs"
bot = telebot.TeleBot(TOKEN)

db.create_tables()

MENU_BUTTON = "Главное меню"


# =====================================================================
#  Вспомогательные функции: числа, слова, тексты
# =====================================================================

def money(x):
    # 5.0 -> "5", 0.714 -> "0.71"
    x = round(x, 2)
    if x == int(x):
        return str(int(x))
    return str(x)


def days_word(n):
    # 1 день, 2 дня, 5 дней
    if n % 100 in [11, 12, 13, 14]:
        word = "дней"
    elif n % 10 == 1:
        word = "день"
    elif n % 10 in [2, 3, 4]:
        word = "дня"
    else:
        word = "дней"
    return f"{n} {word}"


def short_date(text):
    return date.fromisoformat(text).strftime("%d.%m")


# сумма: 300, 3.50, 3,5, 1 000, 1.000 (точка с тремя цифрами после неё это тысячи), 1 000,50
AMOUNT_PATTERN = re.compile(
    r"\d{1,3}(?:[ \u00a0]\d{3})+(?:[.,]\d{1,2})?(?!\d)"
    r"|\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?(?!\d)"
    r"|\d+(?:[.,]\d+)?"
)


def to_number(text):
    # превращает запись суммы в число: "1 000" -> 1000, "1.000" -> 1000, "3,5" -> 3.5
    s = text.replace("\u00a0", "").replace(" ", "")
    if "," in s and "." in s:
        last = max(s.rfind(","), s.rfind("."))
        s = s[:last].replace(",", "").replace(".", "") + "." + s[last + 1:]
    elif "," in s or "." in s:
        sep = "," if "," in s else "."
        parts = s.split(sep)
        if len(parts) > 2 or (len(parts[-1]) == 3 and parts[0] != "0"):
            s = "".join(parts)
        else:
            s = parts[0] + "." + parts[1]
    return float(s)


def parse_plain_amount(text):
    # сообщение должно быть только суммой (можно с «руб.»): "300", "1 000", "300 рублей"
    s = text.lower().strip()
    s = re.sub(r"\s*(?:руб\w*\.?|р\.?|byn|br)$", "", s).strip()
    if AMOUNT_PATTERN.fullmatch(s) is None:
        return None
    return to_number(s)


def parse_expense(text):
    # из текста "кофе 150 рублей" достаёт сумму и описание
    found = AMOUNT_PATTERN.search(text)
    if found is None:
        return None, []
    amount = to_number(found.group())
    rest = (text[:found.start()] + " " + text[found.end():]).lower()
    words = re.findall(r"[а-яёa-z]+", rest)
    skip = ["руб", "рублей", "рубля", "рубль", "р", "byn", "br"]
    words = [w for w in words if w not in skip]
    return amount, words


def text_of(message):
    # текст сообщения (если прислали картинку или стикер, будет пустая строка)
    if message.text is None:
        return ""
    return message.text


def is_command(message):
    # команда или кнопка «Главное меню»: такие сообщения не считаются ответом на вопрос
    text = text_of(message)
    return text.startswith("/") or text == MENU_BUTTON


# =====================================================================
#  Пользователь, тон, шаблоны
# =====================================================================

def ensure_user(user_id):
    con = db.connect()
    cur = con.cursor()
    cur.execute(
        "INSERT OR IGNORE INTO user (id_user, reg_date) VALUES (?, ?)",
        (user_id, str(date.today())),
    )
    con.commit()
    con.close()


def get_tone(user_id):
    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT t.name FROM user u JOIN tone t ON t.id_tone = u.id_tone WHERE u.id_user = ?", (user_id,))
    row = cur.fetchone()
    con.close()
    if row is None:
        return "мягкий"
    return row[0]


def set_tone(user_id, tone):
    con = db.connect()
    cur = con.cursor()
    cur.execute(
        "UPDATE user SET id_tone = (SELECT id_tone FROM tone WHERE name = ?) WHERE id_user = ?",
        (tone, user_id),
    )
    con.commit()
    con.close()


def show_daily(user_id):
    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT show_daily_limit FROM user WHERE id_user = ?", (user_id,))
    row = cur.fetchone()
    con.close()
    return row is not None and row[0] == 1


LAST_PHRASE = {}


def pick_template(cur, kind, tone, user_id=None):
    # берёт случайный вариант текста, но не такой же, как в прошлый раз для этого пользователя
    cur.execute(
        "SELECT m.text FROM message_template m "
        "JOIN message_kind k ON k.id_kind = m.id_kind "
        "JOIN tone t ON t.id_tone = m.id_tone "
        "WHERE k.code = ? AND t.name = ?",
        (kind, tone),
    )
    texts = [row[0] for row in cur.fetchall()]
    if len(texts) == 0:
        return None
    if len(texts) > 1 and LAST_PHRASE.get(user_id) in texts:
        texts.remove(LAST_PHRASE[user_id])
    text = random.choice(texts)
    LAST_PHRASE[user_id] = text
    return text


# =====================================================================
#  Периоды и подсчёты
# =====================================================================

def latest_period(user_id):
    # (id, бюджет, дата начала, дата окончания, итог отправлен)
    con = db.connect()
    cur = con.cursor()
    cur.execute(
        "SELECT id_period, budget, start_date, end_date, summary_sent FROM period "
        "WHERE id_user = ? ORDER BY id_period DESC LIMIT 1",
        (user_id,),
    )
    row = cur.fetchone()
    con.close()
    return row


def active_period(user_id):
    # период, который идёт сейчас (итог не отправлен и дата окончания не прошла)
    period = latest_period(user_id)
    if period is not None and period[4] == 0 and date.fromisoformat(period[3]) >= date.today():
        return period
    return None


def ended_period(user_id):
    # период, который закончился, но итог ещё не получен
    period = latest_period(user_id)
    if period is not None and period[4] == 0 and date.fromisoformat(period[3]) < date.today():
        return period
    return None


def spent_in_period(id_period):
    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT COALESCE(SUM(amount), 0) FROM expense WHERE id_period = ?", (id_period,))
    spent = cur.fetchone()[0]
    con.close()
    return spent


def get_stats(id_period, budget, end_date):
    # остаток бюджета и среднее на оставшиеся дни
    remaining = budget - spent_in_period(id_period)
    days_left = (date.fromisoformat(end_date) - date.today()).days
    if days_left < 1:
        days_left = 1
    return remaining, remaining / days_left


def daily_info(id_period):
    # дневной лимит на сегодня = (остаток на начало дня) / (оставшиеся дни, считая сегодня)
    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT budget, end_date FROM period WHERE id_period = ?", (id_period,))
    budget, end_date = cur.fetchone()
    cur.execute("SELECT COALESCE(SUM(amount), 0) FROM expense WHERE id_period = ?", (id_period,))
    total = cur.fetchone()[0]
    cur.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM expense WHERE id_period = ? AND created = ?",
        (id_period, str(date.today())),
    )
    today_spent = cur.fetchone()[0]
    con.close()

    days_left = (date.fromisoformat(end_date) - date.today()).days
    if days_left < 1:
        days_left = 1
    limit_today = (budget - (total - today_spent)) / days_left
    return {
        "budget": budget,
        "remaining": budget - total,
        "days_left": days_left,
        "limit_today": limit_today,
        "spent_today": today_spent,
        "left_today": limit_today - today_spent,
    }


def status_text(user_id, id_period):
    # остаток и (если включён) дневной лимит: показываются всегда вместе
    info = daily_info(id_period)
    text = f"Остаток: {money(info['remaining'])} руб."
    if show_daily(user_id):
        text += f"\nДневной лимит: {money(max(info['limit_today'], 0))} руб."
        if info["left_today"] >= 0:
            text += f", осталось на сегодня: {money(info['left_today'])} руб."
        else:
            text += f", на сегодня перерасход: {money(-info['left_today'])} руб."
    return text


def categories_for(user_id):
    # общие категории и собственные категории пользователя; «Другое» всегда последняя
    con = db.connect()
    cur = con.cursor()
    cur.execute(
        "SELECT id_category, name FROM category WHERE id_user IS NULL OR id_user = ? "
        "ORDER BY (name = 'Другое'), id_category",
        (user_id,),
    )
    rows = cur.fetchall()
    con.close()
    return rows


def find_category(user_id, words):
    # сначала личный словарь, потом общий; сначала длинные фразы («билет в кино»), потом отдельные слова
    lemmas = [lemma(w) for w in words]
    candidates = []
    for size in [3, 2, 1]:
        for i in range(len(lemmas) - size + 1):
            candidates.append(" ".join(lemmas[i:i + size]))

    con = db.connect()
    cur = con.cursor()
    result = None
    for table in ["user_word", "common_word"]:
        for w in candidates:
            if table == "user_word":
                cur.execute(
                    "SELECT c.id_category, c.name FROM user_word u "
                    "JOIN category c ON c.id_category = u.id_category "
                    "WHERE u.id_user = ? AND u.word = ?",
                    (user_id, w),
                )
            else:
                cur.execute(
                    "SELECT c.id_category, c.name FROM common_word u "
                    "JOIN category c ON c.id_category = u.id_category "
                    "WHERE u.word = ?",
                    (w,),
                )
            result = cur.fetchone()
            if result is not None:
                break
        if result is not None:
            break
    con.close()
    return result


# =====================================================================
#  Предупреждения и замечания
# =====================================================================

def limit_warning(user_id, id_period, id_category, amount):
    # замечание, если ЭТОТ расход превысил лимит категории
    tone = get_tone(user_id)
    if tone == "выключено":
        return None

    con = db.connect()
    cur = con.cursor()
    cur.execute(
        "SELECT limit_sum FROM category_limit WHERE id_user = ? AND id_category = ?",
        (user_id, id_category),
    )
    row = cur.fetchone()
    if row is None:
        con.close()
        return None
    limit = row[0]

    cur.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM expense WHERE id_period = ? AND id_category = ?",
        (id_period, id_category),
    )
    spent = cur.fetchone()[0]
    cur.execute("SELECT name FROM category WHERE id_category = ?", (id_category,))
    cat_name = cur.fetchone()[0]
    template = pick_template(cur, "limit_exceeded", tone, user_id)
    con.close()

    # предупреждаем только в момент пересечения лимита
    if template is not None and spent > limit and spent - amount <= limit:
        return template.format(category=cat_name, spent=money(spent), limit=money(limit))
    return None


def daily_limit_warning(user_id, id_period, amount):
    # сообщаем, что дневной лимит превышен и поэтому он станет меньше
    if not show_daily(user_id):
        return None
    info = daily_info(id_period)
    if info["remaining"] <= 0 or info["days_left"] <= 1:
        return None
    exceeded_now = info["spent_today"] > info["limit_today"]
    exceeded_before = info["spent_today"] - amount > info["limit_today"]
    if not exceeded_now or exceeded_before:
        return None

    days_after = info["days_left"] - 1
    new_limit = info["remaining"] / days_after
    values = {
        "limit": money(info["limit_today"]),
        "new": money(new_limit),
        "days": days_word(days_after),
    }
    tone = get_tone(user_id)
    if tone == "выключено":
        return ("Дневной лимит ({limit} руб.) на сегодня превышен. "
                "Теперь на оставшиеся {days} можно тратить по {new} руб. в день.").format(**values)
    con = db.connect()
    cur = con.cursor()
    template = pick_template(cur, "daily_exceeded", tone, user_id)
    con.close()
    if template is None:
        return None
    return template.format(**values)


def threshold_warning(user_id, id_period, amount):
    # предупреждения по остатку бюджета, которые становятся всё сильнее:
    # 30 % и 10 % (по одному разу), затем после каждого расхода: до 5 %, ниже 5 %, минус
    tone = get_tone(user_id)
    if tone == "выключено":
        return None

    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT budget, start_date, end_date, id_threshold FROM period WHERE id_period = ?", (id_period,))
    budget, start_date, end_date, last_id = cur.fetchone()
    remaining, daily = get_stats(id_period, budget, end_date)
    percent_left = remaining / budget * 100

    # учитываем, сколько дней осталось: если деньги расходуются не быстрее времени
    # (или это последний день и бюджет не превышен), ругаться не за что
    days_left = (date.fromisoformat(end_date) - date.today()).days
    if days_left < 1:
        days_left = 1
    total_days = (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days
    if total_days < 1:
        total_days = 1
    percent_time = days_left / total_days * 100

    # остаток ровно ноль: деньги закончились
    if abs(remaining) < 0.005:
        if days_left <= 1:
            kind = "zero_last"
        else:
            kind = "zero"
        template = pick_template(cur, kind, tone, user_id)
        con.close()
        if template is None:
            return None
        return template.format(days=days_word(days_left))

    if remaining >= 0 and (days_left <= 1 or percent_left >= percent_time):
        con.close()
        return None

    # самый глубокий порог (10 или 30), до которого дошёл остаток
    cur.execute("SELECT id_threshold, percent FROM threshold ORDER BY percent")
    reached = None
    for id_threshold, percent in cur.fetchall():
        if percent_left <= percent:
            reached = (id_threshold, percent)
            break
    if reached is None:
        # денег ещё больше 30 %, но, может быть, они уходят слишком быстро:
        # предупреждаем один раз, в момент, когда отставание от времени стало 20 % и больше
        percent_before = (remaining + amount) / budget * 100
        if percent_time - percent_left >= 20 and percent_time - percent_before < 20:
            template = pick_template(cur, "fast", tone, user_id)
            con.close()
            if template is None:
                return None
            return template.format(days=days_word(days_left), remaining=money(remaining))
        con.close()
        return None

    # впервые ли дошли до этого порога?
    first_time = True
    if last_id is not None:
        cur.execute("SELECT percent FROM threshold WHERE id_threshold = ?", (last_id,))
        last_percent = cur.fetchone()[0]
        if last_percent <= reached[1]:
            first_time = False
    if first_time:
        cur.execute("UPDATE period SET id_threshold = ? WHERE id_period = ?", (reached[0], id_period))
        con.commit()

    # выбираем, насколько сильное сообщение отправить
    if percent_left <= 0:
        if remaining < -budget * 0.1:
            kind = "minus_deep"
        else:
            kind = "minus"
    elif percent_left <= 5:
        kind = "low_5"
    elif percent_left <= 10:
        if first_time:
            kind = "threshold_10"
        else:
            kind = "low_10"
    else:
        if first_time:
            kind = "threshold_30"
        else:
            kind = None

    # много дней впереди, а денег уже мало: самое жёсткое сообщение после каждого расхода
    if remaining >= 0 and percent_time >= 50:
        kind = "fast_hard"

    if kind is None:
        con.close()
        return None
    template = pick_template(cur, kind, tone, user_id)
    con.close()
    if template is None:
        return None
    return template.format(
        percent=reached[1],
        left=max(round(percent_left), 0),
        remaining=money(remaining),
        over=money(-remaining),
        days=days_word(days_left),
    )


def reset_threshold_state(id_period):
    # после смены бюджета или срока пересчитываем, о каких порогах уже "предупреждали"
    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT budget, end_date FROM period WHERE id_period = ?", (id_period,))
    budget, end_date = cur.fetchone()
    remaining, daily = get_stats(id_period, budget, end_date)
    percent_left = remaining / budget * 100
    cur.execute("SELECT id_threshold, percent FROM threshold ORDER BY percent")
    new_id = None
    for id_threshold, percent in cur.fetchall():
        if percent_left <= percent:
            new_id = id_threshold
            break
    cur.execute("UPDATE period SET id_threshold = ? WHERE id_period = ?", (new_id, id_period))
    con.commit()
    con.close()


def send_warnings(chat_id, user_id, id_period, id_category, amount, new_expense=True):
    # после нового расхода: замечание по категории, по дневному лимиту, по остатку бюджета.
    # При простой смене категории у старого расхода проверяется только лимит категории
    warnings = []
    if id_category is not None:
        warnings.append(limit_warning(user_id, id_period, id_category, amount))
    if new_expense:
        warnings.append(daily_limit_warning(user_id, id_period, amount))
        warnings.append(threshold_warning(user_id, id_period, amount))
    for text in warnings:
        if text is not None:
            bot.send_message(chat_id, text)


# =====================================================================
#  Отчёты
# =====================================================================

def report_text(id_period):
    # отчёт за период: бюджет, потрачено, остаток, расходы по категориям
    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT budget, start_date, end_date FROM period WHERE id_period = ?", (id_period,))
    budget, start_date, end_date = cur.fetchone()
    cur.execute(
        "SELECT COALESCE(c.name, 'Без категории'), SUM(e.amount) FROM expense e "
        "LEFT JOIN category c ON c.id_category = e.id_category "
        "WHERE e.id_period = ? GROUP BY e.id_category ORDER BY SUM(e.amount) DESC",
        (id_period,),
    )
    rows = cur.fetchall()
    con.close()

    spent = 0
    for name, total in rows:
        spent += total
    text = f"{short_date(start_date)} – {short_date(end_date)}\n\n"
    text += f"Бюджет: {money(budget)} руб.\nПотрачено: {money(spent)} руб.\nОстаток: {money(budget - spent)} руб."
    if len(rows) > 0:
        text += "\n\nПо категориям:"
        for name, total in rows:
            text += f"\n{name}: {money(total)} руб."
    return text


def stats_report(id_period, days, title):
    # расходы текущего периода за последние days дней
    since = str(date.today() - timedelta(days=days - 1))
    con = db.connect()
    cur = con.cursor()
    cur.execute(
        "SELECT COALESCE(c.name, 'Без категории'), SUM(e.amount) FROM expense e "
        "LEFT JOIN category c ON c.id_category = e.id_category "
        "WHERE e.id_period = ? AND e.created >= ? GROUP BY e.id_category ORDER BY SUM(e.amount) DESC",
        (id_period, since),
    )
    rows = cur.fetchall()
    con.close()

    if len(rows) == 0:
        return f"{title}: расходов нет."
    total = 0
    for name, amount in rows:
        total += amount
    text = f"{title}: {money(total)} руб.\n"
    for name, amount in rows:
        text += f"\n{name}: {money(amount)} руб."
    return text


def finish_period(id_period, user_id):
    # итог периода: отчёт + замечание (если бюджет превышен) или похвала
    text = "Итоги периода\n" + report_text(id_period)

    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT budget FROM period WHERE id_period = ?", (id_period,))
    budget = cur.fetchone()[0]
    cur.execute("SELECT COALESCE(SUM(amount), 0) FROM expense WHERE id_period = ?", (id_period,))
    spent = cur.fetchone()[0]

    tone = get_tone(user_id)
    if tone != "выключено":
        if spent > budget:
            kind = "period_over"
        else:
            kind = "period_ok"
        template = pick_template(cur, kind, tone, user_id)
        if template is not None:
            text += "\n\n" + template.format(spent=money(spent), budget=money(budget))

    cur.execute("UPDATE period SET summary_sent = 1 WHERE id_period = ?", (id_period,))
    con.commit()
    con.close()

    keyboard = types.InlineKeyboardMarkup(row_width=1)
    keyboard.add(types.InlineKeyboardButton("Задать новый бюджет", callback_data="onb"))
    keyboard.add(types.InlineKeyboardButton(MENU_BUTTON, callback_data="m:main"))
    bot.send_message(user_id, text, reply_markup=keyboard)


def check_periods():
    # раз в день: отправляем итог по периодам, которые закончились
    con = db.connect()
    cur = con.cursor()
    cur.execute(
        "SELECT id_period, id_user FROM period WHERE summary_sent = 0 AND end_date < ?",
        (str(date.today()),),
    )
    rows = cur.fetchall()
    con.close()
    for id_period, user_id in rows:
        try:
            finish_period(id_period, user_id)
        except Exception as error:
            print("Не удалось отправить итог:", error)


def weekly_reports():
    # раз в неделю: отчёт за 7 дней тем, у кого идёт период
    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT DISTINCT id_user FROM period WHERE summary_sent = 0 AND end_date >= ?", (str(date.today()),))
    users = cur.fetchall()
    con.close()
    for (user_id,) in users:
        try:
            period = active_period(user_id)
            if period is not None:
                bot.send_message(user_id, stats_report(period[0], 7, "Расходы за неделю"))
        except Exception as error:
            print("Не удалось отправить отчёт:", error)


# =====================================================================
#  Кнопки и экраны
# =====================================================================

def safe_answer(call):
    # подтверждаем нажатие кнопки; если нажатие старое, Telegram вернёт ошибку, её игнорируем
    try:
        bot.answer_callback_query(call.id)
    except Exception as error:
        print("Нажатие на кнопку устарело:", error)


def remove_buttons(call):
    # убираем кнопки под сообщением; если не получилось, ничего страшного
    try:
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id)
    except Exception as error:
        print("Не удалось убрать кнопки:", error)


def kb(*rows):
    # rows: списки пар (текст кнопки, что она отправляет)
    keyboard = types.InlineKeyboardMarkup()
    for row in rows:
        keyboard.row(*[types.InlineKeyboardButton(text, callback_data=data) for text, data in row])
    return keyboard


MENU_ROW = [(MENU_BUTTON, "m:main")]


def show(call, text, keyboard=None, parse_mode=None):
    # меняем текст сообщения с кнопками (чтобы чат не засорялся); если не вышло, отправляем новое
    try:
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id,
                              reply_markup=keyboard, parse_mode=parse_mode)
    except Exception as error:
        if "not modified" in str(error):
            return
        bot.send_message(call.message.chat.id, text, reply_markup=keyboard, parse_mode=parse_mode)


def reply_menu():
    # постоянная кнопка «Главное меню» под полем ввода
    keyboard = types.ReplyKeyboardMarkup(
        resize_keyboard=True, is_persistent=True, input_field_placeholder="Напиши расход, например: кофе 3")
    keyboard.add(types.KeyboardButton(MENU_BUTTON))
    return keyboard


def cancel_keyboard(extra_buttons=None):
    # кнопка «Отмена» под вопросом (можно добавить ещё кнопки сверху)
    keyboard = types.InlineKeyboardMarkup(row_width=1)
    if extra_buttons is not None:
        keyboard.add(*extra_buttons)
    keyboard.add(types.InlineKeyboardButton("Отмена", callback_data="cancel_input"))
    return keyboard


def ask(chat_id, text, handler, *args, extra_buttons=None, with_cancel=True):
    # задаёт вопрос и ждёт ответа. Прежние ожидания сначала отменяем,
    # иначе одно сообщение обработают сразу несколько вопросов
    bot.clear_step_handler_by_chat_id(chat_id)
    if with_cancel:
        keyboard = cancel_keyboard(extra_buttons)
    else:
        keyboard = None
    msg = bot.send_message(chat_id, text, reply_markup=keyboard)
    bot.register_next_step_handler(msg, handler, *args)


GUIDE = (
    "Я «Студенческий бюджет», бот, который помогает студенту не остаться без денег до конца периода.\n\n"
    "Как пользоваться:\n"
    "• Записать расход: просто напиши сообщением, например «кофе 3» или «такси 8». "
    "Категорию я определю сама, а незнакомые слова запомню.\n"
    "• Всё остальное делается кнопками. Кнопка «Главное меню» под полем ввода всегда с тобой.\n\n"
    "Что я умею:\n"
    "• считаю остаток бюджета и дневной лимит;\n"
    "• слежу за лимитами по категориям и предупреждаю, когда деньги заканчиваются "
    "(чем меньше денег, тем сильнее я переживаю или ругаюсь, это зависит от выбранного тона);\n"
    "• показываю отчёты за день, неделю, месяц и весь период;\n"
    "• помогаю исправить или удалить расход.\n\n"
    "Команды: /menu открыть главное меню, /help эта справка."
)

BUDGET_QUESTION = "Давай начнём! Напиши сумму бюджета в рублях, например 300."


def no_period_screen(user_id):
    ended = ended_period(user_id)
    if ended is not None:
        return ("Период закончился. Получи итог, чтобы начать новый.",
                kb([("Получить итог периода", "rep:finish_yes")], MENU_ROW))
    return ("Период пока не задан. Задай бюджет, чтобы начать.",
            kb([("Задать бюджет", "onb")], MENU_ROW))


def main_menu_screen(user_id):
    period = active_period(user_id)
    if period is None:
        text, keyboard = no_period_screen(user_id)
        return "Главное меню\n\n" + text, keyboard
    id_period, budget, start_date, end_date, sent = period
    text = (f"Главное меню\n\nБюджет: {money(budget)} руб., до {short_date(end_date)}\n"
            f"{status_text(user_id, id_period)}\n\n"
            "Чтобы записать расход, напиши его сообщением, например: кофе 3")
    keyboard = kb(
        [("Мои расходы", "m:exp"), ("Отчёты", "m:rep")],
        [("Бюджет и срок", "m:bud"), ("Лимиты", "m:lim")],
        [("Категории", "m:cat"), ("Настройки", "m:set")],
        [("Справка", "m:help")],
    )
    return text, keyboard


def send_menu(chat_id, user_id):
    text, keyboard = main_menu_screen(user_id)
    bot.send_message(chat_id, text, reply_markup=keyboard)


def category_keyboard(id_expense, user_id, cancel_data):
    # кнопки со всеми категориями (общими и своими) для выбранного расхода
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    buttons = []
    for id_cat, name in categories_for(user_id):
        buttons.append(types.InlineKeyboardButton(name, callback_data=f"cat:{id_expense}:{id_cat}"))
    keyboard.add(*buttons)
    keyboard.add(types.InlineKeyboardButton("Отмена", callback_data=cancel_data))
    return keyboard


def after_expense_keyboard(id_expense):
    return kb(
        [("Отменить", f"del:{id_expense}"), ("Изменить категорию", f"chg:{id_expense}")],
        [("Изменить сумму", f"exsum:{id_expense}")],
        MENU_ROW,
    )


# ---------- экраны разделов ----------

def expenses_screen(user_id):
    period = active_period(user_id)
    if period is None:
        return no_period_screen(user_id)
    id_period = period[0]
    con = db.connect()
    cur = con.cursor()
    cur.execute(
        "SELECT id_expense, created, word, amount FROM expense WHERE id_period = ? "
        "ORDER BY id_expense DESC LIMIT 5",
        (id_period,),
    )
    rows = cur.fetchall()
    cur.execute("SELECT COUNT(*) FROM expense WHERE id_period = ? AND id_category IS NULL", (id_period,))
    pending_count = cur.fetchone()[0]
    con.close()

    if len(rows) == 0:
        return ("Мои расходы\n\nВ этом периоде расходов пока нет. Чтобы записать расход, "
                "напиши его сообщением, например: кофе 3", kb(MENU_ROW))
    keyboard_rows = []
    for id_expense, created, word, amount in rows:
        keyboard_rows.append([(f"{short_date(created)} {word}, {money(amount)} руб.", f"ex:{id_expense}")])
    if pending_count > 0:
        keyboard_rows.append([(f"Без категории ({pending_count})", "pend")])
    keyboard_rows.append(MENU_ROW)
    return ("Мои расходы\n\nПоследние 5 расходов текущего периода. "
            "Нажми на расход, чтобы изменить или удалить его:", kb(*keyboard_rows))


def get_expense(user_id, id_expense):
    # расход пользователя: (слово, сумма, дата, категория, период)
    con = db.connect()
    cur = con.cursor()
    cur.execute(
        "SELECT e.word, e.amount, e.created, c.name, e.id_period FROM expense e "
        "JOIN period p ON p.id_period = e.id_period "
        "LEFT JOIN category c ON c.id_category = e.id_category "
        "WHERE e.id_expense = ? AND p.id_user = ?",
        (id_expense, user_id),
    )
    row = cur.fetchone()
    con.close()
    return row


def expense_card_screen(user_id, id_expense):
    row = get_expense(user_id, id_expense)
    if row is None:
        return "Этот расход уже удалён.", kb([("К списку расходов", "m:exp")], MENU_ROW)
    word, amount, created, cat_name, id_period = row
    if cat_name is None:
        cat_name = "без категории"
    text = f"Расход: {word}\nСумма: {money(amount)} руб.\nКатегория: {cat_name}\nДата: {short_date(created)}"
    keyboard = kb(
        [("Изменить сумму", f"exsum:{id_expense}")],
        [("Изменить категорию", f"chg:{id_expense}")],
        [("Удалить расход", f"del:{id_expense}")],
        [("Назад к списку", "m:exp")],
    )
    return text, keyboard


def reports_screen(user_id):
    if active_period(user_id) is None:
        return no_period_screen(user_id)
    return "Отчёты\n\nЗа какой срок показать расходы?", kb(
        [("За сегодня", "rep:today"), ("За неделю", "rep:week")],
        [("За месяц", "rep:month"), ("За период", "rep:period")],
        [("Завершить период", "rep:finish")],
        MENU_ROW,
    )


def budget_screen(user_id):
    period = active_period(user_id)
    if period is None:
        return no_period_screen(user_id)
    id_period, budget, start_date, end_date, sent = period
    total_days = (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days
    text = (f"Бюджет и срок\n\nБюджет: {money(budget)} руб.\n"
            f"Потрачено: {money(spent_in_period(id_period))} руб.\n"
            f"Период: {short_date(start_date)} – {short_date(end_date)} ({days_word(total_days)})\n"
            f"{status_text(user_id, id_period)}")
    return text, kb(
        [("Изменить сумму", "bud:sum"), ("Изменить срок", "bud:days")],
        [("Начать новый период", "bud:new")],
        MENU_ROW,
    )


def limits_screen(user_id):
    con = db.connect()
    cur = con.cursor()
    cur.execute(
        "SELECT c.name, l.limit_sum FROM category_limit l "
        "JOIN category c ON c.id_category = l.id_category WHERE l.id_user = ?",
        (user_id,),
    )
    rows = cur.fetchall()
    con.close()
    if len(rows) == 0:
        text = "Лимиты по категориям\n\nЛимитов пока нет."
    else:
        text = "Лимиты по категориям\n\n"
        for name, limit_sum in rows:
            text += f"{name}: {money(limit_sum)} руб.\n"
    text += "\nВыбери категорию, чтобы задать лимит:"
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    buttons = []
    for id_cat, name in categories_for(user_id):
        buttons.append(types.InlineKeyboardButton(name, callback_data=f"lim:{id_cat}"))
    keyboard.add(*buttons)
    keyboard.add(types.InlineKeyboardButton(MENU_BUTTON, callback_data="m:main"))
    return text, keyboard


def categories_screen(user_id):
    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT id_category, name FROM category WHERE id_user = ? ORDER BY id_category", (user_id,))
    mine = cur.fetchall()
    cur.execute("SELECT name FROM category WHERE id_user IS NULL ORDER BY id_category")
    general = [row[0] for row in cur.fetchall()]
    con.close()

    text = "Категории\n\nОбщие: " + ", ".join(general) + ".\n\n"
    if len(mine) == 0:
        text += "Своих категорий пока нет. Можно добавить, например, «Питомцы» или «Хобби»."
    else:
        text += "Твои категории: " + ", ".join(name for _, name in mine) + "."
    rows = [[("Добавить категорию", "mc:add")]]
    for id_cat, name in mine:
        rows.append([(f"Удалить «{name}»", f"mc:del:{id_cat}")])
    rows.append(MENU_ROW)
    return text, kb(*rows)


def settings_screen(user_id, note=None):
    if show_daily(user_id):
        daily_text = "Дневной лимит: включён"
    else:
        daily_text = "Дневной лимит: выключен"
    text = "Настройки"
    if note is not None:
        text = note + "\n\n" + text
    return text, kb(
        [(f"Тон сообщений: {get_tone(user_id)}", "set:tone")],
        [(daily_text, "set:daily")],
        [("Удалить все данные", "set:reset")],
        MENU_ROW,
    )


def tone_screen(user_id):
    tone = get_tone(user_id)
    def label(name, title):
        return ("✓ " if tone == name else "") + title
    text = (f"Сейчас включён тон: <b>{tone}</b>\n\nВыбери тон сообщений:\n"
            "• Мягкий: добрый, переживает и просит быть аккуратнее\n"
            "• Строгий: злой, с насмешками и упрёками\n"
            "• Выключено: без замечаний и предупреждений")
    keyboard = kb(
        [(label("мягкий", "Мягкий"), "tone:мягкий"), (label("строгий", "Строгий"), "tone:строгий")],
        [(label("выключено", "Выключить"), "tone:выключено")],
        [("Назад", "m:set")],
    )
    return text, keyboard


# =====================================================================
#  Команды (их всего три) и кнопка «Главное меню»
# =====================================================================

@bot.message_handler(commands=["start"])
def start(message):
    user_id = message.from_user.id
    ensure_user(user_id)
    bot.clear_step_handler_by_chat_id(message.chat.id)
    bot.send_message(
        message.chat.id,
        "Привет! Я «Студенческий бюджет». Кнопка «Главное меню» внизу всегда с тобой, "
        "а расходы можно просто писать сообщением, например: кофе 3.",
        reply_markup=reply_menu(),
    )
    if active_period(user_id) is not None:
        send_menu(message.chat.id, user_id)
    else:
        ask(message.chat.id, BUDGET_QUESTION, get_budget, False, with_cancel=False)


@bot.message_handler(commands=["menu"])
def menu_command(message):
    ensure_user(message.from_user.id)
    send_menu(message.chat.id, message.from_user.id)


@bot.message_handler(commands=["help"])
def help_command(message):
    bot.send_message(message.chat.id, GUIDE, reply_markup=kb(MENU_ROW))


@bot.message_handler(func=lambda m: m.text == MENU_BUTTON)
def menu_button(message):
    ensure_user(message.from_user.id)
    bot.clear_step_handler_by_chat_id(message.chat.id)
    send_menu(message.chat.id, message.from_user.id)


@bot.message_handler(func=lambda m: text_of(m).startswith("/"))
def unknown_command(message):
    bot.send_message(
        message.chat.id,
        "Такой команды нет. Всё управление через кнопки главного меню.",
        reply_markup=kb(MENU_ROW),
    )


# =====================================================================
#  Задание бюджета и срока (первый запуск и новый период)
# =====================================================================

def start_onboarding(chat_id, cancelable):
    ask(chat_id, BUDGET_QUESTION, get_budget, cancelable, with_cancel=cancelable)


def get_budget(message, cancelable):
    if is_command(message):
        bot.process_new_messages([message])
        return
    budget = parse_plain_amount(text_of(message))
    if budget is None or budget <= 0:
        ask(message.chat.id, "Сначала нужно задать бюджет. Напиши только сумму в рублях, например 300.",
            get_budget, cancelable, with_cancel=cancelable)
        return
    ask(message.chat.id, "Отлично! На сколько дней? Например: 20 дней", get_days, budget, cancelable,
        with_cancel=cancelable)


def get_days(message, budget, cancelable):
    if is_command(message):
        bot.process_new_messages([message])
        return
    try:
        days = int(text_of(message).split()[0])
        if days <= 0:
            raise ValueError
    except (ValueError, IndexError):
        ask(message.chat.id, "Напиши, на сколько дней задан бюджет, например: 20 дней.",
            get_days, budget, cancelable, with_cancel=cancelable)
        return

    user_id = message.from_user.id
    start_date = date.today()
    end_date = start_date + timedelta(days=days)

    con = db.connect()
    cur = con.cursor()
    # прежние открытые периоды закрываем, чтобы расходы шли только в новый
    cur.execute("UPDATE period SET summary_sent = 1 WHERE id_user = ? AND summary_sent = 0", (user_id,))
    cur.execute(
        "INSERT INTO period (id_user, budget, start_date, end_date) VALUES (?, ?, ?, ?)",
        (user_id, budget, str(start_date), str(end_date)),
    )
    con.commit()
    id_period = cur.lastrowid
    con.close()

    bot.send_message(
        message.chat.id,
        f"Готово! Бюджет {money(budget)} руб. на {days_word(days)}.\n"
        f"{status_text(user_id, id_period)}\n\n"
        "Теперь можешь записывать расходы: просто напиши, на что ушли деньги и сколько, "
        "например: кофе 3 или такси 8.",
        reply_markup=kb(MENU_ROW),
    )


# =====================================================================
#  Запись расхода сообщением
# =====================================================================

@bot.message_handler(content_types=["text"])
def add_expense(message):
    user_id = message.from_user.id
    ensure_user(user_id)

    period = active_period(user_id)
    if period is None:
        text, keyboard = no_period_screen(user_id)
        bot.send_message(message.chat.id, text, reply_markup=keyboard)
        return
    id_period = period[0]

    amount, words = parse_expense(message.text)
    if amount is None:
        bot.send_message(message.chat.id, "Не вижу суммы. Напиши расход так: кофе 3", reply_markup=kb(MENU_ROW))
        return
    if len(words) == 0:
        bot.send_message(message.chat.id, "На что ушли деньги? Напиши так: кофе 3", reply_markup=kb(MENU_ROW))
        return

    description = " ".join(words)
    category = find_category(user_id, words)

    con = db.connect()
    cur = con.cursor()
    if category is not None:
        cur.execute(
            "INSERT INTO expense (id_period, id_category, word, amount, created) VALUES (?, ?, ?, ?, ?)",
            (id_period, category[0], description, amount, str(date.today())),
        )
    else:
        # категория неизвестна: сохраняем расход без категории и спрашиваем
        cur.execute(
            "INSERT INTO expense (id_period, word, amount, created) VALUES (?, ?, ?, ?)",
            (id_period, description, amount, str(date.today())),
        )
    id_expense = cur.lastrowid
    con.commit()
    con.close()

    if category is not None:
        text = (f"Готово! Записан расход: {money(amount)} руб., «{category[1]}».\n"
                f"{status_text(user_id, id_period)}")
        bot.send_message(message.chat.id, text, reply_markup=after_expense_keyboard(id_expense))
        send_warnings(message.chat.id, user_id, id_period, category[0], amount)
        return

    bot.send_message(
        message.chat.id,
        f"Хм, слово «{words[0]}» я пока не знаю. К какой категории отнести расход?",
        reply_markup=category_keyboard(id_expense, user_id, "catcancel"),
    )


def choose_category(call, id_expense, id_category):
    user_id = call.from_user.id
    row = get_expense(user_id, id_expense)
    if row is None:
        show(call, "Этот расход уже удалён.", kb([("К списку расходов", "m:exp")], MENU_ROW))
        return
    word, amount, created, old_cat_name, id_period = row

    con = db.connect()
    cur = con.cursor()
    cur.execute(
        "SELECT name FROM category WHERE id_category = ? AND (id_user IS NULL OR id_user = ?)",
        (id_category, user_id),
    )
    found = cur.fetchone()
    if found is None:
        con.close()
        show(call, "Такой категории уже нет.", kb([("К списку расходов", "m:exp")], MENU_ROW))
        return
    cat_name = found[0]
    cur.execute("UPDATE expense SET id_category = ? WHERE id_expense = ?", (id_category, id_expense))

    # запоминаем слово в личном словаре пользователя
    first = lemma(word.split()[0])
    cur.execute("SELECT 1 FROM user_word WHERE id_user = ? AND word = ?", (user_id, first))
    if cur.fetchone() is None:
        cur.execute(
            "INSERT INTO user_word (id_user, id_category, word) VALUES (?, ?, ?)",
            (user_id, id_category, first),
        )
    else:
        cur.execute(
            "UPDATE user_word SET id_category = ? WHERE id_user = ? AND word = ?",
            (id_category, user_id, first),
        )
    con.commit()
    con.close()

    status = status_text(user_id, id_period)
    if old_cat_name is None:
        text = (f"Принято: «{first}» теперь в «{cat_name}».\n"
                f"Расход: {money(amount)} руб.\n{status}")
    else:
        text = f"Готово! Категория изменена: «{first}» теперь в «{cat_name}»."
    show(call, text, kb([("К списку расходов", "m:exp")], MENU_ROW))

    # замечания и предупреждения только для нового расхода (не при смене категории)
    send_warnings(call.message.chat.id, user_id, id_period, id_category, amount,
                  new_expense=(old_cat_name is None))


# =====================================================================
#  Ответы на вопросы (ввод суммы, срока, лимита, названия)
# =====================================================================

def save_amount(message, id_expense):
    if is_command(message):
        bot.process_new_messages([message])
        return
    user_id = message.from_user.id
    amount = parse_plain_amount(text_of(message))
    if amount is None or amount <= 0:
        ask(message.chat.id, "Нужно число больше нуля, например 5. Попробуй ещё раз.", save_amount, id_expense)
        return
    row = get_expense(user_id, id_expense)
    if row is None:
        bot.send_message(message.chat.id, "Этот расход уже удалён.", reply_markup=kb(MENU_ROW))
        return
    word, old_amount, created, cat_name, id_period = row
    con = db.connect()
    cur = con.cursor()
    cur.execute("UPDATE expense SET amount = ? WHERE id_expense = ?", (amount, id_expense))
    con.commit()
    con.close()
    bot.send_message(
        message.chat.id,
        f"Готово! Сумма изменена: {word}, {money(amount)} руб.\n{status_text(user_id, id_period)}",
        reply_markup=kb([("К списку расходов", "m:exp")], MENU_ROW),
    )


def period_changed_text(user_id, id_period):
    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT budget, start_date, end_date FROM period WHERE id_period = ?", (id_period,))
    budget, start_date, end_date = cur.fetchone()
    con.close()
    total_days = (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days
    return (f"Готово! Бюджет: {money(budget)} руб. на {days_word(total_days)} (до {short_date(end_date)}).\n"
            f"Потрачено: {money(spent_in_period(id_period))} руб.\n{status_text(user_id, id_period)}")


def save_budget(message, id_period):
    if is_command(message):
        bot.process_new_messages([message])
        return
    budget = parse_plain_amount(text_of(message))
    if budget is None or budget <= 0:
        ask(message.chat.id, "Нужно число больше нуля, например 300. Попробуй ещё раз.", save_budget, id_period)
        return
    spent = spent_in_period(id_period)
    if budget < spent:
        ask(message.chat.id,
            f"Уже потрачено {money(spent)} руб., а бюджет это общая сумма на весь период, вместе с потраченным. "
            f"Напиши сумму не меньше {money(spent)}.",
            save_budget, id_period)
        return
    con = db.connect()
    cur = con.cursor()
    cur.execute("UPDATE period SET budget = ? WHERE id_period = ?", (budget, id_period))
    con.commit()
    con.close()
    reset_threshold_state(id_period)
    bot.send_message(message.chat.id, period_changed_text(message.from_user.id, id_period),
                     reply_markup=kb([("Бюджет и срок", "m:bud")], MENU_ROW))


def save_days(message, id_period):
    if is_command(message):
        bot.process_new_messages([message])
        return
    try:
        days = int(text_of(message).split()[0])
        if days <= 0:
            raise ValueError
    except (ValueError, IndexError):
        ask(message.chat.id, "Напиши число дней, например: 30. Попробуй ещё раз.", save_days, id_period)
        return

    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT start_date FROM period WHERE id_period = ?", (id_period,))
    start_date = date.fromisoformat(cur.fetchone()[0])
    new_end = start_date + timedelta(days=days)
    if new_end < date.today():
        con.close()
        ask(message.chat.id,
            f"Такой срок уже прошёл: период начался {short_date(str(start_date))}. Напиши большее число дней.",
            save_days, id_period)
        return
    cur.execute("UPDATE period SET end_date = ? WHERE id_period = ?", (str(new_end), id_period))
    con.commit()
    con.close()
    reset_threshold_state(id_period)
    bot.send_message(message.chat.id, period_changed_text(message.from_user.id, id_period),
                     reply_markup=kb([("Бюджет и срок", "m:bud")], MENU_ROW))


def save_limit(message, id_category, cat_name):
    if is_command(message):
        bot.process_new_messages([message])
        return
    limit = parse_plain_amount(text_of(message))
    if limit is None or limit <= 0:
        ask(message.chat.id,
            "Нужно число больше нуля, например 30. Чтобы убрать лимит, нажми кнопку «Убрать лимит».",
            save_limit, id_category, cat_name,
            extra_buttons=[types.InlineKeyboardButton("Убрать лимит", callback_data=f"limdel:{id_category}")])
        return
    user_id = message.from_user.id
    con = db.connect()
    cur = con.cursor()
    cur.execute("DELETE FROM category_limit WHERE id_user = ? AND id_category = ?", (user_id, id_category))
    cur.execute(
        "INSERT INTO category_limit (id_user, id_category, limit_sum) VALUES (?, ?, ?)",
        (user_id, id_category, limit),
    )
    con.commit()
    con.close()
    bot.send_message(message.chat.id, f"Готово! Лимит на «{cat_name}»: {money(limit)} руб.",
                     reply_markup=kb([("К лимитам", "m:lim")], MENU_ROW))


def save_category_name(message):
    if is_command(message):
        bot.process_new_messages([message])
        return
    user_id = message.from_user.id
    name = text_of(message).strip()

    con = db.connect()
    cur = con.cursor()
    cur.execute("SELECT COUNT(*) FROM category WHERE id_user = ?", (user_id,))
    own_count = cur.fetchone()[0]
    con.close()
    existing = categories_for(user_id)

    problem = None
    if len(name) < 2 or len(name) > 30 or not any(ch.isalpha() for ch in name):
        problem = "Название должно быть от 2 до 30 символов и содержать буквы."
    elif name.lower() in [n.lower() for _, n in existing]:
        problem = "Такая категория уже есть."
    elif own_count >= 10:
        problem = "Можно создать не больше 10 своих категорий."
    if problem is not None:
        ask(message.chat.id, problem + " Попробуй ещё раз.", save_category_name)
        return

    name = name[0].upper() + name[1:]
    con = db.connect()
    cur = con.cursor()
    cur.execute("INSERT INTO category (name, id_user) VALUES (?, ?)", (name, user_id))
    con.commit()
    con.close()
    bot.send_message(
        message.chat.id,
        f"Готово! Категория «{name}» добавлена. Теперь её можно выбирать для расходов и лимитов.",
        reply_markup=kb([("К категориям", "m:cat")], MENU_ROW),
    )


# =====================================================================
#  Нажатия на кнопки
# =====================================================================

@bot.callback_query_handler(func=lambda call: True)
def on_callback(call):
    data = call.data
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    ensure_user(user_id)
    safe_answer(call)

    # ----- разделы главного меню -----
    if data == "m:main":
        show(call, *main_menu_screen(user_id))
    elif data == "m:exp":
        show(call, *expenses_screen(user_id))
    elif data == "m:rep":
        show(call, *reports_screen(user_id))
    elif data == "m:bud":
        show(call, *budget_screen(user_id))
    elif data == "m:lim":
        show(call, *limits_screen(user_id))
    elif data == "m:cat":
        show(call, *categories_screen(user_id))
    elif data == "m:set":
        show(call, *settings_screen(user_id))
    elif data == "m:help":
        show(call, GUIDE, kb(MENU_ROW))
    elif data == "onb":
        remove_buttons(call)
        start_onboarding(chat_id, False)
    elif data == "cancel_input":
        bot.clear_step_handler_by_chat_id(chat_id)
        show(call, *main_menu_screen(user_id))

    # ----- расходы -----
    elif data.startswith("ex:"):
        show(call, *expense_card_screen(user_id, int(data.split(":")[1])))
    elif data.startswith("exsum:"):
        id_expense = int(data.split(":")[1])
        row = get_expense(user_id, id_expense)
        remove_buttons(call)
        if row is None:
            bot.send_message(chat_id, "Этот расход уже удалён.", reply_markup=kb(MENU_ROW))
        else:
            ask(chat_id, f"Сейчас: {row[0]}, {money(row[1])} руб. Напиши новую сумму.", save_amount, id_expense)
    elif data.startswith("chg:"):
        id_expense = int(data.split(":")[1])
        show(call, "Выбери новую категорию:", category_keyboard(id_expense, user_id, f"ex:{id_expense}"))
    elif data.startswith("del:"):
        id_expense = int(data.split(":")[1])
        row = get_expense(user_id, id_expense)
        if row is None:
            show(call, "Этот расход уже удалён.", kb([("К списку расходов", "m:exp")], MENU_ROW))
        else:
            con = db.connect()
            cur = con.cursor()
            cur.execute("DELETE FROM expense WHERE id_expense = ?", (id_expense,))
            con.commit()
            con.close()
            show(call, f"Расход удалён.\n{status_text(user_id, row[4])}",
                 kb([("К списку расходов", "m:exp")], MENU_ROW))
    elif data.startswith("cat:"):
        parts = data.split(":")
        choose_category(call, int(parts[1]), int(parts[2]))
    elif data == "catcancel":
        show(call, "Хорошо, расход остался без категории. Выбрать её можно позже: "
                   "Мои расходы, кнопка «Без категории».", kb([("Мои расходы", "m:exp")], MENU_ROW))
    elif data == "pend":
        period = active_period(user_id)
        if period is None:
            show(call, *no_period_screen(user_id))
            return
        con = db.connect()
        cur = con.cursor()
        cur.execute(
            "SELECT id_expense, word, amount FROM expense WHERE id_period = ? AND id_category IS NULL "
            "ORDER BY id_expense LIMIT 1",
            (period[0],),
        )
        row = cur.fetchone()
        con.close()
        if row is None:
            show(call, "Все расходы с категориями.", kb([("Мои расходы", "m:exp")], MENU_ROW))
        else:
            show(call, f"Расход без категории: {row[1]}, {money(row[2])} руб. К какой категории его отнести?",
                 category_keyboard(row[0], user_id, "m:exp"))

    # ----- отчёты -----
    elif data.startswith("rep:"):
        action = data.split(":")[1]
        period = active_period(user_id)
        if action == "finish_yes":
            period = period or ended_period(user_id)
            if period is None:
                show(call, *no_period_screen(user_id))
            else:
                show(call, "Период завершён. Итог ниже.")
                finish_period(period[0], user_id)
        elif period is None:
            show(call, *no_period_screen(user_id))
        elif action == "finish":
            show(call, "Завершить текущий период и получить итог? После этого нужно будет задать новый бюджет.",
                 kb([("Да, завершить", "rep:finish_yes")], [("Нет", "m:rep")]))
        else:
            if action == "today":
                text = stats_report(period[0], 1, "Расходы за сегодня")
            elif action == "week":
                text = stats_report(period[0], 7, "Расходы за 7 дней")
            elif action == "month":
                text = stats_report(period[0], 30, "Расходы за 30 дней")
            else:
                text = "Отчёт за период\n" + report_text(period[0])
            show(call, text, kb([("Назад", "m:rep")], MENU_ROW))

    # ----- бюджет и срок -----
    elif data.startswith("bud:"):
        action = data.split(":")[1]
        period = active_period(user_id)
        if period is None:
            show(call, *no_period_screen(user_id))
        elif action == "sum":
            remove_buttons(call)
            ask(chat_id,
                f"Сейчас бюджет {money(period[1])} руб., из них уже потрачено {money(spent_in_period(period[0]))} руб. "
                "Напиши новую общую сумму бюджета на весь период (вместе с уже потраченным), например 300.",
                save_budget, period[0])
        elif action == "days":
            remove_buttons(call)
            total_days = (date.fromisoformat(period[3]) - date.fromisoformat(period[2])).days
            ask(chat_id,
                f"Период начался {short_date(period[2])} и рассчитан на {days_word(total_days)} "
                f"(до {short_date(period[3])}). Напиши, на сколько дней всего он должен быть рассчитан, например 30.",
                save_days, period[0])
        elif action == "new":
            show(call, "Начать новый период? Текущий период будет закрыт.",
                 kb([("Да, начать новый", "bud:new_yes")], [("Нет", "m:bud")]))
        elif action == "new_yes":
            remove_buttons(call)
            start_onboarding(chat_id, True)

    # ----- лимиты по категориям -----
    elif data.startswith("lim:"):
        id_category = int(data.split(":")[1])
        con = db.connect()
        cur = con.cursor()
        cur.execute("SELECT name FROM category WHERE id_category = ? AND (id_user IS NULL OR id_user = ?)",
                    (id_category, user_id))
        row = cur.fetchone()
        con.close()
        if row is None:
            show(call, "Такой категории уже нет.", kb([("К лимитам", "m:lim")], MENU_ROW))
            return
        remove_buttons(call)
        ask(chat_id, f"Напиши лимит на «{row[0]}» в рублях, например 30.", save_limit, id_category, row[0],
            extra_buttons=[types.InlineKeyboardButton("Убрать лимит", callback_data=f"limdel:{id_category}")])
    elif data.startswith("limdel:"):
        id_category = int(data.split(":")[1])
        bot.clear_step_handler_by_chat_id(chat_id)
        con = db.connect()
        cur = con.cursor()
        cur.execute("DELETE FROM category_limit WHERE id_user = ? AND id_category = ?", (user_id, id_category))
        cur.execute("SELECT name FROM category WHERE id_category = ?", (id_category,))
        row = cur.fetchone()
        con.commit()
        con.close()
        name = row[0] if row is not None else "категорию"
        show(call, f"Лимит на «{name}» убран.", kb([("К лимитам", "m:lim")], MENU_ROW))

    # ----- свои категории -----
    elif data.startswith("mc:"):
        parts = data.split(":")
        action = parts[1]
        if action == "add":
            remove_buttons(call)
            ask(chat_id, "Напиши название новой категории, например: Питомцы.", save_category_name)
        elif action == "del":
            id_category = int(parts[2])
            con = db.connect()
            cur = con.cursor()
            cur.execute("SELECT name FROM category WHERE id_category = ? AND id_user = ?", (id_category, user_id))
            row = cur.fetchone()
            con.close()
            if row is None:
                show(call, "Такой категории уже нет.", kb([("К категориям", "m:cat")], MENU_ROW))
            else:
                show(call, f"Удалить категорию «{row[0]}»? Расходы из неё останутся без категории, "
                           "а лимит и запомненные слова для неё удалятся.",
                     kb([("Да, удалить", f"mc:yes:{id_category}")], [("Нет, оставить", "m:cat")]))
        elif action == "yes":
            id_category = int(parts[2])
            con = db.connect()
            cur = con.cursor()
            cur.execute("SELECT name FROM category WHERE id_category = ? AND id_user = ?", (id_category, user_id))
            row = cur.fetchone()
            if row is not None:
                cur.execute("UPDATE expense SET id_category = NULL WHERE id_category = ?", (id_category,))
                cur.execute("DELETE FROM category_limit WHERE id_category = ?", (id_category,))
                cur.execute("DELETE FROM user_word WHERE id_category = ?", (id_category,))
                cur.execute("DELETE FROM category WHERE id_category = ? AND id_user = ?", (id_category, user_id))
                con.commit()
            con.close()
            if row is None:
                show(call, "Такой категории уже нет.", kb([("К категориям", "m:cat")], MENU_ROW))
            else:
                show(call, f"Категория «{row[0]}» удалена. Расходы из неё можно распределить: "
                           "Мои расходы, кнопка «Без категории».", kb([("К категориям", "m:cat")], MENU_ROW))

    # ----- настройки -----
    elif data == "set:tone":
        text, keyboard = tone_screen(user_id)
        show(call, text, keyboard, parse_mode="HTML")
    elif data == "set:daily":
        new_value = 0 if show_daily(user_id) else 1
        con = db.connect()
        cur = con.cursor()
        cur.execute("UPDATE user SET show_daily_limit = ? WHERE id_user = ?", (new_value, user_id))
        con.commit()
        con.close()
        if new_value == 1:
            note = "Готово! Дневной лимит снова включён."
        else:
            note = "Готово! Дневной лимит выключен, в сообщениях его больше не будет."
        show(call, *settings_screen(user_id, note))
    elif data == "set:reset":
        show(call, "Точно удалить все твои данные? Пропадут бюджеты, расходы, лимиты, запомненные слова "
                   "и свои категории. Отменить это нельзя.",
             kb([("Да, удалить всё", "reset:yes")], [("Нет, оставить", "m:set")]))
    elif data == "reset:yes":
        bot.clear_step_handler_by_chat_id(chat_id)
        con = db.connect()
        cur = con.cursor()
        cur.execute("DELETE FROM expense WHERE id_period IN (SELECT id_period FROM period WHERE id_user = ?)", (user_id,))
        cur.execute("DELETE FROM period WHERE id_user = ?", (user_id,))
        cur.execute("DELETE FROM category_limit WHERE id_user = ?", (user_id,))
        cur.execute("DELETE FROM user_word WHERE id_user = ?", (user_id,))
        cur.execute("DELETE FROM category WHERE id_user = ?", (user_id,))
        cur.execute("DELETE FROM user WHERE id_user = ?", (user_id,))
        con.commit()
        con.close()
        LAST_PHRASE.pop(user_id, None)
        show(call, "Все твои данные удалены. Чтобы начать заново, нажми кнопку.",
             kb([("Начать заново", "onb")]))
    elif data.startswith("tone:"):
        tone = data.split(":")[1]
        if tone in ["мягкий", "строгий", "выключено"]:
            set_tone(user_id, tone)
            if tone == "мягкий":
                note = "Тон изменён: мягкий. Буду переживать за тебя и мягко просить быть аккуратнее."
            elif tone == "строгий":
                note = "Тон изменён: строгий. Пеняй на себя: церемониться я больше не буду."
            else:
                note = "Готово! Замечания и предупреждения выключены."
            show(call, *settings_screen(user_id, note))


# =====================================================================
#  Описание бота, планировщик, запуск
# =====================================================================

# памятка, которую Telegram показывает в пустом чате до нажатия «Начать»
DESCRIPTION = (
    "Я «Студенческий бюджет». Помогаю студенту не остаться без денег до конца периода.\n\n"
    "• считаю остаток и дневной лимит\n"
    "• записываю расходы: пиши «кофе 3», категорию определю автоматически\n"
    "• слежу за лимитами и предупреждаю, когда деньги заканчиваются\n"
    "• показываю отчёты за день, неделю и весь период\n\n"
    "Всё управление через кнопки главного меню. Нажми «Начать» и задай бюджет."
)
SHORT_DESCRIPTION = "Бот для учёта расходов: считает остаток, следит за лимитами и предупреждает, когда деньги заканчиваются."

bot.set_my_description(DESCRIPTION)
bot.set_my_short_description(SHORT_DESCRIPTION)

# список команд, который Telegram показывает, когда в чате нажимаешь «/»: их всего три
bot.set_my_commands([
    types.BotCommand("start", "Начать"),
    types.BotCommand("menu", "Главное меню"),
    types.BotCommand("help", "Справка"),
])

# планировщик: итоги закончившихся периодов (каждый день в 9:00) и отчёт за неделю (по понедельникам)
scheduler = BackgroundScheduler()
scheduler.add_job(check_periods, "cron", hour=9, minute=0)
scheduler.add_job(weekly_reports, "cron", day_of_week="mon", hour=9, minute=5)
scheduler.start()
check_periods()

bot.infinity_polling()
