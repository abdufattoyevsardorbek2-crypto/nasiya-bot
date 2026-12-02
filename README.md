# Nasiya boshqaruv boti (Telegram bot + Mini App)

Bitta xizmat: FastAPI (API + Mini App) + Aiogram (bot) + PostgreSQL.

## ISHGA TUSHIRISH (Railway, eng oson yo'l)
1. @BotFather → /revoke → botni tanlang → YANGI token oling (eski token chatda ochilib qolgan).
2. Bu papkani GitHub'ga yuklang (.env yuklanmasin — .gitignore bor).
3. railway.app → New Project → Deploy from GitHub → shu repo.
4. Shu loyihada "+ New" → Database → PostgreSQL. Servis Variables'ga: DATABASE_URL = ${{Postgres.DATABASE_URL}}
5. Variables'ga qo'shing:
   BOT_TOKEN = (yangi token)
   ADMIN_IDS = 6204807978,764737785
   DEV_MODE = 0
6. Settings → Networking → Generate Domain. Chiqqan https manzilni WEBAPP_URL o'zgaruvchisiga yozing → servis qayta ishga tushadi.
7. Botga /start yozing, "Panelni ochish" tugmasini bosing.

## Kompyuterda sinash
pip install -r requirements.txt
cp .env.example .env  (BOT_TOKEN va ADMIN_IDS ni yozing, DEV_MODE=1)
uvicorn app:app --reload   → http://localhost:8000

## Xavfsizlik
- Har bir so'rov Telegram initData imzosi bilan tekshiriladi; faqat ADMIN_IDS ichidagilar kiradi.
- Token faqat serverda (.env / Variables). Frontendda yo'q.
- Barcha o'zgarishlar "O'zgarishlar tarixi"da saqlanadi; o'chirilganlar "yumshoq" o'chiriladi.
- Zaxira: botda /zaxira yoki Sozlamalar → Zaxira nusxa.
