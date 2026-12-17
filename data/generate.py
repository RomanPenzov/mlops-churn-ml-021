"""Генератор учебных данных: подписочный онлайн-кинотеатр — пользователи, события, оплаты.

Запуск из корня репозитория:  python data/generate.py
Только стандартная библиотека. Один и тот же seed даёт побайтно те же CSV,
поэтому manifest.json и SHA256SUMS можно сверять.

Данные: 2026-06-01 … 2026-11-30, время в UTC, валюта RUB. Подписка месячная,
списание раз в месяц в день оплаты (1–25 число), неудачное списание повторяется
на следующий день. Пользователь, который решил уйти, в этом месяце не платит
(или его подарочная карта так и не проходит) и дальше не появляется.

Шесть контрольных пользователей (id 900001–900006) собраны руками: их признаки
на срез 2026-11-01 известны заранее и лежат в manifest.json. У них события и оплаты
стоят ровно на границах окон и после среза — так check.py ловит утечку из будущего
и ошибки на единицу в окнах.
"""

import csv
import hashlib
import json
import math
import random
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

VERSION = "v1"
SEED = 2026
DATA_START = date(2026, 6, 1)
DATA_END = date(2026, 12, 1)  # не включая
MONTHS = [date(2026, m, 1) for m in range(6, 12)]
CUTOFFS = {  # дата среза → роль
    "2026-09-01": "train",
    "2026-10-01": "train",
    "2026-11-01": "test",
    "2026-12-01": "scoring",
}
TEST_CUTOFF = date(2026, 11, 1)
N_START = 2_600
NEW_PER_MONTH = 260
ROC_AUC_THRESHOLD = 0.82
CALL_BUDGET = 300  # колл-центр обзванивает 300 клиентов в месяц

CITIES = {
    "Москва": 35,
    "Санкт-Петербург": 20,
    "Казань": 8,
    "Екатеринбург": 8,
    "Новосибирск": 7,
    "Нижний Новгород": 6,
    "Краснодар": 6,
    "Самара": 5,
    "Ростов-на-Дону": 5,
}
CHANNELS = {"organic": 45, "ads": 30, "referral": 15, "partner": 10}
PLANS = {"basic": 299, "standard": 499, "premium": 799}
PLAN_WEIGHTS = {"basic": 45, "standard": 40, "premium": 15}
PAYMENT_METHODS = {"card": 60, "sbp": 28, "gift_card": 12}

OUT = Path(__file__).resolve().parent


def pick(rng, weights):
    return rng.choices(list(weights), weights=list(weights.values()))[0]


def poisson(rng, lam):
    # алгоритм Кнута: для маленьких lam точен и детерминирован
    limit, k, p = math.exp(-lam), 0, rng.random()
    while p > limit:
        k += 1
        p *= rng.random()
    return k


def at(rng, d: date):
    return datetime(d.year, d.month, d.day, rng.randrange(7, 24), rng.randrange(60), tzinfo=UTC)


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, 1)


# --- эталонный расчёт признаков и метки (по ним считаются ответы для контрольных пользователей) ---


def reference_features(user, events, payments, cutoff: date):
    c = datetime(cutoff.year, cutoff.month, cutoff.day, tzinfo=UTC)
    before = [e for e in events if e["event_time"] < c]
    watch = [e for e in before if e["event_name"] == "watch"]
    w30 = [e for e in watch if e["event_time"] >= c - timedelta(days=30)]
    w60 = [e for e in watch if c - timedelta(days=60) <= e["event_time"] < c - timedelta(days=30)]
    ok = [p for p in payments if p["paid_at"] < c and p["status"] == "success"]
    return {
        "tenure_days": (cutoff - user["signup_at"].date()).days,
        "plan": max(ok, key=lambda p: p["paid_at"])["plan"],
        "watch_sessions_30d": len(w30),
        "watch_minutes_30d": sum(e["watch_minutes"] for e in w30),
        "watch_minutes_prev_30d": sum(e["watch_minutes"] for e in w60),
        "days_since_last_watch": (c - max(e["event_time"] for e in watch)).days if watch else None,
        "support_tickets_90d": sum(
            1 for e in before if e["event_name"] == "support_ticket" and e["event_time"] >= c - timedelta(days=90)
        ),
        "payment_failures_90d": sum(
            1 for p in payments if p["status"] == "failed" and c - timedelta(days=90) <= p["paid_at"] < c
        ),
    }


def label(payments, cutoff: date):
    """True — ушёл, False — остался, None — не был активен на срез или исход ещё неизвестен."""
    prev_m, next_m = add_months(cutoff, -1), add_months(cutoff, 1)
    if next_m > DATA_END:
        return None
    ok = [p["paid_at"].date() for p in payments if p["status"] == "success"]
    if not any(prev_m <= d < cutoff for d in ok):
        return None
    return not any(cutoff <= d < next_m for d in ok)


# --- симуляция ---


def simulate(rng):
    users, events, payments = {}, [], []
    state = {}

    def add_user(uid, signup_at):
        users[uid] = {
            "user_id": uid,
            "signup_at": signup_at,
            "city": pick(rng, CITIES),
            "age": None if rng.random() < 0.04 else min(70, max(18, round(rng.gauss(34, 10)))),
            "channel": pick(rng, CHANNELS),
            "payment_method": pick(rng, PAYMENT_METHODS),
        }
        state[uid] = {"plan": pick(rng, PLAN_WEIGHTS), "z": rng.gauss(0, 1), "billing_day": min(signup_at.day, 25),
                      "active": True, "hist": [], "signup": signup_at.date()}

    for uid in range(1, N_START + 1):
        d = add_months(DATA_START, -(1 + min(35, int(rng.expovariate(1 / 10)))))
        add_user(uid, at(rng, date(d.year, d.month, rng.randint(1, 28))))
    next_id = N_START + 1

    for month in MONTHS:
        days = (add_months(month, 1) - month).days
        if month > DATA_START:
            for _ in range(NEW_PER_MONTH):
                add_user(next_id, at(rng, date(month.year, month.month, rng.randint(1, days))))
                next_id += 1
        for uid, s in state.items():
            if not s["active"]:
                continue
            u = users[uid]
            new = s["signup"] >= month
            # решение уйти принимается в начале месяца по тому, что было в прошлые месяцы
            leaving = False
            if s["hist"]:
                last = s["hist"][-1]
                prev = s["hist"][-2] if len(s["hist"]) > 1 else last
                fails = sum(h["fails"] for h in s["hist"][-3:])
                tickets = sum(h["tickets"] for h in s["hist"][-3:])
                drop = max(0.0, (prev["minutes"] - last["minutes"]) / (prev["minutes"] + 30))
                tenure_m = (month - s["signup"]).days / 30
                logit = (
                    -1.3
                    + 1.0 * fails
                    + 0.6 * tickets
                    - 0.45 * math.log1p(last["minutes"] / 10)
                    + 2.2 * drop
                    + 0.04 * min(last["idle"], 45)
                    + {"basic": 0.35, "standard": 0.0, "premium": -0.4}[s["plan"]]
                    + (0.7 if u["payment_method"] == "gift_card" else 0.0)
                    + (0.3 if u["channel"] == "ads" else 0.0)
                    - 0.5 * math.log1p(tenure_m)
                    + (0.3 if u["age"] is not None and u["age"] < 25 else 0.0)
                    + rng.gauss(0, 0.3)
                )
                leaving = rng.random() < 1 / (1 + math.exp(-logit))

            start_day = s["signup"].day if new else 1
            bill_day = s["signup"].day if new else s["billing_day"]
            last_day = bill_day if leaving else days  # ушедший перестаёт смотреть ко дню списания
            declining = rng.random() < 0.15
            p_day = 1 / (1 + math.exp(1.4 - 0.8 * s["z"])) * (0.35 if declining or leaving else 1.0)

            minutes, last_watch = 0, None
            for day in range(start_day, last_day + 1):
                if rng.random() < p_day:
                    for _ in range(1 + poisson(rng, 0.3)):
                        m = max(5, round(rng.lognormvariate(3.4, 0.6)))
                        events.append({"user_id": uid, "event_time": at(rng, date(month.year, month.month, day)),
                                       "event_name": "watch", "watch_minutes": m})
                        minutes += m
                    last_watch = day
            tickets = poisson(rng, 0.06 + (0.3 if declining or leaving else 0.0))
            for _ in range(tickets):
                when = date(month.year, month.month, rng.randint(start_day, last_day))
                events.append({"user_id": uid, "event_time": at(rng, when), "event_name": "support_ticket",
                               "watch_minutes": None})

            # оплата: неудачные попытки повторяются на следующий день; уходящий не платит,
            # у части уходящих с подарочной картой списание так и не проходит
            fails = 0
            involuntary = leaving and u["payment_method"] == "gift_card" and rng.random() < 0.6
            if not leaving or involuntary:
                if involuntary:
                    fails = 3
                elif not new:  # первую оплату при регистрации считаем успешной сразу
                    fails = min(2, poisson(rng, 0.35 if u["payment_method"] == "gift_card" else 0.06))
                if not new and rng.random() < 0.03:
                    s["plan"] = pick(rng, PLAN_WEIGHTS)
                for i in range(fails + (0 if involuntary else 1)):
                    payments.append({"user_id": uid, "paid_at": at(rng, date(month.year, month.month, bill_day + i)),
                                     "plan": s["plan"], "amount": PLANS[s["plan"]],
                                     "status": "failed" if i < fails else "success"})
            s["hist"].append({"minutes": minutes, "fails": fails, "tickets": tickets,
                              "idle": days - last_watch if last_watch else 45})
            if leaving:
                s["active"] = False
    return list(users.values()), events, payments


def control_users():
    """Шесть пользователей с заранее известным ответом на срез 2026-11-01."""
    u, e, p = [], [], []

    def user(uid, signup, city, age, channel, method):
        u.append({"user_id": uid, "signup_at": signup, "city": city, "age": age, "channel": channel,
                  "payment_method": method})

    def watch(uid, ts, minutes):
        e.append({"user_id": uid, "event_time": ts, "event_name": "watch", "watch_minutes": minutes})

    def ticket(uid, ts):
        e.append({"user_id": uid, "event_time": ts, "event_name": "support_ticket", "watch_minutes": None})

    def pay(uid, ts, plan, status="success"):
        p.append({"user_id": uid, "paid_at": ts, "plan": plan, "amount": PLANS[plan], "status": status})

    def dt(m, d, h=12, mi=0):
        return datetime(2026, m, d, h, mi, tzinfo=UTC)

    # 900001 — уходит; события и оплаты на границах окон и после среза
    user(900001, dt(4, 10, 9), "Москва", 23, "ads", "gift_card")
    pay(900001, dt(8, 2, 23, 59), "basic", "failed")  # 2026-08-02 23:59 — раньше 90-дневного окна
    for m in (6, 7, 8):
        pay(900001, dt(m, 10), "basic")
    pay(900001, dt(9, 10), "basic", "failed")
    pay(900001, dt(9, 11), "basic")
    pay(900001, dt(10, 10), "basic", "failed")
    pay(900001, dt(10, 11), "basic", "failed")
    pay(900001, dt(10, 12), "basic")
    for d in (10, 11, 12):  # после среза: в признаки не попадают
        pay(900001, dt(11, d), "basic", "failed")
    watch(900001, dt(9, 15, 20), 50)
    watch(900001, dt(10, 1, 23, 30), 30)  # 2026-10-01 23:30 — ещё «прошлые 30 дней»
    watch(900001, dt(10, 2, 0, 10), 40)  # 2026-10-02 00:10 — уже последние 30 дней
    watch(900001, dt(10, 31, 23, 50), 15)
    watch(900001, dt(11, 1, 0, 5), 120)  # после среза
    ticket(900001, dt(10, 20))
    ticket(900001, dt(11, 3))  # после среза

    # 900002 — оплачивает, но ни разу не смотрел; сменил тариф
    user(900002, dt(9, 20, 18), "Казань", None, "partner", "card")
    pay(900002, dt(9, 20, 18), "basic")
    pay(900002, dt(10, 20), "premium")
    pay(900002, dt(11, 20), "premium")

    # 900003 — в октябре не заплатил: на срез 11-01 не активен (строки быть не должно), на 10-01 — ушёл
    user(900003, dt(6, 5, 10), "Самара", 31, "organic", "sbp")
    for m in (6, 7, 8, 9):
        pay(900003, dt(m, 5), "standard")
    watch(900003, dt(9, 12, 21), 60)
    watch(900003, dt(10, 3, 21), 25)

    # 900004 — давний лояльный
    user(900004, dt(1, 15, 8), "Санкт-Петербург", 41, "organic", "card")
    for m in range(6, 12):
        pay(900004, dt(m, 15), "premium")
    for day in range(2, 31, 2):
        watch(900004, dt(9, day, 21), 80)
        watch(900004, dt(10, day, 21), 90)

    # 900005 — пришёл за 10 дней до среза
    user(900005, dt(10, 22, 15), "Новосибирск", 29, "referral", "sbp")
    pay(900005, dt(10, 22, 15), "standard")
    pay(900005, dt(11, 22), "standard")
    watch(900005, dt(10, 22, 20), 45)
    watch(900005, dt(10, 30, 22), 70)

    # 900006 — смотрит всё меньше, жалуется; в ноябре не продлил
    user(900006, dt(3, 3, 11), "Екатеринбург", 35, "ads", "card")
    for m in range(6, 11):
        pay(900006, dt(m, 3), "standard")
    for day in (5, 9, 14, 18, 23, 27):
        watch(900006, dt(9, day, 20), 70)
    watch(900006, dt(10, 6, 20), 20)
    ticket(900006, dt(10, 8))
    ticket(900006, dt(10, 25))
    return u, e, p


def write_csv(path, header, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def ts(v):
    return v.strftime("%Y-%m-%d %H:%M:%S+00")


def main():
    rng = random.Random(SEED)
    users, events, payments = simulate(rng)
    cu, ce, cp = control_users()
    users += cu
    events = sorted(events + ce, key=lambda e: (e["event_time"], e["user_id"]))
    payments = sorted(payments + cp, key=lambda p: (p["paid_at"], p["user_id"]))
    assert all(DATA_START <= e["event_time"].date() < DATA_END for e in events)
    assert all(DATA_START <= p["paid_at"].date() < DATA_END for p in payments)

    data_dir = OUT / VERSION
    data_dir.mkdir(exist_ok=True)
    tables = {
        "users": (["user_id", "signup_at", "city", "age", "channel", "payment_method"],
                  [(u["user_id"], ts(u["signup_at"]), u["city"], "" if u["age"] is None else u["age"],
                    u["channel"], u["payment_method"]) for u in users]),
        "events": (["event_id", "user_id", "event_time", "event_name", "watch_minutes"],
                   [(i, e["user_id"], ts(e["event_time"]), e["event_name"],
                     "" if e["watch_minutes"] is None else e["watch_minutes"])
                    for i, e in enumerate(events, start=1)]),
        "payments": (["payment_id", "user_id", "paid_at", "plan", "amount", "status"],
                     [(i, p["user_id"], ts(p["paid_at"]), p["plan"], p["amount"], p["status"])
                      for i, p in enumerate(payments, start=1)]),
    }
    files = {}
    for name, (header, rows) in tables.items():
        path = data_dir / f"{name}.csv"
        write_csv(path, header, rows)
        files[name] = {"file": f"{VERSION}/{name}.csv", "rows": len(rows),
                       "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    (data_dir / "SHA256SUMS").write_text(
        "".join(f"{f['sha256']}  {name}.csv\n" for name, f in files.items()), encoding="utf-8")

    by_user_e, by_user_p = {}, {}
    for e in events:
        by_user_e.setdefault(e["user_id"], []).append(e)
    for p in payments:
        by_user_p.setdefault(p["user_id"], []).append(p)

    cutoffs = []
    for cutoff, role in CUTOFFS.items():
        cd = date.fromisoformat(cutoff)
        prev_m = add_months(cd, -1)
        active = [u for u in users if any(prev_m <= p["paid_at"].date() < cd and p["status"] == "success"
                                         for p in by_user_p.get(u["user_id"], []))]
        labels = [label(by_user_p[u["user_id"]], cd) for u in active]
        cutoffs.append({"cutoff_date": cutoff, "role": role, "active_users": len(active),
                        "churned": None if role == "scoring" else sum(labels)})

    control = []
    for u in cu:
        uid = u["user_id"]
        lab = label(by_user_p[uid], TEST_CUTOFF)
        if lab is None:
            control.append({"user_id": uid, "active": False})
            continue
        feats = reference_features(u, by_user_e.get(uid, []), by_user_p[uid], TEST_CUTOFF)
        control.append({"user_id": uid, "active": True, "churned": lab, **feats})

    manifest = {
        "dataset_version": VERSION,
        "schema_version": 1,
        "seed": SEED,
        "currency": "RUB",
        "timezone": "UTC",
        "period": {"start": str(DATA_START), "end": str(DATA_END - timedelta(days=1))},
        "tables": files,
        "cutoffs": cutoffs,
        "quality": {"metric": "roc_auc", "cutoff_date": str(TEST_CUTOFF), "threshold": ROC_AUC_THRESHOLD,
                    "call_budget": CALL_BUDGET},
        "control": {"cutoff_date": str(TEST_CUTOFF), "users": control},
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for name, f in files.items():
        print(f"{name}: {f['rows']} строк, sha256 {f['sha256'][:12]}…")
    for c in cutoffs:
        rate = f", ушли {c['churned']} ({c['churned'] / c['active_users']:.1%})" if c["churned"] is not None else ""
        print(f"срез {c['cutoff_date']} ({c['role']}): активных {c['active_users']}{rate}")


if __name__ == "__main__":
    main()
