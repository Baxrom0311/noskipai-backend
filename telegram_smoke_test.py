from __future__ import annotations

import json
import os
import sys

import models  # noqa: F401
from database import Base, SessionLocal, engine
from models import User
from services.adherence_service import get_window_doses
from services.telegram_link_service import create_link_code
from services.telegram_service import TelegramService


def main() -> int:
    Base.metadata.create_all(bind=engine)
    token = os.getenv("TELEGRAM_BOT_TOKEN", "123456:dummy-token")
    service = TelegramService(token)
    db = SessionLocal()

    try:
        patient = db.query(User).filter(User.phone == "+998901111111").one()
        code_payload = create_link_code(db, patient.id)
        link_result = service._link_user("999001", str(code_payload["code"]))
        today_payload = service._build_today_payload("999001")
        stats_text = service._build_stats_text("999001")
        chat_reply = service._process_chat_message("999001", "Bugun charchadim va ozroq boshim og'riyapti")

        doses = get_window_doses(db, patient, 1)
        first_dose = doses[0] if doses else None
        taken_result = None
        if first_dose is not None:
            taken_result = service._mark_taken("999001", first_dose["medication"].id, first_dose["scheduled_time"])

        result = {
            "link_result": link_result,
            "today_summary": today_payload["summary"],
            "upcoming_count": len(today_payload["upcoming"]),
            "stats_preview": stats_text.splitlines()[:3],
            "chat_reply_preview": chat_reply[:160],
            "taken_result": taken_result,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
