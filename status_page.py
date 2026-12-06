"""Статус Тимторо для магазинов (З-189; паспорт «Поддержка и каталог: идеи по образцу DaData», п. 3) — страница ВНЕ
нашего сервера: GitHub Pages отдельного открытого репозитория (адрес status.timtoro.ru). Работает, даже когда сервер лежит.

Состояния:
  ok      — «Работает» (и, если был, «сбой с … до …»);
  down    — «Сбой — знаем, чиним, данные в сохранности»;
  update  — «Обновление программы, 1–2 минуты»;
  plan    — «Плановые работы до …».
Кто меняет:
  check   — проверка каждые 5 минут в открытом репозитории (.github/workflows/check.yml оттуда, шаблон — deploy/status/):
            та же проверка, что у сторожа «Сайт жив?» (deploy/storozh.py check_all, с повтором через 30 с). «Сбой» —
            только после ДВУХ неудачных проверок подряд (≈ 10 минут; одна неудача — ложная тревога); поднялся — «Работает»
            и строка «сбой с … до …». «Обновление» и «Плановые работы» проверка не перебивает (обновление — до 20 минут).
  set     — выкатка (.github/workflows/deploy.yml: перед выкаткой «Обновление», после — «Работает») и кнопка Тимура
            (Actions → «Статус для магазинов», .github/workflows/status.yml: состояние, текст, срок) — через API GitHub
            токеном STATUS_TOKEN (секрет GitHub) в репозиторий из переменной STATUS_REPO.
  setup   — залить файлы страницы в открытый репозиторий (этот файл, storozh.py, проверку, CNAME) — та же кнопка.
На странице — только состояние, время и текст Тимура (без названий магазинов, данных и технического текста: текст
Тимура — только буквы и знаки, без адресов и кода, не длиннее TEXT_MAX). Только стандартная библиотека Python.
Токен нигде не печатается."""
import argparse
import base64
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))          # Москва без перехода на летнее время
BRAND = "Тимторо"
DOMAIN = "status.timtoro.ru"
SITE = "https://timtoro.ru"
FAILS_FOR_DOWN = 2                          # «Сбой» — после двух неудачных проверок подряд
UPDATE_MAX_MINUTES = 20                     # «Обновление» дольше — проверка снова решает сама
TEXT_MAX = 200
STATES = {
    "ok": "Работает",
    "down": "Сбой — знаем, чиним, данные в сохранности",
    "update": "Обновление программы, 1–2 минуты",
    "plan": "Плановые работы до {until}",
}
WORDS = {"работает": "ok", "сбой": "down", "обновление": "update", "плановые работы": "plan", "плановые": "plan"}
COLORS = {"ok": "#16A34A", "down": "#DC2626", "update": "#B45309", "plan": "#B45309"}
API = "https://api.github.com"


# --- время ------------------------------------------------------------------------------------------------------------
def now_msk():
    return datetime.now(MSK)


def iso(dt):
    return dt.astimezone(MSK).isoformat(timespec="minutes")


def parse_time(value):
    return datetime.fromisoformat(value).astimezone(MSK) if value else None


def parse_until(value, now):
    """«18:00», «07.12 18:00», «07.12.2026 18:00» или ISO → время по Москве; пусто / непонятно — None."""
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%d.%m.%Y %H:%M", "%d.%m %H:%M", "%H:%M"):
        try:
            t = datetime.strptime(value, fmt)
        except ValueError:
            continue
        if fmt == "%H:%M":
            t = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
            return t if t > now else t + timedelta(days=1)
        if fmt == "%d.%m %H:%M":
            t = t.replace(year=now.year)
        return t.replace(tzinfo=MSK)
    try:
        return parse_time(value)
    except ValueError:
        return None


def short(dt, now):
    """«14:05» сегодня, иначе «06.12 14:05»."""
    dt = dt.astimezone(MSK)
    return f"{dt:%H:%M}" if dt.date() == now.date() else f"{dt:%d.%m %H:%M}"


def clean_text(text):
    """Текст Тимура на страницу: одна строка, без адресов, тегов и кода, ≤ TEXT_MAX."""
    text = " ".join(str(text or "").split())
    text = re.sub(r"(https?://|www\.)\S+", "", text)
    text = re.sub(r"[<>{}\[\]`$\\|]", "", text)
    return text[:TEXT_MAX].strip()


# --- состояние --------------------------------------------------------------------------------------------------------
def load(text):
    try:
        st = json.loads(text) if text else {}
    except ValueError:
        st = {}
    if st.get("state") not in STATES:
        st = {"state": "ok"}
    return st


def dump(st):
    return json.dumps(st, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def _to_ok(st, now):
    if st.get("state") == "down" and st.get("since"):
        st["last"] = {"from": st["since"], "to": iso(now)}
    st.update(state="ok", since=iso(now), text="")
    st.pop("until", None)
    return st


def after_check(st, ok, now):
    """Итог проверки → новое состояние (только то, что видно на странице и нужно для «два раза подряд»)."""
    st = dict(st)
    state = st.get("state", "ok")
    st["alive"] = f"{now:%Y-%m}"                      # раз в месяц — запись: GitHub не выключит проверку за тишину
    if state == "plan":
        until = parse_time(st.get("until"))
        if until and now < until:
            return st                                  # плановые работы — проверка не перебивает
        if ok:
            return _to_ok(st, now)
    if state == "update":
        since = parse_time(st.get("since"))
        if since and now - since < timedelta(minutes=UPDATE_MAX_MINUTES):
            return st                                  # идёт выкатка — «Работает» поставит сама выкатка
        if ok:
            return _to_ok(st, now)
    if ok:
        st.pop("fails", None)
        st.pop("fail_from", None)
        return _to_ok(st, now) if state == "down" else st
    st["fails"] = st.get("fails", 0) + 1
    st.setdefault("fail_from", iso(now))
    if st["fails"] >= FAILS_FOR_DOWN and state != "down":
        st.update(state="down", since=st["fail_from"], text="")
        st.pop("until", None)
    return st


def manual(st, state, now, text="", until=""):
    """Кнопка Тимура и выкатка. state — ok / down / update / plan или слово («Работает», «Сбой»…)."""
    state = WORDS.get(str(state).strip().lower(), str(state).strip().lower())
    if state not in STATES:
        raise ValueError("состояние: Работает, Сбой, Обновление или Плановые работы")
    st = dict(st)
    if state == "ok":
        if st.get("state") == "ok":
            st["text"] = clean_text(text)
            return st
        st = _to_ok(st, now)
        st["text"] = clean_text(text)
        return st
    if state == "plan":
        when = parse_until(until, now)
        if when is None:
            raise ValueError("плановые работы — до какого времени? Например: 18:00 или 07.12 18:00")
        st["until"] = iso(when)
    else:
        st.pop("until", None)
    if st.get("state") != state:
        st["since"] = iso(now)
    st.update(state=state, text=clean_text(text))
    st.pop("fails", None)
    st.pop("fail_from", None)
    return st


def finish_update(st, now):
    """После выкатки: было «Обновление» — «Работает»; другое (Тимур поставил сам) — не трогаем."""
    return _to_ok(dict(st), now) if st.get("state") == "update" else st


# --- страница ---------------------------------------------------------------------------------------------------------
def title(st):
    state = st.get("state", "ok")
    if state == "plan":
        until = parse_time(st.get("until"))
        return STATES["plan"].format(until=f"{until:%d.%m %H:%M}" if until else "…")
    return STATES[state]


def render(st, now):
    """index.html — только состояние, время (Москва) и текст Тимура."""
    state = st.get("state", "ok")
    lines = []
    since = parse_time(st.get("since"))
    if since and state != "ok":
        lines.append(f"С {short(since, now)} (время московское).")
    last = st.get("last") or {}
    if state == "ok" and last.get("from") and last.get("to"):
        a, b = parse_time(last["from"]), parse_time(last["to"])
        lines.append(f"Был сбой с {short(a, now)} до {short(b, now)}.")
    if st.get("text"):
        lines.append(st["text"])
    more = "".join(f"<p>{html.escape(x)}</p>" for x in lines)
    return f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="60">
<meta name="robots" content="noindex">
<title>Статус {BRAND}</title>
<style>
  body {{ margin:0; font-family:system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; background:#F5F4F0; color:#0F172A; }}
  main {{ max-width:560px; margin:0 auto; padding:32px 20px; }}
  h1 {{ font-size:20px; margin:0 0 20px; color:#1E3A5F; }}
  .st {{ display:flex; gap:12px; align-items:center; background:#fff; border:1px solid #E4E2DD; border-radius:12px; padding:18px; }}
  .dot {{ width:16px; height:16px; border-radius:50%; flex:none; background:{COLORS[state]}; }}
  .st b {{ font-size:20px; line-height:1.3; }}
  p {{ font-size:16px; line-height:1.5; margin:14px 0 0; }}
  .mu {{ color:#64748B; font-size:14px; }}
  a {{ color:#1E3A5F; }}
</style></head>
<body><main>
<h1>Статус {BRAND}</h1>
<div class="st" id="state" data-state="{state}"><span class="dot" aria-hidden="true"></span><b>{html.escape(title(st))}</b></div>
{more}
<p class="mu">Страница обновляется сама каждую минуту. Проверяем каждые 5 минут.</p>
<p class="mu"><a href="{SITE}">{SITE.removeprefix("https://")}</a></p>
</main></body></html>
"""


# --- проверка (в открытом репозитории) --------------------------------------------------------------------------------
def run_check(folder, check=None, now=None):
    """Прочитать status.json, проверить программу и сайт, записать status.json и index.html, если что-то поменялось.
    → True — файлы изменились (нужен коммит)."""
    if check is None:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import storozh
        app = os.environ.get("STOROZH_APP_URL") or storozh.APP_URL
        site = os.environ.get("STOROZH_SITE_URL") or storozh.SITE_URL
        check = lambda: storozh.check_all(app, site)          # noqa: E731
    now = now or now_msk()
    path = os.path.join(folder, "status.json")
    old_text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
    st = load(old_text)
    bad = check()
    new = after_check(st, not bad, now)
    print(f"{now:%d.%m %H:%M} МСК: {'не отвечает: ' + ', '.join(bad) if bad else 'отвечает'} → {new['state']}")
    if dump(new) == old_text and os.path.exists(os.path.join(folder, "index.html")):
        return False
    with open(path, "w", encoding="utf-8") as f:
        f.write(dump(new))
    with open(os.path.join(folder, "index.html"), "w", encoding="utf-8") as f:
        f.write(render(new, now))
    return True


# --- API GitHub (кнопка Тимура, выкатка, setup) -----------------------------------------------------------------------
def _api(method, path, token, body=None, opener=urllib.request.urlopen):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "timtoro-status",
        "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with opener(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, {}


def get_file(repo, name, token, opener=urllib.request.urlopen):
    code, data = _api("GET", f"/repos/{repo}/contents/{name}", token, opener=opener)
    if code == 404:
        return "", None
    if code != 200:
        raise RuntimeError(f"не прочитал {name}: ответ {code}")
    return base64.b64decode(data.get("content", "")).decode("utf-8"), data.get("sha")


def put_file(repo, name, text, sha, token, message, opener=urllib.request.urlopen):
    body = {"message": message, "content": base64.b64encode(text.encode("utf-8")).decode()}
    if sha:
        body["sha"] = sha
    code, _ = _api("PUT", f"/repos/{repo}/contents/{name}", token, body, opener=opener)
    if code not in (200, 201):
        raise RuntimeError(f"не записал {name}: ответ {code}")


def publish(repo, token, change, now=None, opener=urllib.request.urlopen):
    """Прочитать состояние из открытого репозитория, поменять (change(st, now) → st), записать status.json и index.html."""
    now = now or now_msk()
    old, sha = get_file(repo, "status.json", token, opener)
    st = load(old)
    new = change(st, now)
    if dump(new) == old:
        return new
    put_file(repo, "status.json", dump(new), sha, token, f"Статус: {new['state']}", opener)
    _, sha_html = get_file(repo, "index.html", token, opener)
    put_file(repo, "index.html", render(new, now), sha_html, token, f"Статус: {new['state']}", opener)
    return new


SETUP_FILES = {                     # файл в открытом репозитории ← откуда здесь
    "status_page.py": "deploy/status_page.py",
    "storozh.py": "deploy/storozh.py",
    ".github/workflows/check.yml": "deploy/status/check.yml",
    "README.md": "deploy/status/README.md",
}


def setup(repo, token, root, opener=urllib.request.urlopen):
    """Залить файлы страницы в открытый репозиторий (повтор — обновит). status.json и index.html — только если их нет."""
    done = []
    for name, src in SETUP_FILES.items():
        text = open(os.path.join(root, src), encoding="utf-8").read()
        old, sha = get_file(repo, name, token, opener)
        if old != text:
            put_file(repo, name, text, sha, token, f"Файлы страницы статуса: {name}", opener)
            done.append(name)
    old, sha = get_file(repo, "CNAME", token, opener)
    if old.strip() != DOMAIN:
        put_file(repo, "CNAME", DOMAIN + "\n", sha, token, "Адрес страницы статуса", opener)
        done.append("CNAME")
    if not get_file(repo, "status.json", token, opener)[0]:
        now = now_msk()
        st = {"state": "ok", "since": iso(now)}
        put_file(repo, "status.json", dump(st), None, token, "Статус: ok", opener)
        put_file(repo, "index.html", render(st, now), get_file(repo, "index.html", token, opener)[1], token,
                 "Статус: ok", opener)
        done += ["status.json", "index.html"]
    return done


def main(argv=None):
    p = argparse.ArgumentParser(description="Статус Тимторо для магазинов")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--dir", default=".")
    s = sub.add_parser("set")
    s.add_argument("--state", required=True)
    s.add_argument("--text", default="")
    s.add_argument("--until", default="")
    sub.add_parser("update-start")
    sub.add_parser("update-end")
    sub.add_parser("setup")
    args = p.parse_args(argv)
    if args.cmd == "check":
        changed = run_check(args.dir)
        print("файлы изменились" if changed else "без изменений")
        return 0
    repo, token = os.environ.get("STATUS_REPO", "").strip(), os.environ.get("STATUS_TOKEN", "").strip()
    if not repo or not token:
        print("Страница статуса не настроена (нет переменной STATUS_REPO или секрета STATUS_TOKEN) — пропускаю.")
        return 0 if args.cmd in ("update-start", "update-end") else 1
    try:
        if args.cmd == "setup":
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            print("Залито:", ", ".join(setup(repo, token, root)) or "всё уже так")
            return 0
        if args.cmd == "update-start":
            new = publish(repo, token, lambda st, now: manual(st, "update", now))
        elif args.cmd == "update-end":
            new = publish(repo, token, finish_update)
        else:
            new = publish(repo, token, lambda st, now: manual(st, args.state, now, args.text, args.until))
    except (ValueError, RuntimeError) as e:
        print(f"Не сделано: {e}")
        return 0 if args.cmd in ("update-start", "update-end") else 1      # статус не мешает выкатке
    print(f"Статус: {title(new)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
