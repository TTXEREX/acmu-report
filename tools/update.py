# -*- coding: utf-8 -*-
"""
update.py — лёгкое автообновление базы по глобальной ленте Accepted.

Запускается по расписанию в GitHub Actions (и вручную):
  1. читает последние N страниц «Состояние системы» (все пользователи);
  2. обновляет профили и даты тех, кто недавно сдавал;
  3. пересчитывает топ, популярность задач и индекс людей.

Не требует токенов и не трогает чужие данные.
"""

import gzip
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
USERS = DATA / "u"
BASE = "https://acmu.ru/"
PAGES = 20

DATE_RE = re.compile(r"<td>(\d{2})\.(\d{2})\.(\d{4})\s+(\d{2}):(\d{2}):(\d{2})</td>")
USER_RE = re.compile(r"main=user&id=(\d+)")
TASK_RE = re.compile(r"id_task=(\d+)")
TABLE_RE = re.compile(r"<table[^>]*refresh.*?</table>", re.S | re.I)
ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
UA = "Mozilla/5.0 (compatible; acmu-report/3.0)"


def fetch(url, retries=3):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                return data.decode("cp1251", "replace")
        except Exception as exc:
            last = exc
            time.sleep(1.5 * (i + 1))
    raise last


def parse_feed(html):
    m = TABLE_RE.search(html)
    if not m:
        return {}
    out = {}
    for row in ROW_RE.findall(m.group(0)):
        dm = DATE_RE.search(row)
        um = USER_RE.search(row)
        tm = TASK_RE.search(row)
        if not (dm and um and tm):
            continue
        d, mo, y, h, mi, s = dm.groups()
        uid = um.group(1)
        tid = str(int(tm.group(1)))
        out.setdefault(uid, {})[tid] = "%s-%s-%sT%s:%s:%s" % (y, mo, d, h, mi, s)
    return out


def esc(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def parse_profile(html, uid):
    if "Решенные задачи" not in html and "Место:" not in html:
        return None
    istats = html.find("Общая статистика")
    head = html[:istats] if istats >= 0 else html
    ms = list(re.finditer(r'<td[^>]*class=["\']?menu_title["\']?[^>]*>(.*?)</td>', head, re.S | re.I))
    name = esc(ms[-1].group(1)) if ms else ""
    if not name or name.upper() in ("ВИЗИТКА", "СИСТЕМА", "БИБЛИОТЕКА"):
        name = "ID %s" % uid

    place = place_total = rating = rating_total = 0
    m = re.search(r"Место:\s*(\d+)\s*/\s*(\d+)", html)
    if m:
        place, place_total = int(m.group(1)), int(m.group(2))
    m = re.search(r"Рейтинг:\s*(\d+)\s*/\s*(\d+)", html)
    if m:
        rating, rating_total = int(m.group(1)), int(m.group(2))

    solved = []
    i = html.find("Решенные задачи")
    if i >= 0:
        chunk = html[i:i + 20000]
        end = chunk.find("</p>")
        if end >= 0:
            chunk = chunk[:end]
        seen = set()
        for t in re.findall(r"id_task=(\d+)", chunk):
            t = str(int(t))
            if t not in seen:
                seen.add(t)
                solved.append(int(t))
    solved.sort()
    return {
        "id": int(uid), "name": name,
        "place": place, "placeTotal": place_total,
        "rating": rating, "ratingTotal": rating_total,
        "solved": solved,
    }


def recompute():
    with open(DATA / "tasks.json", "r", encoding="utf-8") as f:
        tasks = json.load(f)
    today = time.strftime("%Y-%m-%d")
    counts = {}
    users = []
    solved_total = 0
    dated_total = 0

    for path in USERS.glob("*.json"):
        try:
            with open(path, "r", encoding="utf-8") as f:
                p = json.load(f)
        except Exception:
            continue
        solved = p.get("solved") or []
        n = len(solved)
        hard = 0
        for t in solved:
            k = str(t)
            counts[k] = counts.get(k, 0) + 1
            info = tasks.get(k)
            if info and (info[1] or 0) >= 67:
                hard += 1
        dates = p.get("dates") or {}
        tn = sum(1 for v in dates.values() if v[:10] == today)
        last = max(dates.values()) if dates else ""
        dated_total += len(dates)
        solved_total += n
        users.append({
            "id": p.get("id"), "name": p.get("name") or ("ID %s" % p.get("id")),
            "place": p.get("place") or 0, "rating": p.get("rating") or 0,
            "n": n, "hard": hard, "today": tn, "last": last,
        })

    by_tasks = sorted(users, key=lambda u: (-u["n"], u["place"] or 10**9, u["name"]))[:100]
    by_rating = sorted(users, key=lambda u: (-u["rating"], u["place"] or 10**9, u["name"]))[:100]
    by_hard = sorted(users, key=lambda u: (-u["hard"], -u["n"], u["name"]))[:100]
    by_today = sorted([u for u in users if u["today"] > 0],
                      key=lambda u: (-u["today"], -u["n"], u["name"]))[:100]

    top = {
        "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "users": len(users), "active": sum(1 for u in users if u["n"]),
        "tasks": len(tasks), "solvedTotal": solved_total,
        "dated": dated_total, "today": sum(u["today"] for u in users),
        "byTasks": by_tasks, "byRating": by_rating, "byHard": by_hard, "byToday": by_today,
    }
    dump(DATA / "top.json", top, indent=None)
    dump(DATA / "task-stats.json", counts, indent=None)
    index = sorted([[u["id"], u["name"], u["n"], u["place"], u["rating"]] for u in users],
                   key=lambda x: (-x[2], x[3] or 10**9, x[1]))
    dump(DATA / "users.json", index, indent=None)
    dump(DATA / "ids.json", [u["id"] for u in users], indent=None)

    try:
        with open(DATA / "meta.json", "r", encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:
        meta = {}
    meta.update({
        "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "users": len(users), "tasks": len(tasks), "solvedTotal": solved_total,
        "active": top["active"], "dated": dated_total, "today": top["today"],
    })
    dump(DATA / "meta.json", meta, indent=1)
    return top


def dump(path, obj, indent=None):
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":") if indent is None else None,
                  indent=indent)
    os.replace(tmp, path)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    recent = {}
    for page in range(1, PAGES + 1):
        try:
            feed = parse_feed(fetch(BASE + "index.asp?main=status&id_res=1&page=%d" % page))
        except Exception as exc:
            print("page %d: %s" % (page, exc))
            break
        if not feed:
            break
        for uid, tasks in feed.items():
            recent.setdefault(uid, {}).update(tasks)
        time.sleep(0.05)

    rows = sum(len(v) for v in recent.values())
    print("recent: %d users, %d rows" % (len(recent), rows))

    updated = 0
    for uid, dates in recent.items():
        try:
            prof = parse_profile(fetch(BASE + "index.asp?main=user&id=%s" % uid), uid)
            if not prof:
                continue
            path = USERS / ("%s.json" % uid)
            old = {}
            if path.exists():
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        old = json.load(f)
                except Exception:
                    old = {}
            merged = old.get("dates") or {}
            merged.update(dates)
            prof["dates"] = merged
            prof["datesCount"] = len(merged)
            prof["datesSolved"] = len(prof["solved"])
            prof["datesAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            dump(path, prof)
            updated += 1
        except Exception as exc:
            print("user %s: %s" % (uid, exc))
        time.sleep(0.04)

    top = recompute()
    print("updated %d profiles; today %d; dated %d" % (updated, top["today"], top["dated"]))


if __name__ == "__main__":
    main()
