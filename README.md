# NoSkipAI Backend

FastAPI backend for `NoSkipAI`, a medication adherence companion focused on TB, hypertension, and diabetes patients in Uzbekistan.

## Setup

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

`.env` ichida kamida `JWT_SECRET` va `INTERNAL_API_TOKEN` qiymatlarini o'zgartiring.

Agar tizimdagi `python3` 3.14 bo'lsa, shu pinned stack `pydantic-core` buildida yiqilishi mumkin. Shu holatda 3.11 env ishlating:

```bash
/Users/baxrom/.local/bin/python3.11 -m venv .venv311
source .venv311/bin/activate
pip install -r requirements.txt
```

## Seed

```bash
python seed.py
```

Bu demo userlar, dorilar, 30 kunlik adherence tarix, family connection va doctor assignment yaratadi.

## AI Layer

`GEMINI_API_KEY` berilsa `/ai/*` va `/risk/*` endpointlar Gemini bilan ishlaydi. Kalit bo'lmasa ham backend fallback javoblar bilan ishlaydi, shuning uchun demo bloklanmaydi.

## Telegram Worker

Task 3 endi alohida process sifatida ham ishga tushishi mumkin. Default holatda backend ichidagi embedded worker o'chirilgan; `RUN_EMBEDDED_TELEGRAM_WORKER=true` bo'lsa eski usul ishlaydi.

Qo'llab-quvvatlanadigan oqim:

- `/start ABC123` orqali account linking
- `/today` orqali bugungi dorilar
- `/stats` orqali adherence/risk statistikasi
- inline tugmalar orqali `taken`, `snooze`, `missed`, `AI chat`
- har daqiqalik scheduler orqali reminder, 30 daqiqalik follow-up, 60 daqiqalik auto-missed

Standalone Task 3 service:

```bash
uvicorn task3_main:app --reload --port 8001
```

Embedded worker faqat kerak bo'lsa:

```bash
RUN_EMBEDDED_TELEGRAM_WORKER=true uvicorn main:app --reload --port 8000
```

Eslatma: polling worker qaysi processda ishlayotgan bo'lsa, o'sha service ni single worker bilan ishga tushiring.

## Run

```bash
uvicorn main:app --reload --port 8000
```

Yoki root papkadan bitta komandada:

```bash
./run_demo.sh
```

Bu default holatda seed qiladi, web UI ni `/` da ochadi va token bo'lsa embedded Telegram worker ni ham ko'taradi. Seedni skip qilish uchun:

```bash
SKIP_SEED=1 ./run_demo.sh
```

Swagger UI: [http://localhost:8000/docs](http://localhost:8000/docs)
Web UI: [http://localhost:8000/](http://localhost:8000/)

## Smoke Test

Server ishlayotganida:

```bash
.venv311/bin/python smoke_test.py
```

Bu login, medications, adherence, AI chat, risk, family, doctor va telegram webhook endpointlarini urib ko'radi.

Telegram worker logikasini networksiz tekshirish uchun:

```bash
.venv311/bin/python telegram_smoke_test.py
```

Bu link code redeem, `/today`, `/stats`, AI text reply va callback logikasining DB tarafini urib ko'radi.

Dori qidiruv typo/transliteratsiya va safety qoidalarini serversiz tekshirish uchun:

```bash
.venv311/bin/python medication_safety_smoke_test.py
```

Bu `парацитамол`, `нурофн`, `цефтриаксон`, `ношпа` kabi fuzzy search holatlarini va penicillin allergiya, warfarin-antibiotik, simvastatin-amlodipine kabi safety signallarini tekshiradi.

## Demo Credentials

- Aziza Karimova: `+998901111111` / `demo1234`
- Bobur Karimov: `+998902222222` / `demo1234`
- Dr. Sanjar Aliyev: `+998903333333` / `demo1234`
- Olim Yusupov: `+998904444444` / `demo1234`
