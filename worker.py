#!/usr/bin/env python3
"""背景工作：處理產文與刪除請求，並執行每日排程。沒有任何對外連接埠。"""
import asyncio, datetime, sys, tempfile, time
from pathlib import Path

import pipeline, providers
from common import DATA, LIB, MAX_PER_DAY, REQUESTS, VOICES, cost, enqueue, pending, read_json, used_on, write_json

STATE = DATA / "state.json"
ALIVE = Path(tempfile.gettempdir()) / "worker-alive"   # 每輪更新一次，給健康檢查看


def generate(req, state):
    today = datetime.date.today().isoformat()
    genre, lang = req.get("genre", "story"), req.get("lang", "ru")
    state["today"] = {"date": today, "count": used_on(state, today) + cost(genre, req["level"])}
    started, used = time.time(), {}
    job = state["job"] = {"status": "running", "lang": lang, "level": req["level"], "topic": req["topic"], "started": started}

    def report(stage, done=0, total=0):   # 網頁的進度條讀這裡
        job.update(stage=stage, done=done, total=total)
        write_json(STATE, state)

    report("writing")
    try:
        for attempt in (1, 2):
            pipeline.last_usage.clear()
            try:
                story = pipeline.generate(req["level"], req["topic"], genre, lang)
            finally:   # 失敗或重試的那次也花了用量
                for k, v in pipeline.last_usage.items():
                    used[k] = used.get(k, 0) + v
            story.update(level=req["level"], genre=genre, lang=lang)
            story["sources"] = [{"title": str(s.get("title") or s["url"])[:200], "url": s["url"]}
                                for s in story.get("sources") or []
                                if isinstance(s, dict) and str(s.get("url", "")).startswith(("https://", "http://"))][:10]
            try:
                pipeline.validate(story)
                break
            except ValueError:
                if attempt == 2:
                    raise
        report("gloss")
        pipeline.last_usage.clear()
        pipeline.try_annotate(story["sentences"], lang)
        for k, v in pipeline.last_usage.items():
            used[k] = used.get(k, 0) + v
        sid = asyncio.run(pipeline.build(story, VOICES[lang][req["voice"]], "-10%", report))
        if not sid:
            raise ValueError("這篇和舊故事重複，請再試一次")
        job.update(status="done", story_id=sid, title=story["title"])
    except (Exception, SystemExit) as e:
        print("產文失敗：", e)
        job.update(status="failed", error=str(e)[:300])
    write_json(STATE, state)
    log = read_json(DATA / "usage.json", [])
    log.insert(0, {"time": datetime.datetime.now().isoformat(timespec="minutes"), "lang": lang, "genre": genre,
                   "level": req["level"], "topic": req["topic"], "title": job.get("title", ""),
                   "status": job["status"], "by": req.get("by", ""), "seconds": round(time.time() - started), **used})
    write_json(DATA / "usage.json", log[:200])


def delete(sid):
    """移到 library/.trash，不直接刪除。"""
    with pipeline.library_lock():
        index = pipeline.load_index()
        if not any(e["id"] == sid for e in index):
            return
        write_json(LIB / "index.json", [e for e in index if e["id"] != sid])
        trash = LIB / ".trash"
        trash.mkdir(exist_ok=True)
        if (LIB / sid).is_dir():
            (LIB / sid).rename(trash / f"{sid}-{int(time.time())}")


def schedule(state):
    """到了設定時間的一小時內，每天排一次。"""
    plan = read_json(DATA / "schedule.json", {})
    if not plan.get("enabled"):
        return
    now = datetime.datetime.now()
    hour, minute = map(int, plan["time"].split(":"))
    due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    today = now.date().isoformat()
    if state.get("last_auto") != today and 0 <= (now - due).total_seconds() < 3600 \
            and not pending("generate"):
        state["last_auto"] = today
        write_json(STATE, state)
        if used_on(state, today) + cost("story", plan["level"]) > MAX_PER_DAY:
            print("今天的額度用完了，略過自動產生")
            return
        enqueue({"type": "generate", "lang": plan.get("lang", "ru"), "level": plan["level"], "voice": "female",
                 "topic": "daily life"})


def healthy():
    """主迴圈一分鐘內有動，或正在產文（最久的情況也不會超過一小時）。"""
    job, now = read_json(STATE, {}).get("job") or {}, time.time()
    if job.get("status") == "running" and now - job.get("started", now) < 3600:
        return True
    return ALIVE.exists() and now - ALIVE.stat().st_mtime < 60


def step():
    ALIVE.touch()
    state = read_json(STATE, {})
    schedule(state)
    for f in sorted(REQUESTS.glob("*.json")):
        req = read_json(f, None)
        try:
            if req and req.get("type") == "generate":
                state["job"] = {"status": "running"}
                write_json(STATE, state)
                f.unlink()
                generate(req, state)
            else:
                f.unlink()
                if req and req.get("type") == "delete":
                    delete(req["id"])
        except Exception as e:
            print("請求處理失敗：", e)


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        sys.exit(0 if healthy() else "背景服務沒有回應")
    REQUESTS.mkdir(parents=True, exist_ok=True)
    # 網頁容器沒有 .env，由這裡告訴它目前用哪個 AI、能不能上網搜尋
    write_json(DATA / "provider.json", {"name": providers.name(), "search": providers.can_search()})
    state = read_json(STATE, {})
    if state.get("job", {}).get("status") == "running":
        state["job"] = {"status": "failed", "error": "服務重新啟動，產生中斷，請再試一次"}
        write_json(STATE, state)
    try:
        pipeline.fill_seconds()
    except Exception as e:   # 補不了也能正常運作，用量頁會改讀各篇檔案
        print("補故事長度失敗：", e)
    while True:
        step()
        time.sleep(2)
