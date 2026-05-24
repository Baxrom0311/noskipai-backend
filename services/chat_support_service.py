from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import AdherenceLog, ChatMessage, Medication, SafetySignal, User
from services.adherence_service import compute_adherence_rate, get_user_timezone, get_window_doses, is_due_dose, parse_medication_times, upsert_adherence_log, utc_now
from services.conversation_state_service import (
    close_conversation_state,
    conversation_slots,
    get_active_conversation_state,
    serialize_conversation_state,
    update_conversation_state,
    upsert_conversation_state,
)
from services.chat_escalation_service import (
    trigger_candidate_medication_escalation,
    trigger_chat_escalation,
    trigger_crisis_escalation,
)
from services.clinical_profile_service import clinical_profile_snapshot
from services.drug_knowledge_service import LOCAL_NAME_ALIASES, get_drug_knowledge
from services.llm_service import _load_json_object, detect_crisis, detect_language, detect_negative_intent, get_llm_service
from services.medication_enrichment_service import medication_snapshot_for_analysis
from services.medication_intelligence_service import analyze_candidate_medication, analyze_medication_intelligence
from services.patient_refresh_service import refresh_patient_decision_state
from services.prompt_templates import SYSTEM_PROMPT_EN, SYSTEM_PROMPT_RU, SYSTEM_PROMPT_UZ
from services.risk_service import assess_patient_risk


_INJECTION_PATTERNS = re.compile(
    r"(ignore\s+(previous|all|above)\s+(instructions?|prompts?|rules?))"
    r"|(you\s+are\s+now\s+a)"
    r"|(system\s*:\s*)"
    r"|(act\s+as\s+(a\s+)?different)"
    r"|(forget\s+(everything|all|your)(\s+\w+)*\s+(instructions?|rules?))",
    re.IGNORECASE,
)

MAX_CHAT_MESSAGE_LENGTH = 2000


def sanitize_chat_input(message: str) -> str:
    """Strip prompt-injection patterns and enforce length limit."""
    text = message[:MAX_CHAT_MESSAGE_LENGTH]
    text = _INJECTION_PATTERNS.sub("", text)
    return text.strip()


STOP_TREATMENT_HINTS = [
    "to'xtat",
    "davolanishni tashla",
    "ichmayman",
    "ichmoqchi emas",
    "boshqa ichmay",
    "хочу бросить",
    "прекратить",
    "не буду пить",
    "stop treatment",
    "quit",
    "stop taking",
]

BARRIER_HINTS = {
    "side_effect": [
        "yon ta'sir",
        "yon tasir",
        "ta'sir qildi",
        "bosh og'ri",
        "ko'ngil",
        "qus",
        "toshma",
        "isitma",
        "sariq",
        "qorin og'ri",
        "jigar",
        "побоч",
        "тошн",
        "голов",
        "сып",
        "температ",
        "желт",
        "side effect",
        "nausea",
        "headache",
        "rash",
        "fever",
        "jaundice",
    ],
    "fatigue": ["charch", "holdan", "bezor", "устал", "надоело", "tired", "exhausted"],
    "money": ["pul", "qimmat", "xarajat", "ololmay", "yetmay", "деньг", "дорого", "расход", "не могу купить", "money", "cost", "expensive", "afford"],
    "depression": ["umidsiz", "yashagim", "depress", "tushkun", "депресс", "безнадеж", "sad", "hopeless"],
    "stigma": [
        "uyat",
        "maxfiy",
        "odamlar bilib",
        "qo'shni",
        "ishdan haydash",
        "sir saqla",
        "yashirmoq",
        "скрыть",
        "стыд",
        "приват",
        "сосед",
        "увол",
        "secret",
        "privacy",
        "stigma",
        "ashamed",
        "hide it",
    ],
    "asymptomatic": [
        "foydasi yo'q",
        "yaxshi bo'ldim",
        "sog'aydim",
        "belgi yo'q",
        "kasallik sezilmay",
        "не помогает",
        "симптомов нет",
        "выздоровел",
        "no symptoms",
        "feel fine",
        "not helping",
    ],
    "forgetfulness": [
        "unut",
        "esdan chiq",
        "band bo'ldim",
        "забыл",
        "не помню",
        "forgot",
        "forget",
        "busy",
    ],
    "confusion": [
        "qaysi dori",
        "adashtirdim",
        "tushunmadim",
        "retsept",
        "nechta",
        "qachon ich",
        "запутался",
        "какое лекарство",
        "рецепт",
        "когда пить",
        "confused",
        "which medicine",
        "prescription",
        "when to take",
    ],
    "family_support": [
        "oiladan yordam",
        "yolg'izman",
        "hech kim",
        "yaqinim",
        "семья",
        "один",
        "никто",
        "family support",
        "alone",
    ],
}

MEDICATION_REVIEW_HINTS = [
    "analiz",
    "tahlil",
    "tekshir",
    "reaksiya",
    "reaktsiya",
    "ta'sirlash",
    "birga ich",
    "bir vaqtda",
    "vaqt oralig",
    "oraliq",
    "qaysi dori",
    "qachon ich",
    "doza",
    "dori jadval",
    "dorilarim",
    "dorilarimni",
    "tarkib",
    "faol modda",
    "chalkash",
    "interaction",
    "interact",
    "together",
    "same time",
    "interval",
    "drug schedule",
    "взаимодейств",
    "вместе",
    "одновременно",
    "интервал",
    "какое лекарство",
]

DAILY_GUIDANCE_HINTS = [
    "bugun",
    "hozir",
    "nima qilish",
    "nima qilay",
    "nimalarga e'tibor",
    "nimalarga etibor",
    "e'tibor ber",
    "etibor ber",
    "maslahat",
    "reja",
    "kunlik",
    "dorilarim bo'yicha",
    "dorilarim boyicha",
    "today",
    "what should i do",
    "what to do",
    "daily plan",
    "advice",
    "сегодня",
    "что делать",
    "совет",
    "план",
]

ADHERENCE_REVIEW_HINTS = [
    "ichdimmi",
    "ichdim",
    "ichmadim",
    "ichmagan",
    "o'tkazdim",
    "otkazdim",
    "qoldirdim",
    "missed",
    "late",
    "kech",
    "progress",
    "statistika",
    "foiz",
    "adherence",
    "qaysi dorini",
    "qaysi dori",
    "today status",
    "did i take",
    "missed dose",
    "progress",
    "statistics",
    "принимал",
    "пропустил",
    "статистика",
    "прогресс",
]

LOG_TAKEN_HINTS = [
    "ichdim",
    "qabul qildim",
    "dori ichildi",
    "dorini ichdim",
    "oldim",
    "ichib oldim",
    "принял",
    "приняла",
    "выпил",
    "выпила",
    "taken",
    "i took",
    "took it",
    "done",
]

LOG_MISSED_HINTS = [
    "ichmadim",
    "qabul qilmadim",
    "o'tkazdim",
    "otkazdim",
    "o'tkazib yubordim",
    "otkazib yubordim",
    "qoldirdim",
    "unutdim",
    "icholmadim",
    "пропустил",
    "пропустила",
    "не принял",
    "не приняла",
    "missed",
    "skipped",
    "i missed",
    "did not take",
]

LOG_ALL_DOSES_HINTS = [
    "hammasini",
    "hammasi",
    "barchasini",
    "barchasi",
    "dorilarni",
    "dorilarimni",
    "bugungi dorilar",
    "all medicines",
    "all meds",
    "all doses",
    "everything",
    "все лекарства",
    "все дозы",
]

CANDIDATE_MEDICATION_HINTS = [
    "ichsam",
    "ichsam bo'ladimi",
    "ichsam boladimi",
    "mumkinmi",
    "bo'ladimi",
    "boladimi",
    "birga",
    "bilan",
    "qo'shsam",
    "qoshsam",
    "qo'shmoq",
    "qoshmoq",
    "yangi dori",
    "menga berishdi",
    "sotib oldim",
    "can i take",
    "take with",
    "add medicine",
    "new medicine",
    "together",
    "можно",
    "вместе",
    "добавить",
    "новое лекарство",
]

DRUG_KNOWLEDGE_HINTS = [
    "nima",
    "haqida",
    "tushuntir",
    "tarkib",
    "tarkibida",
    "modda",
    "faol modda",
    "ma'lumot",
    "malumot",
    "dozasi",
    "qanday dori",
    "what is",
    "ingredient",
    "active ingredient",
    "explain",
    "information",
    "состав",
    "действующее вещество",
    "что такое",
    "расскажи",
]

COMMON_DRUG_NAMES = [
    "amoxicillin clavulanate",
    "amoxicillin",
    "augmentin",
    "amoxiclav",
    "amoksiklav",
    "amoksitsillin",
    "azithromycin",
    "azitromitsin",
    "omeprazole",
    "omeprazol",
    "diclofenac",
    "diklofenak",
    "naproxen",
    "naproksen",
    "warfarin",
    "varfarin",
    "clopidogrel",
    "klopidogrel",
    "rivaroxaban",
    "rivaroksaban",
    "xarelto",
    "apixaban",
    "apiksaban",
    "eliquis",
    "dabigatran",
    "pradaxa",
    "pradaksa",
    "suprastin",
    "chloropyramine",
    "loratadine",
    "cetirizine",
    "acetaminophen",
    "aspirin",
    "ibuprofen",
    "metformin",
    "insulin",
    "rifampicin",
    "rifampin",
    "isoniazid",
    "paracetamol",
    "paratsetamol",
    "parasetamol",
    "simvastatin",
    "atorvastatin",
    "lovastatin",
    "clarithromycin",
    "klaritromitsin",
    "erythromycin",
    "eritromitsin",
    "lisinopril",
    "enalapril",
    "losartan",
    "valsartan",
    "spironolactone",
    "spironolakton",
    "potassium chloride",
    "potassium",
    "kaliy",
    "hydrochlorothiazide",
    "furosemide",
    "metronidazole",
    "metronidazol",
    "flagyl",
    "ethinyl estradiol",
    "levonorgestrel",
    "kontratseptiv",
]

ROOT_CAUSE_OPTIONS = {
    "side_effect": "Yon ta'sir bezovta qilyapti",
    "fatigue": "Davolanishdan charchadim",
    "money": "Pul/xarajat muammo",
    "stigma": "Maxfiylik yoki uyat muammo",
    "asymptomatic": "Foydasini sezmayapman",
    "forgetfulness": "Unutib qo'yyapman",
    "confusion": "Dori jadvali chalkash",
    "family_support": "Yolg'izman, yordam kerak",
}


def _contains_any(message: str, hints: list[str]) -> bool:
    folded = _fold_text(message)
    return any(_fold_text(hint) in folded for hint in hints)


def _fold_text(value: str) -> str:
    return (
        value.lower()
        .replace("'", "")
        .replace("`", "")
        .replace("ʼ", "")
        .replace("‘", "")
        .replace("’", "")
        .replace("ʻ", "")
        .replace("ʿ", "")
    )


def classify_treatment_barrier(message: str) -> str | None:
    folded = _fold_text(message)
    stop_intent = any(_fold_text(hint) in folded for hint in STOP_TREATMENT_HINTS)
    for reason, hints in BARRIER_HINTS.items():
        if _contains_any(message, hints):
            return reason
    if not stop_intent and not detect_negative_intent(message):
        return None
    return "unknown"


def is_medication_review_intent(message: str) -> bool:
    return _contains_any(message, MEDICATION_REVIEW_HINTS)


def is_daily_guidance_intent(message: str) -> bool:
    return _contains_any(message, DAILY_GUIDANCE_HINTS)


def is_adherence_review_intent(message: str) -> bool:
    return _contains_any(message, ADHERENCE_REVIEW_HINTS)


def is_log_taken_intent(message: str) -> bool:
    folded = _fold_text(message)
    question_markers = ["?", "ichdimmi", "qildimmi", "qaysi", "qachon", "nechta", "did i", "which", "когда", "какой", "какие"]
    if any(marker in folded for marker in question_markers):
        return False
    if "ichmadim" in folded or "qabul qilmadim" in folded or "missed" in folded or "пропуст" in folded:
        return False
    return _contains_any(message, LOG_TAKEN_HINTS)


def is_log_missed_intent(message: str) -> bool:
    folded = _fold_text(message)
    question_markers = ["?", "ichmadimmi", "qaysi", "qachon", "nechta", "did i", "which", "когда", "какой", "какие"]
    if any(marker in folded for marker in question_markers):
        return False
    return _contains_any(message, LOG_MISSED_HINTS)


def is_all_doses_log_intent(message: str) -> bool:
    return _contains_any(message, LOG_ALL_DOSES_HINTS)


def is_candidate_medication_question(message: str) -> bool:
    return _contains_any(message, CANDIDATE_MEDICATION_HINTS)


def is_drug_knowledge_intent(message: str, drug_name: str | None) -> bool:
    if not drug_name:
        return False
    lowered = message.lower()
    return _contains_any(message, DRUG_KNOWLEDGE_HINTS) or "mg" in lowered or "ml" in lowered


def _action(action_id: str, label: str, message: str | None = None, payload: dict | None = None) -> dict:
    return {
        "id": action_id,
        "label": label,
        "message": message or label,
        "payload": payload or {},
    }


def _root_cause_actions() -> list[dict]:
    return [
        _action(f"root_cause:{key}", label, label, {"root_cause": key})
        for key, label in ROOT_CAUSE_OPTIONS.items()
    ]


def _detail_actions(reason: str) -> list[dict]:
    actions = {
        "side_effect": [
            ("symptom:nausea", "Ko'ngil aynishi"),
            ("symptom:rash", "Toshma yoki qichishish"),
            ("symptom:liver", "Sariqlik/qorin og'rig'i"),
            ("contact_doctor", "Shifokorga xabar berish"),
        ],
        "fatigue": [
            ("fatigue:today", "Bugun bitta doza"),
            ("fatigue:long", "Davolanish uzoq tuyulyapti"),
            ("family_nudge", "Oiladan yordam so'rash"),
        ],
        "money": [
            ("cost:medicine", "Dori xarajati"),
            ("cost:transport", "Yo'l/analiz xarajati"),
            ("contact_doctor", "Klinikadan yordam so'rash"),
        ],
        "stigma": [
            ("privacy:notifications", "Eslatma matni ko'rinmasin"),
            ("privacy:family", "Oilaga diskret xabar"),
            ("privacy:work", "Ish/qo'shnilar bilmasin"),
        ],
        "asymptomatic": [
            ("benefit:feel_fine", "O'zimni yaxshi his qilyapman"),
            ("benefit:no_symptoms", "Belgi qolmadi"),
            ("contact_doctor", "Kurs tugash sanasini so'rash"),
        ],
        "forgetfulness": [
            ("habit:morning", "Ertalab unutaman"),
            ("habit:busy", "Ish/bandlikda unutaman"),
            ("voice_reminder", "Ovozli eslatma kerak"),
        ],
        "confusion": [
            ("confusion:which", "Qaysi dorini bilmayman"),
            ("confusion:time", "Qachon ichishni bilmayman"),
            ("prescription_photo", "Retsept rasmini o'qitish"),
        ],
        "family_support": [
            ("support:alone", "Yolg'izman"),
            ("support:family", "Oilam yordam bersin"),
            ("support:doctor", "Shifokor bilan gaplashish"),
        ],
        "unknown": [
            ("reason:side_effect", "Yon ta'sir bor"),
            ("reason:fatigue", "Charchadim"),
            ("reason:money", "Pul muammo"),
            ("reason:stigma", "Maxfiylik kerak"),
            ("reason:confusion", "Dori chalkash"),
        ],
    }
    return [_action(action_id, label, label) for action_id, label in actions.get(reason, actions["unknown"])]


def _reason_from_message(message: str) -> str | None:
    reason = classify_treatment_barrier(message)
    if reason and reason != "unknown":
        return reason
    lowered = _fold_text(message)
    for key, label in ROOT_CAUSE_OPTIONS.items():
        if key in lowered or _fold_text(label) in lowered:
            return key
    if "yon" in lowered or "kongil" in lowered or "toshma" in lowered:
        return "side_effect"
    if "charch" in lowered:
        return "fatigue"
    if "pul" in lowered or "qimmat" in lowered:
        return "money"
    if "maxfiy" in lowered or "uyat" in lowered:
        return "stigma"
    if "foyda" in lowered or "yaxshi" in lowered or "sog'ay" in lowered:
        return "asymptomatic"
    if "unut" in lowered:
        return "forgetfulness"
    if "qaysi" in lowered or "qachon" in lowered or "chalkash" in lowered:
        return "confusion"
    if "yolg'iz" in lowered or "oila" in lowered:
        return "family_support"
    return None


def _rescue_plan(reason: str, language: str) -> dict:
    plans = {
        "uz": {
            "side_effect": {
                "title": "Yon ta'sir rescue plan",
                "why_it_matters": "Dorini birdan to'xtatish relaps va doriga chidamlilik xavfini oshirishi mumkin; yon ta'sir esa shifokor bilan boshqariladi.",
                "micro_steps": [
                    "Belgini aniq yozing: qachon boshlandi, qanchalik kuchli, qaysi doridan keyin.",
                    "Bugun doza vaqti bo'lsa, dozani o'zingizcha o'zgartirmang.",
                    "Toshma, sariqlik, nafas qisishi yoki kuchli isitma bo'lsa shifokor/tez yordamga darhol murojaat qiling.",
                ],
                "family_task": "Yaqiningizdan 10 daqiqa yoningizda bo'lishini va belgilarni yozib olishga yordam berishini so'rang.",
                "doctor_note": "Bemor yon ta'sir sabab davolanishni to'xtatish haqida o'ylayapti; simptom va dori jadvalini tekshirish kerak.",
                "escalation": "doctor",
                "confidence": 88,
            },
            "fatigue": {
                "title": "Davolanish charchog'i rescue plan",
                "why_it_matters": "Uzoq davolanishda charchoq normal signal, lekin uni kichik vazifalarga bo'lish treatment dropoutni kamaytiradi.",
                "micro_steps": [
                    "Bugungi maqsadni kichraytiring: suv ichish, bitta doza, keyin 15 daqiqa dam.",
                    "Ertangi doza uchun telefoningizda ovozli eslatmani yoqing.",
                    "O'zingizni yomon ko'rsangiz ham, bir doza progress hisoblanadi.",
                ],
                "family_task": "Yaqiningizdan bugun faqat eslatib qo'yishni emas, doza ichilgandan keyin qisqa qo'llab-quvvatlash xabari yuborishni so'rang.",
                "doctor_note": "Bemor treatment fatigue bildirgan; motivatsiya va soddalashtirilgan kuzatuv kerak.",
                "escalation": "family",
                "confidence": 82,
            },
            "money": {
                "title": "Moliyaviy to'siq rescue plan",
                "why_it_matters": "Pul muammosi uyat emas; muammo yashirilsa, bemor dori uzilishiga kirib qoladi.",
                "micro_steps": [
                    "Qaysi xarajat to'siq bo'layotganini ajrating: dori, yo'l, analiz yoki ovqat.",
                    "Shifokor/klinika bilan arzonroq yoki bepul qo'llab-quvvatlovchi variantni so'rash uchun xabar tayyorlang.",
                    "Bugungi dozani o'tkazmaslik uchun yaqin insondan bir martalik yordam so'rang.",
                ],
                "family_task": "Yaqiningizga aniq so'rov yuboring: bugungi yo'l/dori xarajatiga yordam yoki klinikaga birga borish.",
                "doctor_note": "Bemor moliyaviy sabab bilan non-adherence xavfida; ijtimoiy yordam yoki alternativ ta'minot yo'lini tekshirish kerak.",
                "escalation": "doctor",
                "confidence": 84,
            },
            "depression": {
                "title": "Ruhiy tushkunlik rescue plan",
                "why_it_matters": "Tushkunlik davolanishni davom ettirish kuchini kamaytiradi; bemor yolg'iz qolmasligi kerak.",
                "micro_steps": [
                    "Hozir bitta yaqin insoningizga qisqa xabar yozing: 'men bilan gaplashib tur'.",
                    "Davolanishni to'xtatish qarorini bugun qabul qilmang; avval shifokor bilan gaplashing.",
                    "O'zingizga zarar yetkazish fikri bo'lsa, darhol tez yordam yoki ishonchli insonga murojaat qiling.",
                ],
                "family_task": "Yaqiningiz bemor bilan bugun telefon orqali gaplashib, yolg'iz qolmasligini tekshirsin.",
                "doctor_note": "Bemor tushkunlik va davolanishni to'xtatish xavfini bildirdi; tez follow-up kerak.",
                "escalation": "doctor",
                "confidence": 86,
            },
            "stigma": {
                "title": "Maxfiylik va stigma rescue plan",
                "why_it_matters": "TB yoki uzoq davolanishni yashirish ehtiyoji real to'siq; maxfiylik himoya qilinsa, adherence osonlashadi.",
                "micro_steps": [
                    "Eslatma matnlarini umumiy qilib qo'ying: 'kunlik reja' yoki 'sog'liq vazifasi'.",
                    "Dorini ichadigan joy va vaqtni boshqalar ko'rmaydigan qilib belgilang.",
                    "Faqat bitta ishonchli insonni tanlang: u yordam beradi, lekin ma'lumotni tarqatmaydi.",
                ],
                "family_task": "Yaqiningizdan kasallik nomini tilga olmasdan, faqat 'bugungi reja bajarildimi?' deb so'rashini so'rang.",
                "doctor_note": "Bemor stigma/maxfiylik sabab adherence xavfida; diskret aloqa rejimi kerak.",
                "escalation": "family",
                "confidence": 80,
            },
            "asymptomatic": {
                "title": "Belgi yo'qolganida rescue plan",
                "why_it_matters": "O'zingizni yaxshi his qilish davolanish tugaganini anglatmaydi; kursni erta to'xtatish relaps xavfini oshiradi.",
                "micro_steps": [
                    "Bugungi doza kursni tugatishga yaqinlashtiradigan kichik qadam deb belgilang.",
                    "Shifokordan kurs qachon tugashini aniq sana bilan so'rang.",
                    "Dorini to'xtatish qarorini faqat shifokor bilan tasdiqlang.",
                ],
                "family_task": "Yaqiningizdan 'sog'aydim' degan fikr chiqqanda shifokor tasdiqisiz to'xtatmaslikni eslatishini so'rang.",
                "doctor_note": "Bemor simptom yo'qligi sabab davolanishni erta to'xtatish xavfida; kurs davomiyligini qayta tushuntirish kerak.",
                "escalation": "doctor",
                "confidence": 83,
            },
            "forgetfulness": {
                "title": "Unutishni yopish rescue plan",
                "why_it_matters": "Unutish odat muammosi; uni ayblash emas, muhit va trigger bilan yopish kerak.",
                "micro_steps": [
                    "Dozani mavjud odatga ulang: nonushta, namozdan keyin yoki tish yuvishdan keyin.",
                    "Ovozli eslatma va photo verify tugmasini bitta routinega aylantiring.",
                    "Dori qutisini ko'rinadigan, lekin xavfsiz joyga qo'ying.",
                ],
                "family_task": "Yaqiningiz doza vaqtida bir marta neytral xabar yuborsin: 'kunlik reja esdan chiqmadimi?'",
                "doctor_note": "Bemor unutish sabab missed-dose xavfida; oddiy routine trigger va family nudge yetarli bo'lishi mumkin.",
                "escalation": "family",
                "confidence": 78,
            },
            "confusion": {
                "title": "Dori chalkashuvi rescue plan",
                "why_it_matters": "Qaysi dorini qachon ichishni bilmaslik missed-dose yoki noto'g'ri doza xavfini oshiradi.",
                "micro_steps": [
                    "Dori nomlarini bitta joyga yozing yoki retsept rasmini appga yuklang.",
                    "Aniq bo'lmagan dorini taxmin qilib ichmang.",
                    "Shifokor/hamshiradan jadvalni qayta tasdiqlang.",
                ],
                "family_task": "Yaqiningiz retseptni rasmga olib, dori nomlari va vaqtlarini birga tekshirsin.",
                "doctor_note": "Bemor dori jadvalida chalkashlik bildirgan; schedule reconciliation kerak.",
                "escalation": "doctor",
                "confidence": 85,
            },
            "family_support": {
                "title": "Yaqinlar qo'llovi rescue plan",
                "why_it_matters": "Yolg'izlik adherence xavfini oshiradi; bitta ishonchli odam ham davolanishni ushlab turishi mumkin.",
                "micro_steps": [
                    "Bitta ishonchli insonni tanlang va faqat aniq yordam so'rang.",
                    "Yordam matnini qisqa qiling: 'doza vaqtida eslatib qo'ying'.",
                    "Yordam bermaydigan odamlar bilan kasallik tafsilotini bo'lishmang.",
                ],
                "family_task": "Yaqiningiz har kuni faqat bir marta, muloyim va hukm qilmasdan eslatma bersin.",
                "doctor_note": "Bemor ijtimoiy qo'llov yetishmasligini bildirgan; family/supporter loopni ulash kerak.",
                "escalation": "family",
                "confidence": 76,
            },
            "unknown": {
                "title": "Sababni aniqlash rescue plan",
                "why_it_matters": "Davolanishni to'xtatish istagi odatda bitta ildiz sababdan keladi; sabab aniqlansa, yechim aniq bo'ladi.",
                "micro_steps": [
                    "Eng yaqin sababni tanlang: yon ta'sir, charchoq, pul, maxfiylik yoki foydasini sezmaslik.",
                    "Bugungi dozani to'xtatishdan oldin sababni bitta jumlada yozing.",
                    "Agar sabab kuchli bo'lsa, shifokor yoki yaqin insonni loopga qo'shing.",
                ],
                "family_task": "Yaqiningiz bemorni ayblamasdan: 'qaysi narsa qiyin bo'lyapti?' deb so'rasin.",
                "doctor_note": "Bemor davolanishni to'xtatish niyatini bildirdi, lekin sabab hali aniqlanmagan.",
                "escalation": "doctor",
                "confidence": 55,
            },
        }
    }
    uz_plan = plans["uz"].get(reason, plans["uz"]["unknown"])
    if language == "uz":
        return {"root_cause": reason, **uz_plan}
    if language == "ru":
        return {
            "root_cause": reason,
            "title": "План удержания лечения",
            "why_it_matters": uz_plan["why_it_matters"],
            "micro_steps": uz_plan["micro_steps"],
            "family_task": uz_plan["family_task"],
            "doctor_note": uz_plan["doctor_note"],
            "escalation": uz_plan["escalation"],
            "confidence": uz_plan["confidence"],
        }
    return {
        "root_cause": reason,
        "title": "Treatment rescue plan",
        "why_it_matters": uz_plan["why_it_matters"],
        "micro_steps": uz_plan["micro_steps"],
        "family_task": uz_plan["family_task"],
        "doctor_note": uz_plan["doctor_note"],
        "escalation": uz_plan["escalation"],
        "confidence": uz_plan["confidence"],
    }


def empathetic_dialogue_reply(message: str, language: str) -> dict | None:
    reason = classify_treatment_barrier(message)
    if reason is None:
        return None

    replies = {
        "uz": {
            "side_effect": (
                "Sizni tushundim. Yon ta'sirlar odamni davolanishdan sovutishi mumkin. "
                "Lekin dorini birdan to'xtatish xavfli bo'lishi mumkin. Qaysi belgi kuchliroq: ko'ngil aynishi, bosh og'riq, toshma yoki boshqa holatmi?"
            ),
            "fatigue": (
                "Charchoqni jiddiy qabul qilaman. Uzoq davolanish odamni ruhiy va jismoniy charchatadi. "
                "Bugungi vazifani kichraytiramiz: avval bir stakan suv, keyin bitta dozani ichish. Keyin dam olasiz."
            ),
            "money": (
                "Pul masalasi davolanishga to'siq bo'layotganini tushundim. Bu uyatli holat emas. "
                "Dorilarni to'xtatmasdan, shifokor yoki klinika bilan arzonroq/qo'llab-quvvatlovchi variantlarni so'rash kerak."
            ),
            "depression": (
                "Bu gaplaringiz juda muhim. Siz yolg'iz emassiz. Hozir davolanishni to'xtatishdan oldin yaqin inson yoki shifokor bilan gaplashish kerak. "
                "Agar o'zingizga zarar yetkazish fikri bo'lsa, darhol tez yordam yoki yaqin insoningizga murojaat qiling."
            ),
            "stigma": (
                "Maxfiylik masalasi juda real. Davolanishni davom ettirish uchun kasallik nomini hammaga aytish shart emas. "
                "Keling, eslatmalar va oilaviy yordamni diskret qilib sozlaymiz."
            ),
            "asymptomatic": (
                "O'zingizni yaxshi his qilayotganingiz yaxshi belgi, lekin bu davolanish kursi tugadi degani emas. "
                "Kursni shifokor aytgan muddatgacha davom ettirish relaps xavfini kamaytiradi."
            ),
            "forgetfulness": (
                "Bu dangasalik emas, odat tizimi muammosi. Eslatmani ovoz, rasm orqali tekshiruv va yaqin insonning yumshoq eslatmasi bilan yopamiz."
            ),
            "confusion": (
                "Dori jadvali chalkash bo'lsa, taxmin qilish xavfli. Retseptni rasm orqali o'qitamiz yoki shifokor bilan jadvalni qayta tasdiqlaymiz."
            ),
            "family_support": (
                "Yolg'iz ko'tarish qiyin. Birgina ishonchli odam ham davolanishni davom ettirishda katta farq qiladi."
            ),
            "unknown": (
                "Siz davolanishni to'xtatmoqchi ekaningizni eshitdim. Keling, sababini aniqlaymiz: yon ta'sirmi, charchoqmi, pul masalasimi, maxfiylikmi yoki foydasini sezmayapsizmi?"
            ),
        },
        "ru": {
            "side_effect": "Понимаю. Побочные эффекты могут сильно мешать лечению. Но резко прекращать приём может быть опасно. Что сильнее: тошнота, головная боль, сыпь или другое?",
            "fatigue": "Я слышу усталость. Длительное лечение выматывает. Давайте уменьшим задачу: вода, одна доза, затем отдых.",
            "money": "Понимаю, финансовый вопрос может мешать лечению. Не прекращайте приём самостоятельно: лучше спросить врача или клинику о доступных вариантах.",
            "depression": "Ваши слова важны. Вы не одни. Перед остановкой лечения поговорите с близким или врачом. Если есть мысли навредить себе, срочно обратитесь за помощью.",
            "stigma": "Понимаю вопрос приватности. Чтобы продолжать лечение, не обязательно раскрывать диагноз всем. Давайте сделаем поддержку более дискретной.",
            "asymptomatic": "Хорошо, что вы чувствуете себя лучше, но это не значит, что курс закончен. Завершение курса снижает риск возврата болезни.",
            "forgetfulness": "Это не лень, а проблема привычки. Закроем её напоминанием, проверкой и мягкой поддержкой близкого.",
            "confusion": "Если схема лекарств непонятна, лучше не угадывать. Нужно сверить рецепт или подтвердить расписание с врачом.",
            "family_support": "Одному проходить лечение трудно. Один надёжный человек может сильно помочь.",
            "unknown": "Я слышу, что вы хотите остановить лечение. Давайте поймём причину: побочные эффекты, усталость, деньги, приватность или ощущение, что лечение не помогает?",
        },
        "en": {
            "side_effect": "I hear you. Side effects can make treatment feel hard. Stopping suddenly may be risky. Which symptom is strongest: nausea, headache, rash, or something else?",
            "fatigue": "I hear the fatigue. Long treatment is exhausting. Let us make the task smaller: water first, one dose, then rest.",
            "money": "I understand that cost can block treatment. Please do not stop on your own; ask your doctor or clinic about lower-cost support options.",
            "depression": "What you said matters. You are not alone. Before stopping treatment, talk to a trusted person or doctor. If you may harm yourself, seek urgent help now.",
            "stigma": "Privacy is a real issue. Continuing treatment does not mean everyone must know the diagnosis. Let us make support more discreet.",
            "asymptomatic": "Feeling better is a good sign, but it does not mean the course is finished. Completing the course lowers relapse risk.",
            "forgetfulness": "This is not laziness; it is a habit-system problem. We can close it with voice reminders, verification, and a gentle family nudge.",
            "confusion": "If the medication schedule is unclear, do not guess. Use the prescription photo reader or confirm the schedule with your doctor.",
            "family_support": "Carrying this alone is hard. One trusted supporter can make treatment much easier to continue.",
            "unknown": "I hear that you want to stop treatment. Let us find the reason: side effects, fatigue, money, privacy, or not feeling the benefit?",
        },
    }

    actions = {
        "side_effect": ["Ko'ngil aynishi", "Toshma yoki isitma", "Shifokorga xabar berish"],
        "fatigue": ["Bugun bitta doza", "Ovozli eslatma yoqish", "Oiladan yumshoq eslatma"],
        "money": ["Qaysi xarajat to'siq?", "Shifokorga yordam so'rash", "Oiladan yordam so'rash"],
        "depression": ["Yaqin inson bilan gaplashish", "Shifokorga murojaat qilish"],
        "stigma": ["Maxfiylik kerak", "Oilaga diskret xabar", "Kasallik nomini yashirish"],
        "asymptomatic": ["Foydasini sezmayapman", "Kurs sanasini so'rash", "Shifokor bilan tasdiqlash"],
        "forgetfulness": ["Unutib qo'ydim", "Voice reminder", "Photo verify ishlatish"],
        "confusion": ["Qaysi dori?", "Retsept rasmini o'qish", "Jadvalni tasdiqlash"],
        "family_support": ["Oiladan yordam so'rash", "Ishonchli odam tanlash"],
        "unknown": ["Yon ta'sir bor", "Charchadim", "Pul masalasi", "Maxfiylik kerak", "Foydasini sezmayapman"],
    }
    return {
        "reply": replies.get(language, replies["uz"])[reason],
        "risk_flag": reason in {"side_effect", "depression", "money", "stigma", "asymptomatic", "unknown"},
        "suggested_actions": actions[reason],
        "dialogue_reason": reason,
        "rescue_plan": _rescue_plan(reason, language),
    }


def start_treatment_barrier_flow(db: Session, user: User, reason: str | None, language: str) -> dict:
    if reason is None or reason == "unknown":
        question = (
            "Sizni eshitdim. Davolanishni to'xtatish istagi odatda bitta aniq sababdan keladi. "
            "Qaysi biri sizga eng yaqin?"
        )
        state = upsert_conversation_state(
            db,
            user_id=user.id,
            intent="treatment_barrier",
            stage="awaiting_root_cause",
            slots={},
            last_question=question,
        )
        return {
            "reply": question,
            "risk_flag": True,
            "suggested_actions": _root_cause_actions(),
            "dialogue_reason": "unknown",
            "conversation_state": serialize_conversation_state(state),
        }

    question = _detail_question(reason)
    state = upsert_conversation_state(
        db,
        user_id=user.id,
        intent="treatment_barrier",
        stage="awaiting_details",
        slots={"root_cause": reason},
        last_question=question,
    )
    return {
        "reply": question,
        "risk_flag": reason in {"side_effect", "depression", "money", "stigma", "asymptomatic"},
        "suggested_actions": _detail_actions(reason),
        "dialogue_reason": reason,
        "conversation_state": serialize_conversation_state(state),
    }


def continue_conversation_state(db: Session, user: User, message: str, language: str) -> dict | None:
    state = get_active_conversation_state(db, user.id)
    if state is None or state.intent != "treatment_barrier":
        return None
    lowered = message.lower().strip()
    if lowered in {"bekor", "cancel", "stop", "to'xta", "orqaga"}:
        close_conversation_state(db, state, "cancelled")
        return {
            "reply": "Tushunarli. Bu flow to'xtatildi. Istasangiz, oddiy savol sifatida davom etamiz.",
            "risk_flag": False,
            "suggested_actions": [],
            "conversation_state": serialize_conversation_state(state),
        }

    slots = conversation_slots(state)
    if state.stage == "awaiting_root_cause":
        reason = _reason_from_message(message)
        if reason is None:
            question = "Aniqroq tanlaymiz. Qaysi sabab eng yaqin: yon ta'sir, charchoq, pul, maxfiylik, foydasini sezmaslik yoki dori chalkashuvi?"
            update_conversation_state(db, state, last_question=question)
            return {
                "reply": question,
                "risk_flag": True,
                "suggested_actions": _root_cause_actions(),
                "dialogue_reason": "unknown",
                "conversation_state": serialize_conversation_state(state),
            }
        slots["root_cause"] = reason
        question = _detail_question(reason)
        updated = update_conversation_state(db, state, stage="awaiting_details", slots=slots, last_question=question)
        return {
            "reply": question,
            "risk_flag": True,
            "suggested_actions": _detail_actions(reason),
            "dialogue_reason": reason,
            "conversation_state": serialize_conversation_state(updated),
        }

    if state.stage == "awaiting_details":
        reason = str(slots.get("root_cause") or _reason_from_message(message) or "unknown")
        slots["detail"] = message
        slots["detail_captured_at"] = "now"
        close_conversation_state(db, state, "resolved")
        plan = _rescue_plan(reason, language)
        escalation = trigger_chat_escalation(db, patient=user, reason=reason, detail=message, rescue_plan=plan)
        reply = _plan_ready_reply(reason, message)
        return {
            "reply": reply,
            "risk_flag": reason in {"side_effect", "depression", "money", "stigma", "asymptomatic", "unknown"},
            "suggested_actions": _final_plan_actions(reason),
            "dialogue_reason": reason,
            "rescue_plan": plan,
            "escalation": escalation,
            "conversation_state": serialize_conversation_state(state),
        }

    return None


def _detail_question(reason: str) -> str:
    questions = {
        "side_effect": "Qaysi belgi kuchliroq va qachondan beri: ko'ngil aynishi, bosh og'riq, toshma, sariqlik/qorin og'rig'i yoki boshqa holatmi?",
        "fatigue": "Charchoq nimadan ko'proq: davolanish uzoqligimi, har kuni eslashmi, yon ta'sirmi yoki ruhiy bosimmi?",
        "money": "Qaysi xarajat to'siq bo'lyapti: dori, yo'l, analiz, ovqat yoki boshqa narsa?",
        "depression": "Bu tushkunlik bugun kuchaydimi yoki bir necha kundan beri davom etyaptimi? Yaqin inson bilan gaplasha olasizmi?",
        "stigma": "Maxfiylikda eng katta xavf qayerda: uyda, ishda, qo'shnilar orasida yoki telefon notificationlarda?",
        "asymptomatic": "Foydasini sezmaslik nimada: belgi yo'qoldimi, dori yordam bermayapti deb o'ylayapsizmi yoki kurs juda uzun tuyulyaptimi?",
        "forgetfulness": "Qaysi vaqtda ko'proq unutyapsiz: ertalab, ishda, kechqurun yoki yo'l/uy ishlari paytida?",
        "confusion": "Chalkashlik qaysi joyda: qaysi dori, qachon ichish, ovqat bilanmi yoki dozalar sonimi?",
        "family_support": "Kimdan yordam so'rash mumkin: oila a'zosi, do'st, shifokor yoki Telegram orqali eslatma?",
        "unknown": "Bitta jumlada yozing: davolanishni davom ettirishga aynan nima xalaqit beryapti?",
    }
    return questions.get(reason, questions["unknown"])


def _plan_ready_reply(reason: str, detail: str) -> str:
    lead = {
        "side_effect": "Belgini aniqladik. Yon ta'sirda asosiy qoida: dorini o'zingizcha to'xtatmang, lekin red-flag belgilarni shifokorga tez yetkazing.",
        "fatigue": "Charchoq sababini ajratdik. Endi maqsad davolanishni katta vazifa emas, bugungi bitta kichik qadamga aylantirish.",
        "money": "Moliyaviy to'siqni ajratdik. Bu uyat emas; yashirilsa, dori uzilishi xavfi oshadi.",
        "depression": "Ruhiy bosim signalini jiddiy qabul qilamiz. Bugun yolg'iz qaror qilmang.",
        "stigma": "Maxfiylik sababini ajratdik. Davolanishni davom ettirish uchun kasallik nomini hammaga aytish shart emas.",
        "asymptomatic": "Foydasini sezmaslik sababini ajratdik. O'zingizni yaxshi his qilish kurs tugaganini anglatmaydi.",
        "forgetfulness": "Unutish patternini ajratdik. Bu dangasalik emas, routine trigger muammosi.",
        "confusion": "Dori chalkashuvini ajratdik. Taxmin qilib ichish xavfli; jadvalni tasdiqlash kerak.",
        "family_support": "Qo'llov ehtiyojini ajratdik. Bitta ishonchli odam ham adherence'ni ushlab turishi mumkin.",
        "unknown": "Sababni yozib oldim. Endi uni kichik reja bilan yopamiz.",
    }
    return f"{lead.get(reason, lead['unknown'])}\n\nSiz yozgan detail: {detail}"


def _final_plan_actions(reason: str) -> list[dict]:
    base = [
        _action("show_doctor", "Shifokorga ko'rsatish", "Shifokorga ko'rsatish"),
        _action("continue_ai", "AI bilan davom etish", "Yana bir savolim bor"),
    ]
    if reason in {"side_effect", "depression", "money", "asymptomatic", "confusion"}:
        return [_action("contact_doctor", "Shifokorga xabar berish", "Shifokorga xabar berish"), *base]
    if reason in {"fatigue", "forgetfulness", "family_support", "stigma"}:
        return [_action("family_support", "Oiladan yordam so'rash", "Oiladan yordam so'rash"), *base]
    return base


def save_chat_message(db: Session, user_id: int, role: str, content: str) -> ChatMessage:
    message = ChatMessage(user_id=user_id, role=role, content=content)
    db.add(message)
    db.commit()
    db.refresh(message)
    return message


def get_chat_history(db: Session, user_id: int, limit: int = 6) -> list[ChatMessage]:
    stmt = (
        select(ChatMessage)
        .where(ChatMessage.user_id == user_id)
        .order_by(ChatMessage.timestamp.desc())
        .limit(limit)
    )
    return list(reversed(list(db.scalars(stmt).all())))


def format_chat_history(history: list[ChatMessage]) -> str:
    if not history:
        return "- Oldingi chat yo'q"
    return "\n".join(f"- {item.role}: {item.content}" for item in history[-6:])


def recent_mood_signal(history: list[ChatMessage]) -> str:
    for item in reversed(history):
        if item.content.startswith("__checkin__"):
            for part in item.content.split():
                if part.startswith("mood="):
                    return part.split("=", 1)[1]
    return "unknown"


def _clip(value: str | None, limit: int = 180) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return f"{text[: limit - 3].rstrip()}..."


def get_active_safety_signals(db: Session, patient_id: int, limit: int = 6) -> list[SafetySignal]:
    stmt = (
        select(SafetySignal)
        .where(SafetySignal.patient_id == patient_id, SafetySignal.status == "active")
        .order_by(SafetySignal.updated_at.desc())
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


def format_clinical_profile_context(profile: dict) -> str:
    rows = []
    conditions = ", ".join(profile.get("conditions") or [])
    allergies = ", ".join(profile.get("allergies") or [])
    if conditions:
        rows.append(f"- Chronic/qo'shimcha holatlar: {conditions}")
    if allergies:
        rows.append(f"- Allergiyalar: {allergies}")
    if profile.get("kidney_disease"):
        rows.append("- Buyrak kasalligi bor: dori/dose savollarida ehtiyotkorlik kerak")
    if profile.get("liver_disease"):
        rows.append("- Jigar kasalligi bor: gepatotoksik dori va alkohol bo'yicha ehtiyotkorlik kerak")
    pregnancy = profile.get("pregnancy_status")
    if pregnancy and pregnancy not in {"not_applicable", "none"}:
        rows.append(f"- Homiladorlik holati: {pregnancy}")
    alcohol = profile.get("alcohol_use")
    if alcohol and alcohol != "unknown":
        rows.append(f"- Alkohol iste'moli: {alcohol}")
    risk_context = ", ".join(profile.get("risk_context") or [])
    if risk_context:
        rows.append(f"- Risk konteksti: {risk_context}")
    if profile.get("notes"):
        rows.append(f"- Klinik eslatma: {_clip(profile.get('notes'), 160)}")
    return "\n".join(rows) if rows else "- Klinik profilda maxsus cheklov kiritilmagan"


def format_active_safety_signals(signals: list[SafetySignal]) -> str:
    if not signals:
        return "- Aktiv safety signal yo'q"
    severity_rank = {"urgent": 0, "high": 1, "caution": 2, "medium": 3, "low": 4}
    sorted_signals = sorted(signals, key=lambda item: (severity_rank.get(item.severity, 9), item.updated_at), reverse=False)
    rows = []
    for signal in sorted_signals[:6]:
        rows.append(
            f"- [{signal.severity}] {signal.title}: {_clip(signal.message, 140)} "
            f"Keyingi qadam: {_clip(signal.action, 120)}"
        )
    return "\n".join(rows)


def format_medication_adherence_patterns(medications: list[Medication], doses: list[dict]) -> str:
    if not medications:
        return "- Faol dori yo'q"

    buckets: dict[int, dict] = {
        medication.id: {
            "name": medication.name,
            "dosage": medication.dosage,
            "due": 0,
            "taken": 0,
            "late": 0,
            "missed": 0,
            "other": 0,
            "recent": [],
        }
        for medication in medications
    }

    for dose in sorted(doses, key=lambda item: item["scheduled_time"]):
        medication = dose["medication"]
        bucket = buckets.get(medication.id)
        if bucket is None:
            continue
        status = str(dose.get("status") or "unknown")
        if status == "upcoming":
            continue
        bucket["due"] += 1
        if status in {"taken", "late", "missed"}:
            bucket[status] += 1
        else:
            bucket["other"] += 1
        if len(bucket["recent"]) < 10:
            bucket["recent"].append(status)

    rows = []
    for bucket in buckets.values():
        due = int(bucket["due"])
        if due == 0:
            rows.append(f"- {bucket['name']} {bucket['dosage']}: 7 kunda hali baholanadigan doza yo'q")
            continue
        effective_taken = int(bucket["taken"]) + int(bucket["late"])
        rate = round((effective_taken / due) * 100)
        pattern_flags = []
        if bucket["missed"]:
            pattern_flags.append(f"{bucket['missed']} missed")
        if bucket["late"]:
            pattern_flags.append(f"{bucket['late']} late")
        if not pattern_flags:
            pattern_flags.append("barqaror")
        rows.append(
            f"- {bucket['name']} {bucket['dosage']}: {rate}% bajarilgan "
            f"({effective_taken}/{due}); pattern: {', '.join(pattern_flags)}; "
            f"oxirgi statuslar: {', '.join(bucket['recent'][-5:])}"
        )
    return "\n".join(rows)


def _top_safety_signal(signals: list[SafetySignal]) -> SafetySignal | None:
    if not signals:
        return None
    severity_rank = {"urgent": 0, "high": 1, "caution": 2, "medium": 3, "low": 4}
    return sorted(signals, key=lambda item: (severity_rank.get(item.severity, 9), item.updated_at))[0]


def _worst_medication_pattern(doses: list[dict]) -> dict | None:
    buckets: dict[int, dict] = {}
    for dose in doses:
        status = str(dose.get("status") or "unknown")
        if status == "upcoming":
            continue
        medication = dose["medication"]
        bucket = buckets.setdefault(
            medication.id,
            {"name": medication.name, "due": 0, "taken_or_late": 0, "missed": 0, "late": 0},
        )
        bucket["due"] += 1
        if status in {"taken", "late"}:
            bucket["taken_or_late"] += 1
        if status == "missed":
            bucket["missed"] += 1
        if status == "late":
            bucket["late"] += 1
    candidates = [bucket for bucket in buckets.values() if bucket["due"] > 0]
    if not candidates:
        return None
    for bucket in candidates:
        bucket["rate"] = round((bucket["taken_or_late"] / bucket["due"]) * 100)
    return sorted(candidates, key=lambda item: (item["rate"], -item["missed"], item["name"]))[0]


def _dose_names(doses: list[dict], *, status: str, limit: int = 3) -> str:
    names = []
    seen = set()
    for dose in doses:
        if dose.get("status") != status:
            continue
        name = dose["medication"].name
        if name in seen:
            continue
        seen.add(name)
        names.append(name)
        if len(names) >= limit:
            break
    return ", ".join(names)


def _next_upcoming_dose(patient: User, today_doses: list[dict]) -> str | None:
    upcoming = [dose for dose in today_doses if dose.get("status") == "upcoming"]
    if not upcoming:
        return None
    upcoming.sort(key=lambda item: item["scheduled_time"])
    dose = upcoming[0]
    local_time = dose["scheduled_time"].astimezone(get_user_timezone(patient.timezone)).strftime("%H:%M")
    return f"{dose['medication'].name} ({local_time})"


def daily_guidance_reply(db: Session, user: User, language: str) -> dict:
    today_doses = get_window_doses(db, user, 1)
    recent_doses = get_window_doses(db, user, 7)
    signals = get_active_safety_signals(db, user.id)
    top_signal = _top_safety_signal(signals)
    worst_pattern = _worst_medication_pattern(recent_doses)
    missed_today = [dose for dose in today_doses if dose.get("status") == "missed"]
    late_today = [dose for dose in today_doses if dose.get("status") == "late"]
    next_dose = _next_upcoming_dose(user, today_doses)

    if language == "ru":
        parts = []
        if top_signal:
            parts.append(f"Главный пункт на сегодня: {top_signal.title}. {top_signal.action}")
        if missed_today:
            parts.append(f"Сегодня пропущено доз: {len(missed_today)} ({_dose_names(today_doses, status='missed')}). Не удваивайте следующую дозу самостоятельно; следуйте назначенной схеме и при сомнении свяжитесь с врачом.")
        elif late_today:
            parts.append(f"Есть поздняя доза: {_dose_names(today_doses, status='late')}. Следующий шаг — стабилизировать время приёма, не меняя дозу самостоятельно.")
        elif next_dose:
            parts.append(f"Следующая доза по плану: {next_dose}. Подготовьте лекарство заранее.")
        else:
            parts.append("На сегодня явных невыполненных доз не видно.")
        if worst_pattern and worst_pattern["rate"] < 80:
            parts.append(f"Самый слабый pattern за 7 дней: {worst_pattern['name']} — {worst_pattern['rate']}%, пропусков: {worst_pattern['missed']}. Стоит отдельно понять причину: время, побочный эффект или путаница.")
        return {
            "reply": " ".join(parts[:3]),
            "risk_flag": bool(top_signal or missed_today or (worst_pattern and worst_pattern["rate"] < 80)),
            "suggested_actions": ["Проверить расписание", "Показать врачу", "Уточнить причину пропусков"],
            "daily_guidance": {
                "top_signal_id": top_signal.id if top_signal else None,
                "missed_today": len(missed_today),
                "late_today": len(late_today),
                "next_dose": next_dose,
                "weakest_medication_pattern": worst_pattern,
            },
        }

    if language == "en":
        parts = []
        if top_signal:
            parts.append(f"Today's first priority is: {top_signal.title}. {top_signal.action}")
        if missed_today:
            parts.append(f"You have {len(missed_today)} missed dose(s) today ({_dose_names(today_doses, status='missed')}). Do not double the next dose on your own; follow the prescribed plan and contact your doctor if unsure.")
        elif late_today:
            parts.append(f"There is a late dose today: {_dose_names(today_doses, status='late')}. Focus on stabilizing the timing without changing the dose yourself.")
        elif next_dose:
            parts.append(f"Your next planned dose is {next_dose}. Prepare it before the reminder.")
        else:
            parts.append("I do not see an unfinished dose for today.")
        if worst_pattern and worst_pattern["rate"] < 80:
            parts.append(f"The weakest 7-day pattern is {worst_pattern['name']} at {worst_pattern['rate']}%, with {worst_pattern['missed']} missed dose(s). The next step is to identify the reason: timing, side effect, or confusion.")
        return {
            "reply": " ".join(parts[:3]),
            "risk_flag": bool(top_signal or missed_today or (worst_pattern and worst_pattern["rate"] < 80)),
            "suggested_actions": ["Review schedule", "Show doctor", "Find missed-dose reason"],
            "daily_guidance": {
                "top_signal_id": top_signal.id if top_signal else None,
                "missed_today": len(missed_today),
                "late_today": len(late_today),
                "next_dose": next_dose,
                "weakest_medication_pattern": worst_pattern,
            },
        }

    parts = []
    if top_signal:
        parts.append(f"Bugungi birinchi e'tibor: {top_signal.title}. {top_signal.action}")
    if missed_today:
        parts.append(f"Bugun {len(missed_today)} ta doza o'tib ketgan ({_dose_names(today_doses, status='missed')}). Keyingi dozani o'zingizcha ikki baravar qilmang; belgilangan rejaga qayting va noaniqlik bo'lsa shifokorga yozing.")
    elif late_today:
        parts.append(f"Bugun kech ichilgan doza bor: {_dose_names(today_doses, status='late')}. Hozir maqsad dozani o'zgartirmasdan vaqtni barqarorlashtirish.")
    elif next_dose:
        parts.append(f"Keyingi rejalangan doza: {next_dose}. Eslatma kelishidan oldin dorini tayyorlab qo'ying.")
    else:
        parts.append("Bugun bajarilmagan doza ko'rinmayapti.")
    if worst_pattern and worst_pattern["rate"] < 80:
        parts.append(f"7 kunlik eng zaif pattern: {worst_pattern['name']} — {worst_pattern['rate']}%, missed: {worst_pattern['missed']}. Sababni alohida ajrating: vaqt noqulaymi, yon ta'sirmi yoki jadval chalkashmi.")
    return {
        "reply": " ".join(parts[:3]),
        "risk_flag": bool(top_signal or missed_today or (worst_pattern and worst_pattern["rate"] < 80)),
        "suggested_actions": ["Jadvalni tekshirish", "Shifokorga ko'rsatish", "Missed sababini aniqlash"],
        "daily_guidance": {
            "top_signal_id": top_signal.id if top_signal else None,
            "missed_today": len(missed_today),
            "late_today": len(late_today),
            "next_dose": next_dose,
            "weakest_medication_pattern": worst_pattern,
        },
    }


def adherence_review_reply(db: Session, user: User, language: str) -> dict:
    today_doses = get_window_doses(db, user, 1)
    recent_doses = get_window_doses(db, user, 7)
    adherence_rate = compute_adherence_rate(db, user.id, 7)
    timezone = get_user_timezone(user.timezone)

    today_rows = []
    for dose in sorted(today_doses, key=lambda item: item["scheduled_time"]):
        medication = dose["medication"]
        local_time = dose["scheduled_time"].astimezone(timezone).strftime("%H:%M")
        status = str(dose.get("status") or "upcoming")
        today_rows.append(
            {
                "medication_id": medication.id,
                "name": medication.name,
                "dosage": medication.dosage,
                "scheduled_time": local_time,
                "status": status,
                "action": _dose_status_action(status, language),
            }
        )

    buckets: dict[int, dict] = {}
    for dose in recent_doses:
        medication = dose["medication"]
        bucket = buckets.setdefault(
            medication.id,
            {
                "medication_id": medication.id,
                "name": medication.name,
                "dosage": medication.dosage,
                "due": 0,
                "taken": 0,
                "late": 0,
                "missed": 0,
                "skipped": 0,
                "rate": None,
                "advice": "",
            },
        )
        status = str(dose.get("status") or "upcoming")
        if not is_due_dose(dose.get("log"), dose["scheduled_time"]):
            continue
        bucket["due"] += 1
        if status == "taken":
            bucket["taken"] += 1
        elif status == "late":
            bucket["late"] += 1
        elif status == "skipped":
            bucket["skipped"] += 1
        else:
            bucket["missed"] += 1

    medication_rows = []
    for bucket in buckets.values():
        completed = int(bucket["taken"]) + int(bucket["late"])
        due = int(bucket["due"])
        bucket["rate"] = round((completed / due) * 100, 1) if due else None
        bucket["advice"] = _medication_adherence_advice(bucket, language)
        medication_rows.append(bucket)

    medication_rows.sort(
        key=lambda item: (
            999 if item["rate"] is None else item["rate"],
            -int(item["missed"]),
            -int(item["late"]),
            str(item["name"]).lower(),
        )
    )

    missed_today = [row for row in today_rows if row["status"] == "missed"]
    late_today = [row for row in today_rows if row["status"] == "late"]
    weak_medications = [row for row in medication_rows if row["rate"] is not None and row["rate"] < 80]
    missed_7d = sum(int(row["missed"]) for row in medication_rows)
    late_7d = sum(int(row["late"]) for row in medication_rows)
    recommendation = _adherence_recommendation(missed_today, late_today, weak_medications, language)

    if language == "ru":
        if missed_today:
            reply = f"Сегодня есть пропущенные дозы: {', '.join(row['name'] for row in missed_today)}. Не удваивайте следующую дозу самостоятельно; вернитесь к назначенной схеме и уточните у врача, если сомневаетесь."
        elif late_today:
            reply = f"Сегодня есть поздняя доза: {', '.join(row['name'] for row in late_today)}. Сейчас лучше стабилизировать время, не меняя дозу самостоятельно."
        elif missed_7d:
            weakest = weak_medications[0]["name"] if weak_medications else medication_rows[0]["name"] if medication_rows else "лекарство"
            reply = f"Сегодня явного пропуска не вижу, но за 7 дней есть {missed_7d} пропущенных доз. Самый слабый участок: {weakest}. Нужно понять причину: время, побочный эффект или путаница."
        else:
            reply = f"На сегодня явных пропусков не вижу. 7-дневная приверженность: {adherence_rate}%."
    elif language == "en":
        if missed_today:
            reply = f"Today I see missed dose(s): {', '.join(row['name'] for row in missed_today)}. Do not double the next dose yourself; return to the prescribed plan and ask your doctor if unsure."
        elif late_today:
            reply = f"Today I see a late dose: {', '.join(row['name'] for row in late_today)}. Focus on stabilizing timing without changing the dose yourself."
        elif missed_7d:
            weakest = weak_medications[0]["name"] if weak_medications else medication_rows[0]["name"] if medication_rows else "a medicine"
            reply = f"I do not see a missed dose today, but there are {missed_7d} missed dose(s) in the last 7 days. The weakest point is {weakest}. The next step is to identify the reason: timing, side effect, or confusion."
        else:
            reply = f"I do not see a missed dose for today. Your 7-day adherence is {adherence_rate}%."
    else:
        if missed_today:
            reply = f"Bugun ichilmagan doza bor: {', '.join(row['name'] for row in missed_today)}. Keyingi dozani o'zingizcha ikki baravar qilmang; retseptdagi rejaga qayting va noaniqlik bo'lsa shifokorga yozing."
        elif late_today:
            reply = f"Bugun kech ichilgan doza bor: {', '.join(row['name'] for row in late_today)}. Hozir maqsad dozani o'zgartirmasdan vaqtni barqarorlashtirish."
        elif missed_7d:
            weakest = weak_medications[0]["name"] if weak_medications else medication_rows[0]["name"] if medication_rows else "dori"
            reply = f"Bugun ichilmagan doza ko'rinmayapti, lekin 7 kunda {missed_7d} ta missed doza bor. Eng zaif joy: {weakest}. Sababni ajratish kerak: vaqt noqulaymi, yon ta'sirmi yoki jadval chalkashmi."
        else:
            reply = f"Bugun ichilmagan doza ko'rinmayapti. 7 kunlik adherence: {adherence_rate}%."

    return {
        "reply": reply,
        "risk_flag": bool(missed_today or late_today or weak_medications),
        "suggested_actions": ["Bugungi jadval", "Missed sababini aniqlash", "Shifokorga savol"],
        "dialogue_reason": "forgetfulness" if missed_today or late_today else "confusion",
        "adherence_summary": {
            "adherence_rate_7d": adherence_rate,
            "missed_7d": missed_7d,
            "late_7d": late_7d,
            "today": today_rows,
            "medications": medication_rows[:6],
            "recommendation": recommendation,
        },
    }


def log_taken_from_chat(db: Session, user: User, message: str, language: str) -> dict | None:
    if not is_log_taken_intent(message):
        return None

    today_doses = get_window_doses(db, user, 1)
    should_mark_all = is_all_doses_log_intent(message)
    candidates = today_doses if should_mark_all else _candidate_doses_from_message(today_doses, message)
    pending = [dose for dose in candidates if str(dose.get("status") or "") not in {"taken", "skipped"}]
    if not pending:
        reply = _no_pending_dose_reply(language)
        return {
            "reply": reply,
            "risk_flag": False,
            "suggested_actions": ["Bugungi jadval", "Progressim qanday?"],
            "adherence_log_action": None,
        }

    now = utc_now()
    selected_doses = pending if should_mark_all else [_select_dose_to_mark_taken(pending, user)]
    actions = []
    for selected in selected_doses:
        medication = selected["medication"]
        delay_minutes = max(int((now - selected["scheduled_time"]).total_seconds() // 60), 0)
        status = "taken" if delay_minutes <= 15 else "late"
        log = upsert_adherence_log(
            db,
            patient_id=user.id,
            medication_id=medication.id,
            scheduled_time=selected["scheduled_time"],
            taken_at=now,
            status=status,
            delay_minutes=delay_minutes,
            notes="AI chat orqali belgilandi",
        )
        actions.append(_adherence_log_action_payload(user, selected, log, status, delay_minutes, ""))
    refresh_patient_decision_state(db, user)

    summary = adherence_review_reply(db, user, language)
    any_late = any(action["status"] == "late" for action in actions)
    primary_action = actions[0]
    if len(actions) > 1:
        names_text = ", ".join(action["medication_name"] for action in actions[:4])
        if language == "ru":
            reply = f"Отметил {len(actions)} доз(ы): {names_text}. {'Некоторые дозы отмечены как поздние. ' if any_late else ''}{summary['adherence_summary']['recommendation']}"
        elif language == "en":
            reply = f"Logged {len(actions)} dose(s): {names_text}. {'Some were marked late. ' if any_late else ''}{summary['adherence_summary']['recommendation']}"
        else:
            reply = f"{len(actions)} ta doza belgilandi: {names_text}. {'Ayrimlari kech ichildi. ' if any_late else ''}{summary['adherence_summary']['recommendation']}"
    else:
        medication_name = primary_action["medication_name"]
        dosage = primary_action["dosage"]
        local_time = primary_action["scheduled_time"]
        status = primary_action["status"]
        if language == "ru":
            reply = f"Отметил: {medication_name} {dosage} ({local_time}) — {'принято поздно' if status == 'late' else 'принято'}. {summary['adherence_summary']['recommendation']}"
        elif language == "en":
            reply = f"Logged: {medication_name} {dosage} ({local_time}) — {'taken late' if status == 'late' else 'taken'}. {summary['adherence_summary']['recommendation']}"
        else:
            reply = f"Belgiladim: {medication_name} {dosage} ({local_time}) — {'kech ichildi' if status == 'late' else 'ichildi'}. {summary['adherence_summary']['recommendation']}"

    for action in actions:
        action["message"] = reply

    return {
        **summary,
        "reply": reply,
        "risk_flag": summary["risk_flag"] or any_late,
        "suggested_actions": ["Progressim qanday?", "Bugungi jadval", "Missed sababini aniqlash"],
        "adherence_log_action": primary_action,
        "adherence_log_actions": actions,
    }


def log_missed_from_chat(db: Session, user: User, message: str, language: str) -> dict | None:
    if not is_log_missed_intent(message):
        return None

    today_doses = get_window_doses(db, user, 1)
    should_mark_all = is_all_doses_log_intent(message)
    candidates = today_doses if should_mark_all else _candidate_doses_from_message(today_doses, message)
    pending = [dose for dose in candidates if str(dose.get("status") or "") not in {"taken", "skipped"}]
    if not pending:
        reply = _no_pending_missed_reply(language)
        return {
            "reply": reply,
            "risk_flag": False,
            "suggested_actions": ["Bugungi jadval", "Progressim qanday?"],
            "adherence_log_action": None,
        }

    selected_doses = pending if should_mark_all else [_select_dose_to_mark_missed(pending, user)]
    actions = []
    for selected in selected_doses:
        log = upsert_adherence_log(
            db,
            patient_id=user.id,
            medication_id=selected["medication"].id,
            scheduled_time=selected["scheduled_time"],
            taken_at=None,
            status="missed",
            delay_minutes=0,
            notes="AI chat orqali missed deb belgilandi",
        )
        actions.append(_adherence_log_action_payload(user, selected, log, "missed", 0, ""))
    refresh_patient_decision_state(db, user)

    summary = adherence_review_reply(db, user, language)
    primary_action = actions[0]
    if len(actions) > 1:
        names_text = ", ".join(action["medication_name"] for action in actions[:4])
        if language == "ru":
            reply = f"Отметил {len(actions)} пропущенных доз(ы): {names_text}. Не удваивайте следующую дозу самостоятельно; вернитесь к назначенной схеме."
        elif language == "en":
            reply = f"Marked {len(actions)} dose(s) as missed: {names_text}. Do not double the next dose yourself; return to the prescribed plan."
        else:
            reply = f"{len(actions)} ta doza missed deb belgilandi: {names_text}. Keyingi dozani o'zingizcha ikki baravar qilmang; retseptdagi rejaga qayting."
    else:
        medication_name = primary_action["medication_name"]
        dosage = primary_action["dosage"]
        local_time = primary_action["scheduled_time"]
        if language == "ru":
            reply = f"Отметил пропуск: {medication_name} {dosage} ({local_time}). Не удваивайте следующую дозу самостоятельно; вернитесь к назначенной схеме и уточните у врача, если сомневаетесь."
        elif language == "en":
            reply = f"Marked missed: {medication_name} {dosage} ({local_time}). Do not double the next dose yourself; return to the prescribed plan and ask your doctor if unsure."
        else:
            reply = f"Missed deb belgiladim: {medication_name} {dosage} ({local_time}). Keyingi dozani o'zingizcha ikki baravar qilmang; retseptdagi rejaga qayting va noaniqlik bo'lsa shifokorga yozing."

    for action in actions:
        action["message"] = reply

    return {
        **summary,
        "reply": reply,
        "risk_flag": True,
        "suggested_actions": ["Missed sababini aniqlash", "Progressim qanday?", "Shifokorga savol"],
        "dialogue_reason": "forgetfulness",
        "adherence_log_action": primary_action,
        "adherence_log_actions": actions,
    }


def _adherence_log_action_payload(
    user: User,
    dose: dict,
    log: AdherenceLog,
    status: str,
    delay_minutes: int,
    message: str,
) -> dict:
    medication = dose["medication"]
    return {
        "medication_id": medication.id,
        "medication_name": medication.name,
        "dosage": medication.dosage,
        "scheduled_time": dose["scheduled_time"].astimezone(get_user_timezone(user.timezone)).strftime("%H:%M"),
        "status": status,
        "delay_minutes": delay_minutes,
        "log_id": log.id,
        "message": message,
    }


def _candidate_doses_from_message(today_doses: list[dict], message: str) -> list[dict]:
    folded = _fold_text(message)
    matched = []
    for dose in today_doses:
        medication = dose["medication"]
        names = {
            _fold_text(medication.name),
            _fold_text(LOCAL_NAME_ALIASES.get(_fold_text(medication.name), medication.name)),
        }
        if any(name and name in folded for name in names):
            matched.append(dose)
    return matched or today_doses


def _select_dose_to_mark_taken(doses: list[dict], user: User) -> dict:
    current = utc_now()
    past = [dose for dose in doses if dose["scheduled_time"] <= current]
    if past:
        return sorted(past, key=lambda item: item["scheduled_time"], reverse=True)[0]
    return sorted(doses, key=lambda item: item["scheduled_time"])[0]


def _select_dose_to_mark_missed(doses: list[dict], user: User) -> dict:
    current = utc_now()
    past = [dose for dose in doses if dose["scheduled_time"] <= current]
    if past:
        return sorted(past, key=lambda item: item["scheduled_time"], reverse=True)[0]
    return sorted(doses, key=lambda item: item["scheduled_time"])[0]


def _no_pending_dose_reply(language: str) -> str:
    if language == "ru":
        return "Сегодня я не вижу дозы, которую нужно отметить как принятую. Если вы приняли лекарство за другой день, откройте журнал приёма."
    if language == "en":
        return "I do not see a pending dose to mark as taken today. If this was for another day, use the adherence history."
    return "Bugun 'ichildi' deb belgilaydigan pending doza ko'rinmadi. Agar boshqa kun uchun bo'lsa, adherence tarixidan belgilang."


def _no_pending_missed_reply(language: str) -> str:
    if language == "ru":
        return "Сегодня я не вижу дозы, которую нужно отметить как пропущенную. Если это другой день, откройте журнал приёма."
    if language == "en":
        return "I do not see a pending dose to mark as missed today. If this was for another day, use the adherence history."
    return "Bugun 'missed' deb belgilaydigan pending doza ko'rinmadi. Agar boshqa kun uchun bo'lsa, adherence tarixidan belgilang."


def _dose_status_action(status: str, language: str) -> str:
    if language == "ru":
        return {
            "taken": "Принято, продолжайте по плану.",
            "late": "Поздно принято; стабилизируйте время.",
            "missed": "Не удваивайте дозу самостоятельно.",
            "skipped": "Отметьте причину пропуска.",
            "upcoming": "Подготовьте лекарство заранее.",
        }.get(status, "Следуйте назначенной схеме.")
    if language == "en":
        return {
            "taken": "Taken; continue the plan.",
            "late": "Taken late; stabilize the timing.",
            "missed": "Do not double the next dose yourself.",
            "skipped": "Record the reason for skipping.",
            "upcoming": "Prepare the medicine before the reminder.",
        }.get(status, "Follow the prescribed plan.")
    return {
        "taken": "Ichilgan; rejani davom ettiring.",
        "late": "Kech ichilgan; vaqtni barqarorlashtiring.",
        "missed": "Keyingi dozani ikki baravar qilmang.",
        "skipped": "O'tkazish sababini yozib qo'ying.",
        "upcoming": "Eslatma kelishidan oldin dorini tayyorlang.",
    }.get(status, "Retseptdagi rejaga amal qiling.")


def _medication_adherence_advice(bucket: dict, language: str) -> str:
    name = str(bucket["name"])
    missed = int(bucket["missed"])
    late = int(bucket["late"])
    rate = bucket.get("rate")
    if language == "ru":
        if missed >= 2 or (rate is not None and rate < 70):
            return f"{name}: найдите причину пропусков — время, побочный эффект или путаница."
        if late >= 2:
            return f"{name}: чаще принимается поздно; привяжите время к привычке."
        return f"{name}: явного слабого паттерна нет."
    if language == "en":
        if missed >= 2 or (rate is not None and rate < 70):
            return f"{name}: identify the missed-dose reason — timing, side effect, or confusion."
        if late >= 2:
            return f"{name}: often late; tie the dose time to a daily habit."
        return f"{name}: no clear weak pattern."
    if missed >= 2 or (rate is not None and rate < 70):
        return f"{name}: missed sababini ajrating — vaqt noqulaymi, yon ta'sirmi yoki chalkashuvmi."
    if late >= 2:
        return f"{name}: ko'p kechikmoqda; dozani kundalik odatga bog'lang."
    return f"{name}: aniq zaif pattern ko'rinmadi."


def _adherence_recommendation(missed_today: list[dict], late_today: list[dict], weak_medications: list[dict], language: str) -> str:
    if language == "ru":
        if missed_today:
            return "Сегодня сначала вернитесь к плану: не удваивайте дозу, отметьте причину пропуска и при сомнении свяжитесь с врачом."
        if late_today:
            return "Главная задача — стабилизировать время приёма без самостоятельного изменения дозы."
        if weak_medications:
            return "Есть слабый 7-дневный паттерн; стоит разобрать причину по конкретному лекарству."
        return "Режим выглядит стабильным; продолжайте по назначению."
    if language == "en":
        if missed_today:
            return "First return to the plan today: do not double the dose, record the missed-dose reason, and ask your doctor if unsure."
        if late_today:
            return "The main task is stabilizing timing without changing the dose yourself."
        if weak_medications:
            return "There is a weak 7-day pattern; identify the reason for the specific medicine."
        return "The routine looks stable; continue as prescribed."
    if missed_today:
        return "Bugun avval rejaga qayting: dozani ikki baravar qilmang, missed sababini yozing va noaniqlik bo'lsa shifokorga yozing."
    if late_today:
        return "Asosiy vazifa — dozani o'zgartirmasdan vaqtni barqarorlashtirish."
    if weak_medications:
        return "7 kunlik zaif pattern bor; qaysi dori va qaysi sabab ekanini ajrating."
    return "Reja barqaror ko'rinyapti; retsept bo'yicha davom eting."


def build_patient_context(db: Session, user: User, language: str) -> dict:
    medications = list(
        db.scalars(
            select(Medication).where(Medication.patient_id == user.id, Medication.is_active.is_(True))
        ).all()
    )
    history = get_chat_history(db, user.id, 6)
    clinical_profile = clinical_profile_snapshot(db, user)
    active_signals = get_active_safety_signals(db, user.id)
    adherence_rate = compute_adherence_rate(db, user.id, 7)
    recent_doses = get_window_doses(db, user, 7)
    missed_count = sum(1 for dose in recent_doses if dose["status"] == "missed")
    late_count = sum(1 for dose in recent_doses if dose["status"] == "late")
    today_doses = get_window_doses(db, user, 1)
    diseases = ", ".join(sorted({med.disease for med in medications if med.disease})) or "Unknown"
    return {
        "patient_name": user.full_name,
        "age": user.age or "Noma'lum",
        "diseases": diseases,
        "adherence_rate": adherence_rate,
        "missed_count": missed_count,
        "late_count": late_count,
        "clinical_profile_context": format_clinical_profile_context(clinical_profile),
        "active_safety_signals": format_active_safety_signals(active_signals),
        "medication_adherence_patterns": format_medication_adherence_patterns(medications, recent_doses),
        "active_medications": format_active_medications(medications, language),
        "today_dose_status": format_today_dose_status(today_doses),
        "recent_mood": recent_mood_signal(history),
        "recent_chat_history": format_chat_history(history),
        "language": language,
    }


def format_active_medications(medications: list[Medication], language: str = "uz") -> str:
    if not medications:
        return "- Faol dori yo'q"
    rows = []
    for med in medications:
        med_times = parse_medication_times(med.times)
        times = ", ".join(med_times)
        disease = f" ({med.disease})" if med.disease else ""
        instructions = f"; ko'rsatma: {med.instructions}" if med.instructions else ""
        knowledge = medication_snapshot_for_analysis(med, language=language, doses_per_day=len(med_times))
        knowledge_context = _medication_knowledge_context(knowledge)
        rows.append(f"- {med.name} {med.dosage}{disease}; vaqtlar: {times}; frequency: {med.frequency}{instructions}{knowledge_context}")
    return "\n".join(rows)


def _medication_knowledge_context(knowledge: dict | None) -> str:
    if not knowledge:
        return ""

    parts: list[str] = []
    ingredient_names = [
        str(item.get("name") or "").strip()
        for item in (knowledge.get("ingredients") or [])
        if str(item.get("name") or "").strip()
    ]
    if ingredient_names:
        parts.append(f"faol modda: {', '.join(ingredient_names[:4])}")

    daily_review = knowledge.get("daily_dose_review") or {}
    daily_level = str(daily_review.get("level") or "")
    daily_message = str(daily_review.get("message") or "").strip()
    if daily_message and daily_level in {"review", "caution", "unknown"}:
        parts.append(f"doza review: {_trim_context(daily_message, 180)}")

    administration = knowledge.get("administration_review") or {}
    timing_message = str(administration.get("timing_message") or "").strip()
    if timing_message and administration.get("found"):
        parts.append(f"vaqt/ovqat qoidasi: {_trim_context(timing_message, 180)}")

    warnings = [str(item).strip() for item in (knowledge.get("warnings") or []) if str(item).strip()]
    if warnings:
        parts.append(f"warning: {_trim_context(warnings[0], 160)}")

    return f"; {'; '.join(parts)}" if parts else ""


def _trim_context(value: str, limit: int) -> str:
    compact = " ".join(value.split())
    return compact if len(compact) <= limit else compact[: limit - 1].rstrip() + "…"


def format_today_dose_status(doses: list[dict]) -> str:
    if not doses:
        return "- Bugungi doza yo'q"
    rows = []
    for dose in doses:
        medication = dose["medication"]
        rows.append(f"- {medication.name}: {dose['scheduled_time'].isoformat()} status={dose['status']}")
    return "\n".join(rows)


def medication_intelligence_reply(intelligence: dict, language: str) -> str:
    flags = intelligence.get("potential_interactions") or []
    timing = intelligence.get("timing_suggestions") or []
    schedule = intelligence.get("schedule_advisor") or {}
    schedule_steps = schedule.get("optimization_steps") or []
    questions = intelligence.get("questions_for_doctor") or []
    missed = int(intelligence.get("missed_doses_7d") or 0)

    if language == "ru":
        if flags:
            main = flags[0]
            return (
                f"Я вижу пункт для проверки: {', '.join(main.get('medications', []))}. {main.get('issue', '')} "
                "Не меняйте схему самостоятельно; подтвердите это с врачом или фармацевтом."
            )
        if timing:
            return f"По расписанию есть вопрос по времени: {timing[0]} Не меняйте интервалы самостоятельно, лучше подтвердите схему с врачом."
        if schedule_steps:
            return f"По расписанию есть практический пункт: {schedule_steps[0]} Не меняйте схему самостоятельно; подтвердите с врачом или фармацевтом."
        return "По текущему списку лекарств явного сигнала не видно, но любые новые лекарства лучше сверять с врачом или фармацевтом."

    if language == "en":
        if flags:
            main = flags[0]
            return (
                f"I see one item to review: {', '.join(main.get('medications', []))}. {main.get('issue', '')} "
                "Do not change the schedule yourself; confirm it with a doctor or pharmacist."
            )
        if timing:
            return f"There is a timing question in your schedule: {timing[0]} Do not change intervals yourself; confirm the plan with a clinician."
        if schedule_steps:
            return f"I see one practical schedule item: {schedule_steps[0]} Do not change the plan yourself; confirm it with a clinician or pharmacist."
        return "I do not see a clear schedule flag from your current list, but any new medicine should be checked with a doctor or pharmacist."

    if flags:
        main = flags[0]
        return (
            f"Jadvalda tekshirish kerak bo'lgan joy bor: {', '.join(main.get('medications', []))}. {main.get('issue', '')} "
            "Dorilarni o'zingizcha o'zgartirmang; shifokor yoki farmatsevt bilan tasdiqlang."
        )
    if timing:
        return f"Vaqt bo'yicha savol bor: {timing[0]} Oraliqni o'zingizcha o'zgartirmang, shifokor bilan tasdiqlang."
    if schedule_steps:
        return f"Jadval bo'yicha amaliy signal bor: {schedule_steps[0]} Jadvalni o'zingizcha o'zgartirmang; shifokor yoki farmatsevt bilan tasdiqlang."
    if missed:
        return f"Interaction bo'yicha aniq signal ko'rinmadi, lekin 7 kunda {missed} ta missed doza bor. Keling, sababini ajratib, jadvalni soddalashtiramiz."
    return "Hozirgi dori ro'yxati bo'yicha aniq xavf signali ko'rinmadi. Yangi dori qo'shilsa yoki noaniqlik bo'lsa, shifokor/farmatsevt bilan tasdiqlang."


def medication_suggested_actions(intelligence: dict, language: str) -> list[str]:
    questions = intelligence.get("questions_for_doctor") or []
    schedule_questions = []
    for block in (intelligence.get("schedule_advisor") or {}).get("time_blocks", []):
        schedule_questions.extend(block.get("doctor_questions") or [])
    if language == "ru":
        base = ["Показать врачу", "Проверить расписание"]
    elif language == "en":
        base = ["Show doctor", "Review schedule"]
    else:
        base = ["Shifokorga ko'rsatish", "Jadvalni tekshirish"]
    if schedule_questions:
        return [schedule_questions[0], *base]
    if questions:
        return [questions[0], *base]
    return base


def candidate_medication_reply(review: dict, language: str) -> str:
    candidate = review.get("candidate") or {}
    name = str(candidate.get("name") or "yangi dori")
    level = str(review.get("recommendation_level") or "review")
    main_signal = _primary_candidate_signal(review)
    issue = str(main_signal.get("issue") or "").strip() if main_signal else ""
    action = str(main_signal.get("patient_action") or "").strip() if main_signal else ""
    if language == "ru":
        if level in {"urgent", "caution"}:
            if issue:
                return f"{name}: {issue} {action or 'Не начинайте и не меняйте приём самостоятельно; подтвердите с врачом или фармацевтом.'}"
            return f"{name} по текущей схеме требует проверки. Не начинайте и не меняйте приём самостоятельно; подтвердите с врачом или фармацевтом."
        if review.get("review_required"):
            return f"{name} можно обсуждать, но есть вопросы по схеме/дозе. Покажите карточку врачу или фармацевту."
        return f"По {name} явного сигнала не видно, но принимайте только по назначению и подтверждайте новые лекарства."
    if language == "en":
        if level in {"urgent", "caution"}:
            if issue:
                return f"{name}: {issue} {action or 'Do not start or change it yourself; confirm with a doctor or pharmacist.'}"
            return f"{name} needs review against your current regimen. Do not start or change it yourself; confirm with a doctor or pharmacist."
        if review.get("review_required"):
            return f"{name} has a few schedule/dose items to review. Show this card to your doctor or pharmacist."
        return f"I do not see a clear signal for {name}, but only take new medicines as directed and confirm if unsure."
    if level in {"urgent", "caution"}:
        if issue:
            fallback_action = "O'zingizcha boshlamang yoki jadvalni o'zgartirmang; shifokor/farmatsevt bilan tasdiqlang."
            return f"{name}: {issue} {action or fallback_action}"
        return f"{name} bo'yicha hozirgi dori jadvalingiz bilan ehtiyotkorlik signali bor. O'zingizcha boshlamang yoki jadvalni o'zgartirmang; shifokor/farmatsevt bilan tasdiqlang."
    if review.get("review_required"):
        return f"{name} bo'yicha jadval/doza tarafida tekshiriladigan joylar bor. Quyidagi kartani shifokor yoki farmatsevtga ko'rsating."
    return f"{name} bo'yicha aniq katta signal ko'rinmadi. Baribir yangi dorini faqat ko'rsatma bo'yicha iching va noaniqlik bo'lsa tasdiqlang."


def _primary_candidate_signal(review: dict) -> dict | None:
    signals = [*(review.get("potential_interactions") or []), *(review.get("contraindication_flags") or [])]
    if not signals:
        return None
    rank = {"urgent": 0, "critical": 0, "caution": 1, "review": 2, "ok": 3}
    return sorted(signals, key=lambda item: rank.get(str(item.get("severity") or ""), 9))[0]


def candidate_medication_actions(review: dict, language: str) -> list[str]:
    questions = review.get("questions_for_doctor") or []
    if language == "ru":
        base = ["Показать врачу", "Проверить расписание"]
    elif language == "en":
        base = ["Show doctor", "Review schedule"]
    else:
        base = ["Shifokorga ko'rsatish", "Jadvalni tekshirish"]
    return [*questions[:2], *base][:4]


def extract_candidate_medication_payload(db: Session, user: User, message: str) -> dict | None:
    if not is_candidate_medication_question(message):
        return None

    folded = _fold_text(message)
    active_medications = list(
        db.scalars(select(Medication).where(Medication.patient_id == user.id, Medication.is_active.is_(True))).all()
    )
    active_names: set[str] = set()
    for medication in active_medications:
        folded_name = _fold_text(medication.name)
        active_names.add(folded_name)
        active_names.add(_fold_text(LOCAL_NAME_ALIASES.get(folded_name, folded_name)))
    candidate_names = sorted({*LOCAL_NAME_ALIASES.keys(), *LOCAL_NAME_ALIASES.values(), *COMMON_DRUG_NAMES}, key=len, reverse=True)
    matches = [name for name in candidate_names if _fold_text(name) in folded]
    if not matches:
        return None

    def is_active_match(name: str) -> bool:
        folded_name = _fold_text(name)
        canonical = _fold_text(LOCAL_NAME_ALIASES.get(folded_name, folded_name))
        return any(folded_name in active or canonical in active or active in folded_name for active in active_names)

    non_active_matches = [name for name in matches if not is_active_match(name)]
    if not non_active_matches:
        return None
    selected = non_active_matches[0]
    dosage = _extract_inline_dosage(message) or ""
    selected = LOCAL_NAME_ALIASES.get(_fold_text(selected), selected)
    return {
        "name": selected,
        "dosage": dosage,
        "frequency": None,
        "times": [],
        "instructions": "Chat orqali candidate dori safety check",
        "disease": None,
    }


def extract_freeform_candidate_medication_payload(db: Session, user: User, message: str) -> dict | None:
    if not is_candidate_medication_question(message):
        return None

    active_medications = list(
        db.scalars(select(Medication).where(Medication.patient_id == user.id, Medication.is_active.is_(True))).all()
    )
    active_names = {_fold_text(medication.name) for medication in active_medications}
    active_names.update(_fold_text(LOCAL_NAME_ALIASES.get(name, name)) for name in list(active_names))
    dosage = _extract_inline_dosage(message) or ""
    candidate = _extract_candidate_name_by_patterns(message, active_names)
    source = "heuristic"
    confidence = 0.62

    if not candidate:
        ai_candidate = _extract_candidate_name_with_ai(message, [medication.name for medication in active_medications])
        candidate = ai_candidate.get("name") if ai_candidate else None
        dosage = str(ai_candidate.get("dosage") or dosage) if ai_candidate else dosage
        source = "gemini_extractor"
        confidence = float(ai_candidate.get("confidence") or 0.5) if ai_candidate else 0.0

    if not candidate:
        return None

    selected = LOCAL_NAME_ALIASES.get(_fold_text(candidate), candidate)
    return {
        "name": selected,
        "dosage": dosage,
        "frequency": None,
        "times": [],
        "instructions": f"Chat orqali candidate dori safety check; extraction={source}; confidence={round(confidence, 2)}",
        "disease": None,
    }


def _extract_candidate_name_by_patterns(message: str, active_names: set[str]) -> str | None:
    text = " ".join(message.replace("?", " ? ").replace(",", " , ").split())
    patterns = [
        r"(?:bilan|with|вместе с|с)\s+([A-Za-zА-Яа-яЁё0-9'’ʻ .-]{3,70}?)(?:\s+(?:ichsam|ichish|qabul|mumkin|bo'?ladimi|boladimi|can|take|можно|принимать|пить)|[?.,!]|$)",
        r"(?:menga|yangi dori|berishdi|sotib oldim|buyurdi|tavsiya qildi|назначили|купил|new medicine|add medicine)\s+([A-Za-zА-Яа-яЁё0-9'’ʻ .-]{3,70}?)(?:\s+(?:ichsam|ichish|qabul|mumkin|bo'?ladimi|boladimi|can|take|можно|принимать|пить)|[?.,!]|$)",
        r"([A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё'’ʻ.-]{2,}(?:\s+\d+(?:[.,]\d+)?\s*(?:mg|g|ml|mcg|mkg|iu))?)(?:\s+(?:ichsam|ichish|qabul qilsam|qabul|mumkinmi|mumkin|bo'?ladimi|boladimi|can i take|take|можно|принимать|пить))",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if not match:
            continue
        candidate = _clean_candidate_name(match.group(1), active_names)
        if candidate:
            return candidate
    return None


def _clean_candidate_name(raw: str, active_names: set[str]) -> str | None:
    value = _fold_text(raw)
    value = re.sub(r"\b\d+(?:[.,]\d+)?\s*(mg|g|ml|mcg|mkg|iu|tablet|tab|kapsula|capsule)\b", " ", value)
    for active in sorted(active_names, key=len, reverse=True):
        if active and len(active) >= 3:
            value = re.sub(rf"\b{re.escape(active)}\b", " ", value)
    stopwords = {
        "bilan",
        "with",
        "va",
        "and",
        "yangi",
        "dori",
        "dorini",
        "tabletka",
        "kapsula",
        "ichsam",
        "ichish",
        "qabul",
        "qilsam",
        "mumkin",
        "mumkinmi",
        "boladimi",
        "boladi",
        "bo",
        "ladimi",
        "menga",
        "berishdi",
        "sotib",
        "oldim",
        "can",
        "take",
        "new",
        "medicine",
        "можно",
        "принимать",
        "пить",
        "вместе",
        "назначили",
        "купил",
    }
    tokens = [token for token in re.findall(r"[a-zа-яё][a-zа-яё'’ʻ.-]*", value, flags=re.IGNORECASE) if token not in stopwords]
    if not tokens:
        return None
    candidate = " ".join(tokens[:3]).strip(" .-")
    if len(candidate) < 3 or candidate in active_names:
        return None
    return candidate


def _extract_candidate_name_with_ai(message: str, active_medications: list[str]) -> dict | None:
    llm = get_llm_service()
    if not llm.enabled or not (llm.json_model or llm.model):
        return None
    prompt = (
        "Return JSON only. Extract the NEW/candidate medication name from a patient question.\n"
        "Do not return medicines already in active_medications unless there is no other candidate.\n"
        'Schema: {"name": str|null, "dosage": str|null, "confidence": 0.0-1.0}\n'
        f"active_medications={active_medications}\n"
        f"message={message}"
    )
    try:
        response = (llm.json_model or llm.model).generate_content(prompt)
        data = _load_json_object(response.text)
        name = str(data.get("name") or "").strip()
        if not name or name.lower() == "null":
            return None
        return data
    except Exception:
        return None


def extract_drug_query(db: Session, user: User, message: str) -> tuple[str, str | None, int | None] | None:
    lowered = message.lower()
    medications = list(
        db.scalars(select(Medication).where(Medication.patient_id == user.id, Medication.is_active.is_(True))).all()
    )
    for medication in medications:
        if medication.name.lower() in lowered:
            return medication.name, medication.dosage, len(parse_medication_times(medication.times))

    candidates = sorted({*LOCAL_NAME_ALIASES.keys(), *LOCAL_NAME_ALIASES.values(), *COMMON_DRUG_NAMES}, key=len, reverse=True)
    for candidate in candidates:
        if candidate and candidate.lower() in lowered:
            return candidate, _extract_inline_dosage(message), None
    return None


def _extract_inline_dosage(message: str) -> str | None:
    multi_patterns = [
        r"\b\d+(?:[.,]\d+)?\s*(?:tabletka|tablet|tabl|tab|dona|kapsula|capsule)\s+\d+(?:[.,]\d+)?\s*(?:mg|mcg|mkg|ml|g|iu|unit)\b",
        r"\b\d+(?:[.,]\d+)?\s*[x×*]\s*\d+(?:[.,]\d+)?\s*(?:mg|mcg|mkg|ml|g|iu|unit)\b",
    ]
    for pattern in multi_patterns:
        match = re.search(pattern, message, flags=re.IGNORECASE)
        if match:
            return match.group(0).strip(" ,.;:")
    match = re.search(r"\b\d+(?:[.,]\d+)?\s*(?:mg|mcg|mkg|ml|g|iu|unit|tabletka|tablet|tabl|tab|dona|kapsula|capsule)\b", message, flags=re.IGNORECASE)
    if match:
        return match.group(0).strip(" ,.;:")
    return None


def _build_evidence_cards(knowledge: dict | None = None, intelligence: dict | None = None, safety_review: dict | None = None) -> list[dict]:
    """Extract evidence cards from drug knowledge / medication intelligence data."""
    cards: list[dict] = []
    if knowledge:
        if knowledge.get("patient_summary"):
            cards.append({
                "source": knowledge.get("source") or "rxnorm",
                "title": knowledge.get("drug_name") or "Drug Info",
                "snippet": (knowledge.get("patient_summary") or "")[:300],
                "url": knowledge.get("openfda_url"),
                "confidence": 0.9,
            })
        for w in (knowledge.get("warnings") or [])[:2]:
            cards.append({"source": "openfda", "title": "Warning", "snippet": str(w)[:200], "url": None, "confidence": 0.85})
    if intelligence:
        for interaction in (intelligence.get("potential_interactions") or [])[:2]:
            meds = " + ".join(str(m) for m in (interaction.get("medications") or []))
            cards.append({
                "source": "local_rules",
                "title": f"Interaction: {meds}"[:80],
                "snippet": (interaction.get("issue") or "")[:200],
                "url": None,
                "confidence": 0.85,
            })
        for flag in (intelligence.get("contraindication_flags") or [])[:2]:
            cards.append({
                "source": "clinical_profile",
                "title": flag.get("medication_name", "Safety Flag"),
                "snippet": (flag.get("issue") or "")[:200],
                "url": None,
                "confidence": 0.8,
            })
    if safety_review:
        for issue in (safety_review.get("issues") or [])[:2]:
            cards.append({
                "source": "local_rules",
                "title": issue.get("type", "Safety"),
                "snippet": (issue.get("message") or "")[:200],
                "url": None,
                "confidence": 0.8,
            })
    return cards


def _classify_safety_level(risk_flag: bool = False, knowledge: dict | None = None, intelligence: dict | None = None) -> str:
    """Determine safety_level from available data."""
    if knowledge:
        for w in (knowledge.get("warnings") or []):
            if any(kw in str(w).lower() for kw in ("hepatotox", "fatal", "urgent", "critical")):
                return "critical"
        if knowledge.get("warnings"):
            return "warning"
    if intelligence:
        for interaction in (intelligence.get("potential_interactions") or []):
            sev = (interaction.get("severity") or "").lower()
            if sev in ("urgent", "critical"):
                return "critical"
            if sev in ("caution", "high"):
                return "warning"
    if risk_flag:
        return "caution"
    return "safe"


def _enrich_response(response: dict, *, knowledge: dict | None = None, intelligence: dict | None = None, intent: str = "general") -> dict:
    """Add evidence_cards, intent, safety_level to a chat response dict."""
    response.setdefault("evidence_cards", _build_evidence_cards(knowledge=knowledge, intelligence=intelligence))
    response.setdefault("intent", intent)
    computed_level = _classify_safety_level(
        risk_flag=response.get("risk_flag", False),
        knowledge=knowledge,
        intelligence=intelligence,
    )
    _SEVERITY_RANK = {"safe": 0, "caution": 1, "warning": 2, "critical": 3}
    existing_level = response.get("safety_level", "safe")
    if _SEVERITY_RANK.get(computed_level, 0) > _SEVERITY_RANK.get(existing_level, 0):
        response["safety_level"] = computed_level
    else:
        response.setdefault("safety_level", computed_level)
    return response


def drug_knowledge_reply(knowledge: dict, language: str) -> str:
    summary = knowledge.get("patient_summary") or ""
    dose_message = (knowledge.get("dose_review") or {}).get("message") or ""
    if language == "ru":
        return f"{summary} {dose_message} Не меняйте дозу самостоятельно; подтвердите с врачом или фармацевтом."
    if language == "en":
        return f"{summary} {dose_message} Do not change the dose yourself; confirm with a doctor or pharmacist."
    return f"{summary} {dose_message} Dozani o'zingizcha o'zgartirmang; shifokor yoki farmatsevt bilan tasdiqlang."


def system_prompt(language: str, context: dict) -> str:
    if language == "ru":
        return SYSTEM_PROMPT_RU.format(**context)
    if language == "en":
        return SYSTEM_PROMPT_EN.format(**context)
    return SYSTEM_PROMPT_UZ.format(**context)


def process_patient_chat(
    db: Session,
    user: User,
    message: str,
    *,
    preferred_language: str | None = None,
) -> dict:
    message = sanitize_chat_input(message)
    if not message:
        return _enrich_response({"reply": "Xabar bo'sh.", "risk_flag": False, "suggested_actions": []})
    # Always use the user's profile language — they explicitly chose it at registration.
    # detect_language is unreliable for short messages and causes mixed-language replies.
    language = preferred_language or user.language or "uz"
    llm = get_llm_service()

    save_chat_message(db, user.id, "user", message)

    if detect_crisis(message):
        escalation = trigger_crisis_escalation(db, patient=user, message=message)
        if language == "ru":
            reply = "Ваши чувства очень важны. Пожалуйста, срочно свяжитесь с местной службой экстренной помощи, врачом или близким человеком прямо сейчас."
        elif language == "en":
            reply = "Your feelings matter. Please contact emergency support, a doctor, or a trusted person right away."
        else:
            reply = "His-tuyg'ularingiz juda muhim. Iltimos, darhol shifokor, yaqin inson yoki tez yordam bilan bog'laning."
        save_chat_message(db, user.id, "assistant", reply)
        return _enrich_response({
            "reply": reply,
            "risk_flag": True,
            "requires_urgent_help": True,
            "suggested_actions": ["Emergency support", "Trusted contact"],
            "escalation": escalation,
        }, intent="crisis")

    state_reply = continue_conversation_state(db, user, message, language)
    if state_reply is not None:
        save_chat_message(db, user.id, "assistant", state_reply["reply"])
        if state_reply.get("risk_flag"):
            try:
                assess_patient_risk(db, user.id, llm, language)
            except Exception:
                pass
        return state_reply

    log_reply = log_taken_from_chat(db, user, message, language)
    if log_reply is not None:
        save_chat_message(db, user.id, "assistant", log_reply["reply"])
        return log_reply

    missed_reply = log_missed_from_chat(db, user, message, language)
    if missed_reply is not None:
        save_chat_message(db, user.id, "assistant", missed_reply["reply"])
        return missed_reply

    drug_query = extract_drug_query(db, user, message)
    candidate_payload = extract_candidate_medication_payload(db, user, message) or extract_freeform_candidate_medication_payload(db, user, message)
    if candidate_payload is not None:
        review = analyze_candidate_medication(db, user, candidate_payload)
        escalation = trigger_candidate_medication_escalation(db, patient=user, review=review, question=message)
        reply = candidate_medication_reply(review, language)
        save_chat_message(db, user.id, "assistant", reply)
        return {
            "reply": reply,
            "risk_flag": bool(review.get("review_required")),
            "suggested_actions": candidate_medication_actions(review, language),
            "dialogue_reason": "confusion",
            "candidate_medication_safety": review,
            "escalation": escalation,
        }

    if is_drug_knowledge_intent(message, drug_query[0] if drug_query else None):
        drug_name, dosage, doses_per_day = drug_query or ("", None, None)
        knowledge = get_drug_knowledge(drug_name, dosage, language=language, doses_per_day=doses_per_day)
        reply = drug_knowledge_reply(knowledge, language)
        save_chat_message(db, user.id, "assistant", reply)
        return _enrich_response({
            "reply": reply,
            "risk_flag": bool(knowledge.get("warnings")),
            "suggested_actions": knowledge.get("questions_for_doctor", [])[:2],
            "dialogue_reason": "confusion",
            "drug_knowledge": knowledge,
        }, knowledge=knowledge, intent="drug_knowledge")

    if is_adherence_review_intent(message):
        summary = adherence_review_reply(db, user, language)
        save_chat_message(db, user.id, "assistant", summary["reply"])
        return summary

    if is_medication_review_intent(message):
        intelligence = analyze_medication_intelligence(db, user, use_ai=False)
        reply = medication_intelligence_reply(intelligence, language)
        save_chat_message(db, user.id, "assistant", reply)
        return _enrich_response({
            "reply": reply,
            "risk_flag": bool(intelligence.get("potential_interactions") or intelligence.get("timing_suggestions")),
            "suggested_actions": medication_suggested_actions(intelligence, language),
            "dialogue_reason": "confusion",
            "medication_intelligence": intelligence,
        }, intelligence=intelligence, intent="medication_review")

    barrier_reason = classify_treatment_barrier(message)
    if barrier_reason is not None:
        dialogue = start_treatment_barrier_flow(db, user, barrier_reason, language)
        save_chat_message(db, user.id, "assistant", dialogue["reply"])
        try:
            assess_patient_risk(db, user.id, llm, language)
        except Exception:
            pass
        return dialogue

    if is_daily_guidance_intent(message):
        guidance = daily_guidance_reply(db, user, language)
        save_chat_message(db, user.id, "assistant", guidance["reply"])
        return guidance

    context = build_patient_context(db, user, language)
    history = [{"role": item.role, "content": item.content} for item in get_chat_history(db, user.id, 6)]
    reply = llm.chat(system_prompt(language, context), message, history, language=language)
    save_chat_message(db, user.id, "assistant", reply)

    side_effects = llm.detect_side_effects(message, language)
    risk_flag = detect_negative_intent(message)
    if risk_flag:
        try:
            assess_patient_risk(db, user.id, llm, language)
        except Exception:
            pass

    suggested_actions: list[str] = []
    if side_effects.get("is_side_effect") and side_effects.get("needs_doctor"):
        if language == "ru":
            suggested_actions.append("Связаться с врачом")
        elif language == "en":
            suggested_actions.append("Contact your doctor")
        else:
            suggested_actions.append("Shifokor bilan bog'laning")
    return _enrich_response({"reply": reply, "risk_flag": risk_flag, "suggested_actions": suggested_actions}, intent="general_chat")


def process_check_in(db: Session, user: User, mood: str, feelings: str | None) -> dict:
    llm = get_llm_service()
    language = user.language
    user_content = f"__checkin__ mood={mood} feelings={feelings or ''}".strip()
    save_chat_message(db, user.id, "user", user_content)

    if language == "ru":
        user_message = f"Сегодня я чувствую себя {mood}. {feelings or ''}".strip()
    elif language == "en":
        user_message = f"Today I feel {mood}. {feelings or ''}".strip()
    else:
        user_message = f"Bugun o'zimni {mood} his qilyapman. {feelings or ''}".strip()

    prompt = system_prompt(language, build_patient_context(db, user, language))
    reply = llm.chat(prompt, user_message, language=language)
    save_chat_message(db, user.id, "assistant", reply)

    if mood in {"tired", "sick"}:
        try:
            assess_patient_risk(db, user.id, llm, language)
        except Exception:
            pass

    if language == "ru":
        action = "Проверить связь с врачом, если состояние ухудшается"
    elif language == "en":
        action = "Contact a doctor if symptoms are getting worse"
    else:
        action = "Ahvol yomonlashsa shifokor bilan bog'laning"
    return {"ai_response": reply, "suggested_action": action}
