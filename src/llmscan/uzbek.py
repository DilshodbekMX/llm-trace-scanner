"""Credits in Uzbek, such as "Claude yaratgan" or "ChatGPT yordamida yozilgan", in the Latin and Cyrillic alphabets.

Also "Inson tomonidan tekshirilmagan", which says that no human has checked something.
"""

from __future__ import annotations

import re

_LETTERS = dict(zip(
    "sh ch ya yo yu ts o' g' ' a b d e f g h i j k l m n o p q r s t u v x y z".split(),
    "ш ч я ё ю ц ў ғ ъ а б д е ф г ҳ и ж к л м н о п қ р с т у в х й з".split()))
APOSTROPHE = "['`\u2018\u2019\u02bb\u02bc]"


def words(*phrases: str) -> str:
    """A pattern for any of these phrases, written in either alphabet."""
    cyrillic = (re.sub("|".join(_LETTERS), lambda m: _LETTERS[m.group()], p) for p in phrases)
    longest_first = sorted({*phrases, *cyrillic}, key=lambda p: (-len(p), p))
    return "(?:" + "|".join(p.replace("'", APOSTROPHE).replace(" ", r"\s+") for p in longest_first) + ")"


def forms(stems: str, endings: str) -> str:
    """Every stem with every ending, "yarat" and "gan" for example."""
    return words(*stems.replace("_", " ").split(",")) + words(*endings.replace("_", " ").split(","))


THINGS = words("fayl", "kod", "skript", "modul", "loyiha", "dastur", "hujjat", "matn", "sahifa", "funksiya", "klass",
               "sinf", "test", "ilova", "sayt", "maqola", "hisobot", "izoh", "tarjima", "rasm", "bot", "javob", "yechim", "qism", "joy", "narsa", "jadval") + r"\w*"
_ADVERBS = words("to'liq", "qisman", "asosan", "dastlab", "avtomatik", "avtomatik ravishda", "birgalikda", "birga")
_WHAT = rf"(?:(?:{words('buni', 'shuni', 'uni', 'hammasini', 'barchasini', 'bu', 'ushbu', 'mazkur', 'shu', 'butun')}\s+)?(?:{THINGS}\s+){{0,2}})"

# What may stand before a credit ("Bu faylni ...") and after it ("... 2026-yil 2-yanvar").
LEAD = rf"(?:{words('yozilgan', 'yaratilgan', 'tayyorlangan', 'tuzilgan', 'tarjima')}\s*:\s*)?(?:{words('bu', 'ushbu', 'mazkur', 'shu', 'butun')}\s+)?(?:{THINGS}\s+){{0,3}}(?:{_ADVERBS}\s+)*"
TRIVIAL = THINGS + "|" + words("yil", "kun", "yanvar", "fevral", "mart", "iyun", "iyul", "avgust", "sentabr", "sentyabr",
                               "oktabr", "oktyabr", "noyabr", "dekabr", "uchun") + r"\w*"

_HELPED = words("yordamida", "yordami bilan", "orqali", "vositasida")
_HOW = words("tomonidan", "yordamida", "yordami bilan", "orqali", "bilan", "vositasida")
_CASE = rf"(?:{APOSTROPHE}|-|\s)?{words('da', 'dan', 'ning')}"
_GENERATED = forms("generatsiya_qil,generatsiya_qilin", "gan,di")
_MADE = "(?:" + forms("yarat,yoz,tuz,yasa,tayyorla,qil,ishlab_chiq,generatsiya_qil,tuzat,to'g'rila,tekshir,o'zgartir,yangila,"
                      "optimallashtir,yaxshila,tahrirla,qo'sh,tarjima_qil,taklif_qil,taklif_et,tavsiya_qil,ko'rib_chiq",
                      "gan,qan,kan,di,ti,ib_bergan,ib_berdi,b_bergan,b_berdi") + "|" + forms("yordam", "_bergan,_berdi,lashgan,lashdi") + ")"
# "Cursor yaratildi" only says that a cursor was created, so these need a "tomonidan" or "yordamida" as well.
_WAS_MADE = forms("yaratil,yozil,tuzil,yasal,tayyorlan,qilin,ishlab_chiqil,generatsiya_qilin,tuzatil,to'g'rilan,tekshiril,o'zgartiril,"
                  "yangilan,optimallashtiril,yaxshilan,tahrirlan,qo'shil,tarjima_qilin,olin,ko'chiril,nusxalan,nusxa_olin,ko'rib_chiqil",
                  "gan,di")
_LABEL = words("muallif", "hammuallif", "yaratuvchi", "yaratgan", "yaratdi", "yozgan", "yozdi", "tayyorlagan", "tayyorladi", "tekshirgan",
               "tekshirdi", "tuzgan", "tuzdi", "tuzatgan", "tuzatdi", "yangilagan", "yangiladi", "tarjima qilgan", "tarjima qildi")

_CLOSE = r"(?:\s*[\]`*\"'])*(?:\(https?://[^)\n]*\))?"
_END = rf"(?!\w)(?=\s*(?:$|[^\w \t]|\d|{THINGS}|{words('va', 'uchun')}\b))"  # not "Claude yaratgan xato"

_BY_IT = rf"(?:{_CASE})?\s+(?:{_HOW}\s+)?(?:{_ADVERBS}\s+)*{_WHAT}"
_WITH_IT = rf"(?:{_CASE}\s+(?:{_HOW}\s+)?|\s+{_HOW}\s+)(?:{_ADVERBS}\s+)*{_WHAT}"
_AFTER = rf"{_CLOSE}(?:{_BY_IT}{_MADE}|{_WITH_IT}{_WAS_MADE}){_END}"

# What follows the name in a sentence that says who made something.
MADE = re.compile(_AFTER, re.I)
# Only the forms of "generated", which nobody says about a person.
GENERATED = re.compile(rf"{_CLOSE}{_BY_IT}{_GENERATED}{_END}", re.I)
# Only "made with the help of", which is said about tools.
HELPED = re.compile(rf"{_CLOSE}(?:{_CASE})?\s+{_HELPED}\s+(?:{_ADVERBS}\s+)*{_WHAT}(?:{_MADE}|{_WAS_MADE}){_END}", re.I)
# How somebody took part: "NAME tomonidan", "NAME'ning yordamida"
PART = rf"(?:{_CASE}(?:\s+{_HOW})?|\s+{_HOW})(?!\w)"
# "NAME yordamida", "NAME javobi" and "NAME'ga rahmat", which are credits when nothing else is said.
ALONE = re.compile(rf"{_CLOSE}(?:\s+(?:{words('yordamida', 'yordami', 'yordami bilan', 'javobi', 'kodi', 'yechimi', 'taklifi')}|"
                   rf"{words('bergan', 'yozgan', 'taklif qilgan')}\s+{THINGS})|"
                   rf"(?:{APOSTROPHE}|-|\s)?{words('ga')}\s+{words('rahmat')}){_END}", re.I)
# "Ali va NAME yaratgan" and "NAME va Ali yaratgan"
AND_BEFORE = re.compile(rf"(?<=\w)\s+{words('va', 'hamda')}\s+$", re.I)
AND_AFTER = re.compile(rf"\s+{words('va', 'hamda')}\s+(?=[\w'-]+(?:\s+[\w'-]+)?{_BY_IT}{_MADE}{_END})", re.I)

# "Hech bir inson tekshirmagan" and "Hali inson tomonidan ko'rib chiqilmagan"
_HUMAN = words("inson", "odam", "kishi") + words("lar") + "?"
_NOT_ONE = words("hech bir", "hech qanday", "hech qaysi", "birorta", "birorta ham", "bironta", "bironta ham", "biror")
_SO_FAR = words("hali", "hali ham", "hanuz", "hozircha", "haligacha", "hozirgacha", "shu paytgacha")
_LOOKED = forms("tekshir,tekshirib_chiq,tekshirib_ko'r,ko'rib_chiq,o'qi,o'qib_chiq,tasdiqla,tahrirla,yoz", "magan,madi")
_WAS_LOOKED_AT = forms("tekshiril,tekshirib_chiqil,ko'rib_chiqil,o'qil,o'qib_chiqil,tasdiqlan,tahrirlan,yozil", "magan,madi")
_CHECK = words("tekshiruvidan", "ko'rigidan", "nazoratidan") + r"\s+" + words("o'tmagan", "o'tkazilmagan")
NO_HUMAN = (rf"(?:{_SO_FAR}\s+)?{_WHAT}(?:{_SO_FAR}\s+)?(?:{_NOT_ONE}\s+)?{_HUMAN}\s+"
            rf"(?:{words('tomonidan')}\s+(?:{_SO_FAR}\s+)?{_WAS_LOOKED_AT}|(?:{_SO_FAR}\s+)?{_WHAT}{_LOOKED}|{_CHECK}){_END}")

# What stands in front of the name in "Muallif: Claude".
LABEL = rf"{_LABEL}{words('i', 'lar', 'lari')}?\s*:\s*|{words('rahmat')}[,:]?\s+"
SOURCE = rf"{words('manba', 'manbasi')}\s*[:\u2013\u2014-]\s*"
PEOPLE = words("muallif", "hammuallif", "yaratuvchi", "ishtirokchi")
# All words that only say how somebody took part
WHO = rf"(?:{PEOPLE}\w*|{_LABEL}|{_MADE}|{_WAS_MADE}|{_HOW}|{_CASE}|{words('va', 'hamda', 'yoki')})"
# How a name can go on without an apostrophe: "Claudega", "ChatGPTdan"
CASE = words("da", "dan", "ning", "ga", "ni")
