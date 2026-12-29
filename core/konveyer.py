"""To'lov grafigi — kredit konveyeridagi kabi: foiz kunma-kun, to'lov kuni, imtiyozli davr (faqat foiz), minglikka yaxlitlash.

Kompyuterdagi Scoring dasturidagi Hisob.Grafik bilan bir xil. Hisob butun sonda, tiyinda (yaxlitlash aniq chiqsin).
Foiz bu yerda yozilmaydi: u kredit turlari jadvalidan keladi.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import NamedTuple

BAYRAM = {(1, 1), (3, 8), (3, 21), (5, 9), (9, 1), (10, 1), (12, 8)}
MING = 100_000                                              # 1 000 so'm, tiyinda
KUN = timedelta(1)


class Tolov(NamedTuple):
    """Bitta to'lov; summalar tiyinda."""
    sana: date
    jami: int
    asosiy: int
    foiz: int
    qoldiq: int


def _bayram(d: date) -> bool:
    return (d.month, d.day) in BAYRAM


def ish_kuni(d: date) -> bool:
    """Bayram shanba-yakshanbaga tushsa, dushanba ham dam."""
    return d.weekday() < 5 and not _bayram(d) and not (d.weekday() == 0 and (_bayram(d - KUN) or _bayram(d - 2 * KUN)))


def _oy_qosh(d: date, n: int, kun: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, min(kun, calendar.monthrange(y, m + 1)[1]))


@dataclass
class Shart:
    bosh: date                  # kredit berilgan sana
    kun: int                    # har oyning to'lov kuni
    imtiyoz: int = 0            # faqat foiz to'lanadigan dastlabki oylar
    surish: bool = True         # dam olish kuniga tushsa, keyingi ish kuniga (pensiyada surilmaydi)
    _kunlar: dict = field(default_factory=dict, repr=False)

    def kunlar(self, oy: int) -> list[date]:
        """Oxirgi to'lov tugash sanasida, qolganlari har oyning to'lov kunida."""
        if oy not in self._kunlar:
            oxiri, out = _oy_qosh(self.bosh, oy, self.bosh.day), []
            for i in range(1, oy):
                d = _oy_qosh(self.bosh, i, self.kun)
                while self.surish and not ish_kuni(d):
                    d += KUN
                out.append(min(d, oxiri - KUN))
            self._kunlar[oy] = out + [oxiri]
        return self._kunlar[oy]


def _teng(summa: float, foiz: float, k: int) -> int:
    """Annuitetning har oylik teng to'lovi, tiyinda."""
    r = foiz / 1200
    return int(summa * r / (1 - (1 + r) ** -k) // 1000) * MING if r else 0


def grafik(summa: float, foiz: float, oy: int, jadval: str, sh: Shart) -> list[Tolov]:
    s = q = round(summa) * 100
    f, k = round(foiz * 100), oy - sh.imtiyoz
    teng = _teng(summa, foiz, k) if jadval == "ann" else 0
    oldin, out = sh.bosh, []
    for i, sana in enumerate(sh.kunlar(oy), 1):
        kun = (sana - oldin).days
        yangi = sana.timetuple().tm_yday if sana.year > oldin.year else 0

        def kunlik(yil: int) -> int:                        # qoldiq × foiz / yil kunlari, tiyingacha
            b = 10_000 * (366 if calendar.isleap(yil) else 365)
            return (2 * q * f + b) // (2 * b)
        aniq = (kun - yangi) * kunlik(oldin.year) + yangi * kunlik(sana.year)
        korinish = aniq // kun * kun                        # yil almashgan oyda o'rtacha kunlik foiz tiyingacha qirqiladi
        if i <= sh.imtiyoz:
            asosiy = 0
        elif i == oy:
            asosiy = q
        else:
            tolov = teng or (s + k * aniq) // (k * MING) * MING
            asosiy = min(q, max(0, tolov - aniq))
        q -= asosiy
        out.append(Tolov(sana, asosiy + korinish, asosiy, korinish, q))
        oldin = sana
        if q <= 0:
            break
    return out


def eng_baland(summa: float, foiz: float, oy: int, jadval: str, sh: Shart) -> float:
    return max(t.jami for t in grafik(summa, foiz, oy, jadval, sh)) / 100


def eng_kop(foiz: float, oy: int, jadval: str, sh: Shart, mavjud: float, daromad: float, limit: float,
            kichik: int, katta: int, qadam: int) -> int:
    """Qarz yuki limitdan oshmaydigan eng katta summa; eng kichik summaga ham yetmasa 0."""
    def sigadi(n: int) -> bool:
        if jadval == "ann" and _teng(n * qadam, foiz, oy - sh.imtiyoz) / 100 + mavjud > daromad * limit + 1:
            return False                                    # tez tekshiruv, grafiksiz
        return (eng_baland(n * qadam, foiz, oy, jadval, sh) + mavjud) / daromad <= limit
    a, tepa = -(-kichik // qadam), katta // qadam
    if oy <= sh.imtiyoz or tepa < a or not sigadi(a):
        return 0
    if sigadi(tepa):
        return tepa * qadam
    b = tepa
    while a < b:
        c = (a + b + 1) // 2
        a, b = (c, b) if sigadi(c) else (a, c - 1)
    if jadval == "ann":                                     # yaxlitlash oxirgi to'lovga yig'iladi: biroz kattarog'i ham sig'ishi mumkin
        a = next((c for c in range(min(tepa, a + 15), a, -1) if sigadi(c)), a)
    return a * qadam
