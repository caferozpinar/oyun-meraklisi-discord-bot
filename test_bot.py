"""python test_bot.py"""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import bot

t = bot.parse_time("12.12.2026", " 21:00")
assert (t.hour, t.day, t.utcoffset()) == (21, 12, timedelta(hours=3))
for bad in [("2026-12-12", "21:00"), ("31.02.2026", "21:00"), ("12.12.2026", "25:00"), ("12.12.2026", "9 pm")]:
    try:
        bot.parse_time(*bad)
    except ValueError:
        continue
    raise AssertionError(bad)

# oyun adındaki sahte tarih kanmamalı
assert bot.start_of(bot.announcement("@g", "@c", "x: 01.01.2020, saat 10:00.", t)) == t
assert bot.start_of("Oyun kanalına hoş geldin!") is None


async def outcome(starts, reactions, author=1):
    """tend() bu mesaja ne yaptı?"""
    m = NS(author=NS(id=author), content=bot.announcement("@g", "@c", "Goose", starts), reactions=reactions,
           delete=AsyncMock(), add_reaction=AsyncMock(), remove_reaction=AsyncMock())
    await bot.Bot.tend(NS(user=NS(id=1)), m)
    return [n for n in ("delete", "add_reaction", "remove_reaction") if getattr(m, n).called]


async def main():
    now = datetime.now(bot.TZ)
    past, future = now - timedelta(hours=1), now + timedelta(hours=1)
    r = lambda count, me: [NS(emoji=bot.JOIN, count=count, me=me)]
    assert await outcome(past, r(1, True)) == ["delete"]
    assert await outcome(past, [], author=2) == []           # başkasının mesajına dokunma
    assert await outcome(future, r(1, True)) == []           # henüz katılan yok
    assert await outcome(future, r(2, True)) == ["remove_reaction"]
    assert await outcome(future, r(2, False)) == []
    assert await outcome(future, []) == ["add_reaction"]     # herkes vazgeçti
    assert bot.PanelView().is_persistent()
    for c in bot.bot.tree.get_commands():
        c.to_dict(bot.bot.tree)

asyncio.run(main())
print("tamam")
