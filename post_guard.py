"""Guards for channel posts: one post per day and no repeated content.

State is stored in state/posted_history.json:
- last_post_date: date (Tehran time) of the last channel post.
- items: list of posted topics/captions for near-duplicate checks.
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE_PATH = Path("state/posted_history.json")
TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))


class SkipPost(Exception):
    """Raised when a post must not be sent."""


def today_tehran() -> str:
    return datetime.now(TEHRAN_TZ).strftime("%Y-%m-%d")


def load_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("last_post_date", "")
            data.setdefault("items", [])
            return data
    except Exception:
        pass
    return {"last_post_date": "", "items": []}


def save_state(state: dict):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


def _fingerprint(topic: str, package: dict, normalize) -> str:
    raw = normalize(topic) + "|" + normalize(str(package.get("caption", "")) + " " + str(package.get("hashtags", "")))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def topic_already_posted(topic: str, normalize, near_duplicate) -> bool:
    keys = [str(i.get("topic_key", "")) for i in load_state().get("items", []) if i.get("topic_key")]
    return bool(keys) and near_duplicate(topic, keys)


def content_already_posted(topic: str, package: dict, normalize, near_duplicate) -> bool:
    fp = _fingerprint(topic, package, normalize)
    items = load_state().get("items", [])
    if any(i.get("fingerprint") == fp for i in items):
        return True
    caption = normalize(str(package.get("caption", "")))
    if caption:
        for item in items:
            old = str(item.get("caption_key", ""))
            if old and near_duplicate(caption, [old]):
                return True
    return False


def record_posted(topic: str, package: dict, normalize):
    state = load_state()
    state["last_post_date"] = today_tehran()
    state.setdefault("items", []).append({
        "date": today_tehran(),
        "time": int(time.time()),
        "topic": topic,
        "topic_key": normalize(topic),
        "caption_key": normalize(str(package.get("caption", ""))),
        "fingerprint": _fingerprint(topic, package, normalize),
    })
    state["items"] = state["items"][-400:]
    save_state(state)


def run():
    import agent_core as ac
    from topic_discovery import normalize, _near_duplicate

    if not ac.CUSTOM_TOPIC and load_state().get("last_post_date") == today_tehran():
        print("امروز قبلاً مطلب در کانال منتشر شده است؛ اجرای دوباره متوقف شد.")
        return

    original_get_topic = ac.get_topic
    original_generate = ac.generate_content_package
    original_send_message = ac.send_message
    holder = {}

    def guarded_get_topic():
        topic = original_get_topic()
        for _ in range(3):
            if ac.CUSTOM_TOPIC or not topic_already_posted(topic, normalize, _near_duplicate):
                return topic
            print(f"موضوع تکراری بود و رد شد: {topic}")
            topic = original_get_topic()
        if not ac.CUSTOM_TOPIC and topic_already_posted(topic, normalize, _near_duplicate):
            raise SkipPost("همه موضوع‌های پیشنهادی تکراری بودند؛ امروز مطلبی ارسال نشد.")
        return topic

    def guarded_generate(topic):
        package = original_generate(topic)
        if content_already_posted(topic, package, normalize, _near_duplicate):
            raise SkipPost("محتوای مشابه قبلاً منتشر شده است؛ از ارسال تکراری جلوگیری شد.")
        holder["value"] = (topic, package)
        return package

    def guarded_send_message(text):
        if not holder.get("recorded"):
            if not ac.CUSTOM_TOPIC and load_state().get("last_post_date") == today_tehran():
                raise SkipPost("امروز قبلاً مطلب در کانال منتشر شده است؛ اجرای دوباره متوقف شد.")
            topic, package = holder.get("value", (ac.CURRENT_TOPIC, {}))
            record_posted(topic, package, normalize)
            holder["recorded"] = True
        return original_send_message(text)

    ac.get_topic = guarded_get_topic
    ac.generate_content_package = guarded_generate
    ac.send_message = guarded_send_message
    try:
        ac.main()
    except SkipPost as exc:
        print(str(exc))
