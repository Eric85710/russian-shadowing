"""網頁服務與背景產文共用：資料夾位置、原子寫檔。"""
import json, os, re, uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIB = Path(os.environ.get("RU_LIBRARY", ROOT / "library"))
DATA = Path(os.environ.get("RU_DATA", ROOT / "data"))
REQUESTS = DATA / "requests"
STORY_ID = re.compile(r"^\d{4}-\d{2}-\d{2}-[0-9a-f]{8}$")
LEVELS = ("A0", "A1", "A2", "B1", "B2", "C1")
GENRES = ("story", "news", "tech")   # 分級故事、時事分析、技術文章
LANGS = ("ru", "en")   # 學習的語言；沒有 lang 的舊故事、舊設定都是俄文
VOICES = {"ru": {"female": "ru-RU-SvetlanaNeural", "male": "en-US-BrianMultilingualNeural"},  # ru-RU-DmitryNeural 常常不回傳音訊
          "en": {"female": "en-US-AvaNeural", "male": "en-US-AndrewNeural"}}
MAX_PER_DAY = int(os.environ.get("MAX_PER_DAY", "10"))
CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def cost(genre, level):
    """每日額度的計價：長文或要上網搜尋的算 3 篇。"""
    return 3 if genre != "story" or level in ("B1", "B2", "C1") else 1


def used_on(state, day):
    """state.json 裡記的某一天已用額度。"""
    today = state.get("today") or {}
    return today.get("count", 0) if today.get("date") == day else 0


def read_json(path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{uuid.uuid4().hex}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    tmp.replace(path)


def enqueue(request):
    write_json(REQUESTS / f"{uuid.uuid4().hex}.json", request)


def pending(kind=None):
    return [r for f in sorted(REQUESTS.glob("*.json"))
            if (r := read_json(f, None)) and (kind is None or r.get("type") == kind)]
