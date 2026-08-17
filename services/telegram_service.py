from __future__ import annotations

import asyncio
import io
import logging
from datetime import datetime, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from config import get_settings
from database import SessionLocal
from models import FamilyConnection, Medication, User
from services.adherence_service import ensure_utc, get_user_timezone, get_window_doses, summarize_doses, upsert_adherence_log, utc_now
from services.analytics_service import get_patient_dashboard
from services.chat_support_service import process_patient_chat
from services.observation_service import detect_signal_mismatch, record_observation
from services.telegram_link_service import redeem_link_code
from services.voice_service import get_voice_service


logger = logging.getLogger(__name__)


class TelegramService:
    def __init__(self, token: str):
        self.token = token
        self.settings = get_settings()
        self.application = Application.builder().token(token).build()
        self.reminder_service = None
        self.started = False
        self.bot_username: str | None = None
        self._register_handlers()

    def attach_reminder_service(self, reminder_service) -> None:
        self.reminder_service = reminder_service

    def _register_handlers(self) -> None:
        self.application.add_handler(CommandHandler("start", self.start_command))
        self.application.add_handler(CommandHandler("help", self.help_command))
        self.application.add_handler(CommandHandler("today", self.today_command))
        self.application.add_handler(CommandHandler("stats", self.stats_command))
        self.application.add_handler(CallbackQueryHandler(self.callback_handler))
        self.application.add_handler(MessageHandler(filters.VOICE, self.voice_handler))
        self.application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.chat_handler))

    async def start(self) -> None:
        if self.started:
            return
        await self.application.initialize()
        await self.application.start()
        if self.application.updater is not None:
            await self.application.updater.start_polling(drop_pending_updates=True)
        try:
            me = await self.application.bot.get_me()
            self.bot_username = me.username
        except Exception:
            logger.exception("Failed to fetch Telegram bot profile")
        self.started = True
        logger.info("Telegram polling started%s", f" for @{self.bot_username}" if self.bot_username else "")

    async def stop(self) -> None:
        if not self.started:
            return
        if self.application.updater is not None:
            await self.application.updater.stop()
        await self.application.stop()
        await self.application.shutdown()
        self.started = False
        logger.info("Telegram polling stopped")

    async def process_update(self, payload: dict) -> None:
        update = Update.de_json(payload, self.application.bot)
        if update is None:
            return
        await self.application.process_update(update)

    async def start_command(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_chat is None or update.message is None:
            return

        text = update.message.text or ""
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            await update.message.reply_text(
                "Akkauntni bog'lash uchun ilovadan kod oling va `/start ABC123` yuboring.",
                parse_mode="Markdown",
            )
            return

        result = await asyncio.to_thread(self._link_user, str(update.effective_chat.id), parts[1].strip())
        await update.message.reply_text(result)

    async def help_command(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None:
            return
        await update.message.reply_text(
            "\n".join(
                [
                    "Mavjud komandalar:",
                    "/start ABC123 - akkauntni bog'lash",
                    "/today - bugungi dorilar",
                    "/stats - adherence statistikasi",
                    "/help - yordam",
                    "",
                    "Bog'langandan keyin oddiy matn yuborsangiz, AI yordamchi javob beradi.",
                ]
            )
        )

    async def today_command(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_chat is None or update.message is None:
            return
        payload = await asyncio.to_thread(self._build_today_payload, str(update.effective_chat.id))
        await update.message.reply_text(payload["summary"])
        for reminder in payload["upcoming"]:
            await self.send_reminder(
                reminder["telegram_id"],
                reminder["patient_name"],
                reminder["language"],
                reminder["medication_id"],
                reminder["medication_name"],
                reminder["dosage"],
                reminder["instructions"],
                reminder["scheduled_time"],
                stage="today",
            )

    async def stats_command(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_chat is None or update.message is None:
            return
        text = await asyncio.to_thread(self._build_stats_text, str(update.effective_chat.id))
        await update.message.reply_text(text)

    async def chat_handler(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_chat is None or update.message is None or not update.message.text:
            return
        reply = await asyncio.to_thread(self._process_chat_message, str(update.effective_chat.id), update.message.text)
        await update.message.reply_text(reply)

    async def voice_handler(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_chat is None or update.message is None or update.message.voice is None:
            return
        voice_file = await update.message.voice.get_file()
        audio_bytes = bytes(await voice_file.download_as_bytearray())
        payload = await asyncio.to_thread(self._process_voice_message, str(update.effective_chat.id), audio_bytes)
        if payload["audio"]:
            voice_io = io.BytesIO(payload["audio"])
            voice_io.name = "ai-hamroh-reply.ogg"
            await update.message.reply_voice(voice=voice_io)
            return
        await update.message.reply_text(f"Transkript: {payload['transcript']}\n\n{payload['reply']}")

    async def callback_handler(self, update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or update.effective_chat is None:
            return
        await query.answer()

        raw_data = query.data or ""
        if raw_data.startswith("obs|"):
            message = await asyncio.to_thread(
                self._record_family_observation_callback,
                str(update.effective_chat.id),
                raw_data,
            )
            await query.edit_message_text(message)
            return

        action, medication_id, scheduled_time = self._parse_callback_data(raw_data)
        if action is None or medication_id is None or scheduled_time is None:
            await query.edit_message_text("Noto'g'ri callback ma'lumoti.")
            return

        if action == "taken":
            message = await asyncio.to_thread(
                self._mark_taken,
                str(update.effective_chat.id),
                medication_id,
                scheduled_time,
            )
            await query.edit_message_text(message)
            return

        if action == "missed":
            message = await asyncio.to_thread(
                self._mark_missed,
                str(update.effective_chat.id),
                medication_id,
                scheduled_time,
            )
            await query.edit_message_text(message)
            return

        if action == "snooze":
            message = await asyncio.to_thread(
                self._schedule_snooze,
                str(update.effective_chat.id),
                medication_id,
                scheduled_time,
            )
            await query.edit_message_text(message)
            return

        if action == "chat":
            await query.message.reply_text("Savolingizni shu chatga yuboring, men AI yordamchi sifatida javob beraman.")
            return

        await query.edit_message_text("Qo'llab-quvvatlanmaydigan action.")

    async def send_reminder(
        self,
        telegram_id: str,
        patient_name: str,
        language: str,
        medication_id: int,
        medication_name: str,
        dosage: str,
        instructions: str | None,
        scheduled_time: datetime,
        *,
        stage: str,
    ) -> None:
        local_time = self._format_local_time(scheduled_time, telegram_id)
        privacy_mode = self._privacy_mode_for_chat(telegram_id)
        if privacy_mode:
            if language == "ru":
                title = "Напоминание"
                suffix = "Проверьте ваш дневной план"
                dose_line = "Ежедневный пункт"
            elif language == "en":
                title = "Daily reminder"
                suffix = "Please check your daily plan"
                dose_line = "Daily item"
            else:
                title = "Kunlik eslatma"
                suffix = "Kunlik rejangizni tekshiring"
                dose_line = "Kunlik vazifa"
        elif language == "ru":
            title = "Напоминание о лекарстве"
            suffix = "Повторное напоминание" if stage == "followup" else "Пора принять лекарство"
            dose_line = f"{medication_name} {dosage}"
        elif language == "en":
            title = "Medication reminder"
            suffix = "Follow-up reminder" if stage == "followup" else "Time to take your medicine"
            dose_line = f"{medication_name} {dosage}"
        else:
            title = "Dori eslatmasi"
            suffix = "Qayta eslatma" if stage == "followup" else "Dorining vaqti bo'ldi"
            dose_line = f"{medication_name} {dosage}"

        lines = [
            f"{title}: {patient_name}",
            suffix,
            f"- {dose_line}",
            f"- Vaqti: {local_time}",
        ]
        if instructions and not privacy_mode:
            lines.append(f"- Eslatma: {instructions}")

        markup = self._dose_markup(medication_id, scheduled_time)
        await self.application.bot.send_message(
            chat_id=telegram_id,
            text="\n".join(lines),
            reply_markup=markup,
        )

    async def send_plain_message(self, telegram_id: str, text: str) -> None:
        await self.application.bot.send_message(chat_id=telegram_id, text=text)

    async def send_family_observation_prompt(
        self,
        telegram_id: str,
        *,
        patient_id: int,
        patient_name: str,
        privacy_mode: bool,
    ) -> None:
        subject = "yaqiningiz" if privacy_mode else patient_name
        text = f"Bugun {subject} holati qanday? 5 soniyada bitta signal bering."
        markup = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("😊 Yaxshi, ichdi", callback_data=self.observation_callback_data(patient_id, "good", True)),
                    InlineKeyboardButton("😐 Charchagan", callback_data=self.observation_callback_data(patient_id, "tired", False)),
                ],
                [
                    InlineKeyboardButton("😟 Yomon", callback_data=self.observation_callback_data(patient_id, "bad", False)),
                    InlineKeyboardButton("💊 Ichganini ko'rdim", callback_data=self.observation_callback_data(patient_id, "good", True)),
                ],
            ]
        )
        await self.application.bot.send_message(chat_id=telegram_id, text=text, reply_markup=markup)

    def _dose_markup(self, medication_id: int, scheduled_time: datetime) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✅ Ichdim", callback_data=self.callback_data("taken", medication_id, scheduled_time)),
                    InlineKeyboardButton("⏰ 15 min", callback_data=self.callback_data("snooze", medication_id, scheduled_time)),
                ],
                [
                    InlineKeyboardButton("❌ O'tkazib", callback_data=self.callback_data("missed", medication_id, scheduled_time)),
                    InlineKeyboardButton("💬 AI", callback_data=self.callback_data("chat", medication_id, scheduled_time)),
                ],
            ]
        )

    def _link_user(self, telegram_id: str, code: str) -> str:
        db = SessionLocal()
        try:
            user_id = redeem_link_code(db, code)
            if user_id is None:
                return "Kod topilmadi yoki eskirgan. Ilovadan yangi kod oling."
            user = db.get(User, user_id)
            if user is None:
                return "Foydalanuvchi topilmadi."
            existing = db.query(User).filter(User.telegram_id == telegram_id, User.id != user.id).one_or_none()
            if existing is not None:
                existing.telegram_id = None
                db.add(existing)
            user.telegram_id = telegram_id
            db.add(user)
            db.commit()
            return f"{user.full_name} akkaunti muvaffaqiyatli bog'landi. Endi /today va /stats ishlaydi."
        finally:
            db.close()

    def _build_today_payload(self, telegram_id: str) -> dict:
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == telegram_id).one_or_none()
            if user is None:
                return {"summary": "Avval akkauntni `/start ABC123` orqali bog'lang.", "upcoming": []}
            if user.role != "patient":
                return {"summary": "Telegram reminder funksiyasi hozircha patient akkauntlari uchun ishlaydi.", "upcoming": []}

            doses = get_window_doses(db, user, 1)
            patient_tz = get_user_timezone(user.timezone)
            lines = [
                f"{user.full_name} uchun bugungi reja:"
                if user.privacy_mode
                else f"{user.full_name} uchun bugungi dorilar:"
            ]
            upcoming: list[dict] = []
            for dose in doses:
                local_dt = dose["scheduled_time"].astimezone(patient_tz)
                status_icon = {"taken": "✅", "late": "🕒", "missed": "❌", "upcoming": "⏳"}.get(dose["status"], "•")
                item_name = "Kunlik vazifa" if user.privacy_mode else f"{dose['medication'].name} {dose['medication'].dosage}"
                lines.append(f"{status_icon} {local_dt.strftime('%H:%M')} - {item_name} ({dose['status']})")
                if dose["status"] == "upcoming":
                    upcoming.append(
                        {
                            "telegram_id": telegram_id,
                            "patient_name": user.full_name,
                            "language": user.language,
                            "medication_id": dose["medication"].id,
                            "medication_name": dose["medication"].name,
                            "dosage": dose["medication"].dosage,
                            "instructions": dose["medication"].instructions,
                            "scheduled_time": dose["scheduled_time"],
                        }
                    )
            if len(lines) == 1:
                lines.append("Bugun uchun faol dori topilmadi.")
            return {"summary": "\n".join(lines), "upcoming": upcoming}
        finally:
            db.close()

    def _build_stats_text(self, telegram_id: str) -> str:
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == telegram_id).one_or_none()
            if user is None:
                return "Avval akkauntni `/start ABC123` orqali bog'lang."
            if user.role != "patient":
                return "Statistika hozircha patient akkauntlari uchun ochiq."

            dashboard = get_patient_dashboard(db, user.id)
            summary_30d = summarize_doses(get_window_doses(db, user, 30))
            return "\n".join(
                [
                    f"{user.full_name} statistikasi:",
                    f"- Bugun: {dashboard['today']['taken']}/{dashboard['today']['scheduled']} reja bajarilgan"
                    if user.privacy_mode
                    else f"- Bugun: {dashboard['today']['taken']}/{dashboard['today']['scheduled']} dose bajarilgan",
                    f"- 7 kunlik adherence: {dashboard['week']['adherence_rate']}%",
                    f"- 30 kunlik adherence: {summary_30d['adherence_rate']}%",
                    f"- Joriy streak: {dashboard['streak']['current']}",
                    f"- Risk: {dashboard['risk']['current_level']} ({dashboard['risk']['current_score']:.0f}/100)",
                ]
            )
        finally:
            db.close()

    def _process_chat_message(self, telegram_id: str, message: str) -> str:
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == telegram_id).one_or_none()
            if user is None:
                return "Avval akkauntni `/start ABC123` orqali bog'lang."
            if user.role != "patient":
                return "AI chat hozircha patient akkauntlari uchun ishlaydi."

            result = process_patient_chat(db, user, message)
            reply = result["reply"]
            if result["suggested_actions"]:
                reply += "\n\n" + "\n".join(f"- {_action_label(item)}" for item in result["suggested_actions"])
            return reply
        finally:
            db.close()

    def _process_voice_message(self, telegram_id: str, audio_bytes: bytes) -> dict:
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == telegram_id).one_or_none()
            if user is None:
                return {"transcript": "", "reply": "Avval akkauntni `/start ABC123` orqali bog'lang.", "audio": None}
            if user.role != "patient":
                return {"transcript": "", "reply": "Voice AI chat hozircha patient akkauntlari uchun ishlaydi.", "audio": None}
            voice = get_voice_service()
            transcript = voice.transcribe(audio_bytes, mime_type="audio/ogg", language=user.language)
            result = process_patient_chat(db, user, transcript)
            reply = result["reply"]
            if result["suggested_actions"]:
                reply += "\n\n" + "\n".join(f"- {_action_label(item)}" for item in result["suggested_actions"])
            audio_reply = voice.synthesize(reply, language=user.language)
            return {"transcript": transcript, "reply": reply, "audio": audio_reply[0] if audio_reply else None}
        finally:
            db.close()
    @staticmethod
    def _medication_belongs_to_user(db, user: User, medication_id: int) -> bool:
        """Ensure the medication referenced by a Telegram callback actually belongs
        to the requesting user before any adherence write happens. Telegram
        callback_data is unsigned and can be forged by a modified client, so we
        never trust medication_id alone."""
        medication = db.get(Medication, medication_id)
        if medication is None or medication.patient_id != user.id:
            logger.warning(
                "Rejected Telegram callback for medication_id=%s: does not belong to user_id=%s",
                medication_id,
                user.id,
            )
            return False
        return True

    def _mark_taken(self, telegram_id: str, medication_id: int, scheduled_time: datetime) -> str:
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == telegram_id).one_or_none()
            if user is None:
                return "Avval akkauntni bog'lang."
            if not self._medication_belongs_to_user(db, user, medication_id):
                return "Bu dori sizga tegishli emas."
            log = upsert_adherence_log(
                db,
                patient_id=user.id,
                medication_id=medication_id,
                scheduled_time=scheduled_time,
                taken_at=utc_now(),
                status="taken",
                delay_minutes=max(int((utc_now() - scheduled_time).total_seconds() // 60), 0),
                notes="telegram_callback",
            )
            local_time = ensure_utc(log.scheduled_time).astimezone(get_user_timezone(user.timezone)).strftime("%H:%M")
            return f"Qabul qilindi: {local_time} doza ichildi deb belgilandi."
        finally:
            db.close()

    def _mark_missed(self, telegram_id: str, medication_id: int, scheduled_time: datetime) -> str:
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == telegram_id).one_or_none()
            if user is None:
                return "Avval akkauntni bog'lang."
            if not self._medication_belongs_to_user(db, user, medication_id):
                return "Bu dori sizga tegishli emas."
            upsert_adherence_log(
                db,
                patient_id=user.id,
                medication_id=medication_id,
                scheduled_time=scheduled_time,
                taken_at=None,
                status="missed",
                delay_minutes=0,
                notes="telegram_callback",
            )
            local_time = ensure_utc(scheduled_time).astimezone(get_user_timezone(user.timezone)).strftime("%H:%M")
            return f"Qayd etildi: {local_time} doza o'tkazib yuborildi deb belgilandi."
        finally:
            db.close()

    def _schedule_snooze(self, telegram_id: str, medication_id: int, scheduled_time: datetime) -> str:
        if self.reminder_service is None:
            return "Snooze xizmati hozircha faol emas."
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == telegram_id).one_or_none()
            if user is None:
                return "Avval akkauntni bog'lang."
            if not self._medication_belongs_to_user(db, user, medication_id):
                return "Bu dori sizga tegishli emas."
            self.reminder_service.schedule_snooze(user.id, medication_id, scheduled_time, minutes=15)
            return "15 daqiqadan keyin qayta eslataman."
        finally:
            db.close()

    def _record_family_observation_callback(self, telegram_id: str, raw_data: str) -> str:
        parts = raw_data.split("|")
        if len(parts) != 4:
            return "Noto'g'ri family signal."
        try:
            patient_id = int(parts[1])
        except ValueError:
            return "Noto'g'ri patient."
        mood_signal = parts[2]
        took_medication = parts[3] == "1"
        if mood_signal not in {"good", "tired", "bad"}:
            return "Noto'g'ri kayfiyat signali."

        db = SessionLocal()
        try:
            family_user = db.query(User).filter(User.telegram_id == telegram_id).one_or_none()
            if family_user is None:
                return "Avval akkauntni `/start ABC123` orqali bog'lang."
            if family_user.role != "family":
                return "Bu signal family akkauntlari uchun."
            connection = (
                db.query(FamilyConnection)
                .filter(
                    FamilyConnection.family_member_id == family_user.id,
                    FamilyConnection.patient_id == patient_id,
                    FamilyConnection.is_approved.is_(True),
                )
                .one_or_none()
            )
            if connection is None:
                return "Bu patient uchun tasdiqlangan connection topilmadi."
            patient = db.get(User, patient_id)
            observation = record_observation(
                db,
                family_member_id=family_user.id,
                patient_id=patient_id,
                mood_signal=mood_signal,
                took_medication=took_medication,
                notes="telegram_daily_prompt",
            )
            mismatch = detect_signal_mismatch(db, patient_id, observation.date)
            patient_name = patient.full_name if patient else "Bemor"
            return f"{patient_name} uchun signal qabul qilindi. {mismatch['message']}"
        finally:
            db.close()

    def _format_local_time(self, scheduled_time: datetime, telegram_id: str) -> str:
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == telegram_id).one_or_none()
            timezone_name = user.timezone if user is not None else self.settings.default_timezone
        finally:
            db.close()
        return ensure_utc(scheduled_time).astimezone(get_user_timezone(timezone_name)).strftime("%H:%M")

    def _privacy_mode_for_chat(self, telegram_id: str) -> bool:
        db = SessionLocal()
        try:
            user = db.query(User).filter(User.telegram_id == telegram_id).one_or_none()
            return bool(user and user.privacy_mode)
        finally:
            db.close()

    def _parse_callback_data(self, raw: str) -> tuple[str | None, int | None, datetime | None]:
        parts = raw.split("|")
        if len(parts) != 3:
            return None, None, None
        action = parts[0]
        try:
            medication_id = int(parts[1])
            scheduled_time = datetime.fromtimestamp(int(parts[2]), tz=timezone.utc)
        except ValueError:
            return None, None, None
        return action, medication_id, scheduled_time

    @staticmethod
    def callback_data(action: str, medication_id: int, scheduled_time: datetime) -> str:
        return f"{action}|{medication_id}|{int(scheduled_time.timestamp())}"

    @staticmethod
    def observation_callback_data(patient_id: int, mood_signal: str, took_medication: bool) -> str:
        return f"obs|{patient_id}|{mood_signal}|{1 if took_medication else 0}"


def _action_label(item) -> str:
    if isinstance(item, dict):
        return str(item.get("label") or item.get("message") or "")
    return str(item)
