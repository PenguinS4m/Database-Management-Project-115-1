"""所有設定集中在這裡。每個人的資料庫密碼不同 → 寫在專案最上層的 .env，不要改程式。
用 Docker 啟動時，這些設定由 docker-compose.yml 直接給（容器裡沒有 .env）。"""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]  # 專案最上層（backend/ 的上一層）
load_dotenv(ROOT / ".env")  # 沒有這個檔就用下面的預設值；已經設定的環境變數不會被蓋掉

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/ntu_food")
MONGO_URL = os.getenv("MONGO_URL", "mongodb://localhost:27017")
MONGO_DB = os.getenv("MONGO_DB", "ntu_food")

JWT_SECRET = os.getenv("JWT_SECRET", "dev-secret-please-change-me-0123456789")
TOKEN_HOURS = int(os.getenv("TOKEN_HOURS", "12"))

EXPIRE_CHECK_SECONDS = int(os.getenv("EXPIRE_CHECK_SECONDS", "60"))  # 每幾秒檢查一次「逾時未取」
DEMO_LOCK_DELAY = float(os.getenv("DEMO_LOCK_DELAY", "0"))  # 展示搶購用：鎖住庫存後故意停幾秒
DEV_MODE = os.getenv("DEV_MODE", "1") == "1"  # 開發模式：臺大驗證碼直接放在回應裡，方便測試
