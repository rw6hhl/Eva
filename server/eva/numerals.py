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
    if n < 1000000:
        thousands = n // 1000
        rest = n % 1000
        if rest == 0:
            # 1000 → тысячный, 2000 → двухтысячный, 2100 → двухтысячесотый, 2026 → две тысячи двадцать шестой
            return _thousand_only_ord(thousands)
        if thousands == 1:
            head = "тысяча"
        else:
            head = int_to_words(thousands, "f") + " " + plural(thousands, SCALE_PLURAL[1])
        return head + " " + ord_suffix(rest, "m")
    thousands = n // 1000
    rest = n % 1000
    head = int_to_words(thousands, "f") + " " + plural(thousands, SCALE_PLURAL[1])
    if rest == 0:
        return head + " " + ord_suffix(thousands, "m").split(" ")[-1]
    return head + " " + ord_suffix(rest, "m")


_THOUSAND_STEMS = {1: "тысяч", 2: "двухтысяч", 3: "трёхтысяч", 4: "четырёхтысяч", 5: "пятитысяч",
                   6: "шеститысяч", 7: "семитысяч", 8: "восьмитысяч", 9: "девятитысяч", 10: "десятитысяч",
                   11: "одиннадцатитысяч", 12: "двенадцатитысяч", 20: "двадцатитысяч", 100: "стотысяч"}


def _thousand_only_ord(thousands):
    """Порядковое «круглых» тысяч: 1 → «тысячный», 2 → «двухтысячный», 21 → «двадцатиоднотысячный» (упрощённо — «двадцать первая тысяча»)."""
    if thousands == 1:
        return "тысячный"
    if thousands in _THOUSAND_STEMS:
        return _THOUSAND_STEMS[thousands] + "ный"
    # составные: 25 → «двадцатипятитысячный» — строим из основ
    def stem(x):
        if x in _THOUSAND_STEMS:
            return _THOUSAND_STEMS[x]
        if x < 10:
            return UNITS_M[x].rstrip("ь") + "и"
        if x < 20:
            return TEENS[x - 10].rstrip("ь") + "и"
        t, u = divmod(x, 10)
        tw = TENS[t].rstrip("ь")
        if tw.endswith("о"):
            tw = tw[:-1] + "а"
        if tw.endswith("ь"):
            tw = tw[:-1] + "и"
        if u == 0:
            return tw + "и"
        return tw + "и" + UNITS_M[u].rstrip("ь") + "и"
    return stem(thousands) + "тысячный"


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


# ---------- Падежи порядковых числительных (для дат и «в 2026 году», «к 5 мая» и т. п.) ----------

_ORD_END = ("ый", "ий", "ой")


def _ord_adj(word, form):
    """Склоняет порядковое прилагательное по роду/падежу: form = (род, падеж) — 'm','f','n' / 'nom','gen','dat','acc','ins','pre'."""
    gender, case = form
    w = word
    if case == "nom" and gender == "m":
        return w
    if w.endswith("ий"):
        stem = w[:-2]
        if w.endswith(("тий",)):  # третий → третьего, третьему…
            stem = w[:-2] + "ь"
            table = {"m": {"gen": stem + "его", "dat": stem + "ему", "ins": stem + "им", "pre": stem + "ем"},
                     "f": {"nom": w, "gen": stem + "ей", "dat": stem + "ей", "ins": stem + "ей", "pre": stem + "ей"},
                     "n": {"nom": stem + "е", "gen": stem + "его", "dat": stem + "ему", "ins": stem + "им", "pre": stem + "ем"}}
        else:
            table = {"m": {"gen": stem + "ьего", "dat": stem + "ьему", "ins": stem + "ьим", "pre": stem + "ьем"},
                     "f": {"nom": stem + "ья", "gen": stem + "ьей", "dat": stem + "ьей", "ins": stem + "ьей", "pre": stem + "ьей"},
                     "n": {"nom": stem + "ье", "gen": stem + "ьего", "dat": stem + "ьему", "ins": stem + "ьим", "pre": stem + "ьем"}}
        return table[gender].get(case) or table[gender]["nom"]
    stem = w[:-2] if w.endswith(("ый", "ой")) else w
    # мягкая основа после «н»: синий → синего, последний → последнего
    soft = w.endswith("ний") and not w.endswith(("дний",))
    if w.endswith(("ый", "ой")):
        table = {"m": {"gen": stem + "ого", "dat": stem + "ому", "ins": stem + "ым", "pre": stem + "ом"},
                 "f": {"nom": stem + "ая", "gen": stem + "ой", "dat": stem + "ой", "ins": stem + "ой", "pre": stem + "ой"},
                 "n": {"nom": stem + "ое", "gen": stem + "ого", "dat": stem + "ому", "ins": stem + "ым", "pre": stem + "ом"}}
        return table[gender].get(case) or table[gender]["nom"]
    if soft:
        stem2 = w[:-2]
        table = {"m": {"gen": stem2 + "его", "dat": stem2 + "ему", "ins": stem2 + "им", "pre": stem2 + "ем"},
                 "f": {"nom": w, "gen": stem2 + "ей", "dat": stem2 + "ей", "ins": stem2 + "ей", "pre": stem2 + "ей"},
                 "n": {"nom": stem2 + "ее", "gen": stem2 + "его", "dat": stem2 + "ему", "ins": stem2 + "им", "pre": stem2 + "ем"}}
        return table[gender].get(case) or table[gender]["nom"]
    return w


def ord_case(n, gender="m", case="nom"):
    """Порядковое числительное в нужном роде и падеже: ord_case(26,'m','gen') → «двадцать шестого»."""
    o = ord_suffix(n, "m")
    if case == "nom" and gender == "m":
        return o
    parts = o.split(" ")
    parts[-1] = _ord_adj(parts[-1], (gender, case))
    return " ".join(parts)


# ---------- Даты: «10 января 2026 г.» → «десятого января две тысячи двадцать шестого года» ----------

_MONTH_GEN = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
              "сентября", "октября", "ноября", "декабря")
_MONTH_GEN_RE = r"(?:январ[яь]|феврал[яь]|март[ае]?|апрел[яь]|ма[яй]|июн[яь]|июл[яь]|август[ае]?|сентябр[яь]|октябр[яь]|ноябр[яь]|декабр[яь])"
_YEAR_SUFFIX = r"(?:\s*(?:г\.?|года|году|годах|годам|годов|годом))"

_DATE_DMY = re.compile(
    r"(?<![\d?PpXx])(\d{1,2})\.(\d{1,2})\.(?:(\d{4}))\s*(г\.)?(?![\d.])"
)
_DATE_MDY_NUM = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{4})(?!\d)")
_DATE_RANGE = re.compile(
    r"(?<![\d])(\d{1,2})\s*(?:-?(?:го|е|ое))?\s+по\s+(\d{1,2})\s*(?:-?(?:го|е|ое|ое))?\s*("
    + _MONTH_GEN_RE + r")\b(?:\s+(\d{4})(?:\s*(?:г\.|года|году|год))?)?"
)
_DATE_D_MON = re.compile(
    r"(?<![\d])(\d{1,2})(?:\s*-?\s*(?:го|ое|е|ый|й))?\s*(" + _MONTH_GEN_RE + r")\b(?:(?:\s+)(\d{4})(?:\s*(?:г\.|года|году|годах|годам|годов|годом|год))?)?"
)
_YEAR_G = re.compile(r"(?<![\d])(\d{4})\s*(г\.|года|году|годах|годам|годов|годом|год)(?!\w)")
_YEAR_BEFORE = re.compile(r"\b(год|года|году|годом|годе)\s+(\d{4})(?!\d)", re.I)

_PREP_GEN = re.compile(r"(?:^|\s)(с|со|от|до|после|из|из-за|без|около|возле|у|для|кроме|вокруг|начиная)\s*$", re.I)
_PREP_DAT = re.compile(r"(?:^|\s)(к|ко)\s*$", re.I)
_PREP_ACC = re.compile(r"(?:^|\s)(по|за|про|через|на)\s*$", re.I)
_PREP_INS = re.compile(r"(?:^|\s)(перед|под|над|между)\s*$", re.I)


def _date_case(before, after, has_year=False):
    """Падеж даты по контексту: предлог → падеж; без предлога полная дата с годом — родительный («написан 10 января 2026 г.» → «десятого января … года»), без года — именительный («5 мая» → «пятое мая»)."""
    b = (before or "").rstrip()
    if re.search(r"которого\s*$", b, re.I):
        return "gen"
    if _PREP_GEN.search(b):
        return "gen"
    if _PREP_DAT.search(b):
        return "dat"
    if _PREP_ACC.search(b):
        return "acc"
    if _PREP_INS.search(b):
        return "ins"
    return "gen" if has_year else "nom"


def _date_phrase_cnt(day, month_idx, year, case):
    """Дата словами: день — порядковое в падеже case; месяц — всегда родительный; год — всегда родительный + «года»."""
    if not (1 <= day <= 31) or not (1 <= month_idx <= 12):
        return None
    month = _MONTH_GEN[month_idx - 1]
    day_w = ord_case(day, "n", case)
    tail = (" " + ord_case(year, "m", "gen") + " года") if year else ""
    return day_w + " " + month + tail


def _month_num(mstr):
    m = (mstr or "").lower().replace("ё", "е")
    for i, nm in enumerate(_MONTH_GEN, 1):
        if nm.startswith(m[:5]) or m.startswith(nm[:5]) or (i == 5 and m.startswith("ма")):
            return i
    return 0


def replace_dates(text):
    """Даты словами в правильном падеже.

    «10 января 2026 г.» → «десятого января две тысячи двадцать шестого года» (при «сегодня»/в начале),
    «5 мая» → «пятое мая», «с 1 мая» → «с первого мая», «к 9 мая» → «к девятому мая»,
    «10.01.2026» → «десятого января две тысячи двадцать шестого года», «в 2026 году» → «в две тысячи двадцать шестом году».
    """
    if not text:
        return text

    def dmy_repl(m):
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        before = text[max(0, m.start() - 40):m.start()]
        case = _date_case(before, "", True)
        phrase = _date_phrase_cnt(day, month, year, case)
        return phrase if phrase else m.group(0)

    def range_repl(m):
        d1, d2 = int(m.group(1)), int(m.group(2))
        month = _month_num(m.group(3))
        year = int(m.group(4)) if m.group(4) else 0
        if not (1 <= d1 <= 31 and 1 <= d2 <= 31 and month):
            return m.group(0)
        before = text[max(0, m.start() - 40):m.start()]
        first_case = _date_case(before, "", bool(year))
        if first_case not in ("gen", "dat", "ins"):
            first_case = "gen"
        res = ord_case(d1, "n", first_case) + " по " + ord_case(d2, "n", "acc") + " " + _MONTH_GEN[month - 1]
        if year:
            res += " " + ord_case(year, "m", "gen") + " года"
        return res

    def dmon_repl(m):
        day = int(m.group(1))
        month = _month_num(m.group(2))
        year = int(m.group(3)) if m.group(3) else 0
        before = text[max(0, m.start() - 40):m.start()]
        case = _date_case(before, "", bool(year))
        # явное окончание в записи даёт падеж: «1-го января» → десятого, «1-е января» → первое
        explicit = m.group(0)[len(m.group(1)):].strip().lower().lstrip("-").split()[0] if m.group(0)[len(m.group(1)):].strip() else ""
        if explicit.startswith("го") and len(explicit) <= 3:
            case = "gen"
        elif explicit.startswith("му") and len(explicit) <= 3:
            case = "dat"
        elif explicit.startswith("ым") and len(explicit) <= 3:
            case = "ins"
        elif explicit.startswith("ом") and len(explicit) <= 3:
            case = "pre"
        elif explicit in ("е", "ое", "ый", "й"):
            case = "nom"
        phrase = _date_phrase_cnt(day, month, year, case)
        return phrase if phrase else m.group(0)

    def year_g_repl(m):
        year = int(m.group(1))
        word = m.group(2).lower()
        if not (1500 <= year <= 2199):
            return m.group(0)
        before = text[max(0, m.start() - 30):m.start()]
        if word == "г.":
            if re.search(r"(?:^|\s)(?:в|во)\s*$", before, re.I):
                return ord_case(year, "m", "pre") + " году"
            return ord_case(year, "m", "gen") + " года"
        if word == "года":
            return ord_case(year, "m", "gen") + " года"
        if word == "году":
            if re.search(r"(?:^|\s)(?:к|ко)\s*$", before, re.I):
                return ord_case(year, "m", "dat") + " году"
            return ord_case(year, "m", "pre") + " году"
        if word == "годах":
            return ord_case(year, "m", "pre") + " годах"
        if word == "годам":
            return ord_case(year, "m", "dat") + " годам"
        if word == "годов":
            return ord_case(year, "m", "gen") + " годов"
        if word == "годом":
            return ord_case(year, "m", "ins") + " годом"
        if word == "год":
            return ord_case(year, "m", "nom") + " год"
        return m.group(0)

    def year_before_repl(m):
        word = m.group(1).lower()
        year = int(m.group(2))
        if not (1500 <= year <= 2199):
            return m.group(0)
        case = {"год": "nom", "года": "gen", "году": "dat", "годом": "ins", "годе": "pre"}.get(word, "nom")
        return m.group(1) + " " + ord_case(year, "m", case) + ({"год": " год", "года": " года", "году": " году", "годом": " годом", "годе": " годе"}.get(word, ""))

    out = _DATE_DMY.sub(dmy_repl, text)
    out = _DATE_MDY_NUM.sub(dmy_repl, out)
    out = _DATE_RANGE.sub(range_repl, out)
    out = _DATE_D_MON.sub(dmon_repl, out)
    out = _YEAR_BEFORE.sub(year_before_repl, out)
    out = _YEAR_G.sub(year_g_repl, out)
    return out


NUM_RE = re.compile(r"(?<![A-Za-zА-Яа-я0-9])(-?\d+(?:[.,]\d+)?)(?![A-Za-zА-Яа-я0-9])")
UNIT_AFTER = re.compile(r"\s*(°\s*[CcСс]|%|км/ч|м/с|минут[аы]?|секунд[аы]?|недел[яиь]|штук[аи]?|лампочк[аи]?)(?![а-яa-z])")

# «1-го», «2026-м», «3-я», «5-е» — порядковое числительное с падежным окончанием
_ORD_DIGIT_RE = re.compile(r"(?<![\w\d])(\d{1,4})\s*-\s*(го|му|ое|ый|е|й|я|ю|ым|ом|м)\b", re.I)


def replace_ordinal_digits(text):
    """«1-го января» → «первого января» (если дата не распознана как дата), «в 2026-м году» → «в две тысячи двадцать шестом году»."""
    if not text:
        return text

    def repl(m):
        n = int(m.group(1))
        suf = m.group(2).lower()
        if suf == "го":
            return ord_case(n, "m", "gen")
        if suf == "му":
            return ord_case(n, "m", "dat")
        if suf in ("е", "ое"):
            return ord_case(n, "n", "nom")
        if suf in ("ый", "й"):
            return ord_case(n, "m", "nom")
        if suf == "я":
            return ord_case(n, "f", "nom")
        if suf == "ю":
            return ord_case(n, "f", "nom")
        if suf == "ым":
            return ord_case(n, "m", "ins")
        if suf in ("ом", "м"):
            return ord_case(n, "m", "pre")
        return m.group(0)

    return _ORD_DIGIT_RE.sub(repl, text)
UNIT_GEN = re.compile(
    r"\s*(градус(?:ов|а)?|процент(?:ов|а)?|минут(?:ы)?|секунд(?:ы)?|недел(?:и|ь)|штук(?:и)?|лампоч(?:ки)?|"
    r"километр(?:ов|а)?|метр(?:ов|а)?|руб(?:лей|ля)?|рубл(?:ей|я)?|коп(?:еек|ейки)?|"
    r"тысяч(?:и)?|миллион(?:ов|а)?|миллиард(?:ов|а)?|человек(?:а)?|год(?:а|ов)?|лет|"
    r"дн(?:я|ей)|день|час(?:а|ов)?|этаж(?:а|ей)?|месяц(?:а|ев)?|раз(?:а)?|литр(?:ов|а)?)(?![а-яa-z])"
)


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
