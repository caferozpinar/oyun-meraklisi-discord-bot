"""python test_bot.py"""
import asyncio, os, tempfile
from datetime import datetime, timedelta
from pathlib import Path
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

# oyun adındaki sahte tarih okunmamalı, bozuk tarih hata vermemeli
for fake in ("01.01.2020, saat 10:00.", "01.01.2020, saat 10:00.\nKatılmak", "99.99.2020, saat 10:00.\nKatılmak"):
    assert bot.start_of(bot.announcement("@g", "@c", fake, t)) == t
assert bot.start_of("99.99.2020, saat 10:00.\nKatılmak için bas") is None
assert bot.start_of("Oyun kanalına hoş geldin!") is None


# token: önce ortam değişkeni, sonra dosya, ikisi de yoksa açık hata
with tempfile.TemporaryDirectory() as d:
    bot.HERE = Path(d)
    os.environ.pop("DISCORD_TOKEN", None)
    try:
        bot.read_token()
        raise AssertionError("token yokken hata vermedi")
    except SystemExit:
        pass
    (bot.HERE / "token.txt").write_text("dosya\n")
    assert bot.read_token() == "dosya"
    os.environ["DISCORD_TOKEN"] = "ortam"
    assert bot.read_token() == "ortam"


class Channel:
    def __init__(self, id, pins=(), history=()):
        self.id, self.name, self._pins, self._history = id, str(id), pins, history

    async def pins(self):
        for m in self._pins:
            yield m

    async def history(self, limit):
        for m in self._history:
            yield m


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

    # daha yeni sabitlenmiş duyuru panel sanılmamalı
    me = NS(id=1)
    panel = NS(id=10, author=me, components=[NS(children=[NS(custom_id="oyun:perm")])])
    notice = NS(id=20, author=me, components=[])
    b = NS(user=me, panels={})
    await bot.Bot.find_panel(b, NS(id=7, text_channels=[Channel(100, [panel]), Channel(200, [notice])]))
    assert b.panels == {7: 100}
    # sabitlenmemiş panel de bulunmalı
    b.panels = {}
    await bot.Bot.find_panel(b, NS(id=7, text_channels=[Channel(100, history=[notice, panel]), Channel(200)]))
    assert b.panels == {7: 100}

    assert bot.PanelView().is_persistent()
    for c in bot.bot.tree.get_commands():
        c.to_dict(bot.bot.tree)

asyncio.run(main())
print("tamam")
