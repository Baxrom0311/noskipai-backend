"""Notify patients when their doctor acts on a safety signal."""
from __future__ import annotations

import json

from sqlalchemy.orm import Session

from models import Notification, User
from models.clinical import SafetySignal
from models.doctor_review import DoctorReview

_MESSAGES = {
    "uz": {
        "confirm": "Shifokoringiz xavfsizlik signalini tasdiqladi: {title}. Tavsiyalarni ko'ring.",
        "dismiss": "Shifokoringiz signalni tekshirdi va xavfsiz deb topdi: {title}.",
        "modify": "Shifokoringiz yangi tavsiya berdi: {title}. Tafsilotlarni ko'ring.",
        "request_info": "Shifokoringiz qo'shimcha ma'lumot so'ramoqda: {title}.",
    },
    "ru": {
        "confirm": "Ваш врач подтвердил сигнал безопасности: {title}. Посмотрите рекомендации.",
        "dismiss": "Ваш врач проверил сигнал и счёл его безопасным: {title}.",
        "modify": "Ваш врач дал новую рекомендацию: {title}. Посмотрите детали.",
        "request_info": "Ваш врач запрашивает дополнительную информацию: {title}.",
    },
}


def notify_patient_on_review(
    db: Session,
    *,
    patient: User,
    signal: SafetySignal,
    review: DoctorReview,
) -> int:
    """Create in-app (+ telegram) notification for the patient after doctor review."""
    lang = patient.language if patient.language in _MESSAGES else "uz"
    templates = _MESSAGES[lang]
    message = templates.get(review.action, templates["confirm"]).format(title=signal.title)

    related = json.dumps({"signal_id": signal.id, "action": review.action, "review_id": review.id}, ensure_ascii=False)
    count = 0

    db.add(Notification(user_id=patient.id, type="doctor_review", channel="in_app", message=message, related_data=related))
    count += 1

    if patient.telegram_id:
        db.add(Notification(user_id=patient.id, type="doctor_review", channel="telegram", message=message, related_data=related))
        count += 1

    return count
