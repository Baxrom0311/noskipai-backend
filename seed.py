from __future__ import annotations

import json
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import models  # noqa: F401
from database import Base, SessionLocal, engine
from models import AdherenceLog, ChatMessage, DoctorPatientAssignment, FamilyConnection, Medication, RiskAssessment, User
from services.auth_service import hash_password
from services.medication_enrichment_service import apply_drug_snapshot


def reset_database() -> None:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


def build_local_datetime(target_date, hour: int, minute: int, tz_name: str) -> datetime:
    return datetime.combine(target_date, time(hour, minute), tzinfo=ZoneInfo(tz_name)).astimezone(timezone.utc)


def seed() -> None:
    reset_database()
    session = SessionLocal()

    try:
        today_local = datetime.now(ZoneInfo("Asia/Tashkent")).date()

        users = [
            User(
                full_name="Aziza Karimova",
                phone="+998901111111",
                password_hash=hash_password("demo1234"),
                role="patient",
                age=45,
                gender="female",
                language="uz",
                timezone="Asia/Tashkent",
            ),
            User(
                full_name="Bobur Karimov",
                phone="+998902222222",
                password_hash=hash_password("demo1234"),
                role="family",
                language="uz",
                timezone="Asia/Tashkent",
            ),
            User(
                full_name="Dr. Sanjar Aliyev",
                phone="+998903333333",
                password_hash=hash_password("demo1234"),
                role="doctor",
                language="uz",
                timezone="Asia/Tashkent",
            ),
            User(
                full_name="Olim Yusupov",
                phone="+998904444444",
                password_hash=hash_password("demo1234"),
                role="patient",
                age=62,
                gender="male",
                language="uz",
                timezone="Asia/Tashkent",
            ),
        ]
        session.add_all(users)
        session.commit()

        aziza = session.query(User).filter_by(phone="+998901111111").one()
        bobur = session.query(User).filter_by(phone="+998902222222").one()
        sanjar = session.query(User).filter_by(phone="+998903333333").one()
        olim = session.query(User).filter_by(phone="+998904444444").one()

        aziza_start = today_local - timedelta(days=119)
        aziza_end = today_local + timedelta(days=61)
        olim_start = today_local - timedelta(days=45)

        medications = [
            Medication(
                patient_id=aziza.id,
                name="Изониазид",
                dosage="300mg",
                frequency="1 marta kuniga",
                times=json.dumps(["08:00"]),
                start_date=aziza_start,
                end_date=aziza_end,
                instructions="Ovqatdan oldin",
                disease="TB",
            ),
            Medication(
                patient_id=aziza.id,
                name="Рифампицин",
                dosage="600mg",
                frequency="1 marta kuniga",
                times=json.dumps(["08:00"]),
                start_date=aziza_start,
                end_date=aziza_end,
                instructions="Ovqatdan oldin",
                disease="TB",
            ),
            Medication(
                patient_id=aziza.id,
                name="Пиразинамид",
                dosage="1500mg",
                frequency="1 marta kuniga",
                times=json.dumps(["08:00"]),
                start_date=aziza_start,
                end_date=aziza_end,
                instructions="Ovqatdan keyin",
                disease="TB",
            ),
            Medication(
                patient_id=olim.id,
                name="Lisinopril",
                dosage="10mg",
                frequency="1 marta kuniga",
                times=json.dumps(["09:00"]),
                start_date=olim_start,
                end_date=None,
                instructions="Har kuni bir vaqtda iching",
                disease="Hypertension",
            ),
        ]
        for medication in medications:
            apply_drug_snapshot(medication, language="uz")
        session.add_all(medications)
        session.commit()

        aziza_meds = session.query(Medication).filter_by(patient_id=aziza.id).order_by(Medication.id.asc()).all()
        olim_med = session.query(Medication).filter_by(patient_id=olim.id).one()

        missed_positions = {5, 11, 17, 23, 29, 35, 41, 47, 53, 59, 65, 71, 82, 85, 88}
        late_positions = {8, 26, 44, 62, 79}
        pointer = 0

        aziza_logs: list[AdherenceLog] = []
        for days_back in range(29, -1, -1):
            current_date = today_local - timedelta(days=days_back)
            for medication in aziza_meds:
                scheduled_at = build_local_datetime(current_date, 8, 0, aziza.timezone)
                if pointer in missed_positions:
                    aziza_logs.append(
                        AdherenceLog(
                            medication_id=medication.id,
                            patient_id=aziza.id,
                            scheduled_time=scheduled_at,
                            taken_at=None,
                            status="missed",
                            delay_minutes=0,
                            mood="tired" if pointer >= 82 else "good",
                            side_effects="Ko'ngil aynishi" if pointer in {82, 85, 88} else None,
                        )
                    )
                elif pointer in late_positions:
                    taken_at = scheduled_at + timedelta(minutes=30)
                    aziza_logs.append(
                        AdherenceLog(
                            medication_id=medication.id,
                            patient_id=aziza.id,
                            scheduled_time=scheduled_at,
                            taken_at=taken_at,
                            status="late",
                            delay_minutes=30,
                            mood="tired",
                        )
                    )
                else:
                    taken_at = scheduled_at + timedelta(minutes=5)
                    aziza_logs.append(
                        AdherenceLog(
                            medication_id=medication.id,
                            patient_id=aziza.id,
                            scheduled_time=scheduled_at,
                            taken_at=taken_at,
                            status="taken",
                            delay_minutes=5,
                            mood="good",
                        )
                    )
                pointer += 1

        olim_logs = []
        for days_back in range(13, -1, -1):
            current_date = today_local - timedelta(days=days_back)
            scheduled_at = build_local_datetime(current_date, 9, 0, olim.timezone)
            olim_logs.append(
                AdherenceLog(
                    medication_id=olim_med.id,
                    patient_id=olim.id,
                    scheduled_time=scheduled_at,
                    taken_at=scheduled_at + timedelta(minutes=3),
                    status="taken",
                    delay_minutes=3,
                    mood="good",
                )
            )

        session.add_all(aziza_logs + olim_logs)

        session.add(
            FamilyConnection(
                patient_id=aziza.id,
                family_member_id=bobur.id,
                relationship="er",
                is_approved=True,
            )
        )
        session.add(
            DoctorPatientAssignment(
                doctor_id=sanjar.id,
                patient_id=aziza.id,
                is_active=True,
            )
        )

        session.add_all(
            [
                ChatMessage(user_id=aziza.id, role="user", content="Bugun sal charchadim"),
                ChatMessage(user_id=aziza.id, role="assistant", content="Aziza opa, o'zingizni asrang va bugungi dorilarni unutmaslikka harakat qiling."),
                ChatMessage(user_id=aziza.id, role="user", content="Boshim og'riyapti, yon ta'sir bo'lishi mumkinmi?"),
                ChatMessage(user_id=aziza.id, role="assistant", content="Bu holatni shifokoringiz bilan muhokama qilishingiz muhim."),
                ChatMessage(user_id=aziza.id, role="user", content="Ba'zan davolanishni to'xtatgim keladi"),
            ]
        )

        session.add_all(
            [
                RiskAssessment(
                    patient_id=aziza.id,
                    risk_score=67.0,
                    risk_level="high",
                    factors=json.dumps(
                        [
                            {"name": "low_adherence_7d", "weight": 30, "description": "So'nggi 7 kunda pasayish"},
                            {"name": "consecutive_missed", "weight": 25, "description": "3 recent missed"},
                        ]
                    ),
                    ai_analysis="So'nggi haftada missed dozalar ko'paygan, shifokor bilan yaqindan kuzatish tavsiya etiladi.",
                ),
                RiskAssessment(
                    patient_id=olim.id,
                    risk_score=12.0,
                    risk_level="low",
                    factors=json.dumps([]),
                    ai_analysis="Joriy holat barqaror.",
                ),
            ]
        )

        session.commit()
        print("Seed completed successfully.")
    finally:
        session.close()


if __name__ == "__main__":
    seed()
