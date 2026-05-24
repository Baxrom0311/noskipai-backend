from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request


BASE_URL = "http://127.0.0.1:8000"
TINY_PNG_BASE64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="


def request(path: str, method: str = "GET", token: str | None = None, data: dict | None = None) -> dict:
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = None if data is None else json.dumps(data).encode()
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE_URL + path, data=payload, headers=headers, method=method)
    with urllib.request.urlopen(req) as response:
        return json.loads(response.read().decode())


def login(phone: str, password: str) -> str:
    response = request(
        "/auth/login",
        method="POST",
        data={"phone": phone, "password": password},
    )
    return response["data"]["access_token"]


def main() -> int:
    try:
        patient_token = login("+998901111111", "demo1234")
        family_token = login("+998902222222", "demo1234")
        doctor_token = login("+998903333333", "demo1234")

        checks = {
            "health": request("/health"),
            "medications_today": request("/medications/today", token=patient_token),
            "adherence_stats": request("/adherence/stats", token=patient_token),
            "ai_chat": request(
                "/ai/chat",
                method="POST",
                token=patient_token,
                data={"message": "Bugun charchadim, dorilar foyda berayotganga o'xshamayapti"},
            ),
            "risk_assess": request("/risk/assess", method="POST", token=patient_token),
            "photo_verify": request(
                "/ai/verify-medication-photo",
                method="POST",
                token=patient_token,
                data={"image_base64": TINY_PNG_BASE64, "mime_type": "image/png", "medication_id": 1},
            ),
            "pill_bottle_audit": request(
                "/medications/1/pill-audit",
                method="POST",
                token=patient_token,
                data={"image_base64": TINY_PNG_BASE64, "mime_type": "image/png", "starting_count": 30},
            ),
            "prescription_read": request(
                "/ai/read-prescription",
                method="POST",
                token=patient_token,
                data={"image_base64": TINY_PNG_BASE64, "mime_type": "image/png"},
            ),
            "mdr_cost_calculator": request("/ai/mdr-cost-calculator", token=patient_token),
            "family_status": request("/family/patient-status", token=family_token),
            "doctor_soap_note": request("/doctor/patient/1/soap-note", token=doctor_token),
            "doctor_high_risk": request("/doctor/high-risk-patients", token=doctor_token),
            "telegram_webhook": request("/telegram/webhook", method="POST", data={"update_id": 123456}),
        }
    except urllib.error.HTTPError as exc:
        body = exc.read().decode()
        print(body)
        return 1
    except urllib.error.URLError as exc:
        print(f"Connection failed: {exc}")
        return 1

    print(json.dumps(checks, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
