from __future__ import annotations

import json
import logging
from datetime import timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select

from database import SessionLocal
from models import DoctorPatientAssignment, FamilyConnection, Notification, User
from services.adherence_service import ensure_utc, get_user_timezone, get_window_doses, schedule_key, upsert_adherence_log, utc_now
from services.risk_service import assess_patient_risk, get_consecutive_missed


logger = logging.getLogger(__name__)


class ReminderService:
    def __init__(self, telegram_service):
        self.telegram_service = telegram_service
        self.scheduler = AsyncIOScheduler(timezone="UTC")

    def start(self) -> None:
        self.scheduler.add_job(
            self.run_cycle,
            "interval",
            minutes=1,
            id="telegram-reminders",
            replace_existing=True,
            next_run_time=utc_now(),
        )
        self.scheduler.add_job(
            self.send_family_observation_prompts,
            "cron",
            hour=14,
            minute=0,
            id="family-observation-prompt",
            replace_existing=True,
        )
        self.scheduler.start()
        logger.info("Reminder scheduler started")

    def stop(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
            logger.info("Reminder scheduler stopped")

    def schedule_snooze(self, user_id: int, medication_id: int, scheduled_time, minutes: int = 15) -> None:
        job_id = f"snooze:{user_id}:{medication_id}:{int(scheduled_time.timestamp())}"
        self.scheduler.add_job(
            self._run_snoozed_reminder,
            "date",
            run_date=utc_now() + timedelta(minutes=minutes),
            args=[user_id, medication_id, scheduled_time],
            id=job_id,
            replace_existing=True,
        )

    async def run_cycle(self) -> None:
        try:
            await self.send_due_reminders()
            await self.send_followup_reminders()
            await self.auto_mark_missed()
            await self.deliver_pending_notifications()
        except Exception:
            logger.exception("Reminder cycle failed")

    async def send_due_reminders(self) -> None:
        db = SessionLocal()
        try:
            now = utc_now()
            patients = list(
                db.scalars(
                    select(User).where(
                        User.role == "patient",
                        User.telegram_id.is_not(None),
                    )
                ).all()
            )
            for patient in patients:
                try:
                    doses = get_window_doses(db, patient, 2, now)
                    for dose in doses:
                        if dose["status"] != "upcoming":
                            continue
                        if not (now - timedelta(seconds=60) <= dose["scheduled_time"] <= now + timedelta(seconds=60)):
                            continue
                        if self._has_schedule_notification(
                            db,
                            patient.id,
                            "medication_reminder_initial",
                            schedule_key(dose["medication"].id, dose["scheduled_time"]),
                        ):
                            continue
                        await self.telegram_service.send_reminder(
                            patient.telegram_id,
                            patient.full_name,
                            patient.language,
                            dose["medication"].id,
                            dose["medication"].name,
                            dose["medication"].dosage,
                            dose["medication"].instructions,
                            dose["scheduled_time"],
                            stage="initial",
                        )
                        self._create_notification(
                            db,
                            patient.id,
                            "medication_reminder_initial",
                            f"{dose['medication'].name} uchun eslatma yuborildi",
                            {"schedule_key": schedule_key(dose["medication"].id, dose["scheduled_time"])},
                            channel="telegram",
                            mark_processed=True,
                        )
                        db.commit()
                except Exception:
                    db.rollback()
                    logger.warning("Failed to send due reminder for patient_id=%s", patient.id, exc_info=True)
        finally:
            db.close()

    async def send_followup_reminders(self) -> None:
        db = SessionLocal()
        try:
            now = utc_now()
            patients = list(
                db.scalars(
                    select(User).where(
                        User.role == "patient",
                        User.telegram_id.is_not(None),
                    )
                ).all()
            )
            for patient in patients:
                try:
                    doses = get_window_doses(db, patient, 2, now)
                    for dose in doses:
                        if dose["status"] != "upcoming":
                            continue
                        if dose["scheduled_time"] > now - timedelta(minutes=30):
                            continue
                        if self._has_schedule_notification(
                            db,
                            patient.id,
                            "medication_reminder_followup",
                            schedule_key(dose["medication"].id, dose["scheduled_time"]),
                        ):
                            continue
                        await self.telegram_service.send_reminder(
                            patient.telegram_id,
                            patient.full_name,
                            patient.language,
                            dose["medication"].id,
                            dose["medication"].name,
                            dose["medication"].dosage,
                            dose["medication"].instructions,
                            dose["scheduled_time"],
                            stage="followup",
                        )
                        self._create_notification(
                            db,
                            patient.id,
                            "medication_reminder_followup",
                            f"{dose['medication'].name} uchun qayta eslatma yuborildi",
                            {"schedule_key": schedule_key(dose["medication"].id, dose["scheduled_time"])},
                            channel="telegram",
                            mark_processed=True,
                        )
                        db.commit()
                except Exception:
                    db.rollback()
                    logger.warning("Failed to send follow-up reminder for patient_id=%s", patient.id, exc_info=True)
        finally:
            db.close()

    async def auto_mark_missed(self) -> None:
        db = SessionLocal()
        try:
            now = utc_now()
            patients = list(db.scalars(select(User).where(User.role == "patient")).all())
            for patient in patients:
                try:
                    doses = get_window_doses(db, patient, 2, now)
                    for dose in doses:
                        if dose["status"] != "upcoming":
                            continue
                        if dose["scheduled_time"] > now - timedelta(minutes=60):
                            continue
                        upsert_adherence_log(
                            db,
                            patient_id=patient.id,
                            medication_id=dose["medication"].id,
                            scheduled_time=dose["scheduled_time"],
                            taken_at=None,
                            status="missed",
                            delay_minutes=0,
                            notes="auto_missed_by_scheduler",
                        )
                        local_time = ensure_utc(dose["scheduled_time"]).astimezone(get_user_timezone(patient.timezone)).strftime("%H:%M")
                        if patient.privacy_mode:
                            family_message = f"{patient.full_name} {local_time} dagi kunlik rejasini hali bajarmadi."
                        else:
                            family_message = f"{patient.full_name} {local_time} dagi {dose['medication'].name} dozasini o'tkazib yubordi."
                        await self._alert_family_members(db, patient.id, family_message, dose["medication"].id, dose["scheduled_time"])
                        if get_consecutive_missed(db, patient.id) >= 3:
                            doctor_message = (
                                f"{patient.full_name} ketma-ket 3+ doza missed qilmoqda. "
                                f"Oxirgi missed: {local_time}, {dose['medication'].name}."
                            )
                            await self._alert_doctors(db, patient.id, doctor_message, dose["medication"].id, dose["scheduled_time"])
                        try:
                            assess_patient_risk(db, patient.id)
                        except Exception:
                            logger.exception("Risk assessment failed after auto-miss", extra={"patient_id": patient.id})
                    db.commit()
                except Exception:
                    db.rollback()
                    logger.warning("Failed to auto-mark-missed for patient_id=%s", patient.id, exc_info=True)
        finally:
            db.close()

    async def deliver_pending_notifications(self) -> None:
        db = SessionLocal()
        try:
            pending = list(
                db.scalars(
                    select(Notification).where(
                        Notification.channel == "telegram",
                        Notification.is_read.is_(False),
                    )
                ).all()
            )
            for notification in pending:
                user = db.get(User, notification.user_id)
                if user is None or not user.telegram_id:
                    notification.is_read = True
                    db.add(notification)
                    continue
                try:
                    await self.telegram_service.send_plain_message(user.telegram_id, notification.message)
                except Exception:
                    logger.exception("Failed to deliver telegram notification", extra={"notification_id": notification.id})
                    continue
                notification.is_read = True
                db.add(notification)
            db.commit()
        finally:
            db.close()

    async def send_family_observation_prompts(self) -> None:
        db = SessionLocal()
        try:
            today_key = utc_now().date().isoformat()
            connections = list(
                db.scalars(
                    select(FamilyConnection).where(
                        FamilyConnection.is_approved.is_(True),
                        FamilyConnection.notify_on_miss.is_(True),
                    )
                ).all()
            )
            for connection in connections:
                patient = db.get(User, connection.patient_id)
                family_member = db.get(User, connection.family_member_id)
                if patient is None or family_member is None or not family_member.telegram_id:
                    continue
                dose_key = f"family-observation:{patient.id}:{today_key}"
                if self._has_schedule_notification(db, family_member.id, "family_observation_prompt", dose_key):
                    continue
                await self.telegram_service.send_family_observation_prompt(
                    family_member.telegram_id,
                    patient_id=patient.id,
                    patient_name=patient.full_name,
                    privacy_mode=patient.privacy_mode,
                )
                self._create_notification(
                    db,
                    family_member.id,
                    "family_observation_prompt",
                    f"{patient.full_name} uchun kunlik family signal so'raldi",
                    {"schedule_key": dose_key, "patient_id": patient.id},
                    channel="telegram",
                    mark_processed=True,
                )
            db.commit()
        finally:
            db.close()

    async def _run_snoozed_reminder(self, user_id: int, medication_id: int, scheduled_time) -> None:
        db = SessionLocal()
        try:
            user = db.get(User, user_id)
            if user is None or not user.telegram_id:
                return
            doses = get_window_doses(db, user, 2)
            target = next(
                (
                    dose
                    for dose in doses
                    if dose["medication"].id == medication_id and dose["scheduled_time"] == scheduled_time
                ),
                None,
            )
            if target is None or target["status"] != "upcoming":
                return
            await self.telegram_service.send_reminder(
                user.telegram_id,
                user.full_name,
                user.language,
                target["medication"].id,
                target["medication"].name,
                target["medication"].dosage,
                target["medication"].instructions,
                target["scheduled_time"],
                stage="snooze",
            )
            self._create_notification(
                db,
                user.id,
                "medication_reminder_snooze",
                f"{target['medication'].name} uchun snooze eslatma yuborildi",
                {"schedule_key": schedule_key(target["medication"].id, target["scheduled_time"])},
                channel="telegram",
                mark_processed=True,
            )
            db.commit()
        finally:
            db.close()

    async def _alert_family_members(self, db, patient_id: int, message: str, medication_id: int, scheduled_time) -> None:
        connections = list(
            db.scalars(
                select(FamilyConnection).where(
                    FamilyConnection.patient_id == patient_id,
                    FamilyConnection.is_approved.is_(True),
                    FamilyConnection.notify_on_miss.is_(True),
                )
            ).all()
        )
        for connection in connections:
            recipient = db.get(User, connection.family_member_id)
            if recipient is None or not recipient.telegram_id:
                continue
            if self._has_schedule_notification(
                db,
                recipient.id,
                "family_missed_alert",
                schedule_key(medication_id, scheduled_time),
            ):
                continue
            await self.telegram_service.send_plain_message(recipient.telegram_id, message)
            self._create_notification(
                db,
                recipient.id,
                "family_missed_alert",
                message,
                {"schedule_key": schedule_key(medication_id, scheduled_time), "patient_id": patient_id},
                channel="telegram",
                mark_processed=True,
            )

    async def _alert_doctors(self, db, patient_id: int, message: str, medication_id: int, scheduled_time) -> None:
        assignments = list(
            db.scalars(
                select(DoctorPatientAssignment).where(
                    DoctorPatientAssignment.patient_id == patient_id,
                    DoctorPatientAssignment.is_active.is_(True),
                )
            ).all()
        )
        for assignment in assignments:
            recipient = db.get(User, assignment.doctor_id)
            if recipient is None or not recipient.telegram_id:
                continue
            if self._has_schedule_notification(
                db,
                recipient.id,
                "doctor_missed_alert",
                schedule_key(medication_id, scheduled_time),
            ):
                continue
            await self.telegram_service.send_plain_message(recipient.telegram_id, message)
            self._create_notification(
                db,
                recipient.id,
                "doctor_missed_alert",
                message,
                {"schedule_key": schedule_key(medication_id, scheduled_time), "patient_id": patient_id},
                channel="telegram",
                mark_processed=True,
            )

    def _has_schedule_notification(self, db, user_id: int, notification_type: str, dose_key: str) -> bool:
        stmt = select(Notification.id).where(
            Notification.user_id == user_id,
            Notification.type == notification_type,
            Notification.related_data.is_not(None),
            Notification.related_data.like(f"%{dose_key}%"),
        )
        return db.scalar(stmt) is not None

    def _create_notification(
        self,
        db,
        user_id: int,
        notification_type: str,
        message: str,
        related_data: dict,
        *,
        channel: str,
        mark_processed: bool,
    ) -> None:
        db.add(
            Notification(
                user_id=user_id,
                type=notification_type,
                channel=channel,
                message=message,
                related_data=json.dumps(related_data, ensure_ascii=False),
                is_read=mark_processed,
            )
        )
