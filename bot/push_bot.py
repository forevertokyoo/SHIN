import os
import math
from datetime import datetime, timedelta, timezone
import requests

BOT_TOKEN = os.environ["BOT_TOKEN"]
SUPABASE_URL = os.environ["SUPABASE_URL"].strip().rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"].strip()
WEBAPP_URL = os.environ["WEBAPP_URL"]
FORCE_SLOT = os.environ.get("FORCE_SLOT", "").strip().lower()

SB_HEADERS = {
    "apikey": SUPABASE_SERVICE_ROLE_KEY,
    "Content-Type": "application/json",
}
if not SUPABASE_SERVICE_ROLE_KEY.startswith("sb_"):
    SB_HEADERS["Authorization"] = f"Bearer {SUPABASE_SERVICE_ROLE_KEY}"


def fmt_num(n: float) -> str:
    return f"{int(round(n)):,}".replace(",", " ")


def fetch_users() -> list[dict]:
    res = requests.get(
        f"{SUPABASE_URL}/rest/v1/shin_users?select=*",
        headers=SB_HEADERS,
        timeout=20,
    )
    if not res.ok:
        print(
            "SUPABASE_ERR:",
            res.status_code,
            "KEY_PREFIX:",
            SUPABASE_SERVICE_ROLE_KEY[:12],
            "BODY:",
            res.text,
        )
    res.raise_for_status()
    return res.json()

def mark_pushed(tg_user_id: int, slot: str, local_date: str) -> None:
    col = f"last_push_{slot}"
    res = requests.patch(
        f"{SUPABASE_URL}/rest/v1/shin_users?tg_user_id=eq.{tg_user_id}",
        headers=SB_HEADERS,
        json={col: local_date},
        timeout=20,
    )
    res.raise_for_status()


def send_telegram(chat_id: int, text: str) -> None:
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "reply_markup": {
            "inline_keyboard": [[{"text": "Открыть SHIN", "web_app": {"url": WEBAPP_URL}}]]
        },
    }
    res = requests.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json=payload,
        timeout=20,
    )
    res.raise_for_status()


def detect_slot(local_hour: int) -> str | None:
    if FORCE_SLOT in ("morning", "afternoon", "evening"):
        return FORCE_SLOT
    if 8 <= local_hour <= 11:
        return "morning"
    if 14 <= local_hour <= 17:
        return "afternoon"
    if 20 <= local_hour <= 23:
        return "evening"
    return None


def build_message(slot: str, state: dict, today_str: str) -> str | None:
    goal = state.get("goal") or {}
    tasks = state.get("tasks") or []
    txs = state.get("transactions") or []
    sessions = (state.get("pomodoro") or {}).get("sessions") or []

    target = float(goal.get("target") or 0)
    current = float(goal.get("current") or 0)
    unit = goal.get("unit") or "₽"
    deadline_str = goal.get("deadline") or today_str
    left = max(0.0, target - current)

    try:
        days_left = max(1, (datetime.strptime(deadline_str, "%Y-%m-%d") - datetime.strptime(today_str, "%Y-%m-%d")).days)
    except ValueError:
        days_left = 1
    per_day = math.ceil(left / days_left) if left > 0 else 0

    focus_today = [t for t in tasks if t.get("date") == today_str and t.get("focus")]
    focus_done = [t for t in focus_today if t.get("done")]
    overdue = [t for t in tasks if not t.get("done") and t.get("date") and t.get("date") < today_str]
    pomo_min = sum(int(s.get("minutes") or 0) for s in sessions if s.get("date") == today_str)

    inc_today = sum(float(t.get("amount") or 0) for t in txs if t.get("date") == today_str and t.get("type") == "income")
    exp_today = sum(float(t.get("amount") or 0) for t in txs if t.get("date") == today_str and t.get("type") == "expense")

    if slot == "morning":
        lines = ["<b>SHIN · Утро</b>"]
        if target > 0:
            if left > 0:
                lines.append(f"Цель: осталось <b>{fmt_num(left)} {unit}</b> ({days_left} дн. · темп {fmt_num(per_day)} {unit}/день)")
            else:
                lines.append("Главная цель закрыта. Пора задать следующую.")
        if not focus_today:
            lines.append("Фокус дня пуст — выбери 3 главные задачи.")
        else:
            lines.append(f"В фокусе на сегодня: {len(focus_today)} задач(и).")
        if overdue:
            lines.append(f"Со вчера осталось незакрыто: {len(overdue)} — разбери за 10 секунд.")
        return "\n".join(lines)

    if slot == "afternoon":
        # Не спамим днём, если уже есть прогресс
        if len(focus_done) > 0 or pomo_min > 0:
            return None
        lines = [
            "<b>SHIN · Проверка темпа</b>",
            "Пока 0 закрытых задач и 0 минут фокуса.",
            "Запусти одну сессию на 25 минут, чтобы сдвинуть день с мёртвой точки.",
        ]
        return "\n".join(lines)

    if slot == "evening":
        lines = [
            "<b>SHIN · Итоги дня</b>",
            f"Фокус: <b>{len(focus_done)}/{len(focus_today)}</b> · Помодоро: <b>{pomo_min} мин</b>",
            f"Деньги сегодня: +{fmt_num(inc_today)} ₽ / −{fmt_num(exp_today)} ₽",
        ]
        unclosed = len(focus_today) - len(focus_done)
        if unclosed > 0:
            lines.append(f"Осталось закрыть в фокусе: {unclosed}. Зафиксируй траты и итог перед сном.")
        else:
            lines.append("Фокус закрыт. Проверь траты за день и отдыхай.")
        return "\n".join(lines)

    return None


def main() -> None:
    utc_now = datetime.now(timezone.utc)
    users = fetch_users()
    print(f"Loaded {len(users)} user(s)")

    for u in users:
        tz_min = int(u.get("tz_offset_min") if u.get("tz_offset_min") is not None else 360)
        local_now = utc_now + timedelta(minutes=tz_min)
        today_str = local_now.strftime("%Y-%m-%d")
        slot = detect_slot(local_now.hour)
        if not slot:
            continue

        if not FORCE_SLOT and u.get(f"last_push_{slot}") == today_str:
            continue

        text = build_message(slot, u.get("state") or {}, today_str)
        if not text:
            continue

        try:
            send_telegram(int(u["chat_id"]), text)
            mark_pushed(int(u["tg_user_id"]), slot, today_str)
            print(f"Sent {slot} push to {u['tg_user_id']}")
        except requests.exceptions.HTTPError as e:
            if e.response is not None and e.response.status_code == 403:
                print(f"Skip user {u['tg_user_id']}: bot blocked or not started (403)")
                continue
            print(f"HTTP error for {u['tg_user_id']}: {e}")
        except Exception as e:
            print(f"Unexpected error for {u['tg_user_id']}: {e}")    


if __name__ == "__main__":
    main()
