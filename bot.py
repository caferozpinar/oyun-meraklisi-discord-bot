"""Oyun kanalı botu: rol paneli, /oyun duyuruları, katılım ve sunucuya özel /setup."""
import asyncio, collections, os, re, time
from datetime import datetime, timezone
from pathlib import Path

import discord
from discord import app_commands, ui
from discord.ext import tasks

from db import ALL_FIELDS, FIELDS, Store, resolve_start

LIFETIME = 2 * 60 * 60   # başlangıçtan ilk kapanış kontrolüne kadar
EXTEND = 30 * 60         # hareket varsa uzatma, aynı zamanda yazışmaya bakılan süre
ACCESS_CHECK = 5 * 60    # shortcut: sunucudan çıkan ya da rolü alınan en geç bu kadar saniyede fark edilir (anında olması için üye izni gerekir)
HERE = Path(__file__).parent
CHANNEL_PERMS = {"view_channel": "Kanalı Görüntüle", "read_message_history": "Mesaj Geçmişini Oku",
                 "send_messages": "Mesaj Gönder", "embed_links": "Bağlantı Yerleştir"}
LABELS = dict(zip(ALL_FIELDS, ("Oyun rolü", "Rol kanalı", "Duyuru kanalı", "Sohbet kanalı", "Oda kategorisi",
                               "Yönetim rolü (isteğe bağlı)")))
NAMES = dict(zip(FIELDS, ("gamers", "oyun-perm", "oyun-duyuru", "oyun-sohbet", "Oyun Masası")))  # Otomatik kur'un verdiği adlar

# Otomatik kur ve İzinleri düzelt'in uyguladığı izinler: alan -> kime -> izin
READ = dict(view_channel=True, read_message_history=True)
QUIET = dict(send_messages=False, create_public_threads=False, create_private_threads=False, send_messages_in_threads=False)
BOT = dict(**READ, send_messages=True, embed_links=True)
MOD = dict(**READ, send_messages=True, manage_messages=True, manage_channels=True)
HIDDEN = dict(view_channel=False)
LAYOUT = {
    "panel_channel_id": {"bot": BOT, "mod": MOD, "everyone": READ | QUIET},
    "announce_channel_id": {"bot": BOT, "mod": MOD, "gamers": READ | QUIET | dict(use_application_commands=True), "everyone": HIDDEN},
    "chat_channel_id": {"bot": BOT, "mod": MOD, "gamers": READ | dict(send_messages=True, use_application_commands=True), "everyone": HIDDEN},
    "category_id": {"bot": BOT | dict(manage_channels=True, connect=True), "mod": MOD | dict(connect=True, speak=True), "everyone": HIDDEN},
}
ROOM_BOT = LAYOUT["category_id"]["bot"]
ROOM_MOD = LAYOUT["category_id"]["mod"]
ROOM_PLAYER = dict(**READ, send_messages=True, connect=True, speak=True)
CREATE_ORDER = ("role_id", "category_id", "panel_channel_id", "announce_channel_id", "chat_channel_id")
PERM_LABELS = CHANNEL_PERMS | {
    "create_public_threads": "Herkese Açık Alt Başlık", "create_private_threads": "Özel Alt Başlık",
    "send_messages_in_threads": "Alt Başlıkta Yazma", "use_application_commands": "Komut Kullan",
    "manage_messages": "Mesajları Yönet", "manage_channels": "Kanalı Yönet", "connect": "Bağlan", "speak": "Konuş"}


def read_token():
    """Barındırma sitesinde DISCORD_TOKEN, yerelde token.txt."""
    file = HERE / "token.txt"
    token = os.environ.get("DISCORD_TOKEN", "").strip() or (file.read_text().strip() if file.exists() else "")
    if not token:
        raise SystemExit("Token yok: DISCORD_TOKEN ortam değişkenini ayarla ya da token.txt dosyasına yaz.")
    return token


def db_path():
    """FadeHost'ta /data yeniden dağıtımda silinmez; yerelde bot klasörü."""
    data = Path("/data")
    return (data if data.is_dir() and os.access(data, os.W_OK) else HERE) / "oyun.db"


def title(game):
    return discord.utils.escape_markdown(game["name"])


def people(game, count):
    return f"{count}/{game['quota']}" if game["quota"] else str(count)


def game_embed(game, count, now):
    start = f"<t:{game['starts_at']}:f>"
    planned = game["starts_at"] > now
    embed = discord.Embed(title=f"🎮 {title(game)}", color=discord.Color.blurple() if planned else discord.Color.green())
    embed.add_field(name="Durum", value="Planlandı" if planned else "Devam ediyor")
    embed.add_field(name="Katılımcı", value=people(game, count))
    embed.add_field(name="Oluşturan", value=f"<@{game['owner_id']}>")
    embed.add_field(name="Başlangıç", value=f"{start} (<t:{game['starts_at']}:R>)" if planned else start, inline=False)
    return embed


def role_problem(guild, role, chooser=None):
    """Rol bot tarafından güvenle dağıtılamıyorsa sebebi. chooser: rolü /setup'ta seçen kişi."""
    if role is None:
        return "Oyun rolü bulunamadı."
    if role.is_default() or role.managed:
        return f"{role.name} dağıtılabilecek bir rol değil."
    if role.permissions.value & (discord.Permissions.elevated().value | discord.Permissions(mention_everyone=True).value):
        return f"{role.name} rolünün yönetim yetkileri var, yalnızca ayrıcalıksız bir rol dağıtılabilir."
    if role >= guild.me.top_role:
        return f"Botun rolü {role.name} rolünün üstünde olmalı."
    if chooser and chooser.id != guild.owner_id and role >= chooser.top_role:
        return f"{role.name} senin en yüksek rolünden aşağıda değil, onu seçemezsin."
    return None


def missing_permissions(guild, values):
    """Botun eksik izinleri, kanal ve işlem bazında."""
    lines = [] if guild.me.guild_permissions.manage_roles else ["Sunucu: **Rolleri Yönet** (rol dağıtmak için)"]
    for field in ("panel_channel_id", "announce_channel_id"):
        perms = guild.get_channel(values[field]).permissions_for(guild.me)
        if missing := [label for name, label in CHANNEL_PERMS.items() if not getattr(perms, name)]:
            lines.append(f"<#{values[field]}>: **{', '.join(missing)}**")
    perms = guild.get_channel(values["category_id"]).permissions_for(guild.me)
    if missing := [PERM_LABELS[name] for name in ROOM_BOT if not getattr(perms, name)]:
        lines.append(f"<#{values['category_id']}> (oyun odaları): **{', '.join(missing)}**")
    return lines


def wanted_overwrites(guild, field, values):
    """Kanalda olması gereken izinler: [(hedef, izinler)]. Botta olmayan izinler çıkarılır, bot onları veremez.
    Bot önce gelir: @everyone'a kapatılan kanalda erişimini kaybetmesin."""
    targets = {"bot": guild.self_role or guild.me, "mod": guild.get_role(values.get("mod_role_id") or 0),
               "gamers": guild.get_role(values["role_id"]), "everyone": guild.default_role}
    mine = guild.me.guild_permissions
    return [(targets[who], {p: v for p, v in perms.items() if getattr(mine, p)})
            for who, perms in LAYOUT[field].items() if targets[who]]


def room_names(owner, game):
    """(metin, ses) kanal adları, ör. ('charasys-minecraft', "Charasy's Minecraft")."""
    slug = re.sub(r"[^\w]+", "-", f"{owner}s-{game}".lower()).strip("-")
    return slug[:100] or "oyun", f"{owner}'s {game}"[:100]


class RoomProblem(Exception):
    """Oda var ama bot ona güvenle dokunamaz; yöneticiye /setup'ta gösterilir."""


async def find_room(guild, game, column):
    """Oyunun odası; hiç açılmamışsa ya da silindiği kesinse None. Emin olunamıyorsa hata verir, çağıran sonra tekrar dener."""
    channel_id, kind = game[column], discord.TextChannel if column == "text_id" else discord.VoiceChannel
    if not channel_id:
        return None
    channel = guild.get_channel(channel_id)
    if channel is None:
        try:
            channel = await guild.fetch_channel(channel_id)
        except discord.NotFound:
            return None
    if not isinstance(channel, kind) or channel.guild.id != game["guild_id"]:
        raise RoomProblem(f"{game['name']}: kayıtlı oda ({channel_id}) beklenen türde değil, dokunulmadı.")
    return channel


async def is_active(guild, game, since):
    """Ses odasında şu an bir insan var mı ya da since'ten beri metin odasına bir insan yazdı mı? Okunamazsa hata verir."""
    voice, text = await find_room(guild, game, "voice_id"), await find_room(guild, game, "text_id")
    for user_id in voice.voice_states if voice else ():
        try:
            member = guild.get_member(user_id) or await guild.fetch_member(user_id)
        except discord.NotFound:
            continue
        if not member.bot:
            return True
    # izin eksikse Discord hata yerine boş sonuç verir: hareketli oda boş sanılıp silinmesin
    if (voice and not voice.permissions_for(guild.me).view_channel) or (
            text and not (text.permissions_for(guild.me).view_channel and text.permissions_for(guild.me).read_message_history)):
        raise PermissionError("bot odaların hareketini okuyamıyor, Kanalı Görüntüle ve Mesaj Geçmişini Oku izinleri gerekli")
    if text:
        # mesajlar kaydedilmez, geçmişten bakılır: bot kapalıyken yazılanlar da sayılır
        async for message in text.history(limit=None, after=datetime.fromtimestamp(since, timezone.utc), oldest_first=False):
            if not message.author.bot and message.webhook_id is None:
                return True
    return False


def cannot_give(guild):
    """Yönetim rolüne verilmek istenip botta olmayan izinler."""
    return [PERM_LABELS[p] for p in (*MOD, "connect", "speak") if not getattr(guild.me.guild_permissions, p)]


def overwrite_changes(guild, values):
    """Seçili kanallardaki farklar: [(kanal, hedef, yeni izin, açıklama)]. Diğer rollerin ayarlarına bakılmaz."""
    changes = []
    for field in LAYOUT:
        channel = guild.get_channel(values[field])
        for target, perms in wanted_overwrites(guild, field, values):
            current = channel.overwrites_for(target)
            diff = {p: v for p, v in perms.items() if getattr(current, p) is not v}
            if diff:
                current.update(**diff)
                text = ", ".join(f"{'✅' if v else '⛔'} {PERM_LABELS[p]}" for p, v in diff.items())
                changes.append((channel, target, current, f"- {channel.mention} · {target.name}: {text}"))
    return changes


async def whisper(interaction, text, **kwargs):
    """Yalnızca kullanana görünen cevap."""
    if interaction.response.is_done():
        return await interaction.followup.send(text, ephemeral=True, **kwargs)
    await interaction.response.send_message(text, ephemeral=True, **kwargs)


def rooms_text(game, ready, problem=None):
    """Oda bağlantıları; odalar ya da üyenin erişimi hazır değilse bağlantı yerine açıklama."""
    if ready and game and problem:
        return f"⚠️ Odalar açık ama {problem}. Yetkililere haber ver."
    if ready and game:
        return f"Odaların: <#{game['text_id']}> ve <#{game['voice_id']}>"
    return "⚠️ Özel odalar şu an hazır değil, bot yeniden deneyecek. Uzun sürerse yetkililere haber ver."


def has_role(member, settings):
    return any(r.id == settings["role_id"] for r in member.roles)


class ConfirmView(ui.View):
    """Kişiye özel onay; action(interaction) onaylanınca bir kez çalışır."""

    def __init__(self, label, action):
        super().__init__(timeout=60)
        self.action = action
        self.yes.label = label

    @ui.button(style=discord.ButtonStyle.danger)
    async def yes(self, interaction, button):
        if self.is_finished():
            return
        self.stop()
        await interaction.response.edit_message(content="İşleniyor…", view=None)
        await interaction.edit_original_response(content=await self.action(interaction))

    @ui.button(label="Vazgeç", style=discord.ButtonStyle.secondary)
    async def no(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Vazgeçildi, bir şey değişmedi.", view=None)


class PanelView(ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def role(self, interaction):
        """Dağıtılacak rol; sorun varsa kullanıcıya söyler ve None döndürür."""
        settings = interaction.client.store.settings(interaction.guild_id)
        role = settings and interaction.guild.get_role(settings["role_id"])
        if problem := role_problem(interaction.guild, role):
            await whisper(interaction, f"{problem} Yetkililere haber ver.")
            return None
        return role

    @ui.button(label="Oyun Rolü Al", emoji="🎮", style=discord.ButtonStyle.success, custom_id="oyun:perm")
    async def take(self, interaction, button):
        if (role := await self.role(interaction)) is None:
            return
        if role in interaction.user.roles:
            return await whisper(interaction, "Oyun rolün zaten var.")
        try:
            await interaction.user.add_roles(role)
        except discord.HTTPException as e:
            print(f"Rol verilemedi: {e}")
            return await whisper(interaction, "Rolü veremedim, yetkililere haber ver.")
        await whisper(interaction, "Oyun rolün verildi.")

    @ui.button(label="Oyun Rolünü Bırak", style=discord.ButtonStyle.secondary, custom_id="oyun:birak")
    async def drop(self, interaction, button):
        if (role := await self.role(interaction)) is None:
            return
        if role not in interaction.user.roles:
            return await whisper(interaction, "Oyun rolün zaten yok.")
        bot, store = interaction.client, interaction.client.store

        async def action(inter):
            try:
                await inter.user.remove_roles(role)
            except discord.HTTPException as e:
                print(f"Rol alınamadı: {e}")
                return "Rolü alamadım, yetkililere haber ver. Oyunlarından ayrılmadın."
            for game in store.joined(inter.guild_id, inter.user.id):
                await bot.leave(game["id"], inter.user.id)
            return "Oyun rolünü bıraktın."

        games = store.joined(interaction.guild_id, interaction.user.id)
        lines = [f"- {title(g)}" + (" (son katılımcı sensin, **oyun kapanır**)" if store.count(g["id"]) == 1 else "") for g in games]
        text = "Oyun rolünü bırakmak istiyor musun?"
        if games:
            text += " Şu oyunlardan da ayrılırsın:\n" + short_list(lines)
        await whisper(interaction, text, view=ConfirmView("Rolü bırak", action))


class GameView(ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @ui.button(label="Katıl", emoji="✅", style=discord.ButtonStyle.success, custom_id="oyun:katil")
    async def join(self, interaction, button):
        store = interaction.client.store
        game = store.by_message(interaction.guild_id, interaction.message.id)
        if game is None:
            return await whisper(interaction, "Bu oyun kapanmış.")
        settings = store.settings(interaction.guild_id)
        if not has_role(interaction.user, settings):
            return await whisper(interaction, f"Önce <#{settings['panel_channel_id']}> kanalından oyun rolü almalısın.")
        result = store.join(game["id"], interaction.user.id, time.time())
        if result != "ok":
            return await whisper(interaction, {"already": "Bu oyuna zaten katıldın.", "full": "Bu oyunda yer kalmadı.",
                                               "closed": "Bu oyun kapanmış."}[result])
        await interaction.response.defer(ephemeral=True, thinking=True)
        await whisper(interaction, f"Oyuna katıldın. {await interaction.client.rooms_for(game['id'], interaction.user)}")
        await interaction.client.refresh(game["id"])

    @ui.button(label="Ayrıl", style=discord.ButtonStyle.secondary, custom_id="oyun:ayril")
    async def leave(self, interaction, button):
        game = interaction.client.store.by_message(interaction.guild_id, interaction.message.id)
        if game is None:
            return await whisper(interaction, "Bu oyun kapanmış.")
        await interaction.response.defer()
        result = await interaction.client.leave(game["id"], interaction.user.id)
        await whisper(interaction, {"ok": "Oyundan ayrıldın.", "absent": "Bu oyuna katılmamıştın.",
                                    "empty": "Oyundan ayrıldın. Kimse kalmadığı için oyun kapandı."}[result])


class CancelView(ui.View):
    def __init__(self, games):
        super().__init__(timeout=120)
        self.pick.options = [discord.SelectOption(label=g["name"], value=str(g["id"])) for g in games]

    @ui.select(placeholder="İptal edilecek oyunu seç")
    async def pick(self, interaction, select):
        bot, game_id = interaction.client, int(select.values[0])

        def mine():
            return next((g for g in bot.store.owned(interaction.guild_id, interaction.user.id) if g["id"] == game_id), None)

        async def action(inter):
            if mine() is None:
                return "Bu oyun zaten kapanmış."
            bot.store.mark_closing(game_id)
            return "Oyun iptal edildi." if await bot.close_game(game_id) else "Oyun iptal edildi, duyurusu birazdan silinecek."

        self.stop()
        if (game := mine()) is None:
            return await interaction.response.edit_message(content="Bu oyun zaten kapanmış.", view=None)
        await interaction.response.edit_message(content=f"**{title(game)}** iptal edilsin mi? Odaları ve içindeki mesajlar da silinir, geri alınamaz.",
                                                view=ConfirmView("Oyunu iptal et", action))


CHANGED = "Önizlemeden sonra seçimler, izinler ya da kanallar değişti. Hiçbir şey yapılmadı, butona yeniden bas."

STALE = "Ayarlar bu ekran açıldıktan sonra değişti. Hiçbir şey yapılmadı, `/setup` yazıp yeni ekranla devam et."


class SetupView(ui.LayoutView):
    """Yalnızca /setup yazana görünen, 5 dakikalık ayar ekranı. Kaydet'e basılana kadar bir şey değişmez."""

    def __init__(self, guild, user_id, values, rev=0, status="Alanları seçip kaydet ya da boş alanları bota kurdur."):
        super().__init__(timeout=300)
        self.guild, self.user_id, self.values, self.saved_role_id = guild, user_id, values, values["role_id"]
        self.rev = rev  # ekran açıldığındaki kurulum sayısı: başkası o arada kurduysa bu ekran eskidir
        self.build(status)

    def build(self, status):
        self.clear_items()
        self.add_item(ui.TextDisplay("## Oyun botu ayarları"))
        for field in ALL_FIELDS:
            is_role = field in ("role_id", "mod_role_id")
            target = self.guild.get_role(self.values[field]) if is_role else self.guild.get_channel(self.values[field])
            if target is None:
                self.values[field] = 0  # silinmiş ya da hiç seçilmemiş: başka kaynakla eşleştirilmez
            options = {"placeholder": f"{LABELS[field]} seç", "default_values": [target] if target else [], "min_values": 0}
            if is_role:
                select = ui.RoleSelect(**options)
            else:
                kind = discord.ChannelType.category if field == "category_id" else discord.ChannelType.text
                select = ui.ChannelSelect(channel_types=[kind], **options)
            select.callback = self.picker(field, select)
            self.add_item(ui.TextDisplay(f"**{LABELS[field]}**"))
            self.add_item(ui.ActionRow(select))
        save = ui.Button(label="Kaydet ve paneli yenile", style=discord.ButtonStyle.success)
        save.callback = self.save
        auto = ui.Button(label="Eksikleri otomatik kur", style=discord.ButtonStyle.primary)
        auto.callback = self.auto
        fix = ui.Button(label="İzinleri düzelt", style=discord.ButtonStyle.secondary)
        fix.callback = self.fix
        self.add_item(ui.ActionRow(save, auto, fix))
        self.add_item(ui.TextDisplay(status))

    def picker(self, field, select):
        async def callback(interaction):
            self.values[field] = select.values[0].id if select.values else 0
            await interaction.response.defer()
        return callback

    async def interaction_check(self, interaction):
        return interaction.user.id == self.user_id and interaction.guild_id == self.guild.id

    def problem(self, user, values, allow_empty=False):
        """Seçimlerdeki sorun. allow_empty: boş alanları bot oluşturacak, yalnızca seçilmiş olanlar denetlenir."""
        if (missing := [LABELS[f] for f in FIELDS if not values[f]]) and not allow_empty:
            return f"Eksik: {', '.join(missing)}."
        texts = [values[f] for f in ("panel_channel_id", "announce_channel_id", "chat_channel_id") if values[f]]
        if len(set(texts)) < len(texts):
            return "Rol, duyuru ve sohbet kanalları birbirinden farklı olmalı."
        for f in FIELDS[1:]:
            if not values[f]:
                continue
            channel = self.guild.get_channel(values[f])
            if not isinstance(channel, discord.CategoryChannel if f == "category_id" else discord.TextChannel):
                return f"{LABELS[f]} bu sunucuda bulunamadı."
        mod = self.guild.get_role(values["mod_role_id"])
        if mod and (mod.is_default() or mod.managed or mod.id == values["role_id"]):
            return "Yönetim rolü @everyone, bir bot rolü ya da oyun rolü olamaz."
        if not values["role_id"]:
            return None
        saved = self.saved_role_id == values["role_id"]  # kayıtlı rolü değiştirmeyen moderatör de ayar yapabilsin
        return role_problem(self.guild, self.guild.get_role(values["role_id"]), None if saved else user)

    def role_locked(self, store, values):
        """Açık oyun varken oyun rolü değişemez (silinmiş olsa bile): yeni rolü taşımayanlar düşer, odaları silinirdi."""
        old = store.settings(self.guild.id)
        if old and old["role_id"] != values["role_id"] and store.open_games(self.guild.id):
            return ("Açık oyunlar varken oyun rolü değiştirilemez, silinmiş olsa bile. Oyunları açanlar `/iptal` ile kapatmalı "
                    "ya da hareketsiz kalıp kapanmalarını beklemelisin.")
        return None

    async def save(self, interaction):
        await interaction.response.defer()
        async with interaction.client.setup_locks[self.guild.id]:
            if self.stale(interaction.client):
                return await whisper(interaction, STALE)
            await self.finish(interaction, interaction.user, dict(self.values))

    def stale(self, bot):
        return self.rev != bot.setup_revs[self.guild.id]

    def claim(self, bot):
        """Yazmaya başlarken: öteki ekranlar eskir, bu ekran günceldir. setup_locks tutulurken çağrılır."""
        bot.setup_revs[self.guild.id] += 1
        self.rev = bot.setup_revs[self.guild.id]

    async def finish(self, interaction, user, values, note=""):
        """Ayarları denetleyip kaydeder, ayar ekranını sonuçla yeniler; (kaydedildi mi, sonuç) döndürür.
        setup_locks tutulurken çağrılır. Denetimle kayıt arasında await yok: arada oyun açılamaz."""
        if problem := self.problem(user, values) or self.role_locked(interaction.client.store, values):
            status = f"⚠️ Kaydedilmedi. {problem}"
        else:
            self.claim(interaction.client)
            self.saved_role_id = values["role_id"]
            panel = await interaction.client.apply_settings(self.guild, values)
            missing = missing_permissions(self.guild, values)
            status = "✅ Ayarlar kaydedildi. " + ("Panel hazır." if panel else "⚠️ Panel gönderilemedi, izinleri düzeltip tekrar kaydet.")
            if missing:
                status += "\n**Botun eksik izinleri:**\n" + "\n".join(f"- {line}" for line in missing)
        self.values = dict(values)
        self.build(status + note)
        await interaction.edit_original_response(view=self)
        return not problem, status + note

    def lacks(self):
        """Kanal kurmak ve izin düzenlemek için botta eksik olan izinler."""
        mine = self.guild.me.guild_permissions
        return [label for name, label in (("manage_channels", "Kanalları Yönet"), ("manage_roles", "Rolleri Yönet")) if not getattr(mine, name)]

    async def refuse(self, interaction):
        if missing := self.lacks():
            await whisper(interaction, f"Bunun için botun rolüne şu izinler verilmeli: **{', '.join(missing)}**")
        return bool(missing)

    def mod_note(self, values):
        if not values["mod_role_id"]:
            return "\n⚠️ Yönetim rolü seçmedin: yönetici olmayan moderatörler gizli kanalları göremez."
        if missing := cannot_give(self.guild):
            return f"\n⚠️ Botta olmadığı için yönetim rolüne verilemeyecek izinler: {', '.join(missing)}"
        return ""

    def auto_plan(self, user, values):
        """(engel, önizleme satırları)"""
        if gone := [LABELS[f] for f in ALL_FIELDS if values[f] and not (
                self.guild.get_role(values[f]) if f in ("role_id", "mod_role_id") else self.guild.get_channel(values[f]))]:
            return f"Artık bulunamıyor: {', '.join(gone)}.", []
        if problem := self.problem(user, values, allow_empty=True):
            return problem, []
        return None, [f"- {LABELS[f]}: **{NAMES[f]}**" for f in FIELDS if not values[f]] + [self.mod_note(values)]

    async def auto(self, interaction):
        await interaction.response.defer()
        if self.stale(interaction.client):
            return await whisper(interaction, STALE)
        if await self.refuse(interaction):
            return
        values, store = dict(self.values), interaction.client.store
        if all(values[f] for f in FIELDS):
            return await whisper(interaction, "Beş alan da dolu. Yenisini kurmak istediğin alanı boşalt ya da **İzinleri düzelt**'i kullan.")
        bot, guild_id, rev = interaction.client, self.guild.id, self.rev
        problem, shown = self.auto_plan(interaction.user, values)
        if problem := problem or self.role_locked(store, values):
            return await whisper(interaction, problem)

        async def action(inter):
            async with bot.setup_locks[guild_id]:  # ilk oluşturmadan önce: aynı anda gelen onaylar kopya kanal açmasın
                if (inter.user.id != self.user_id or self.values != values or self.rev != rev or self.stale(bot)
                        or self.auto_plan(inter.user, values) != (None, shown) or self.lacks()):
                    return CHANGED
                if problem := self.role_locked(store, values):
                    return problem
                self.claim(bot)
                created = dict(values)  # kurulum sürerken menülerde yapılan seçimler karışmasın
                try:
                    await self.create_missing(created)
                except Exception as e:  # ağ hataları dahil: oluşanların kimliği kaybolursa yeniden denemede kopyası açılır
                    step = LABELS[next(f for f in CREATE_ORDER if not created[f])]
                    print(f"Otomatik kurulum yarım kaldı ({step}): {e!r}")
                    self.values = created
                    self.build(f"⚠️ Kurulum yarım kaldı: **{step}** oluşturulamadı. Oluşanlar seçildi, tekrar **Eksikleri otomatik kur**'a basabilirsin.")
                    await interaction.edit_original_response(view=self)
                    if isinstance(e, discord.HTTPException):
                        return f"Kurulum yarım kaldı, {step} oluşturulamadı: {e.text or e}"
                    return (f"Kurulum yarım kaldı, {step} için Discord'dan cevap gelmedi. Yeniden denemeden önce sunucuda oluşmuş mu bak, "
                            "oluştuysa ayar ekranında onu seç.")
                saved, _ = await self.finish(interaction, inter.user, created)
            return "Kurulum bitti, sonuç ayar ekranında." if saved else "⚠️ Eksikler oluşturuldu ama ayarlar kaydedilemedi, sebebi ayar ekranında."

        await whisper(interaction, "Şunlar oluşturulacak, ayarlar kaydedilecek ve panel konacak:\n" + "\n".join(shown), view=ConfirmView("Kur", action))

    async def create_missing(self, values):
        """Boş alanları oluşturur, kimliklerini values'a yazar."""
        guild = self.guild
        if not values["role_id"]:
            # herkesten bahsedemeyen bot rolü ancak etiketlenebilirse bildirim gönderebilir
            role = await guild.create_role(name=NAMES["role_id"], mentionable=not guild.me.guild_permissions.mention_everyone)
            values["role_id"] = role.id
            for _ in range(20):  # rol, Discord olayı gelince önbelleğe girer
                if guild.get_role(role.id):
                    break
                await asyncio.sleep(0.25)
        fresh = lambda field: {target: discord.PermissionOverwrite(**perms) for target, perms in wanted_overwrites(guild, field, values)}
        if not values["category_id"]:
            values["category_id"] = (await guild.create_category(NAMES["category_id"], overwrites=fresh("category_id"))).id
        category = guild.get_channel(values["category_id"])  # yazı kanalları da oyun odalarıyla aynı kategoride durur
        for field in CREATE_ORDER[2:]:
            if not values[field]:
                values[field] = (await guild.create_text_channel(NAMES[field], category=category, overwrites=fresh(field))).id

    def fix_plan(self, user, values):
        """(engel, değişiklikler)"""
        if problem := self.problem(user, values):
            return problem, []
        channels = [self.guild.get_channel(values[f]) for f in LAYOUT]
        # /setup izni verilen biri, kendi yönetemediği bir kanalı herkese açamasın
        if denied := [c.mention for c in channels if not c.permissions_for(user).manage_channels]:
            return f"Bu kanallarda **Kanalı Yönet** iznin yok: {', '.join(denied)}", []
        if hidden := [c.mention for c in channels if not c.permissions_for(self.guild.me).view_channel]:
            return (f"Bot şu kanalları göremediği için düzenleyemez: {', '.join(hidden)}\nBot rolüne orada "
                    "**Kanalı Görüntüle** ver ya da alanı boşaltıp **Eksikleri otomatik kur**'a bas."), []
        return None, overwrite_changes(self.guild, values)

    async def fix(self, interaction):
        await interaction.response.defer()
        if self.stale(interaction.client):
            return await whisper(interaction, STALE)
        if await self.refuse(interaction):
            return
        values, store = dict(self.values), interaction.client.store
        bot, guild_id, rev = interaction.client, self.guild.id, self.rev
        problem, shown = self.fix_plan(interaction.user, values)
        if problem := problem or self.role_locked(store, values):
            return await whisper(interaction, problem)
        if not shown:
            return await whisper(interaction, "İzinler zaten doğru." + self.mod_note(values))
        key = lambda changes: [(channel.id, target.id, overwrite, text) for channel, target, overwrite, text in changes]

        async def action(inter):
            async with bot.setup_locks[guild_id]:
                problem, changes = self.fix_plan(inter.user, values)
                if (inter.user.id != self.user_id or self.values != values or self.rev != rev or self.stale(bot)
                        or problem or key(changes) != key(shown) or self.lacks()):
                    return CHANGED
                if problem := self.role_locked(store, values):
                    return problem
                self.claim(bot)
                failed = []
                for channel, target, overwrite, _ in changes:
                    try:
                        await channel.set_permissions(target, overwrite=overwrite)
                    except discord.HTTPException as e:
                        print(f"İzin değiştirilemedi ({channel.id}, {target}): {e}")
                        failed.append(f"- {channel.mention} · {target.name}")
                await asyncio.sleep(2)  # yeni izinler önbelleğe olaylarla gelir, denetim eskiye bakmasın
                saved, _ = await self.finish(interaction, inter.user, values,
                                             "\n⚠️ Değiştirilemeyen izinler:\n" + "\n".join(failed) if failed else "")
            return "Bitti, sonuç ayar ekranında." if saved else "⚠️ Ayarlar kaydedilemedi, sebebi ayar ekranında."

        await whisper(interaction, "Şu izinler değişecek, sonra ayarlar kaydedilecek:\n" + short_list([c[3] for c in shown], unit="değişiklik")
                      + self.mod_note(values), view=ConfirmView("İzinleri düzelt", action))


class Bot(discord.Client):
    def __init__(self, store):
        super().__init__(intents=discord.Intents(guilds=True, voice_states=True), allowed_mentions=discord.AllowedMentions.none())
        self.tree = app_commands.CommandTree(self)
        self.store = store
        self.locks = collections.defaultdict(asyncio.Lock)  # oyun -> duyurusunu düzenleme sırası
        self.setup_locks = collections.defaultdict(asyncio.Lock)  # sunucu -> kurulum sırası
        self.setup_revs = collections.Counter()  # sunucu -> kurulum sayısı: önizlemeden sonra değiştiyse onay geçersiz
        self.next_access_check = 0
        self.room_notes = {}  # oda ya da ('oyun', no) -> (sunucu, yöneticiye /setup'ta gösterilecek sorun)

    async def setup_hook(self):
        self.store.delete_unsent()
        # custom_id'ler sabit olduğu için eski mesajların butonları yeniden başlatınca da çalışır
        self.add_view(PanelView())
        self.add_view(GameView())
        await self.tree.sync()
        self.tick.start()

    async def on_ready(self):
        print(f"{self.user} hazır.")

    def message(self, game):
        return self.get_partial_messageable(game["channel_id"], guild_id=game["guild_id"]).get_partial_message(game["message_id"])

    async def refresh(self, game_id):
        """Duyuruyu güncel sayıyla yazar. Başarılıysa ya da duyuru elle silinmişse True."""
        async with self.locks[game_id]:  # eski sayı yeninin üstüne yazılmasın
            game = self.store.game(game_id)
            if game is None or game["closing"]:
                return True
            try:
                await self.message(game).edit(embed=game_embed(game, self.store.count(game_id), time.time()))
            except discord.NotFound:
                pass
            except discord.HTTPException as e:
                print(f"Duyuru güncellenemedi ({game_id}): {e}")
                return False
            return True

    async def leave(self, game_id, user_id):
        result = self.store.leave(game_id, user_id)
        if result == "ok":
            await self.sync_rooms(game_id)
            await self.refresh(game_id)
        elif result == "empty":
            await self.close_game(game_id)
        return result

    async def close_game(self, game_id):
        """Kapanıyor işaretli oyunun duyurusunu, odalarını ve kaydını siler. Olmazsa kayıt kalır, tick tekrar dener."""
        async with self.locks[game_id]:
            game = self.store.game(game_id)
            if game is not None:
                try:
                    await self.message(game).delete()
                except discord.NotFound:
                    pass  # elle silinmiş
                except discord.HTTPException as e:
                    print(f"Duyuru silinemedi, tekrar denenecek ({game_id}): {e}")
                    return False
                if not await self.delete_rooms(game):
                    return False
                self.store.delete(game_id)
        self.room_notes.pop(("oyun", game_id), None)
        self.locks.pop(game_id, None)
        return True

    async def delete_rooms(self, game):
        guild = self.get_guild(game["guild_id"])
        if guild is None or guild.unavailable:
            return not (game["text_id"] or game["voice_id"])  # kanallar şu an görülemiyor, sonra denenecek
        for column in ("text_id", "voice_id"):
            try:
                channel = await self.own_room(guild, game, column)
                if channel:
                    await channel.delete(reason="Oyun kapandı")
            except RoomProblem as e:
                print(f"Oda silinmedi: {e}")  # yöneticiye bırakılır, oyunun kapanışını durdurmaz
                self.room_notes[game[column]] = (guild.id, f"{e} Oyun kapandı, odayı elle silmelisin.")
            except discord.NotFound:
                pass  # hiç açılmamış ya da elle silinmiş
            except discord.HTTPException as e:
                print(f"Oda silinemedi, tekrar denenecek ({game[column]}): {e}")
                return False
        return True

    async def own_room(self, guild, game, column):
        """find_room gibi, ama kayıtlı kategoride olmayan odayı da reddeder: izin değiştirmeden ve silmeden önce kullanılır."""
        channel = await find_room(guild, game, column)
        if channel and channel.category_id != game["category_id"]:
            raise RoomProblem(f"{game['name']}: <#{channel.id}> başka kategoriye taşınmış, bot ona dokunmuyor.")
        return channel

    async def sync_rooms(self, game_id):
        """Eksik ya da silinmiş odaları açar, erişimi katılımcılarla eşitler, başlangıcı bildirir. İki oda da doğrulandıysa True.
        Hata olursa tick tekrar dener. Bildirim hatası odaları geçersiz saydırmaz."""
        async with self.locks[game_id]:
            game = self.store.game(game_id)
            if game is None or game["closing"]:
                return False
            guild = self.get_guild(game["guild_id"])
            if guild is None or guild.unavailable:
                return False
            try:
                rooms, errors = {}, []
                for column in ("text_id", "voice_id"):
                    try:
                        rooms[column] = await self.own_room(guild, game, column)
                    except Exception as e:
                        errors.append(e)
                verified = not errors
                # önce var olan odalar: öteki odadaki sorun ayrılanın buradaki erişimini açık bırakmasın
                try:
                    await self.sync_access(guild, game, [room for room in rooms.values() if room])
                except RoomProblem as e:
                    errors.append(e)
                if verified and None in rooms.values():
                    try:
                        rooms["text_id"], rooms["voice_id"] = await self.create_rooms(guild, game, rooms["text_id"], rooms["voice_id"])
                    except Exception as e:
                        errors.append(e if isinstance(e, RoomProblem) else RoomProblem(f"{game['name']}: eksik oda açılamadı ({e!r})"))
                if errors:
                    raise errors[0] if len(errors) == 1 else RoomProblem(" · ".join(str(e) for e in errors))
            except Exception as e:  # ağ hataları dahil
                print(f"Oyun odaları hazırlanamadı, tekrar denenecek ({game_id}): {e!r}")
                reason = str(e) if isinstance(e, RoomProblem) else f"{game['name']}: odalar hazırlanamadı ({e})"
                self.room_notes["oyun", game_id] = (guild.id, reason)
                return False
            self.room_notes.pop(("oyun", game_id), None)
            try:
                await self.notify_start(game, rooms["text_id"])
            except Exception as e:
                print(f"Başlangıç bildirilemedi, tekrar denenecek ({game_id}): {e!r}")
            return True

    async def create_rooms(self, guild, game, text, voice):
        """Verilmeyen odayı açar, olana dokunmaz; (metin, ses) döndürür."""
        settings = self.store.settings(guild.id)
        category = guild.get_channel(game["category_id"] or settings["category_id"])
        mine = guild.me.guild_permissions
        # erişim ayarlanamayacaksa oda hiç açılmaz: herkese açık kalmasın
        if not isinstance(category, discord.CategoryChannel) or not (mine.manage_channels and mine.manage_roles):
            raise RoomProblem(f"{game['name']}: oda kategorisi bulunamadı ya da botta Kanalları Yönet / Rolleri Yönet izni yok")
        give = lambda perms: discord.PermissionOverwrite(**{p: v for p, v in perms.items() if getattr(mine, p)})
        overwrites = {guild.default_role: discord.PermissionOverwrite(view_channel=False), guild.self_role or guild.me: give(ROOM_BOT)}
        mod = guild.get_role(settings["mod_role_id"] or 0)
        if mod:
            overwrites[mod] = give(ROOM_MOD)
        for user_id in self.store.members(game["id"]):
            overwrites[discord.Object(user_id, type=discord.Member)] = give(ROOM_PLAYER)
        try:
            owner = (await guild.fetch_member(game["owner_id"])).display_name
        except discord.NotFound:
            owner = "oyuncu"
        text_name, voice_name = room_names(owner, game["name"])
        if game["text_id"] or game["voice_id"]:  # açık odalardan biri silinmiş: içindekilere dönmeleri için süre tanınır
            check = game["next_check"] or game["starts_at"] + LIFETIME
            self.store.set_next_check(game["id"], max(check, int(time.time()) + EXTEND))
        if text is None:
            text = await guild.create_text_channel(text_name, category=category, overwrites=overwrites)
            self.store.set_room(game["id"], "text_id", text.id, category.id)
            try:
                await text.send(f"**{title(game)}** için özel oda. Yalnızca katılanlar{' ve sunucu yönetimi' if mod else ''} görür.\n"
                                "Oyun başladıktan 2 saat sonra, seste kimse yoksa ve son 30 dakikada buraya yazılmadıysa oyun kapanır.\n"
                                "Oyun kapanınca bu oda, ses odası ve bütün mesajlar **silinir**.")
            except discord.HTTPException as e:
                print(f"Oda mesajı gönderilemedi: {e}")
        if voice is None:
            voice = await guild.create_voice_channel(voice_name, category=category, overwrites=overwrites)
            self.store.set_room(game["id"], "voice_id", voice.id, category.id)
        return text, voice

    async def sync_access(self, guild, game, rooms):
        """Odalardaki kişisel izinleri katılımcılarla eşitler. Bir yöneticinin kapattığı (⛔) izin açılmaz ve ayrılınca da
        saklanır, yoksa çıkıp yeniden giren kısıtlamadan kurtulurdu. Bir oda ya da kişideki hata ötekileri engellemez;
        hepsi denendikten sonra RoomProblem ile bildirilir."""
        failed = []
        wanted = set(self.store.members(game["id"]))
        mine = guild.me.guild_permissions
        grant = [p for p in ROOM_PLAYER if getattr(mine, p)]
        for channel in rooms:
            current = {t.id: o for t, o in channel.overwrites.items()
                       if not (isinstance(t, discord.Role) or getattr(t, "type", None) is discord.Role)}
            for user_id in (wanted | set(current)) - {self.user.id}:
                old = current.get(user_id, discord.PermissionOverwrite())
                if user_id in wanted:
                    new = discord.PermissionOverwrite.from_pair(*old.pair())
                    new.update(**{p: True for p in grant if getattr(old, p) is None})
                else:
                    new = discord.PermissionOverwrite(**{p: False for p, v in old if v is False})
                if new == old:
                    continue
                try:
                    await channel.set_permissions(await self.fetch_user(user_id), overwrite=None if new.is_empty() else new)
                except Exception as e:  # ağ hataları dahil
                    print(f"Oda izni ayarlanamadı (sunucu {guild.id}, oyun {game['id']}, oda {channel.id}, kullanıcı {user_id}): {e!r}")
                    failed.append(f"<#{channel.id}> odasında <@{user_id}> için {'izin verilemedi' if user_id in wanted else 'erişim kaldırılamadı'}")
        if failed:
            more = f" ve {len(failed) - 5} işlem daha" if len(failed) > 5 else ""
            raise RoomProblem(f"{game['name']}: {', '.join(failed[:5])}{more}. Botun odadaki izinlerine bak.")

    async def access_problem(self, guild, game, member):
        """Üyenin odalarda gerçekten kullanamadığı izinler; hepsi açıksa None. Discord'dan güncel okunur, önbellek geriden gelir."""
        lines = []
        try:
            for column, needed in (("text_id", ("view_channel", "read_message_history", "send_messages")),
                                   ("voice_id", ("view_channel", "connect", "speak"))):
                perms = (await guild.fetch_channel(game[column])).permissions_for(member)
                if closed := [PERM_LABELS[p] for p in needed if not getattr(perms, p)]:
                    lines.append(f"{'metin' if column == 'text_id' else 'ses'} odasında {', '.join(closed)}")
        except Exception as e:  # ağ hataları dahil
            print(f"Oda erişimi doğrulanamadı ({game['id']}, {member.id}): {e!r}")
            return "odalara erişimin doğrulanamadı"
        return f"sana kapalı izinler var: {'; '.join(lines)}" if lines else None

    async def rooms_for(self, game_id, member):
        """Odaları hazırlar ve bu üyeye gösterilecek cevabı döndürür."""
        ready = await self.sync_rooms(game_id)
        game = self.store.game(game_id)
        problem = await self.access_problem(self.get_guild(game["guild_id"]), game, member) if ready and game else None
        return rooms_text(game, ready, problem)

    async def notify_start(self, game, channel):
        """Başlangıcı bildirir ve gönderim başarılıysa kaydeder. Bot tam gönderimle kayıt arasında kapanırsa
        yeniden başlayınca ikinci bir bildirim gider: hiç gitmemesindense bu tercih edildi."""
        if game["notified"] or game["starts_at"] > time.time():
            return
        mentions = " ".join(f"<@{u}>" for u in self.store.members(game["id"])[:80])  # mesaj sınırına sığan kadar
        await channel.send(f"🎮 **{title(game)}** başladı! {mentions}", allowed_mentions=discord.AllowedMentions(users=True))
        self.store.set_notified(game["id"], 1)

    async def drop_absent(self):
        """Sunucudan ayrılan ya da oyun rolü başka yoldan alınan kişileri oyunlardan çıkarır."""
        checked = {}
        for game in self.store.announced():
            guild = self.get_guild(game["guild_id"])
            settings = self.store.settings(game["guild_id"])
            if game["closing"] or guild is None or guild.unavailable or guild.get_role(settings["role_id"]) is None:
                continue  # rolün kendisi silinmişse herkes çıkarılmasın
            for user_id in self.store.members(game["id"]):
                key = (guild.id, user_id)
                if key not in checked:
                    try:
                        checked[key] = has_role(await guild.fetch_member(user_id), settings)
                    except discord.NotFound:
                        checked[key] = False
                    except discord.HTTPException as e:
                        print(f"Üye denetlenemedi ({user_id}): {e}")
                        checked[key] = True
                if not checked[key]:
                    await self.leave(game["id"], user_id)

    async def apply_settings(self, guild, values):
        """Ayarları kaydeder, paneli aynı mesajda günceller ya da yeni kanala taşır. Panel hazırsa True.
        setup_locks tutulurken çağrılır."""
        old = self.store.settings(guild.id)
        self.store.save_settings(guild.id, values)
        embed = discord.Embed(title="🎮 Oyun Rolü", color=discord.Color.blurple(), description=(
            f"Oyunlara katılmak için rolü al. Duyurular <#{values['announce_channel_id']}> kanalında. "
            f"<#{values['chat_channel_id']}> kanalında `/oyun` yazarak sen de oyun açabilirsin."))
        channel = guild.get_channel(values["panel_channel_id"])
        old_message = None
        if old and old["panel_message_id"]:
            old_message = self.get_partial_messageable(old["panel_channel_id"], guild_id=guild.id).get_partial_message(old["panel_message_id"])
        try:
            if old_message and old["panel_channel_id"] == channel.id:
                try:
                    await old_message.edit(embed=embed, view=PanelView())
                    return True
                except discord.NotFound:
                    old_message = None  # elle silinmiş: yenisi gönderilir
            message = await channel.send(embed=embed, view=PanelView())
        except discord.HTTPException as e:
            print(f"Panel gönderilemedi: {e}")
            if old and old["panel_channel_id"] != channel.id:  # eski panel eski kanalda kaldı, yeni kanalda aranmasın
                self.store.set_panel(guild.id, None)
            return False
        self.store.set_panel(guild.id, message.id)
        if old_message:
            try:
                await old_message.delete()
            except discord.HTTPException as e:
                print(f"Eski panel silinemedi: {e}")
        return True

    async def expired(self, guild, game, now):
        """Kapanış kontrolü geldiyse ve odalar hareketsizse True; hareket varsa sıradaki kontrolü 30 dakika öteler.
        Hareket okunamazsa hata tick'e gider: oyun kapanmaz, sonraki turda yeniden bakılır."""
        check = game["next_check"] or game["starts_at"] + LIFETIME
        if check > now:
            return False
        if not await is_active(guild, game, check - EXTEND):
            return True
        self.store.set_next_check(game["id"], check + EXTEND * ((now - check) // EXTEND + 1))  # bot kapalıyken kaçan kontroller atlanır
        return False

    @tasks.loop(seconds=15)
    async def tick(self):
        now = int(time.time())
        for game in self.store.announced():
            guild = self.get_guild(game["guild_id"])
            if guild is None or guild.unavailable:
                continue  # sunucuya şu an erişilemiyor
            try:
                if not game["closing"]:
                    if not game["started"] and game["starts_at"] <= now and await self.refresh(game["id"]):
                        self.store.mark_started(game["id"])
                    ready = await self.sync_rooms(game["id"])  # önce odalar: eksik oda hareketsizlik sayılmasın
                    game = self.store.game(game["id"])
                    if game is None or (not ready and (game["text_id"] or game["voice_id"])):
                        continue  # odalar doğrulanamadı: kapanış ertelenir (hiç oda açılamadıysa hareket de olamaz)
                    if not await self.expired(guild, game, now):
                        continue
                    self.store.mark_closing(game["id"])
                await self.close_game(game["id"])
            except Exception as e:  # bir oyundaki hata öteki sunucuların işini durdurmasın
                print(f"Oyun işlenemedi, tekrar denenecek ({game['id']}): {e!r}")
        if now >= self.next_access_check:
            self.next_access_check = now + ACCESS_CHECK
            try:
                await self.drop_absent()
            except Exception as e:
                print(f"Üyeler denetlenemedi, tekrar denenecek: {e!r}")

    @tick.before_loop
    async def before_tick(self):
        await self.wait_until_ready()


def short_list(lines, limit=1500, unit="oyun"):
    """Satırları mesaj sınırına sığacak kadar birleştirir."""
    text, shown = "", 0
    for line in lines:
        if len(text) + len(line) > limit:
            break
        text, shown = f"{text}{line}\n", shown + 1
    return text + (f"… ve {len(lines) - shown} {unit} daha" if shown < len(lines) else "")


@app_commands.command(name="setup", description="Oyun botunun kanal ve rol ayarları")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)  # başka kişilere Sunucu Ayarları > Entegrasyonlar'dan açılır
async def setup(interaction: discord.Interaction):
    saved = interaction.client.store.settings(interaction.guild_id)
    values = {f: (saved[f] if saved else 0) or 0 for f in ALL_FIELDS}
    view = SetupView(interaction.guild, interaction.user.id, values, interaction.client.setup_revs[interaction.guild_id])
    notes = [text for guild_id, text in interaction.client.room_notes.values() if guild_id == interaction.guild_id]
    if notes:
        view.build("⚠️ **Oyun odası sorunları:**\n" + short_list([f"- {n}" for n in notes], unit="sorun"))
    await interaction.response.send_message(view=view, ephemeral=True)


async def allowed_here(interaction, *fields):
    """Komut ayarlı kanallardan birindeyse ayarlar; değilse kullanıcıya söyler ve None döndürür."""
    settings = interaction.client.store.settings(interaction.guild_id)
    if settings is None:
        await whisper(interaction, "Bot henüz kurulmadı. Bir yetkili `/setup` yazmalı.")
        return None
    if interaction.channel_id not in [settings[f] for f in fields]:
        await whisper(interaction, f"Bu komut yalnızca şurada çalışır: {', '.join(f'<#{settings[f]}>' for f in fields)}")
        return None
    return settings


@app_commands.command(name="oyun", description="Oyun duyurusu açar")
@app_commands.guild_only()
@app_commands.describe(oyun="Oyunun adı", saat="Türkiye saati, ör. 21:00. Boşsa oyun hemen başlar",
                       tarih="Gün.ay.yıl, ör. 31.12.2026. Boşsa bugün", kontenjan="Sen dahil en fazla kaç kişi. Boşsa sınırsız")
async def oyun(interaction: discord.Interaction, oyun: app_commands.Range[str, 1, 100], saat: str | None = None,
               tarih: str | None = None, kontenjan: app_commands.Range[int, 1, 1000] | None = None):
    # duyuru kanalında yazma kapalı olduğu için Discord üyelere orada komut kutusu göstermez: komut sohbetten verilir
    if (settings := await allowed_here(interaction, "chat_channel_id", "announce_channel_id")) is None:
        return
    if not has_role(interaction.user, settings):
        return await whisper(interaction, f"Önce <#{settings['panel_channel_id']}> kanalından oyun rolü almalısın.")
    name = " ".join(oyun.split())
    if not name:
        return await whisper(interaction, "Oyunun adını yaz.")
    channel = interaction.guild.get_channel(settings["announce_channel_id"])
    if channel is None:
        return await whisper(interaction, "Duyuru kanalı bulunamadı. Bir yetkili `/setup` ile yeniden seçmeli.")
    now = time.time()
    try:
        starts = resolve_start(tarih, saat, now)
    except ValueError as e:
        return await whisper(interaction, str(e))
    bot, store = interaction.client, interaction.client.store
    game_id = store.create(interaction.guild_id, interaction.user.id, name, kontenjan, starts, channel.id, now)
    if game_id is None:
        return await whisper(interaction, "Zaten 2 açık oyunun var. Yenisi için birini `/iptal` ile kapat.")
    try:
        await interaction.response.defer(ephemeral=True)
        message = await channel.send(
            f"<@&{settings['role_id']}> yeni oyun!", embed=game_embed(store.game(game_id), 1, now), view=GameView(),
            allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=[discord.Object(settings["role_id"])]))
    except Exception as e:  # ağ hatası dahil: duyurusuz kayıt açık oyun hakkını doldurmasın
        store.delete(game_id)
        print(f"Duyuru gönderilemedi: {e!r}")
        return await whisper(interaction, "Duyuruyu gönderemedim, yetkililer `/setup` ile botun izinlerine baksın.")
    store.set_message(game_id, message.id)
    rooms = await bot.rooms_for(game_id, interaction.user)
    await whisper(interaction, f"Oyunun <#{channel.id}> kanalında açıldı, sen de katıldın. {rooms}\nKapatmak için `/iptal` yaz.")


@app_commands.command(name="oyunlar", description="Açık oyunları gösterir")
@app_commands.guild_only()
async def oyunlar(interaction: discord.Interaction):
    if await allowed_here(interaction, "announce_channel_id", "chat_channel_id") is None:
        return
    store, now = interaction.client.store, time.time()
    lines = [f"- [{title(g)}](https://discord.com/channels/{g['guild_id']}/{g['channel_id']}/{g['message_id']}) · "
             f"{people(g, store.count(g['id']))} kişi · " + (f"<t:{g['starts_at']}:f>" if g["starts_at"] > now else "devam ediyor")
             for g in store.open_games(interaction.guild_id) if g["message_id"]]
    await whisper(interaction, short_list(lines) or "Şu an açık oyun yok.")


@app_commands.command(name="iptal", description="Açtığın bir oyunu kapatır")
@app_commands.guild_only()
async def iptal(interaction: discord.Interaction):
    if await allowed_here(interaction, "announce_channel_id", "chat_channel_id") is None:
        return
    games = [g for g in interaction.client.store.owned(interaction.guild_id, interaction.user.id) if g["message_id"]]
    if not games:
        return await whisper(interaction, "Açık oyunun yok.")
    await whisper(interaction, "Hangi oyunu iptal etmek istiyorsun?", view=CancelView(games))


def make_bot(path):
    bot = Bot(Store(path))
    for command in (setup, oyun, oyunlar, iptal):
        bot.tree.add_command(command)
    return bot


if __name__ == "__main__":
    path = db_path()
    print(f"Kayıtlar: {path}")
    make_bot(path).run(read_token())
