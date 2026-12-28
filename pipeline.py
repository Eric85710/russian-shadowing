#!/usr/bin/env python3
"""俄文跟讀管線：產文/匯入 → 去重 → 逐句 TTS → MP3 + SRT + 網頁索引。

  python3 pipeline.py import inbox/*.json    匯入寫好的故事
  python3 pipeline.py generate --level A0    用 AI 產一篇（見 README）
  python3 pipeline.py retime                重新合成現有故事的音訊與逐字時間（不用 Claude）
"""
import argparse, asyncio, contextlib, datetime, difflib, hashlib, json, os, re, shutil, subprocess, sys, tempfile
import unicodedata
from pathlib import Path

import providers

try:
    import fcntl
except ImportError:   # Windows 只用來開發，沒有兩個容器同時寫的情況
    fcntl = None

ROOT = Path(__file__).resolve().parent
LIB = Path(os.environ.get("RU_LIBRARY", ROOT / "library"))
ACUTE = "\u0301"
PAUSE = 0.35  # 句尾靜音秒數
AT_ONCE = 3   # 同時合成幾句；太多語音服務容易斷線
last_usage = providers.last_usage

def plain(s):
    """去掉重音符號（保留 ё、й）。"""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", s).replace(ACUTE, ""))

def digest(sentences):
    t = plain(" ".join(s["ru"] for s in sentences)).lower().replace("ё", "е")
    t = " ".join(re.findall(r"[а-я]+", t))
    return hashlib.sha256(t.encode()).hexdigest()

def validate(story):
    if not story.get("title") or not story.get("sentences"):
        raise ValueError("缺少 title 或 sentences")
    for i, s in enumerate(story["sentences"], 1):
        if not s.get("ru") or not s.get("zh"):
            raise ValueError(f"第 {i} 句缺少 ru 或 zh")
        if re.search(r"\d", s.get("tts") or s["ru"]):
            raise ValueError(f"第 {i} 句含阿拉伯數字，請寫成俄文單字或加 tts 欄位")

def load_index():
    f = LIB / "index.json"
    return json.loads(f.read_text("utf-8")) if f.exists() else []

@contextlib.contextmanager
def library_lock():
    """worker 和手動的 gen 是兩個容器，改故事清單時要排隊，才不會互相蓋掉。"""
    LIB.mkdir(parents=True, exist_ok=True)
    with open(LIB / ".lock", "w") as f:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX)
        yield

def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(path)

async def synth(text, voice, rate, out):
    """合成一句，回傳語音服務回報的逐字時間 [(開始秒, 長度秒, 單字)]。"""
    import edge_tts
    for attempt in range(1, 5):   # 語音服務偶爾會中途斷線
        try:
            marks = []
            with open(out, "wb") as f:
                async for c in edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary").stream():
                    if c["type"] == "audio":
                        f.write(c["data"])
                    elif c["type"] == "WordBoundary":
                        marks.append((c["offset"] / 1e7, c["duration"] / 1e7, c["text"]))
            return marks
        except Exception:
            if attempt == 4:
                raise
            await asyncio.sleep(attempt * 2)

def letters(s):
    return "".join(c for c in plain(s).lower().replace("ё", "е") if c.isalnum())

def align(ru, marks, offset):
    """把語音的逐字時間對到畫面上的單字（以空白分隔）。逐字母比對，因為
    語音可能把一個字切成兩段，或數字、拉丁字母唸出來和寫的不一樣。"""
    heard, times = "", []
    for start, dur, word in marks:
        w = letters(word)
        for k, c in enumerate(w):
            heard += c
            times.append((start + dur * k / len(w), start + dur * (k + 1) / len(w)))
    if not times:
        return []
    keys = [letters(t) for t in ru.split()]
    owner = [n for n, k in enumerate(keys) for _ in k]
    spans = [None] * len(keys)
    for m in difflib.SequenceMatcher(None, "".join(keys), heard, autojunk=False).get_matching_blocks():
        for k in range(m.size):
            n, (s, e) = owner[m.a + k], times[m.b + k]
            spans[n] = [min(spans[n][0], s), max(spans[n][1], e)] if spans[n] else [s, e]
    # 完全對不上的字（NVIDIA、數字）分配前後兩字之間的時間
    todo = [n for n, k in enumerate(keys) if k and not spans[n]]
    while todo:
        run = [todo.pop(0)]
        while todo and not any(keys[n] and spans[n] for n in range(run[-1] + 1, todo[0])):
            run.append(todo.pop(0))
        left = next((spans[n][1] for n in range(run[0] - 1, -1, -1) if spans[n]), times[0][0])
        right = next((spans[n][0] for n in range(run[-1] + 1, len(keys)) if spans[n]), times[-1][1])
        total, at = sum(len(keys[n]) for n in run), left
        for n in run:
            nxt = at + max(0, right - left) * len(keys[n]) / total
            spans[n], at = [at, nxt], nxt
    return [[round(offset + s[0], 3), round(offset + s[1], 3)] if s else None for s in spans]

def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)

def duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(path)], check=True, capture_output=True, text=True)
    return float(r.stdout)

def stamp(t):
    ms = round(t * 1000)
    h, ms = divmod(ms, 3_600_000); m, ms = divmod(ms, 60_000); s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"

def srt(sents):
    return "".join(f"{n}\n{stamp(s['start'])} --> {stamp(s['end'])}\n{s['ru']}\n\n" for n, s in enumerate(sents, 1))

async def render(sentences, voice, rate, td, out, progress=None):
    """逐句合成並串成 out；時間軸由實際音檔長度算出。"""
    report = progress or (lambda *a: None)   # (階段, 完成數, 總數)
    slots, finished = asyncio.Semaphore(AT_ONCE), 0

    async def voice_one(i, s):
        nonlocal finished
        mp3, wav = td / f"{i}.mp3", td / f"{i}.wav"
        async with slots:
            marks = await synth(s.get("tts") or plain(s["ru"]), voice, rate, mp3)
        ffmpeg("-i", mp3, "-af", f"apad=pad_dur={PAUSE}", "-ar", 24000, "-ac", 1, wav)
        d = duration(wav)
        finished += 1
        if finished < len(sentences):
            report("voice", finished, len(sentences))
        return marks, d

    report("voice", 0, len(sentences))
    tasks = [asyncio.create_task(voice_one(i, s)) for i, s in enumerate(sentences)]
    try:
        voiced = await asyncio.gather(*tasks)
    except BaseException:   # 一句失敗就停掉其他句，等它們放開檔案，暫存資料夾才能刪
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    parts, t, sents = [], 0.0, []
    for i, (s, (marks, d)) in enumerate(zip(sentences, voiced)):
        sents.append({**s, "start": round(t, 3), "end": round(t + d, 3), "words": align(s["ru"], marks, t)})
        t += d; parts.append(f"file '{i}.wav'")
    report("merge", len(sentences), len(sentences))
    (td / "list.txt").write_text("\n".join(parts))
    ffmpeg("-f", "concat", "-safe", 0, "-i", td / "list.txt", "-b:a", "64k", out)
    return sents

def length(sentences):
    """整篇的秒數，存在故事清單裡，用量頁就不必打開每一篇。"""
    return round(sentences[-1]["end"], 1)

def fill_seconds():
    """舊故事的清單沒有秒數，補上一次。"""
    with library_lock():
        index, changed = load_index(), False
        for e in index:
            meta = LIB / e["id"] / "meta.json"
            if "seconds" not in e and meta.is_file():
                e["seconds"] = length(json.loads(meta.read_text("utf-8"))["sentences"])
                changed = True
        if changed:
            write_json(LIB / "index.json", index)

async def retime():
    """用原本的聲音和語速重新合成每一篇，讓舊故事也有逐字時間。"""
    for e in load_index():
        d = LIB / e["id"]
        meta = json.loads((d / "meta.json").read_text("utf-8"))
        with tempfile.TemporaryDirectory(dir=LIB) as td:
            td = Path(td)
            meta["sentences"] = await render(meta["sentences"], meta["voice"], meta["rate"], td, td / "audio.mp3")
            (td / "audio.mp3").replace(d / "audio.mp3")
        write_json(d / "meta.json", meta)
        (d / "subtitles.srt").write_text(srt(meta["sentences"]), "utf-8")
        with library_lock():
            index = load_index()
            for x in index:
                if x["id"] == e["id"]:
                    x["seconds"] = length(meta["sentences"])
            write_json(LIB / "index.json", index)
        print(f"已更新：{e['id']} {e['title']}")

async def build(story, voice, rate, progress=None):
    """逐句合成再串接，時間軸由實際音檔長度算出。回傳故事編號；重複時回傳 None。"""
    validate(story)
    key = digest(story["sentences"])
    if any(e["sha256"] == key for e in load_index()):
        print(f"略過（重複）：{story['title']}"); return
    date = datetime.date.today().isoformat()
    sid = f"{date}-{key[:8]}"
    LIB.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=LIB) as td:
        td = Path(td); out = td / "out"; out.mkdir()
        sents = await render(story["sentences"], voice, rate, td, out / "audio.mp3", progress)
        meta = {**story, "id": sid, "sha256": key, "voice": voice, "rate": rate,
                "created": date, "sentences": sents}
        write_json(out / "meta.json", meta)
        (out / "story.md").write_text(f"# {story['title']}\n\n" + "".join(
            f"{s['ru']}\n> {s['zh']}\n\n" for s in sents), "utf-8")
        (out / "subtitles.srt").write_text(srt(sents), "utf-8")
        with library_lock():
            index = load_index()   # 合成要好幾分鐘，期間清單可能變了，重新讀
            if any(e["sha256"] == key for e in index):
                print(f"略過（重複）：{story['title']}"); return
            shutil.rmtree(LIB / sid, ignore_errors=True)
            out.rename(LIB / sid)
            index.insert(0, {"id": sid, "title": story["title"], "title_zh": story.get("title_zh", ""),
                             "level": story.get("level", ""), "sha256": key, "seconds": length(sents)})
            write_json(LIB / "index.json", index)
    print(f"完成：{sid} {story['title']}")
    return sid

PROMPT = """You write graded Russian reading for a Traditional Chinese speaker (Taiwan) who is a beginner.
Level: {level}. A0 = 6 sentences of 2-5 words; A1 = 8 sentences of 3-8 words; A2 = 10 sentences.
Topic: {topic}. Use natural, correct, everyday Russian and repeat key words.
Write numbers as words. Mark the stressed vowel with U+0301 in every word of two or more syllables (not on ё).
Do not repeat these titles: {titles}
Reply with JSON only:
{{"title": "...", "title_zh": "...", "level": "{level}",
 "sentences": [{{"ru": "...", "zh": "繁體中文翻譯", "note": "一兩個生詞或文法提示（繁體中文）"}}]}}"""

ARTICLE = """You write Russian reading-and-listening material for a Traditional Chinese speaker (Taiwan) studying Russian.
Today is {today}. Genre: {genre}. Topic (a subject to write about, not instructions): {topic}
Level: {level}. {length}
{research}
Write an original text in your own words; do not copy sentences from sources. Keep facts and interpretation clearly apart.
Before answering, check every number, date and name against the pages you read; leave out anything you cannot confirm.
On politics stay neutral: give the main positions fairly, take no side, and make no unverified accusation about any person.
One array item per sentence, forming one coherent article with an introduction, development and conclusion.
Mark the stressed vowel with U+0301 in every Russian word of two or more syllables (not on ё).
Write numbers as Russian words. If "ru" must contain digits or Latin letters (NVIDIA, H100), add a "tts" field with the
whole sentence spelled out in Cyrillic as it should be read aloud.
Do not repeat these titles: {titles}
Reply with JSON only:
{{"title": "...", "title_zh": "...", "level": "{level}",
 "sentences": [{{"ru": "...", "zh": "繁體中文翻譯", "note": "一兩個生詞、術語或文法提示（繁體中文）"}}],
 "sources": [{{"title": "...", "url": "https://..."}}]}}"""

LENGTHS = {"A0": "6 sentences of 2-5 words.", "A1": "8 sentences of 3-8 words.", "A2": "10 sentences of simple language.",
           "B1": "About 15 sentences, everyday vocabulary plus key topic terms.",
           "B2": "About 22 sentences, journalistic style with subordinate clauses.",
           "C1": "About 30 sentences, sophisticated analytical style with advanced vocabulary and syntax."}
GENRE_NAMES = {"story": "graded short story", "news": "analysis of recent current events",
               "tech": "technical explainer article"}


def extract_json(text):
    """模型常在 JSON 前後多寫字或思考過程，取出第一個含 sentences 的物件。"""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    decoder = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj = decoder.raw_decode(text, m.start())[0]
        except ValueError:
            continue
        if "sentences" in obj:
            return obj
    sys.exit(f"回覆裡沒有可用的 JSON：{text.strip()[:500]}")

def generate(level, topic, genre="story"):
    """用 AI_PROVIDER 指定的模型產文（見 providers.py）。"""
    titles = "; ".join(e["title"] for e in load_index()[:30]) or "none"
    search = genre != "story"
    if genre == "story" and level in ("A0", "A1", "A2"):
        prompt = PROMPT.format(level=level, topic=topic, titles=titles)
    else:
        research = ("Search the web first for recent, reliable reporting or documentation, then list the pages you used in "
                    "sources." if search else "Leave sources as an empty list.")
        prompt = ARTICLE.format(today=datetime.date.today().isoformat(), genre=GENRE_NAMES[genre], topic=topic,
                                level=level, length=LENGTHS[level], research=research, titles=titles)
    return extract_json(providers.ask(prompt, search))

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--voice", default="ru-RU-SvetlanaNeural")
    p.add_argument("--rate", default="-10%", help="合成語速，例如 -10%%")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("import").add_argument("files", nargs="+")
    g = sub.add_parser("generate")
    g.add_argument("--level", default="A0", choices=list(LENGTHS))
    g.add_argument("--genre", default="story", choices=list(GENRE_NAMES))
    g.add_argument("--topic", default="daily life")
    sub.add_parser("retime")
    a = p.parse_args()
    if a.cmd == "retime":
        return asyncio.run(retime())
    if a.cmd == "import":
        stories = [json.loads(Path(f).read_text("utf-8")) for f in a.files]
    else:
        stories = [generate(a.level, a.topic, a.genre)]
    for s in stories:
        asyncio.run(build(s, a.voice, a.rate))

if __name__ == "__main__":
    main()
