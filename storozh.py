"""Сторож «Сайт жив?» (З-116) — работает СНАРУЖИ сервера, в GitHub Actions (.github/workflows/storozh.yml).

Открывает программу (адрес проверки /zhiv/ — «ok», если программа и база отвечают) и сайт (главная). Не ответило —
ещё раз через 30 секунд (ложная тревога от одного медленного ответа не будит Тимура). Сообщение в Telegram:
  упало      → «Тимторо не отвечает: … с ЧЧ:ММ»                     (один раз)
  всё ещё    → «Тимторо всё ещё не отвечает: …, уже N мин»          (не чаще раза в 2 часа)
  поднялось  → «Тимторо снова работает, простой N минут»            (один раз)
Прошлое состояние — файл JSON (между запусками его хранит кэш Actions). Только стандартная библиотека Python.

Запуск: python deploy/storozh.py --state storozh_state.json [--test-message]
Адреса — STOROZH_APP_URL, STOROZH_SITE_URL; токен и чат — TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (секреты GitHub).
Токен нигде не печатается: в журнал идут только «ушло» / «не ушло (ответ 401)»."""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))          # Москва без перехода на летнее время
APP_URL = "https://app.timtoro.ru/zhiv/"
SITE_URL = "https://timtoro.ru/"
RETRY_SECONDS = 30
REMIND_MINUTES = 120
TIMEOUT = 20


def fetch(url):
    """(код ответа, начало текста) или (0, причина) — без исключений."""
    request = urllib.request.Request(url, headers={"User-Agent": "timtoro-storozh"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:     # noqa: S310 — свой адрес, https
            return response.status, response.read(200).decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, ""
    except Exception as error:  # noqa: BLE001 — нет связи, время вышло, сертификат
        return 0, type(error).__name__


def check_app(url):
    """Пусто — программа жива, иначе причина. Старая версия без /zhiv/ (404) — смотрим страницу входа."""
    code, body = fetch(url)
    if code == 200 and body.strip() == "ok":
        return ""
    if code == 404:
        login = urllib.parse.urljoin(url, "/login/")
        code2, _ = fetch(login)
        if code2 == 200:
            return ""
        code, body = code2, ""
    return why(code, body)


def check_site(url):
    code, body = fetch(url)
    return "" if code == 200 else why(code, body)


def why(code, body):
    if code == 0:
        return {"URLError": "нет связи", "TimeoutError": "не ответил за 20 с", "timeout": "не ответил за 20 с",
                "SSLCertVerificationError": "сертификат"}.get(body, f"нет связи ({body})")
    if code == 503 and "ошибка" in body:
        return "база не отвечает"
    return f"ошибка {code}"


def check_all(app_url, site_url, wait=time.sleep):
    """{«программа»: причина, «сайт»: причина} — только то, что не ответило и при повторе."""
    checks = {"программа": lambda: check_app(app_url), "сайт": lambda: check_site(site_url)}
    bad = {name: run() for name, run in checks.items()}
    bad = {name: reason for name, reason in bad.items() if reason}
    if bad:
        wait(RETRY_SECONDS)
        bad = {name: checks[name]() for name in bad}
        bad = {name: reason for name, reason in bad.items() if reason}
    return bad


def hhmm(ts):
    return datetime.fromtimestamp(ts, MSK).strftime("%H:%M")


def minutes(a, b):
    return max(1, round((b - a) / 60))


def decide(state, bad, now):
    """Что сказать и какое состояние запомнить. state: {} или {"down_since", "told_at", "what"}.
    Сообщение не ушло — состояние «не сказано», в следующий раз скажем снова."""
    what = ", ".join(f"{name} ({reason})" for name, reason in sorted(bad.items()))
    if bad:
        if not state.get("down_since"):
            return f"Тимторо не отвечает: {what} с {hhmm(now)}", {"down_since": now, "told_at": None, "what": what}
        since = state["down_since"]
        if not state.get("told_at"):
            return (f"Тимторо не отвечает: {what} с {hhmm(since)}",
                    {"down_since": since, "told_at": None, "what": what})
        if now - state["told_at"] >= REMIND_MINUTES * 60:
            return (f"Тимторо всё ещё не отвечает: {what}, уже {minutes(since, now)} мин (с {hhmm(since)})",
                    {**state, "what": what, "told_at": None, "remind": True})
        return None, {**state, "what": what}
    if state.get("down_since"):
        if not state.get("told_at") and not state.get("remind"):
            return None, {}                 # упало и поднялось, а сказать не успели — молчим
        return (f"Тимторо снова работает, простой {minutes(state['down_since'], now)} мин "
                f"(с {hhmm(state['down_since'])} до {hhmm(now)})", {})
    return None, {}


def tell(text, token, chat_id):
    """True — ушло. Токен только в адресе запроса, в журнал не попадает."""
    if not token or not chat_id:
        print("Telegram: нет секретов TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID — сообщение не ушло")
        return False
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}).encode()
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data,   # noqa: S310
                                    timeout=TIMEOUT) as response:
            ok = json.loads(response.read().decode("utf-8")).get("ok") is True
    except urllib.error.HTTPError as error:
        print(f"Telegram: сообщение не ушло (ответ {error.code})")
        return False
    except Exception as error:  # noqa: BLE001
        print(f"Telegram: сообщение не ушло ({type(error).__name__})")
        return False
    print("Telegram: сообщение ушло" if ok else "Telegram: сообщение не ушло (ok=false)")
    return ok


def run(state_path, test_message=False, env=os.environ, check=check_all, send=tell, now=None):
    try:
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    bad = check(env.get("STOROZH_APP_URL") or APP_URL, env.get("STOROZH_SITE_URL") or SITE_URL)
    now = time.time() if now is None else now
    for name in ("программа", "сайт"):
        print(f"{name}: {'НЕ ОТВЕЧАЕТ — ' + bad[name] if name in bad else 'ок'}")
    token, chat = env.get("TELEGRAM_BOT_TOKEN", "").strip(), env.get("TELEGRAM_CHAT_ID", "").strip()

    if test_message:
        status = "; ".join(f"{n}: {'не отвечает — ' + bad[n] if n in bad else 'ок'}" for n in ("программа", "сайт"))
        sent = send(f"Проверка сторожа Тимторо: сообщение доходит. Сейчас {hhmm(now)} — {status}.", token, chat)
        return 0 if sent else 1          # кнопка «проверочное сообщение»: не дошло — прогон красный

    text, new_state = decide(state, bad, now)
    if text:
        print("Сообщение:", text)
        if send(text, token, chat):
            if new_state.get("down_since"):
                new_state["told_at"] = now
                new_state.pop("remind", None)
        elif not new_state.get("down_since") and state.get("down_since"):
            new_state = state            # «снова работает» не ушло — повторим в следующий раз
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(new_state, f, ensure_ascii=False)
    return 0


def main():
    parser = argparse.ArgumentParser(description="Сторож «Сайт жив?» (З-116)")
    parser.add_argument("--state", default="storozh_state.json")
    parser.add_argument("--test-message", action="store_true")
    args = parser.parse_args()
    sys.exit(run(args.state, args.test_message))


if __name__ == "__main__":
    main()
