"""Interval arithmetic for #43, using the canonical #37 calendar adapter.

No day/year expansion: annual recurrences are represented by first/last/count.
"""

import calendar as gregorian
from backend.runtime_v3.calendar import (
    current_time,
    profile_of,
    date_parts,
    ordinal,
    _dates,
)


def target_minute(state, amount, unit, *, calendar_weeks=False):
    if type(amount) is not int or not 1 <= amount <= 200:
        raise ValueError("Выбери интервал от 1 до 200 единиц.")
    now = state["meta"]["world_time"]
    if unit == "weeks":
        week = len(profile_of(state).get('weekday_names') or range(7)) if calendar_weeks else 7
        target = now + amount * week * 1440
    elif unit in ("months", "years"):
        today = current_time(state)["date"]
        if not today:
            raise ValueError("Для месяцев и лет нужна установленная дата календаря.")
        profile = profile_of(state)
        year, month, day = date_parts(today, profile)
        months = (
            len(profile["month_lengths"]) if profile.get("system") == "custom" else 12
        )
        index = (
            (year - 1) * months
            + month
            - 1
            + amount * (months if unit == "years" else 1)
        )
        y, m = divmod(index, months)
        y += 1
        m += 1
        length = (
            profile["month_lengths"][m - 1]
            if profile.get("system") == "custom"
            else gregorian.monthrange(y, m)[1]
        )
        destination = f"{y:04d}-{m:02d}-{min(day, length):02d}"
        target = now + (ordinal(destination, profile) - ordinal(today, profile)) * 1440
    else:
        raise ValueError("Неизвестная единица длительного перехода.")
    if target - now <= 10080:
        raise ValueError("До 7 суток используй обычный пропуск времени.")
    if current_time(state)["date"] and not current_time(state, target)["date"]:
        raise ValueError("Интервал выходит за диапазон календаря.")
    return target


def annual_occurrences(state, start, target, relevant_ids):
    """One row per configured date, including Gregorian Feb 29 without year loops."""
    profile = profile_of(state)
    first_date, last_date = (
        current_time(state, start)["date"],
        current_time(state, target)["date"],
    )
    if not first_date or not last_date:
        return []
    sy, sm, sd = date_parts(first_date, profile)
    ey, em, ed = date_parts(last_date, profile)
    anchor = ordinal(first_date, profile)

    def leap_count(y):
        return y // 4 - y // 100 + y // 400

    rows = []
    for rule in _dates(state, relevant_ids):
        month, day = rule["month"], rule["day"]
        lo = max(sy + int((month, day) <= (sm, sd)), rule.get("since_year", 1))
        hi = ey - int((month, day) > (em, ed))
        if lo > hi:
            continue
        leap = profile.get("system") != "custom" and (month, day) == (2, 29)
        if leap:
            count = leap_count(hi) - leap_count(lo - 1)
            if not count:
                continue
            # A Gregorian century can skip at most one four-year recurrence.
            lo += (-lo) % 4
            if not gregorian.isleap(lo):
                lo += 4
            hi -= hi % 4
            if not gregorian.isleap(hi):
                hi -= 4
        else:
            count = hi - lo + 1
        first = f"{lo:04d}-{month:02d}-{day:02d}"
        last = f"{hi:04d}-{month:02d}-{day:02d}"
        rows.append(
            dict(
                rule,
                first_date=first,
                last_date=last,
                count=count,
                minute=start + (ordinal(first, profile) - anchor) * 1440,
            )
        )
    return sorted(rows, key=lambda r: (r["minute"], r["id"]))


def chapter_timeline(state, start, end):
    """Bounded display samples and calendar-aligned major divisions for the ruler."""
    profile = profile_of(state)
    first, last = current_time(state, start), current_time(state, end)
    custom = profile.get('system') == 'custom'
    months = len(profile['month_lengths']) if custom else 12
    names = profile.get('month_names') or ([str(i+1) for i in range(months)] if custom else
        'января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split())
    span = end - start
    week = len(profile.get('weekday_names') or range(7))
    anchored = first['date'] and last['date']
    month_span = 0
    if anchored:
        year, month, day = date_parts(first['date'], profile)
        ey, em, _ = date_parts(last['date'], profile)
        month_span = (ey - year) * months + em - month
    samples = []
    steps = max(1, min(160, span // 1440))
    for index in range(steps + 1):
        minute = start + span * index // steps
        clock = current_time(state, minute)
        days = clock['day'] - first['day']
        label = f"День {clock['day']}"
        elapsed = f'{days} дн.'
        if anchored:
            y, m, d = date_parts(clock['date'], profile)
            label = f'{d} {names[m-1]} {y}'
            # A clamped target (Jan 31 → Feb 28) completes the requested month.
            length = profile['month_lengths'][m-1] if custom else gregorian.monthrange(y, m)[1]
            whole = (y-year)*months + m-month - int(d < min(day, length))
            if whole > 0 and month_span >= 2:
                years, rest = divmod(whole, months)
                elapsed = ' '.join(filter(None, (f'{years} г.' if years else '', f'{rest} мес.' if rest else '')))
        samples.append(dict(label=label, elapsed=elapsed))
    ticks = []
    if anchored and month_span >= 4:
        # Aim for 4–12 labelled divisions; a century uses decades.
        if month_span >= 3 * months:
            stride = months * next(n for n in (1, 2, 5, 10, 25, 50, 100, month_span)
                                   if n * months >= month_span / 12)
        else:
            stride = next(n for n in (1, 2, 3, 6, months) if n >= month_span / 12)
        origin = ordinal(first['date'], profile)
        start_index = year*months + month - 1
        for offset in range(-5, month_span // stride + 7):
            y, m0 = divmod((start_index // stride + offset)*stride, months)
            if not 1 <= y <= 9999:
                continue
            delta = ordinal(f'{y:04d}-{m0+1:02d}-01', profile) - origin
            label = str(y) if stride >= months else f'{m0+1:02d} · {y}'
            ticks.append(dict(at=delta*1440/span, label=label))
    else:
        days = max(1, last['day'] - first['day'])
        stride = max(1, round(days / (8*week))) * week if days >= week*2 else max(1, days//5)
        for offset in range(-5, days//stride+7):
            clock = current_time(state, start + offset*stride*1440)
            label = f"День {clock['day']}"
            if clock['date']:
                _, m, d = date_parts(clock['date'], profile)
                label = f'{d} {names[m-1]}'
            ticks.append(dict(at=offset*stride*1440/max(1,span), label=label))
    return dict(samples=samples, ticks=ticks, days=last['day']-first['day'])
