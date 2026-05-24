from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy.orm import Session

from models import User
from services.adherence_service import get_local_date_range, list_active_medications, utc_now


TB_SIDE_EFFECT_RULES = [
    {
        "aliases": ["rifampicin", "rifampin", "рифампицин", "rifampitsin", "rifampits"],
        "title": "Siydik/ko'z yoshi to'q sariq-qizil bo'lishi mumkin",
        "message": "Rifampitsin fonida siydik, ter yoki ko'z yoshi to'q sariq-qizil ko'rinishi mumkin. Bu ko'p hollarda kutiladigan holat.",
        "action": "Agar kuchli qorin og'rig'i, sariqlik yoki holsizlik qo'shilsa shifokorga xabar bering.",
        "start_day": 1,
        "end_day": 14,
        "severity": "normal",
    },
    {
        "aliases": ["rifampicin", "rifampin", "рифампицин", "rifampitsin", "rifampits"],
        "title": "Ko'ngil aynishi yoki ishtaha pasayishi",
        "message": "Dastlabki haftalarda oshqozon bezovtaligi bo'lishi mumkin. Belgilarni yozib boring va kuchaysa shifokorga ayting.",
        "action": "Dorini o'zingizcha to'xtatmang; kuchli qusish yoki sariqlik bo'lsa shifokorga murojaat qiling.",
        "start_day": 1,
        "end_day": 21,
        "severity": "watch",
    },
    {
        "aliases": ["isoniazid", "изониазид", "izoniazid", "izoniyazid"],
        "title": "Qo'l-oyoq uvishishi yoki achishishi",
        "message": "Izoniazid fonida ba'zi bemorlarda qo'l-oyoqda uvishish sezilishi mumkin. Bu belgini erta aytish muhim.",
        "action": "Uvishish, kuchli holsizlik yoki sariqlik bo'lsa shifokorga xabar bering.",
        "start_day": 7,
        "end_day": 90,
        "severity": "watch",
    },
    {
        "aliases": ["isoniazid", "изониазид", "izoniazid", "izoniyazid", "rifampicin", "рифампицин", "pyrazinamide", "пиразинамид"],
        "title": "Jigar signallarini kuzating",
        "message": "TB dorilarida sariqlik, qorinning o'ng yuqori qismida og'riq yoki juda to'q siydik jiddiy signal bo'lishi mumkin.",
        "action": "Bu belgilar paydo bo'lsa, keyingi dozani o'zgartirishdan oldin darhol shifokor bilan bog'laning.",
        "start_day": 1,
        "end_day": 180,
        "severity": "urgent",
    },
    {
        "aliases": ["pyrazinamide", "пиразинамид", "pirazinamid"],
        "title": "Bo'g'im og'rig'i kuzatilishi mumkin",
        "message": "Pirazinamid fonida bo'g'imlarda og'riq yoki noqulaylik paydo bo'lishi mumkin.",
        "action": "Og'riq kuchaysa yoki yurishga xalaqit qilsa shifokorga yozing.",
        "start_day": 7,
        "end_day": 60,
        "severity": "watch",
    },
    {
        "aliases": ["ethambutol", "этамбутол", "etambutol"],
        "title": "Ko'rishdagi o'zgarishlar jiddiy signal",
        "message": "Etambutol qabul qilayotgan bemorda ko'rish xiralashishi yoki ranglarni ajratish qiyinlashishi alohida e'tibor talab qiladi.",
        "action": "Ko'rish o'zgarsa darhol shifokorga murojaat qiling.",
        "start_day": 1,
        "end_day": 180,
        "severity": "urgent",
    },
]


GENERIC_CARD = {
    "title": "Belgilarni oldindan yozib boring",
    "message": "Yangi yoki bezovta qiluvchi belgi chiqsa, qachon boshlanganini va qaysi dozadan keyin bo'lganini yozing.",
    "action": "Dorini o'zingizcha to'xtatmang; kuchli belgi bo'lsa shifokor bilan bog'laning.",
    "severity": "normal",
    "start_day": 1,
    "end_day": 180,
}


RED_FLAGS = [
    "Sariqlik, juda to'q siydik yoki kuchli qorin og'rig'i",
    "Nafas qisishi, yuz/lab shishi yoki kuchli allergik toshma",
    "Ko'rish xiralashishi yoki ranglarni ajratish qiyinlashishi",
    "Tinmay qusish, hushdan ketish yoki juda kuchli holsizlik",
]


def build_side_effect_calendar(db: Session, user: User, days: int = 14) -> dict:
    medications = list_active_medications(db, user.id)
    _tz, local_now, _start_date, _end_date = get_local_date_range(user, 1, utc_now())
    today = local_now.date()
    cards: list[dict] = []

    for medication in medications:
        med_day = max((today - medication.start_date).days + 1, 1)
        rules = _rules_for_medication(medication.name)
        if not rules:
            rules = [GENERIC_CARD]
        for rule in rules:
            if _is_relevant(rule, med_day, days):
                cards.append(_card_for_rule(medication.id, medication.name, med_day, rule, today, medication.start_date))

    cards = _dedupe_cards(cards)
    today_cards = [card for card in cards if card["is_today"]]
    upcoming_cards = [card for card in cards if not card["is_today"]]

    return {
        "generated_at": local_now.isoformat(),
        "summary": _summary(len(medications), today_cards, upcoming_cards),
        "today": today_cards[:6],
        "upcoming": upcoming_cards[:8],
        "red_flags": RED_FLAGS,
        "patient_message": (
            "Bu kalendar davolanishni oldindan tushunishga yordam beradi. "
            "Doza yoki dori tartibini faqat shifokor bilan kelishib o'zgartiring."
        ),
    }


def _rules_for_medication(name: str) -> list[dict]:
    lowered = name.lower()
    return [
        rule
        for rule in TB_SIDE_EFFECT_RULES
        if any(alias in lowered for alias in rule["aliases"])
    ]


def _is_relevant(rule: dict, med_day: int, horizon_days: int) -> bool:
    start_day = int(rule["start_day"])
    end_day = int(rule["end_day"])
    horizon_end = med_day + horizon_days - 1
    return not (end_day < med_day or start_day > horizon_end)


def _card_for_rule(medication_id: int, medication_name: str, med_day: int, rule: dict, today: date, start_date: date) -> dict:
    start_day = int(rule["start_day"])
    end_day = int(rule["end_day"])
    effective_day = max(med_day, start_day)
    target_date = start_date + timedelta(days=effective_day - 1)
    return {
        "medication_id": medication_id,
        "medication_name": medication_name,
        "treatment_day": med_day,
        "expected_day": effective_day,
        "date": target_date.isoformat(),
        "window_label": f"{start_day}-{end_day}-kunlar",
        "title": rule["title"],
        "message": rule["message"],
        "action": rule["action"],
        "severity": rule["severity"],
        "is_today": target_date <= today,
    }


def _dedupe_cards(cards: list[dict]) -> list[dict]:
    seen: set[tuple[int, str]] = set()
    ordered = []
    severity_rank = {"urgent": 0, "watch": 1, "normal": 2}
    for card in sorted(cards, key=lambda item: (severity_rank.get(item["severity"], 3), item["expected_day"], item["medication_id"])):
        key = (card["medication_id"], card["title"])
        if key in seen:
            continue
        seen.add(key)
        ordered.append(card)
    return ordered


def _summary(medication_count: int, today_cards: list[dict], upcoming_cards: list[dict]) -> str:
    if medication_count == 0:
        return "Faol dori topilmadi. Dori qo'shsangiz, side-effect kalendar avtomatik tuziladi."
    if today_cards:
        return f"Bugun {len(today_cards)} ta kutiladigan yoki kuzatilishi kerak bo'lgan belgi bor."
    if upcoming_cards:
        return f"Keyingi kunlarda {len(upcoming_cards)} ta oldindan bilish kerak bo'lgan belgi bor."
    return "Hozircha maxsus side-effect oynasi aniqlanmadi, lekin red-flag belgilarni kuzatib boring."
