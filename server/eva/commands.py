import re
from datetime import datetime

from .numerals import gen_masc, gen_neut, ord_suffix

MONTHS = [
    "\u044f\u043d\u0432\u0430\u0440\u044f", "\u0444\u0435\u0432\u0440\u0430\u043b\u044f", "\u043c\u0430\u0440\u0442\u0430", "\u0430\u043f\u0440\u0435\u043b\u044f",
    "\u043c\u0430\u044f", "\u0438\u044e\u043d\u044f", "\u0438\u044e\u043b\u044f", "\u0430\u0432\u0433\u0443\u0441\u0442\u0430",
    "\u0441\u0435\u043d\u0442\u044f\u0431\u0440\u044f", "\u043e\u043a\u0442\u044f\u0431\u0440\u044f", "\u043d\u043e\u044f\u0431\u0440\u044f", "\u0434\u0435\u043a\u0430\u0431\u0440\u044f",
]
MONTHS_NOM = [
    "\u044f\u043d\u0432\u0430\u0440\u044c", "\u0444\u0435\u0432\u0440\u0430\u043b\u044c", "\u043c\u0430\u0440\u0442", "\u0430\u043f\u0440\u0435\u043b\u044c",
    "\u043c\u0430\u0439", "\u0438\u044e\u043d\u044c", "\u0438\u044e\u043b\u044c", "\u0430\u0432\u0433\u0443\u0441\u0442",
    "\u0441\u0435\u043d\u0442\u044f\u0431\u0440\u044c", "\u043e\u043a\u0442\u044f\u0431\u0440\u044c", "\u043d\u043e\u044f\u0431\u0440\u044c", "\u0434\u0435\u043a\u0430\u0431\u0440\u044c",
]
WEEKDAYS = [
    "\u043f\u043e\u043d\u0435\u0434\u0435\u043b\u044c\u043d\u0438\u043a", "\u0432\u0442\u043e\u0440\u043d\u0438\u043a", "\u0441\u0440\u0435\u0434\u0430", "\u0447\u0435\u0442\u0432\u0435\u0440\u0433",
    "\u043f\u044f\u0442\u043d\u0438\u0446\u0430", "\u0441\u0443\u0431\u0431\u043e\u0442\u0430", "\u0432\u043e\u0441\u043a\u0440\u0435\u0441\u0435\u043d\u044c\u0435",
]

HOUR_FORMS = ("\u0447\u0430\u0441", "\u0447\u0430\u0441\u0430", "\u0447\u0430\u0441\u043e\u0432")
MINUTE_FORMS = ("\u043c\u0438\u043d\u0443\u0442\u0430", "\u043c\u0438\u043d\u0443\u0442\u044b", "\u043c\u0438\u043d\u0443\u0442")


def plural(n, forms):
    n = abs(int(n)) % 100
    if 11 <= n <= 19:
        return forms[2]
    n %= 10
    if n == 1:
        return forms[0]
    if 2 <= n <= 4:
        return forms[1]
    return forms[2]


def say_time(now):
    return "\u0421\u0435\u0439\u0447\u0430\u0441 %d %s %d %s." % (
        now.hour, plural(now.hour, HOUR_FORMS), now.minute, plural(now.minute, MINUTE_FORMS)
    )


def say_date(now):
    return "Сегодня %s %s %s года, %s." % (
        gen_neut(now.day), MONTHS[now.month - 1], gen_masc(now.year), WEEKDAYS[now.weekday()],
    )


def say_date_short(now):
    """«16 декабря» → «шестнадцатого декабря» (порядковое в родительном падеже, без года)."""
    return "%s %s." % (gen_neut(now.day), MONTHS[now.month - 1])


class SimpleCommands:
    """Быстрые команды без нейросети: время, дата, поворот камеры, светодиод, стоп."""

    PEN = "\u043f\u043e\u0432\u0435\u0440\u043d"
    NAK = "\u043d\u0430\u043a\u043b\u043e\u043d"

    def __init__(self, cfg, move_lock=None):
        self.cfg = cfg
        self.pan = 90
        self.tilt = 90
        self.pan_step = 30
        self.tilt_step = 20

    def _norm(self, text):
        t = " " + text.lower().replace("\u0451", "\u0435") + " "
        t = re.sub(r"[.,!?;:]+", " ", t)
        t = re.sub(r"\s+", " ", t)
        return t.strip()

    def handle(self, text):
        t = self._norm(text)
        if not t:
            return None

        if re.fullmatch(r"(стоп|замолчи|хватит|перестань|отмена)", t):
            return "", [{"type": "stop_audio"}]

        now = datetime.now()
        if re.search(r"(который час|сколько времени|сколько время|текущее время|скажи время|\bвремя\b)", t):
            return say_time(now), []

        if re.search(r"(какой (сейчас |сегодня |текущий )?год|какой год (сейчас|идёт|идет|на дворе)|текущий год|какой сейчас год)", t):
            return "Сейчас %s год." % ord_suffix(now.year, "m"), []

        if re.search(r"(какой (сейчас |сегодня |текущий )?месяц|какой месяц (сейчас|идёт|идет)|текущий месяц|какой сейчас месяц)", t):
            return "Сейчас %s." % MONTHS_NOM[now.month - 1], []

        if re.search(r"(какой (сейчас |сегодня )?день недели|какой (сегодня|сейчас) день$)", t):
            return "Сегодня %s." % WEEKDAYS[now.weekday()], []

        if re.search(r"(какая (сейчас |сегодня )?дата|какое (сегодня |сейчас )?число|какое число (сегодня|сейчас)|текущая дата|сегодняшняя дата)", t):
            return say_date(now), []

        if re.fullmatch(r"(привет|здравствуй|здравствуйте|добрый день|доброе утро|добрый вечер)", t):
            return "\u0417\u0434\u0440\u0430\u0432\u0441\u0442\u0432\u0443\u0439\u0442\u0435! \u042f \u0415\u0432\u0430, \u0432\u0430\u0448 \u0433\u043e\u043b\u043e\u0441\u043e\u0432\u043e\u0439 \u043f\u043e\u043c\u043e\u0449\u043d\u0438\u043a. \u0421\u043b\u0443\u0448\u0430\u044e \u0432\u0430\u0441.", []

        if re.search(r"\bспасибо\b", t) and len(t.split()) <= 4:
            return "\u041f\u043e\u0436\u0430\u043b\u0443\u0439\u0441\u0442\u0430!", []

        if re.search(r"\bмигн", t):
            return "\u041c\u0438\u0433\u0430\u044e.", [{"type": "led", "r": 0, "g": 255, "b": 255, "blink": 2}]

        if re.search(r"(выключи|погаси) светодиод", t):
            return "\u0412\u044b\u043a\u043b\u044e\u0447\u0438\u043b\u0430 \u0441\u0432\u0435\u0442\u043e\u0434\u0438\u043e\u0434.", [{"type": "led", "r": 0, "g": 0, "b": 0}]

        if re.search(r"включи светодиод", t):
            return "\u0412\u043a\u043b\u044e\u0447\u0438\u043b\u0430 \u0441\u0432\u0435\u0442\u043e\u0434\u0438\u043e\u0434.", [{"type": "led", "r": 255, "g": 255, "b": 255}]

        if re.search(r"(поверн|разверн|наклони)", t):
            return self._movement(t)

        return None

    def _movement(self, t):
        new_pan, new_tilt = self.pan, self.tilt
        if re.search(r"(в центр|по центру|прямо|на место|исходное)", t):
            new_pan, new_tilt = 90, 90
            reply = "\u0412\u0435\u0440\u043d\u0443\u043b\u0430\u0441\u044c \u0432 \u0446\u0435\u043d\u0442\u0440."
        elif re.search(r"(налево|влево|левее)", t):
            new_pan = min(180, self.pan + self.pan_step)
            reply = "\u041f\u043e\u0432\u0435\u0440\u043d\u0443\u043b\u0430 \u043d\u0430\u043b\u0435\u0432\u043e."
        elif re.search(r"(направо|вправо|правее)", t):
            new_pan = max(0, self.pan - self.pan_step)
            reply = "\u041f\u043e\u0432\u0435\u0440\u043d\u0443\u043b\u0430 \u043d\u0430\u043f\u0440\u0430\u0432\u043e."
        elif re.search(r"(\u0432\u0432\u0435\u0440\u0445|\u0432\u044b\u0448\u0435|\u043f\u043e\u0434\u043d\u0438\u043c\u0438)", t):
            new_tilt = min(180, self.tilt + self.tilt_step)
            reply = "\u041f\u043e\u0434\u043d\u044f\u043b\u0430 \u043a\u0430\u043c\u0435\u0440\u0443."
        elif re.search(r"(\u0432\u043d\u0438\u0437|\u043d\u0438\u0436\u0435|\u043e\u043f\u0443\u0441\u0442\u0438)", t):
            new_tilt = max(0, self.tilt - self.tilt_step)
            reply = "\u041e\u043f\u0443\u0441\u0442\u0438\u043b\u0430 \u043a\u0430\u043c\u0435\u0440\u0443."
        else:
            return None
        self.pan, self.tilt = new_pan, new_tilt
        return reply, [{"type": "servo", "pan": new_pan, "tilt": new_tilt}]
