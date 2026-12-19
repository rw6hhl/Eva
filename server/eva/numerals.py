import re

UNITS_M = ["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
UNITS_F = ["", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
TEENS = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать",
         "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]
HUNDREDS = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот"]

SCALE_PLURAL = [None, ("тысяча", "тысячи", "тысяч"), ("миллион", "миллиона", "миллионов"), ("миллиард", "миллиарда", "миллиардов")]

ORD_M = {0: "нулевой", 1: "первый", 2: "второй", 3: "третий", 4: "четвёртый", 5: "пятый",
         6: "шестой", 7: "седьмой", 8: "восьмой", 9: "девятый"}
ORD_F = {0: "нулевая", 1: "первая", 2: "вторая", 3: "третья", 4: "четвёртая", 5: "пятая",
         6: "шестая", 7: "седьмая", 8: "восьмая", 9: "девятая"}
ORD_NEUT = {0: "нулевое", 1: "первое", 2: "второе", 3: "третье", 4: "четвёртое", 5: "пятое",
            6: "шестое", 7: "седьмое", 8: "восьмое", 9: "девятое"}
ORD_TEENS = ["десятый", "одиннадцатый", "двенадцатый", "тринадцатый", "четырнадцатый", "пятнадцатый",
             "шестнадцатый", "семнадцатый", "восемнадцатый", "девятнадцатый"]
ORD_TENS = ["", "", "двадцатый", "тридцатый", "сороковой", "пятидесятый", "шестидесятый", "семидесятый", "восьмидесятый", "девяностый"]
ORD_HUNDREDS = ["", "сотый", "двухсотый", "трёхсотый", "четырёхсотый", "пятисотый", "шестисотый", "семисотый", "восьмисотый", "девятисотый"]


def plural(n, forms):
    """Выбор формы: forms = ('час', 'часа', 'часов')."""
    n = abs(int(n)) % 100
    if 11 <= n <= 19:
        return forms[2]
    n %= 10
    if n == 1:
        return forms[0]
    if 2 <= n <= 4:
        return forms[1]
    return forms[2]


def _three(n, gender="m"):
    """0..999 прописью; gender: 'm' | 'f'."""
    words = []
    h, rest = divmod(int(n), 100)
    if h:
        words.append(HUNDREDS[h])
    if rest >= 20:
        words.append(TENS[rest // 10])
        rest %= 10
    if rest >= 10:
        words.append(TEENS[rest - 10])
        rest = 0
    if rest:
        words.append((UNITS_F if gender == "f" else UNITS_M)[rest])
    return [w for w in words if w]


def int_to_words(n, gender="m"):
    """Целое число прописью: 17 → «семнадцать», 2026 → «две тысячи двадцать шесть», 2 (ж.р.) → «две»."""
    n = int(n)
    if n < 0:
        return "минус " + int_to_words(-n, gender)
    if n == 0:
        return "ноль"
    groups = []
    while n > 0:
        groups.append(n % 1000)
        n //= 1000
    out = []
    for idx in range(len(groups) - 1, -1, -1):
        g = groups[idx]
        if g == 0:
            continue
        if idx == 1:
            gend = "f"
        elif idx == 0:
            gend = gender
        else:
            gend = "m"
        out.extend(_three(g, gend))
        if idx > 0:
            out.append(plural(g, SCALE_PLURAL[idx]))
    return " ".join(out)


def ord_suffix(n, gender="m"):
    """Порядковое числительное: 26 → «двадцать шестой»; gender='f' → «шестая»; удобно склонять по окончанию."""
    n = int(n)
    if n < 0:
        return "минус " + ord_suffix(-n, gender)
    if n < 10:
        return {"m": ORD_M, "f": ORD_F, "n": ORD_NEUT}.get(gender, ORD_M)[n]
    if n < 20:
        return ORD_TEENS[n - 10]
    if n < 100:
        tens, unit = divmod(n, 10)
        if unit == 0:
            return ORD_TENS[tens]
        return TENS[tens] + " " + ORD_M[unit]
    if n < 1000:
        h, rest = divmod(n, 100)
        if rest == 0:
            return ORD_HUNDREDS[h]
        return HUNDREDS[h] + " " + ord_suffix(rest, "m")
    thousands = n // 1000
    rest = n % 1000
    if thousands == 1:
        head = "одна тысяча"
    else:
        head = int_to_words(thousands, "f") + " " + plural(thousands, SCALE_PLURAL[1])
    if rest == 0:
        return "тысячный" if thousands == 1 else (head + " тысячный")
    return head + " " + ord_suffix(rest, "m")


def gen_masc(n):
    """Родительный падеж: 2026 → «две тысячи двадцать шестого»."""
    o = ord_suffix(n, "m")
    if o.endswith(("ый", "ой")):
        return o[:-2] + "ого"
    if o.endswith("ий"):
        return o[:-2] + "ьего"
    return o


def gen_neut(n):
    """Средний род: 19 → «девятнадцатое», 3 → «третье»."""
    o = ord_suffix(n, "m")
    if o.endswith(("ый", "ой")):
        return o[:-2] + "ое"
    if o.endswith("ий"):
        return o[:-2] + "ье"
    return o


def gen_fem(n):
    """Женский род: 1 → «первая», 3 → «третья»."""
    return ord_suffix(n, "f")


def decimal_to_words(tok):
    """Дробное число: 1.7 → «одна целая семь десятых», 0.5 → «ноль целых пять десятых»."""
    neg = tok.startswith("-")
    tok = tok.lstrip("-").replace(",", ".")
    whole_s, frac_s = tok.split(".", 1)
    whole = int(whole_s)
    frac = int(frac_s)
    digits = len(frac_s)
    whole_word = "целая" if (whole % 10 == 1 and whole % 100 != 11) else "целых"
    whole_words = int_to_words(whole, "f")
    unit_forms = {1: ("десятая", "десятых"), 2: ("сотая", "сотых"), 3: ("тысячная", "тысячных"),
                  4: ("десятитысячная", "десятитысячных")}
    if digits in unit_forms:
        singular, plur = unit_forms[digits]
        form = singular if (frac % 10 == 1 and frac % 100 != 11) else plur
        frac_words = int_to_words(frac)
        res = "%s %s %s %s" % (whole_words, whole_word, frac_words, form)
    else:
        frac_words = " ".join(UNITS_M[int(ch)] if ch != "0" else "ноль" for ch in frac_s)
        res = "%s %s %s" % (whole_words, whole_word, frac_words)
    return ("минус " + res) if neg else res


def num_to_words(n, gender="m"):
    if isinstance(n, float) and abs(n - int(n)) > 1e-9:
        s = ("%f" % n).rstrip("0").rstrip(".")
        return decimal_to_words(s)
    return int_to_words(int(round(n)), gender)


NUM_RE = re.compile(r"(?<![A-Za-zА-Яа-я0-9])(-?\d+(?:[.,]\d+)?)(?![A-Za-zА-Яа-я0-9])")
UNIT_AFTER = re.compile(r"\s*(°\s*[CcСс]|%|км/ч|м/с|минут[аы]?|секунд[аы]?|недел[яиь]|штук[аи]?|лампочк[аи]?)(?![а-яa-z])")


def _num_value(tok):
    s = tok.replace(",", ".")
    if "." in s:
        return float(s), True
    return int(s), False


def replace_numbers(text):
    """Замена чисел на русские слова для озвучки (Silero цифры не читает).

    «Сейчас 17 часов 10 минут» → «Сейчас семнадцать часов десять минут»;
    «-4°C» → «минус четыре градуса», «0°C» → «ноль градусов»,
    «1.7 м/с» → «одна целая семь десятых метра в секунду», «95%» → «девяносто пять процентов».
    """
    if not text:
        return text
    out = []
    pos = 0
    for m in NUM_RE.finditer(text):
        if m.start() < pos:
            continue
        tok = m.group(1)
        val, is_float = _num_value(tok)
        tail = UNIT_AFTER.match(text, m.end())
        unit = tail.group(1).lower().replace(" ", "") if tail else ""
        neg = val < 0
        sign = "минус " if neg else ""
        aval = abs(val)
        consume_to = m.end()
        if unit.startswith("°"):
            rep = sign + num_to_words(aval) + " " + plural(aval, ("градус", "градуса", "градусов"))
            consume_to = tail.end()
        elif unit == "%":
            rep = sign + num_to_words(aval) + " " + plural(aval, ("процент", "процента", "процентов"))
            consume_to = tail.end()
        elif unit == "м/с":
            w = "метра в секунду" if is_float else plural(aval, ("метр", "метра", "метров")) + " в секунду"
            rep = sign + num_to_words(aval) + " " + w
            consume_to = tail.end()
        elif unit == "км/ч":
            w = "километра в час" if is_float else plural(aval, ("километр", "километра", "километров")) + " в час"
            rep = sign + num_to_words(aval) + " " + w
            consume_to = tail.end()
        elif unit.startswith(("минут", "секунд", "недел", "штук", "лампочк")):
            rep = sign + (decimal_to_words(tok.lstrip("-")) if is_float else int_to_words(int(aval), "f"))
        else:
            rep = decimal_to_words(tok) if is_float else int_to_words(int(val))
        out.append(text[pos:m.start()])
        out.append(rep)
        pos = consume_to
    out.append(text[pos:])
    return "".join(out)
