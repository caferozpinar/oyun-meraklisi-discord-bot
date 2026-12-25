"""python test_bot.py"""
import asyncio, os, tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord

import bot
from db import ALL_FIELDS, FIELDS, TZ, Store, resolve_start

NOW = datetime(2026, 12, 25, 16, 0, tzinfo=TZ).timestamp()
A, B = 1, 2  # sunucular


def fails(*args):
    try:
        resolve_start(*args, NOW)
    except ValueError as e:
        return str(e)
    raise AssertionError(args)


def test_start():
    at = lambda *a: datetime.fromtimestamp(resolve_start(*a, NOW), TZ).strftime("%d.%m %H:%M")
    assert resolve_start(None, None, NOW) == NOW
    assert at(None, "21:00") == "25.12 21:00" and at("28.12.2026", " 21:00 ") == "28.12 21:00"
    assert at("24.01.2027", "16:00") == "24.01 16:00"  # tam 30 gün
    assert "saati de" in fails("28.12.2026", None)
    assert "geçmiş" in fails(None, "15:59") and "geçmiş" in fails("24.12.2026", "21:00")
    assert "30 gün" in fails("24.01.2027", "16:01")
    for bad in [("31.02.2027", "21:00"), ("28.12.2026", "25:00"), ("2026-12-28", "21:00"), (None, "9 pm")]:
        assert "hatalı" in fails(*bad)


def test_store():
    s = Store(":memory:")
    new = lambda guild, owner, quota=None, starts=NOW + 100: s.create(guild, owner, "Goose", quota, starts, 9, NOW)
    g = new(A, 5, quota=2)
    assert s.count(g) == 1  # oluşturan otomatik katılır
    # son boş yer yalnızca bir kişiye
    assert [s.join(g, u, NOW) for u in (5, 6, 7)] == ["already", "ok", "full"] and s.count(g) == 2
    assert s.leave(g, 7) == "absent"
    # iki açık oyun sınırı; oluşturan ayrılsa da sayılır, iptal hakkı sürer, öteki sunucu etkilenmez
    assert new(A, 5) and new(A, 5) is None and new(B, 5)
    assert s.leave(g, 5) == "ok" and new(A, 5) is None and g in [x["id"] for x in s.owned(A, 5)]
    assert s.join(g, 7, NOW) == "ok"
    s.set_message(g, 50)
    assert s.by_message(A, 50)["id"] == g and s.by_message(B, 50) is None
    # son kişi ayrılınca kapanır, kimse katılamaz, sınır boşalır
    assert [s.leave(g, 6), s.leave(g, 7)] == ["ok", "empty"]
    assert s.join(g, 8, NOW) == "closed" and s.by_message(A, 50) is None and new(A, 5)
    assert [x["id"] for x in s.announced()] == [g]
    s.delete(g)
    assert s.join(g, 8, NOW) == "closed" and s._one("SELECT COUNT(*) FROM participants WHERE game_id = ?", g)[0] == 0
    # yarım kalan kayıtlar
    s = Store(":memory:")
    a, b = s.create(A, 1, "a", None, NOW + 100, 9, NOW), s.create(A, 1, "b", None, NOW, 9, NOW)
    s.set_message(a, 1)
    s.set_message(b, 2)
    s.create(B, 1, "yarım", None, NOW, 9, NOW)
    assert [x["id"] for x in s.announced()] == [a, b]
    s.delete_unsent()
    assert s.open_games(B) == [] and len(s.open_games(A)) == 2
    # ayarlar sunucuya özel, panel kimliği ayar değişince korunur
    s.save_settings(A, dict.fromkeys(FIELDS, 1))
    s.set_panel(A, 77)
    s.save_settings(A, dict.fromkeys(FIELDS, 2))
    assert s.settings(A)["panel_message_id"] == 77 and s.settings(A)["role_id"] == 2 and s.settings(B) is None


def test_persistence_and_token():
    with tempfile.TemporaryDirectory() as d:
        s = Store(Path(d) / "x.db")
        s.set_message(s.create(A, 1, "a", 3, NOW, 9, NOW), 4)
        s.db.close()
        assert Store(Path(d) / "x.db").by_message(A, 4)["quota"] == 3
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
        del os.environ["DISCORD_TOKEN"]


def http_error(kind, status):
    return kind(NS(status=status, reason=""), "hata")


def fake_role(id, position, perms=0):
    guild = MagicMock(id=A)
    return discord.Role(guild=guild, state=None, data={"id": id, "name": f"r{id}", "position": position, "permissions": str(perms)})


async def test_messages():
    b = bot.make_bot(":memory:")
    s, msg = b.store, NS(edit=AsyncMock(), delete=AsyncMock())
    b.message = lambda game: msg
    b.get_guild = lambda id: NS(unavailable=False, get_channel=lambda id: None)
    b.sync_rooms, b.next_access_check = AsyncMock(return_value=True), NOW * 2
    g = s.create(A, 5, "Goose", 5, NOW - 1, 9, NOW - 10)
    s.set_message(g, 50)
    s.join(g, 6, NOW)
    bot.time = NS(time=lambda: NOW)
    # başlangıç: düzenleme olmazsa tekrar denenir, olunca bir kez işaretlenir
    msg.edit.side_effect = http_error(discord.HTTPException, 500)
    await b.tick()
    assert not s.game(g)["started"]
    msg.edit.side_effect = None
    await b.tick()
    fields = {f.name: f.value for f in msg.edit.call_args.kwargs["embed"].fields}
    assert s.game(g)["started"] and fields["Durum"] == "Devam ediyor" and fields["Katılımcı"] == "2/5"
    # silme olmazsa kayıt kalır ve kimse katılamaz, sonraki turda tamamlanır
    msg.delete.side_effect = http_error(discord.Forbidden, 403)
    assert await b.leave(g, 5) == "ok" and await b.leave(g, 6) == "empty"
    assert s.game(g)["closing"] and s.join(g, 7, NOW) == "closed"
    msg.delete.side_effect = None
    await b.tick()
    assert s.game(g) is None
    # süresi dolan oyun, duyurusu elle silinmişse de kapanır
    g = s.create(A, 5, "Goose", None, NOW - bot.LIFETIME, 9, NOW)
    s.set_message(g, 51)
    msg.delete.side_effect = http_error(discord.NotFound, 404)
    await b.tick()
    assert s.game(g) is None


async def test_views():
    assert bot.PanelView().is_persistent() and bot.GameView().is_persistent()
    b = bot.make_bot(":memory:")
    commands = {c.name: c.to_dict(b.tree) for c in b.tree.get_commands()}
    assert set(commands) == {"setup", "oyun", "oyunlar", "iptal"}
    assert int(commands["setup"]["default_member_permissions"]) == discord.Permissions(manage_guild=True).value
    assert [o["name"] for o in commands["oyun"]["options"] if o.get("required")] == ["oyun"]

    # rol güvenliği
    top, mod = fake_role(90, 9), fake_role(80, 5)
    guild = MagicMock(id=A, owner_id=1)
    guild.me.top_role = top
    ok, admin = fake_role(10, 2), fake_role(11, 2, discord.Permissions(administrator=True).value)
    for r in (top, mod, ok, admin):
        r.guild = guild
    chooser = NS(id=2, top_role=mod)
    assert bot.role_problem(guild, ok, chooser) is None
    assert "ayrıcalıksız" in bot.role_problem(guild, admin) and "bulunamadı" in bot.role_problem(guild, None)
    high = fake_role(12, 7)
    high.guild = guild
    assert "seçemezsin" in bot.role_problem(guild, high, chooser) and bot.role_problem(guild, high, NS(id=1, top_role=mod)) is None

    # ayar ekranı
    text = {i: MagicMock(spec=discord.TextChannel, id=i) for i in (20, 21, 22)}
    channels = {**text, 30: MagicMock(spec=discord.CategoryChannel, id=30)}
    guild.get_channel, guild.get_role = channels.get, {10: ok}.get
    empty = bot.SetupView(guild, 2, dict.fromkeys(ALL_FIELDS, 0))
    assert "Eksik" in empty.problem(chooser, empty.values) and len(empty.to_components()) == 15
    view = bot.SetupView(guild, 2, dict.fromkeys(ALL_FIELDS, 0))
    view.values = dict(zip(ALL_FIELDS, (10, 20, 21, 22, 30, 0)))
    assert view.problem(chooser, view.values) is None
    # rolden aşağıdaki moderatör: kayıtlı rolle kaydedebilir, yeni rol olarak seçemez
    low = NS(id=2, top_role=ok)
    assert "seçemezsin" in view.problem(low, view.values)
    view.saved_role_id = 10
    assert view.problem(low, view.values) is None
    view.values["chat_channel_id"] = 20
    assert "farklı" in view.problem(chooser, view.values)
    assert not await view.interaction_check(NS(user=NS(id=3), guild_id=A))
    # kaydedilmiş seçimler ekrana gerçek Discord nesneleriyle geri gelir
    real = discord.TextChannel(state=MagicMock(), guild=guild, data={"id": 20, "name": "x", "type": 0, "position": 0})
    guild.get_channel = {20: real}.get
    shown = bot.SetupView(guild, 2, dict(zip(ALL_FIELDS, (10, 20, 999, 0, 0, 0))))
    selects = [r["components"][0] for r in shown.to_components() if r["type"] == 1]
    assert [len(c.get("default_values", [])) for c in selects[:3]] == [1, 1, 0] and shown.values["announce_channel_id"] == 0

    assert "oyun daha" in bot.short_list(["x" * 100] * 50) and len(bot.short_list(["x" * 100] * 50)) < 2000


async def test_panel():
    b = bot.make_bot(":memory:")
    old = NS(edit=AsyncMock(), delete=AsyncMock())
    b.get_partial_messageable = lambda *a, **k: NS(get_partial_message=lambda id: old)
    chans = {i: NS(id=i, send=AsyncMock(return_value=NS(id=i * 10))) for i in (20, 25)}
    guild = NS(id=A, get_channel=chans.get)
    values = dict(zip(FIELDS, (10, 20, 21, 22, 30)))
    assert await b.apply_settings(guild, values) and b.store.settings(A)["panel_message_id"] == 200
    assert await b.apply_settings(guild, values) and old.edit.called and chans[20].send.call_count == 1  # aynı mesaj güncellenir
    old.edit.side_effect = http_error(discord.NotFound, 404)
    assert await b.apply_settings(guild, values) and chans[20].send.call_count == 2 and not old.delete.called
    assert await b.apply_settings(guild, {**values, "panel_channel_id": 25})
    assert old.delete.called and b.store.settings(A)["panel_message_id"] == 250


async def test_flow():
    """/oyun -> Katıl -> rolü bırak -> /iptal, sahte Discord ile."""
    b = bot.make_bot(":memory:")
    b.store.save_settings(A, dict(zip(FIELDS, (10, 20, 21, 22, 30))))
    msg = NS(edit=AsyncMock(), delete=AsyncMock())
    b.message = lambda game: msg
    b.sync_rooms, b.delete_rooms = AsyncMock(return_value=False), AsyncMock(return_value=True)
    bot.time = NS(time=lambda: NOW)
    role = fake_role(10, 2)
    top = fake_role(90, 9)
    top.guild, role.guild.me.top_role = role.guild, top
    role.guild.get_role = {10: role}.get

    announce = NS(id=21, send=AsyncMock(return_value=NS(id=500)))
    role.guild.get_channel = {21: announce}.get

    def press(user, channel=22, roles=(role,), message=500):
        i = MagicMock(client=b, guild=role.guild, guild_id=A, channel_id=channel, message=NS(id=message))
        i.user = NS(id=user, roles=list(roles), remove_roles=AsyncMock(), add_roles=AsyncMock())
        i.response = NS(is_done=lambda: False, send_message=AsyncMock(), defer=AsyncMock(), edit_message=AsyncMock())
        i.followup.send, i.edit_original_response = AsyncMock(), AsyncMock()
        return i

    said = lambda i: i.response.send_message.call_args.args[0]
    for i, expected in ((press(5, channel=20), "yalnızca"), (press(5, roles=()), "rolü almalısın")):
        await bot.oyun.callback(i, "Goose")
        assert expected in said(i) and not b.store.open_games(A)
    for error in (http_error(discord.Forbidden, 403), OSError("ağ")):
        i = press(5)
        announce.send.side_effect = error
        await bot.oyun.callback(i, "Goose")
        assert not b.store.open_games(A)  # gönderilemeyen duyurunun kaydı kalmaz
    announce.send.side_effect = None
    i = press(5)
    await bot.oyun.callback(i, " Goose\n Goose ", "21:00", None, 3)
    game = b.store.open_games(A)[0]
    assert game["name"] == "Goose Goose" and game["message_id"] == 500 and game["channel_id"] == 21 and b.store.count(game["id"]) == 1
    assert [r.id for r in announce.send.call_args.kwargs["allowed_mentions"].roles] == [10]

    view = bot.GameView()
    i = press(6, roles=())
    await view.join.callback(i)
    assert "rolü almalısın" in said(i)
    i = press(6)
    await view.join.callback(i)
    assert "katıldın" in said(i) and "hazır değil" in said(i) and "<#" not in said(i)  # oda yokken geçersiz bağlantı verilmez
    assert b.store.count(game["id"]) == 2
    i = press(7)
    await bot.oyunlar.callback(i)
    assert "Goose Goose" in said(i) and "2/3" in said(i)

    # rolü bırakmak onaydan sonra oyundan da çıkarır
    i = press(6, channel=20)
    await bot.PanelView().drop.callback(i)
    assert "Goose Goose" in said(i) and b.store.count(game["id"]) == 2
    confirm = i.response.send_message.call_args.kwargs["view"]
    i = press(6, channel=20)
    await confirm.yes.callback(i)
    assert i.user.remove_roles.called and b.store.count(game["id"]) == 1

    # başkası iptal edemez, oluşturan onaylayınca kapanır
    i = press(6)
    await bot.iptal.callback(i)
    assert said(i) == "Açık oyunun yok."
    cancel = bot.CancelView(b.store.owned(A, 5))
    i = press(5)
    cancel.pick._values = [str(game["id"])]
    await cancel.pick.callback(i)
    assert b.store.game(game["id"])
    await i.response.edit_message.call_args.kwargs["view"].yes.callback(press(5))
    assert b.store.game(game["id"]) is None and msg.delete.called


class FakeChannel:
    """İzinleri gerçekten tutan kanal."""

    def __init__(self, id, name, category=None, overwrites=None):
        self.id, self.name, self.category, self.mention = id, name, category, f"<#{id}>"
        self.ow = dict(overwrites or {})
        self.set_permissions = AsyncMock(side_effect=lambda t, overwrite: self.ow.__setitem__(t, overwrite))

    def overwrites_for(self, target):
        return discord.PermissionOverwrite.from_pair(*self.ow[target].pair()) if target in self.ow else discord.PermissionOverwrite()


class Target(NS):
    __hash__ = object.__hash__


async def test_auto_setup():
    perms = discord.Permissions(manage_roles=True, manage_channels=True, view_channel=True, send_messages=True, embed_links=True,
                                read_message_history=True, use_application_commands=True, create_public_threads=True,
                                create_private_threads=True, send_messages_in_threads=True, connect=True, speak=True)  # Mesajları Yönet yok
    everyone, me, mod, other = (Target(id=i, name=n) for i, n in ((1, "@everyone"), (90, "bot"), (80, "mod"), (70, "başka")))
    roles, channels, ids = {80: mod}, {}, iter(range(100, 200))

    async def create_role(name, mentionable):
        r = Target(id=next(ids), name=name, mentionable=mentionable)
        roles[r.id] = r
        return r

    async def create(name, category=None, overwrites=None):
        c = FakeChannel(next(ids), name, category, overwrites)
        channels[c.id] = c
        return c
    guild = NS(id=A, me=NS(guild_permissions=perms), self_role=me, default_role=everyone, get_role=roles.get, get_channel=channels.get,
               create_role=create_role, create_text_channel=create, create_category=create)
    view = bot.SetupView.__new__(bot.SetupView)
    view.rev, view.guild, view.values = 0, guild, {**dict.fromkeys(ALL_FIELDS, 0), "mod_role_id": 80}
    await view.create_missing(view.values)
    v = view.values
    assert all(v[f] for f in FIELDS) and sorted(c.name for c in channels.values()) == sorted(["oyun-perm", "oyun-duyuru", "oyun-sohbet", "Oyun Masası"])
    assert all(channels[v[f]].category is channels[v["category_id"]] for f in list(bot.LAYOUT)[:3])
    assert roles[v["role_id"]].mentionable  # botta Herkesten Bahset yok
    gamers = roles[v["role_id"]]
    see = lambda f, who: (channels[v[f]].ow[who].view_channel, channels[v[f]].ow[who].send_messages)
    assert see("panel_channel_id", everyone) == (True, False) and see("announce_channel_id", everyone)[0] is False
    assert see("announce_channel_id", gamers) == (True, False) and see("chat_channel_id", gamers) == (True, True)
    assert all(see(f, me) == (True, True) and see(f, mod) == (True, True) for f in bot.LAYOUT)
    assert channels[v["chat_channel_id"]].ow[mod].manage_messages is None and bot.cannot_give(guild) == ["Mesajları Yönet"]
    # kurulan izinler zaten doğru; ikinci çalıştırma bir şey oluşturmaz
    assert bot.overwrite_changes(guild, v) == []
    before = len(channels)
    await view.create_missing(view.values)
    assert len(channels) == before
    # bozulan izin düzelir, başka rolün ve aynı hedefin öteki ayarları kalır, bot @everyone'dan önce işlenir
    ann = channels[v["announce_channel_id"]]
    ann.ow = {other: discord.PermissionOverwrite(view_channel=True), gamers: discord.PermissionOverwrite(send_messages=True, add_reactions=False)}
    changes = bot.overwrite_changes(guild, v)
    assert [c[1] for c in changes] == [me, mod, gamers, everyone]
    for channel, target, overwrite, _ in changes:
        await channel.set_permissions(target, overwrite=overwrite)
    assert ann.ow[gamers].send_messages is False and ann.ow[gamers].add_reactions is False and ann.ow[other].view_channel
    assert bot.overwrite_changes(guild, v) == []

    # açık oyun varken rol değişmez, oyun yokken değişir
    b = bot.make_bot(":memory:")
    b.apply_settings, bot_missing = AsyncMock(return_value=True), bot.missing_permissions
    bot.missing_permissions, view.problem, view.build = lambda *a: [], lambda user, values, **k: None, lambda status: None
    b.store.save_settings(A, {**v, "role_id": 80})
    game = b.store.create(A, 5, "Goose", None, NOW, 21, NOW)
    i = MagicMock(client=b, edit_original_response=AsyncMock())
    assert "rolü değiştirilemez" in (await view.finish(i, None, dict(v)))[1] and not b.apply_settings.called
    b.store.delete(game)
    assert "kaydedildi" in (await view.finish(i, None, dict(v)))[1] and b.apply_settings.called
    bot.missing_permissions = bot_missing

    # P1-01: eski rol silinmişken de açık oyun varsa kilitli; ikinci sunucu etkilenmez, aynı rolle kayıt serbest
    b.apply_settings.reset_mock()
    game = b.store.create(A, 5, "Goose", None, NOW, 21, NOW)
    b.store.save_settings(A, {**v, "role_id": 12345})  # sunucuda artık olmayan rol
    assert "rolü değiştirilemez" in (await view.finish(i, None, dict(v)))[1] and not b.apply_settings.called
    assert b.store.settings(A)["role_id"] == 12345 and b.store.count(game) == 1
    bot.missing_permissions = lambda *a: []
    b.store.save_settings(A, v)
    assert "kaydedildi" in (await view.finish(i, None, dict(v)))[1]
    guild.id = B
    b.store.save_settings(B, {**v, "role_id": 12345})
    assert "kaydedildi" in (await view.finish(i, None, dict(v)))[1]
    guild.id = A
    b.store.delete(game)

    view.rev = b.setup_revs[A]

    # P1-02: onay yalnızca önizlemede gösterileni uygular
    bot.asyncio = NS(sleep=AsyncMock(), Lock=asyncio.Lock)
    real_finish, view.user_id, view.finish = view.finish, 2, AsyncMock(return_value=(True, ""))
    yes = discord.Permissions(manage_channels=True, view_channel=True)
    for c in channels.values():
        c.permissions_for = lambda who: yes
    said = []

    def click(user=2):
        i = MagicMock(client=b, user=NS(id=user))
        i.response.defer, i.response.is_done, i.edit_original_response = AsyncMock(), lambda: True, AsyncMock()
        i.followup.send = AsyncMock(side_effect=lambda text, **k: said.append(text))
        return i

    async def preview(button):
        i = click()
        await button(i)
        return i.followup.send.call_args.kwargs["view"].action

    all_channels = list(channels.values())

    def writes():
        return sum(c.set_permissions.call_count for c in all_channels)
    broken = {gamers: discord.PermissionOverwrite(send_messages=True)}
    ann.ow = dict(broken)
    start, good = writes(), dict(v)
    view.problem = lambda user, values, **k: None if ann.id in channels else "yok"
    for spoil in (lambda: view.values.update(announce_channel_id=v["chat_channel_id"]),  # başka kanal seçildi
                  lambda: view.values.update(mod_role_id=0),                              # yönetim rolü değişti
                  lambda: ann.ow.update({gamers: discord.PermissionOverwrite(send_messages=False)}),  # izinler arada değişti
                  lambda: setattr(ann, "permissions_for", lambda who: discord.Permissions.none()),  # yetki gitti
                  lambda: channels.pop(ann.id)):                                          # kanal silindi
        view.values, ann.ow = dict(good), dict(broken)
        ann.permissions_for = lambda who: yes
        channels[ann.id] = ann
        action = await preview(view.fix)
        spoil()
        assert await action(click()) == bot.CHANGED and writes() == start and not view.finish.called
    view.values, ann.ow, channels[ann.id] = dict(good), dict(broken), ann
    action, second = await preview(view.fix), await preview(view.fix)
    assert await action(click(user=3)) == bot.CHANGED  # başkası onaylayamaz
    assert "Bitti" in await action(click()) and writes() == start + 4 and view.finish.call_args.args[2] == good
    assert await second(click()) == bot.CHANGED and writes() == start + 4  # aynı önizleme ikinci kez uygulanmaz
    # otomatik kurulum
    view.finish.reset_mock()
    view.values = {**good, "chat_channel_id": 0}
    before, action = len(channels), await preview(view.auto)
    view.values["mod_role_id"] = 0
    assert await action(click()) == bot.CHANGED and len(channels) == before and not view.finish.called
    view.values = {**good, "chat_channel_id": 0}
    action, second = await preview(view.auto), await preview(view.auto)
    assert "Kurulum bitti" in await action(click()) and len(channels) == before + 1
    saved = view.finish.call_args.args[2]
    assert saved["chat_channel_id"] and {**saved, "chat_channel_id": 0} == view.values
    view.values = saved
    assert await second(click()) == bot.CHANGED and len(channels) == before + 1
    # kayıt reddedilirse başarılı denmez
    view.finish.return_value, view.values = (False, "red"), {**good, "chat_channel_id": 0}
    assert "kaydedilemedi" in await (await preview(view.auto))(click())
    view.finish.return_value = (True, "")

    # BUG-05: geçersiz seçimle hiçbir şey oluşturulmaz (önizlemede ve onay sırasında)
    del view.problem
    guild.create_role = AsyncMock(side_effect=create_role)
    guild.create_text_channel, guild.create_category = AsyncMock(side_effect=create), AsyncMock(side_effect=create)
    made = lambda: guild.create_role.call_count + guild.create_text_channel.call_count + guild.create_category.call_count
    guild.me.top_role, guild.owner_id = fake_role(90, 9), 2
    top = guild.me.top_role
    ok_role, mod_role = fake_role(good["role_id"], 1), fake_role(80, 3)
    for role in (ok_role, mod_role):
        role.guild = top.guild
        roles[role.id] = role
    kinds = {f: channels[good[f]] for f in bot.LAYOUT}
    for f, c in kinds.items():
        channels[good[f]] = MagicMock(spec=discord.CategoryChannel if f == "category_id" else discord.TextChannel, id=good[f])
    view.saved_role_id = good["role_id"]
    bad = ({"chat_channel_id": 0, "mod_role_id": good["role_id"]},                       # oyun rolü = yönetim rolü
           {"chat_channel_id": 0, "announce_channel_id": good["panel_channel_id"]},       # aynı kanal iki kez
           {"chat_channel_id": 0, "category_id": good["panel_channel_id"]})               # yanlış tür
    before, saved_before = made(), dict(b.store.settings(A))
    for change in bad:
        view.values = {**good, **change}
        i = click()
        await view.auto(i)
        assert "view" not in i.followup.send.call_args.kwargs and made() == before
    view.values = {**good, "chat_channel_id": 0}
    action = await preview(view.auto)
    channels[good["panel_channel_id"]] = MagicMock(spec=discord.VoiceChannel, id=good["panel_channel_id"])
    assert await action(click()) == bot.CHANGED and made() == before and dict(b.store.settings(A)) == saved_before
    channels[good["panel_channel_id"]] = MagicMock(spec=discord.TextChannel, id=good["panel_channel_id"])
    assert "Kurulum bitti" in await (await preview(view.auto))(click()) and made() == before + 1

    # BUG-04: iki ayrı ekrandan aynı anda onay: kanal bir kez oluşturulur, öteki sunucu beklemez
    def screen(where):
        other = bot.SetupView.__new__(bot.SetupView)
        other.guild, other.values, other.saved_role_id, other.user_id = where, {**good, "chat_channel_id": 0}, good["role_id"], 2
        other.rev = b.setup_revs[where.id]
        other.build, other.finish = lambda status: None, AsyncMock(return_value=(True, ""))
        return other
    gate, entered = asyncio.Event(), asyncio.Event()

    async def slow(name, category=None, overwrites=None):
        entered.set()
        await gate.wait()
        return await create(name, category, overwrites)
    guild.create_text_channel = AsyncMock(side_effect=slow)
    one, two = screen(guild), screen(guild)
    first, second = await preview(one.auto), await preview(two.auto)
    jobs = [asyncio.create_task(first(click())), asyncio.create_task(second(click()))]
    await entered.wait()
    b_guild = NS(**{**vars(guild), "id": B, "create_text_channel": AsyncMock(side_effect=create)})
    assert "Kurulum bitti" in await (await preview(screen(b_guild).auto))(click())  # A beklerken B tamamlanır
    gate.set()
    assert ["Kurulum bitti" in x for x in await asyncio.gather(*jobs)] == [True, False]
    assert guild.create_text_channel.call_count == 1 and one.finish.call_args.args[2]["chat_channel_id"] in channels
    # hata kilidi tutmaz, yeniden denemede tamamlanır
    guild.create_text_channel = AsyncMock(side_effect=http_error(discord.Forbidden, 403))
    again = screen(guild)
    assert "yarım kaldı" in await (await preview(again.auto))(click())
    guild.create_text_channel = AsyncMock(side_effect=create)
    assert "Kurulum bitti" in await (await preview(again.auto))(click())

    # BUG-07: başka ekran kaydettikten sonra eski ekran yeni önizleme alsa da yazamaz
    b.store.save_settings(A, {**good, "chat_channel_id": 999})

    async def saves(guild_, values):
        b.store.save_settings(guild_.id, values)
        return True

    class Screen(bot.SetupView):
        def build(self, status):  # çizim sahte kanal kabul etmez; ayrıca test_views'da sınanıyor
            pass

    def real_screen(where):
        shown = Screen(where, 2, {**good, "chat_channel_id": 0}, rev=b.setup_revs[where.id])
        shown.saved_role_id = good["role_id"]
        return shown
    plain_apply, b.apply_settings, bot.missing_permissions = b.apply_settings, AsyncMock(side_effect=saves), lambda *a: []

    async def create_real(name, category=None, overwrites=None):
        c = MagicMock(spec=discord.TextChannel, id=next(ids))
        channels[c.id] = c
        return c
    guild.create_text_channel = b_guild.create_text_channel = AsyncMock(side_effect=create_real)
    one, old, b_screen = real_screen(guild), real_screen(guild), real_screen(b_guild)
    assert "Kurulum bitti" in await (await preview(one.auto))(click())
    first_id, count = b.store.settings(A)["chat_channel_id"], guild.create_text_channel.call_count
    assert count == 1 and first_id in channels
    for choice in ({}, {"chat_channel_id": good["announce_channel_id"]}):  # seçim değiştirmek ekranı güncel yapmaz
        old.values = {**old.values, **choice}
        for button in (old.auto, old.fix, old.save):
            i = click()
            await button(i)
            assert "view" not in i.followup.send.call_args.kwargs and said[-1] == bot.STALE
    assert guild.create_text_channel.call_count == count and b.store.settings(A)["chat_channel_id"] == first_id
    # işlemi yapan ekran ve öteki sunucunun ekranı kullanılabilir
    await one.save(click())
    assert b.apply_settings.call_count == 2 and b.store.settings(A)["chat_channel_id"] == first_id
    assert "Kurulum bitti" in await (await preview(b_screen.auto))(click())
    # yarım kalan kurulumda yeniden deneme, oluşanı çoğaltmaz (BUG-09: ağ hatasında da)
    for error in (http_error(discord.Forbidden, 403), OSError("connection lost"), asyncio.TimeoutError()):
        retry, calls = real_screen(guild), []
        retry.values["announce_channel_id"] = 0

        async def second_fails(name, category=None, overwrites=None):
            calls.append(name)
            if len(calls) == 2:
                raise error
            return await create_real(name)
        guild.create_text_channel = AsyncMock(side_effect=second_fails)
        answer = await (await preview(retry.auto))(click())
        assert "yarım kaldı" in answer and "Sohbet kanalı" in answer and not b.setup_locks[A].locked()
        kept = retry.values["announce_channel_id"]
        assert kept in channels and "Kurulum bitti" in await (await preview(retry.auto))(click())
        assert calls == ["oyun-duyuru", "oyun-sohbet", "oyun-sohbet"] and b.store.settings(A)["announce_channel_id"] == kept
    b.apply_settings, view.rev = plain_apply, b.setup_revs[A]

    # BUG-01: kayıt sırasını beklerken açılan oyun rol değişimini durdurur
    view.finish, view.problem = real_finish, lambda user, values, **k: None
    b.store.save_settings(A, good)
    b.apply_settings.reset_mock()
    view.values = {**good, "role_id": 80}
    async with b.setup_locks[A]:
        job = asyncio.create_task(view.save(click()))
        for _ in range(5):
            await asyncio.sleep(0)
        assert not job.done()
        game = b.store.create(A, 5, "Goose", None, NOW, 21, NOW)
    await job
    assert not b.apply_settings.called and b.store.settings(A)["role_id"] == good["role_id"] and b.store.count(game) == 1
    b.store.delete(game)
    await view.save(click())
    assert b.apply_settings.called
    view.finish = AsyncMock(return_value=(True, ""))
    for f, c in kinds.items():
        channels[good[f]] = c

    # açık oyun varken silinmiş rolün yerine yenisi kurulmaz
    b.store.create(A, 5, "Goose", None, NOW, 21, NOW)
    roles_before, view.values = len(roles), {**good, "role_id": 0}
    await view.auto(click())
    assert "rolü değiştirilemez" in said[-1] and len(roles) == roles_before
    bot.asyncio, bot.missing_permissions = asyncio, bot_missing
    view.values = dict(good)

    # başkasının yönetemediği kanalı düzeltmesine izin yok
    said = []
    for c in channels.values():
        c.permissions_for = lambda who: discord.Permissions.none()
    await view.fix(click())
    assert "iznin yok" in said[0]


class FakeUser(NS):
    __hash__ = object.__hash__


async def test_rooms():
    b = bot.make_bot(":memory:")
    s, sent = b.store, []
    s.save_settings(A, dict(zip(ALL_FIELDS, (10, 20, 21, 22, 30, 80))))
    b._connection.user = NS(id=99)
    b.message = lambda game: NS(edit=AsyncMock(), delete=AsyncMock())
    perms = discord.Permissions.all_channel()
    everyone, mine, mod, gamers = fake_role(A, 0), fake_role(90, 9), fake_role(80, 5), fake_role(10, 1)
    category = MagicMock(spec=discord.CategoryChannel, id=30)
    channels, ids, clock = {30: category}, iter(range(1000, 2000)), [NOW]
    bot.time = NS(time=lambda: clock[0])

    def maker(kind):
        async def make(name, category, overwrites):
            c = MagicMock(spec=kind, id=next(ids), category_id=category.id, overwrites=dict(overwrites))
            c.name, c.guild = name, guild

            async def set_permissions(user, overwrite):
                c.overwrites = {t: o for t, o in c.overwrites.items() if t.id != user.id} | ({user: overwrite} if overwrite else {})

            async def delete(reason):
                del channels[c.id]
            c.set_permissions, c.delete = AsyncMock(side_effect=set_permissions), AsyncMock(side_effect=delete)
            c.send = AsyncMock(side_effect=lambda text, **k: sent.append(text))
            c.voice_states, c.written = {}, []

            async def history(limit, after, oldest_first):
                for m in c.written:
                    if m.at >= after.timestamp():
                        yield m
            c.history = history
            c.permissions_for = lambda who: perms
            channels[c.id] = c
            return c
        return AsyncMock(side_effect=make)
    members = {u: NS(display_name="Charasy", roles=[gamers]) for u in (5, 6, 7)}

    async def fetch_member(id):
        if id not in members:
            raise http_error(discord.NotFound, 404)
        return members[id]
    guild = NS(id=A, unavailable=False, me=NS(guild_permissions=perms), self_role=mine, default_role=everyone, get_channel=channels.get,
               get_role={80: mod, 10: gamers}.get, fetch_member=fetch_member, get_member=lambda id: None,
               fetch_channel=AsyncMock(side_effect=http_error(discord.NotFound, 404)),
               create_text_channel=maker(discord.TextChannel), create_voice_channel=maker(discord.VoiceChannel))
    b.get_guild = lambda id: guild
    b.fetch_user = AsyncMock(side_effect=lambda id: FakeUser(id=id))

    def new(owner=5, starts=NOW + 600):
        g = s.create(A, owner, "Goose Goose!", None, starts, 21, clock[0])
        s.set_message(g, g)
        return g
    # kategori ya da izin yoksa hiçbir oda açılmaz
    g = new()
    guild.me.guild_permissions = discord.Permissions(manage_channels=True)
    assert not await b.sync_rooms(g) and len(channels) == 1
    guild.me.guild_permissions = perms
    # ses odası açılamazsa metin odası kalır, ikinci deneme onu yeniden açmaz
    ok, guild.create_voice_channel = guild.create_voice_channel, AsyncMock(side_effect=http_error(discord.Forbidden, 403))
    assert not await b.sync_rooms(g) and s.game(g)["text_id"] and not s.game(g)["voice_id"]
    guild.create_voice_channel = ok
    assert await b.sync_rooms(g) and guild.create_text_channel.call_count == 1
    text, voice = channels[s.game(g)["text_id"]], channels[s.game(g)["voice_id"]]
    assert (text.name, voice.name) == ("charasys-goose-goose", "Charasy's Goose Goose!") and "silinir" in sent[0]
    people = lambda c: {t.id for t in c.overwrites if not isinstance(t, discord.Role)}
    for c in (text, voice):
        assert c.overwrites[everyone].view_channel is False and c.overwrites[mod].view_channel and people(c) == {5}
        assert gamers not in c.overwrites
    # katılan erişir, ayrılan erişemez; değişiklik yoksa Discord'a istek gitmez
    s.join(g, 6, NOW)
    await b.sync_rooms(g)
    assert people(text) == people(voice) == {5, 6}
    calls = text.set_permissions.call_count
    await b.sync_rooms(g)
    assert text.set_permissions.call_count == calls
    assert await b.leave(g, 5) == "ok" and people(text) == people(voice) == {6}
    # başlangıç bildirimi bir kez, gönderilemezse tekrar denenir
    assert len(sent) == 1
    clock[0] = NOW + 600
    send, text.send = text.send, AsyncMock(side_effect=http_error(discord.HTTPException, 500))
    await b.tick()
    assert not s.game(g)["notified"]
    text.send = send
    await b.tick()
    await b.tick()
    assert len(sent) == 2 and "başladı" in sent[1] and "<@6>" in sent[1]
    # oyun içinde katılım sürer; rolü alınan ve sunucudan çıkan düşer, son kişi düşünce odalar da silinir
    s.join(g, 7, NOW)
    await b.sync_rooms(g)
    members[6].roles = []
    await b.drop_absent()
    assert people(text) == {7}
    del members[7]
    await b.drop_absent()
    assert s.game(g) is None and set(channels) == {30}
    # iki saat sonra kapanır; başka kategoriye taşınan oda silinmez, silme hatasında kayıt kalır
    g = new(starts=clock[0])
    await b.sync_rooms(g)
    text, voice = channels[s.game(g)["text_id"]], channels[s.game(g)["voice_id"]]
    clock[0] += bot.LIFETIME - 1
    await b.tick()
    assert s.game(g) and not s.game(g)["closing"]
    clock[0] += 1
    voice.category_id = 31
    s.mark_closing(g)  # iptal: taşınmış oda kapanışı durdurmaz
    delete, text.delete = text.delete, AsyncMock(side_effect=http_error(discord.Forbidden, 403))
    await b.tick()
    assert s.game(g)["closing"] and text.id in channels
    text.delete = delete
    await b.tick()
    assert s.game(g) is None and set(channels) == {30, voice.id}
    assert "başka kategoriye" in b.room_notes.pop(voice.id)[1]  # geride kalan oda yöneticiye bildirilir
    moved = voice.id
    # hareket uzatması
    members[5] = NS(display_name="Charasy", roles=[gamers], bot=False)
    members[50] = NS(display_name="müzik", roles=[], bot=True)
    human, robot = NS(bot=False), NS(bot=True)
    b.next_access_check = float("inf")

    async def at(minutes):
        """Saati oyunun başlangıcından minutes sonrasına alıp bir tur çalıştırır; oyun açıksa True."""
        clock[0] = start + minutes * 60
        await b.tick()
        return s.game(g) is not None

    async def fresh():
        g = new(starts=clock[0])
        await b.sync_rooms(g)
        return g, clock[0], channels[s.game(g)["text_id"]], channels[s.game(g)["voice_id"]]
    g, start, text, voice = await fresh()
    say = lambda minutes, author=human, webhook=None: text.written.append(NS(at=start + minutes * 60, author=author, webhook_id=webhook))
    voice.voice_states = {5: None, 50: None}
    before = len(sent)
    assert await at(120) and s.game(g)["next_check"] == start + 150 * 60  # tek ses kullanıcısı yeter
    voice.voice_states = {}
    assert await at(149)  # kontroller arasında kapanmaz
    say(125)
    assert await at(150)  # yalnızca yazışma
    say(155, robot)
    say(156, human, webhook=1)
    voice.voice_states = {50: None}
    assert len(sent) == before  # sessizce uzar
    assert not await at(180)  # botlar ve webhook sayılmaz, 125. dakika eski kaldı
    # 90. dakikadan önceki yazışma ilk kontrolü kurtarmaz
    g, start, text, voice = await fresh()
    say(89)
    assert await at(119) and not await at(120)
    # hareket okunamazsa silinmez, okununca karar verilir
    g, start, text, voice = await fresh()

    def broken(**k):
        raise http_error(discord.Forbidden, 403)
    works, text.history = text.history, broken
    assert await at(120) and not s.game(g)["closing"]
    text.history = works
    # izin eksikse Discord boş liste verir: yine silinmez
    text.permissions_for = lambda who: discord.Permissions(view_channel=True)
    assert await at(120) and not s.game(g)["closing"]
    text.permissions_for = lambda who: perms
    assert not await at(121)
    # bot 120-200. dakikalar arasında kapalıydı: o sırada yazılan sayılır, sıradaki kontrol ileride
    g, start, text, voice = await fresh()
    say(130)
    assert await at(200) and s.game(g)["next_check"] == start + 210 * 60
    assert not await at(210)
    # planlı oyunun hazırlık süresi sayılmaz
    g = new(starts=clock[0] + 5 * 3600)
    start = clock[0]
    await b.sync_rooms(g)
    assert await at(299) and await at(300 + 119) and not await at(300 + 120)
    assert set(channels) == {30, moved}
    # elle silinen oda, kapanışı bozmaz
    g = new()
    await b.sync_rooms(g)
    del channels[s.game(g)["text_id"]]
    made = guild.create_text_channel.call_count
    s.mark_closing(g)
    assert not await b.sync_rooms(g) and guild.create_text_channel.call_count == made  # kapanan oyuna oda açılmaz
    assert await b.close_game(g) and s.game(g) is None


    await failed_checks(b, guild, channels, fresh, clock, people, sent)
    await partial_access(b, guild, channels, fresh, clock, people)
    await room_recovery(b, guild, channels, fresh, clock, people, sent, at_time=b.tick)


async def failed_checks(b, guild, channels, fresh, clock, people, sent):
    """BUG-02 ve BUG-03: denetim başarısızken kapanmama, oyuncunun gerçek erişimi."""
    s = b.store
    end = lambda g: s.game(g)["starts_at"] + bot.LIFETIME

    # kategori uyuşmazlığı: hiçbir şey silinmez, düzelince normal kapanır
    g, start, text, voice = await fresh()
    text.category_id, clock[0], calls = 77, end(g), text.set_permissions.call_count
    await b.tick()
    assert s.game(g) and not s.game(g)["closing"] and text.id in channels and voice.id in channels
    assert text.set_permissions.call_count == calls and any("başka kategoriye" in t for _, t in b.room_notes.values())
    text.category_id = 30
    await b.tick()
    assert s.game(g) is None and text.id not in channels and not b.room_notes
    # izin yazılamadı: kapanmaz, erişim düzelince harekete göre uzar
    g, start, text, voice = await fresh()
    s.join(g, 6, clock[0])
    works, text.set_permissions = text.set_permissions, AsyncMock(side_effect=http_error(discord.Forbidden, 403))
    clock[0] = end(g)
    await b.tick()
    assert s.game(g) and not s.game(g)["closing"]
    text.set_permissions, voice.voice_states = works, {5: None}
    await b.tick()
    assert s.game(g)["next_check"] == end(g) + bot.EXTEND and people(text) == {5, 6}
    s.mark_closing(g)
    assert await b.close_game(g)
    # yalnızca bildirim gitmiyor: odalar geçerli sayılır, açık oyunda yeniden denenir, boş oyun yine kapanır
    g, start, text, voice = await fresh()
    s.set_notified(g, 0)
    works, text.send = text.send, AsyncMock(side_effect=OSError("ağ"))
    assert await b.sync_rooms(g) and not s.game(g)["notified"]
    text.send = works
    await b.tick()
    assert s.game(g)["notified"]
    s.set_notified(g, 0)
    text.send, clock[0] = AsyncMock(side_effect=OSError("ağ")), end(g)
    await b.tick()
    assert s.game(g) is None

    # BUG-03: açık ret korunur ve o kişiye hazır denmez, ötekiler etkilenmez, gereksiz yazım olmaz
    g, start, text, voice = await fresh()
    s.join(g, 6, clock[0])
    assert await b.sync_rooms(g)
    guild.fetch_channel = AsyncMock(side_effect=lambda id: channels[id])
    member = lambda id: NS(id=id)

    def effective(channel):
        def permissions_for(who):
            own = next((o for t, o in channel.overwrites.items() if t.id == who.id), discord.PermissionOverwrite())
            return discord.Permissions(**{p: getattr(own, p) is True for p in bot.ROOM_PLAYER}) if who.id in (5, 6) else discord.Permissions.all_channel()
        return permissions_for
    text.permissions_for, voice.permissions_for = effective(text), effective(voice)
    assert await b.access_problem(guild, s.game(g), member(6)) is None
    for room, perm, label in ((text, "view_channel", "Kanalı Görüntüle"), (voice, "connect", "Bağlan")):
        own = next(t for t in room.overwrites if t.id == 6)
        room.overwrites[own] = discord.PermissionOverwrite(**{**bot.ROOM_PLAYER, perm: False})
        calls = room.set_permissions.call_count
        assert await b.sync_rooms(g) and room.set_permissions.call_count == calls  # ret silinmedi
        assert label in await b.access_problem(guild, s.game(g), member(6))
        assert await b.access_problem(guild, s.game(g), member(5)) is None
    assert "hazır değil" not in bot.rooms_text(s.game(g), True, "x") and "<#" not in bot.rooms_text(s.game(g), True, "x")
    # kayıt var ama izinler boş kalmış: tamamlanır
    own = next(t for t in text.overwrites if t.id == 5)
    text.overwrites[own] = discord.PermissionOverwrite()
    assert await b.sync_rooms(g) and await b.access_problem(guild, s.game(g), member(5)) is None
    # çıkıp yeniden girmek yöneticinin kısıtlamasını kaldırmaz
    await b.leave(g, 6)
    left = {t.id: o for t, o in text.overwrites.items()}[6]
    assert left.view_channel is False and left.send_messages is None
    s.join(g, 6, clock[0])
    assert await b.sync_rooms(g) and "Kanalı Görüntüle" in await b.access_problem(guild, s.game(g), member(6))
    guild.fetch_channel = AsyncMock(side_effect=OSError("ağ"))
    assert "doğrulanamadı" in await b.access_problem(guild, s.game(g), member(5))
    guild.fetch_channel = AsyncMock(side_effect=http_error(discord.NotFound, 404))
    s.mark_closing(g)
    assert await b.close_game(g)


async def partial_access(b, guild, channels, fresh, clock, people):
    """BUG-06: bir oda ya da kullanıcıdaki hata ötekilerin izinlerini engellemez."""
    s, denied = b.store, http_error(discord.Forbidden, 403)
    for broken_name in ("text", "voice"):
        g, start, text, voice = await fresh()
        s.join(g, 6, clock[0])
        assert await b.sync_rooms(g)
        bad, good = (text, voice) if broken_name == "text" else (voice, text)
        works, bad.set_permissions = bad.set_permissions, AsyncMock(side_effect=denied)
        assert await b.leave(g, 6) == "ok" and people(good) == {5} and people(bad) == {5, 6}  # sağlam odada ilk işlemde kalktı
        writes = good.set_permissions.call_count
        for _ in range(3):
            clock[0] += 15
            await b.tick()
        assert bad.set_permissions.call_count == 4 and good.set_permissions.call_count == writes and s.members(g) == [5]
        note = b.room_notes["oyun", g][1]
        assert f"<#{bad.id}>" in note and "<@6>" in note and f"<#{good.id}>" not in note
        # süre dolsa da kapanmaz; düzelince uyarı kalkar
        clock[0] = start + bot.LIFETIME
        await b.tick()
        assert s.game(g) and not s.game(g)["closing"]
        bad.set_permissions, voice.voice_states = works, {5: None}
        await b.tick()
        assert people(bad) == {5} and not b.room_notes and s.game(g)["next_check"]
        assert await b.leave(g, 5) == "empty" and s.game(g) is None  # son katılımcı kuralı
    # BUG-08: silinmiş oda yeniden açılamazken ayrılanın sağlam odadaki erişimi yine kalkar
    for column, maker in (("text_id", "create_text_channel"), ("voice_id", "create_voice_channel")):
        g, start, text, voice = await fresh()
        s.join(g, 6, clock[0])
        assert await b.sync_rooms(g)
        gone, good = (text, voice) if column == "text_id" else (voice, text)
        del channels[gone.id]
        works = getattr(guild, maker)
        setattr(guild, maker, AsyncMock(side_effect=denied))
        writes = good.set_permissions.call_count
        assert await b.leave(g, 6) == "ok" and people(good) == {5} and good.set_permissions.call_count == writes + 1
        for _ in range(3):
            clock[0] += 15
            await b.tick()
        clock[0] = start + bot.LIFETIME + 3600
        await b.tick()
        assert good.set_permissions.call_count == writes + 1 and people(good) == {5} and good.id in channels
        assert not s.game(g)["closing"] and ("oyun", g) in b.room_notes and getattr(guild, maker).call_count == 5
        setattr(guild, maker, works)
        await b.tick()
        new = channels[s.game(g)[column]]
        assert new.id != gone.id and people(new) == people(good) == {5} and good.id in channels and not b.room_notes
        s.mark_closing(g)
        assert await b.close_game(g)
    # bir kullanıcının sorgusu ya da yazımı bozuksa aynı odadaki ötekiler tamamlanır, açık ret korunur
    g, start, text, voice = await fresh()
    for user in (6, 7, 8):
        s.join(g, user, clock[0])
    real, b.fetch_user = b.fetch_user, AsyncMock(side_effect=lambda id: (_ for _ in ()).throw(OSError("ağ")) if id == 6 else FakeUser(id=id))
    works = text.set_permissions

    async def refuse_seven(user, overwrite):
        if user.id == 7:
            raise denied
        await works(user, overwrite=overwrite)
    text.set_permissions = AsyncMock(side_effect=refuse_seven)
    assert not await b.sync_rooms(g) and people(text) == {5, 8} and people(voice) == {5, 7, 8}
    b.fetch_user, text.set_permissions = real, works
    own = next(t for t in text.overwrites if t.id == 8)
    text.overwrites[own] = discord.PermissionOverwrite(**{**bot.ROOM_PLAYER, "send_messages": False})
    assert await b.sync_rooms(g) and people(text) == people(voice) == {5, 6, 7, 8} and text.overwrites[own].send_messages is False
    # taşınmış odaya dokunulmaz ama ayrılanın öteki odadaki erişimi kalkar
    text.category_id, calls = 77, text.set_permissions.call_count
    await b.leave(g, 6)
    assert text.set_permissions.call_count == calls and 6 in people(text) and 6 not in people(voice)
    text.category_id = 30
    assert await b.sync_rooms(g) and 6 not in people(text)
    s.mark_closing(g)
    assert await b.close_game(g)


async def room_recovery(b, guild, channels, fresh, clock, people, sent, at_time):
    """P1-03 ve P2-01: kaybolan odalar ve başlangıç bildirimi."""
    s = b.store
    made = lambda: (guild.create_text_channel.call_count, guild.create_voice_channel.call_count)
    ids = lambda g: (s.game(g)["text_id"], s.game(g)["voice_id"])
    for gone in ((0,), (1,), (0, 1)):  # yalnız metin, yalnız ses, ikisi
        g, start, text, voice = await fresh()
        s.join(g, 6, clock[0])
        await b.sync_rooms(g)
        old, count = ids(g), made()
        for n in gone:
            del channels[old[n]]
        assert await b.sync_rooms(g) and await b.sync_rooms(g)
        assert made() == (count[0] + (0 in gone), count[1] + (1 in gone))  # yalnızca eksik olan, bir kez
        for n in (0, 1):
            room = channels[ids(g)[n]]
            assert (ids(g)[n] != old[n]) == (n in gone) and people(room) == {5, 6}
            assert room.overwrites[guild.default_role].view_channel is False
        s.mark_closing(g)
        assert await b.close_game(g)

    # önbellekte yok ama Discord'da var: aynı oda kullanılır
    g, start, text, voice = await fresh()
    count = made()
    del channels[text.id]
    missing, guild.fetch_channel = guild.fetch_channel, AsyncMock(return_value=text)
    assert await b.sync_rooms(g) and made() == count and ids(g)[0] == text.id
    # erişim reddi ve geçici hata: kimlik kalır, oda açılmaz, süre dolmuş olsa da oyun silinmez
    for error in (http_error(discord.Forbidden, 403), http_error(discord.HTTPException, 500), OSError("ağ")):
        guild.fetch_channel = AsyncMock(side_effect=error)
        clock[0] = start + bot.LIFETIME + 60
        await b.tick()
        assert made() == count and ids(g)[0] == text.id and not s.game(g)["closing"] and not await b.sync_rooms(g)
    guild.fetch_channel, channels[text.id] = missing, text
    # başka kategori: izinlere dokunulmaz, yöneticiye bildirilir, geri taşınınca uyarı kalkar
    s.join(g, 6, clock[0])
    text.category_id, calls = 77, text.set_permissions.call_count
    assert not await b.sync_rooms(g) and made() == count and text.set_permissions.call_count == calls
    assert [(where, "başka kategoriye" in note) for where, note in b.room_notes.values()] == [(guild.id, True)]
    text.category_id = 30
    assert await b.sync_rooms(g) and not b.room_notes and people(text) == {5, 6}
    s.mark_closing(g)
    assert await b.close_game(g)
    # kontrol anında silinmiş ses odası hareketsizlik sayılmaz, içindekilere dönmeleri için süre verilir
    g, start, text, voice = await fresh()
    del channels[voice.id]
    clock[0] = start + bot.LIFETIME
    await b.tick()
    assert s.game(g) and s.game(g)["next_check"] == clock[0] + bot.EXTEND
    s.mark_closing(g)
    assert await b.close_game(g)

    # bildirim: kanal yokken ve açılamıyorken beklemede, açılınca bir kez; başlamamış oyunda gitmez
    g = s.create(A, 5, "Bildirim", None, clock[0] + 60, 21, clock[0])
    s.set_message(g, g)
    assert await b.sync_rooms(g) and not any("Bildirim** başladı" in t for t in sent)
    del channels[ids(g)[0]]
    works, guild.create_text_channel = guild.create_text_channel, AsyncMock(side_effect=http_error(discord.Forbidden, 403))
    clock[0] += 60
    await b.tick()
    assert not s.game(g)["notified"]
    guild.create_text_channel = works
    await b.tick()
    await b.tick()
    assert sum("Bildirim** başladı" in t for t in sent) == 1 and s.game(g)["notified"]
    s.mark_closing(g)
    s.set_notified(g, 0)
    await b.tick()
    assert sum("Bildirim** başladı" in t for t in sent) == 1  # kapanan oyunda gitmez


async def test_restart():
    """Yeniden başlatmada bildirim durumu ve oda kimlikleri korunur."""
    with tempfile.TemporaryDirectory() as d:
        s = Store(Path(d) / "x.db")
        g = s.create(A, 1, "a", None, NOW, 9, NOW)
        s.set_message(g, 4)
        s.set_room(g, "text_id", 11, 30)
        s.set_notified(g, 1)
        s.db.close()
        again = Store(Path(d) / "x.db").game(g)
        assert (again["text_id"], again["category_id"], again["notified"]) == (11, 30, 1)


async def main():
    await test_rooms()
    await test_restart()
    await test_auto_setup()
    await test_messages()
    await test_flow()
    await test_views()
    await test_panel()

test_start()
test_store()
test_persistence_and_token()
asyncio.run(main())
print("tamam")
