"""Oyun kanalı botu: butonla oyun permi verir, /oyun ile duyuru açar."""
import os, re, time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import tasks

ROLE = "gamers"          # butonun verdiği, duyuruda etiketlenen ve /oyun için gereken rol
COOLDOWN = 10 * 60       # aynı kişinin iki duyurusu arasındaki en az süre (saniye)
JOIN = "✅"              # duyuruya katılma emojisi
PANEL_ID = "oyun:perm"   # değişirse eski paneller tanınmaz
TZ = ZoneInfo("Europe/Istanbul")
HERE = Path(__file__).parent


def parse_time(tarih, saat):
    """'12.12.2026', '21:00' -> Türkiye saatiyle datetime; biçim yanlışsa ValueError."""
    return datetime.strptime(f"{tarih.strip()} {saat.strip()}", "%d.%m.%Y %H:%M").replace(tzinfo=TZ)


def announcement(role, user, oyun, starts):
    return (f"Dikkat {role}! {user} bir **{oyun}** oyunu açıyor: {starts:%d.%m.%Y}, saat {starts:%H:%M}.\n"
            f"Katılmak için {JOIN} emojisine bas, vazgeçersen tekrar bas.")


def start_of(text):
    """Duyuru metnindeki oyun zamanı; mesaj duyuru değilse None. announcement() ile aynı biçimi bekler."""
    # yalnızca metnin sonundaki zaman: oyun adına yazılmış sahte tarih sayılmaz
    m = re.search(r"(\d\d\.\d\d\.\d{4}), saat (\d\d:\d\d)\.\nKatılmak[^\n]*\Z", text)
    try:
        return parse_time(*m.groups()) if m else None
    except ValueError:
        return None


def is_panel(message):
    return any(getattr(c, "custom_id", None) == PANEL_ID for row in message.components for c in getattr(row, "children", []))


def read_token():
    """Barındırma sitesinde DISCORD_TOKEN, yerelde token.txt."""
    file = HERE / "token.txt"
    token = os.environ.get("DISCORD_TOKEN", "").strip() or (file.read_text().strip() if file.exists() else "")
    if not token:
        raise SystemExit("Token yok: DISCORD_TOKEN ortam değişkenini ayarla ya da token.txt dosyasına yaz.")
    return token


def gamer_role(guild):
    return discord.utils.get(guild.roles, name=ROLE)


async def whisper(interaction, text):
    await interaction.response.send_message(text, ephemeral=True)


class PanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Oyun permi al", emoji="🎮", style=discord.ButtonStyle.success, custom_id=PANEL_ID)
    async def perm(self, interaction, button):
        role = gamer_role(interaction.guild)
        if role is None:
            return await whisper(interaction, f"`{ROLE}` rolü bulunamadı, yetkililere haber ver.")
        if role in interaction.user.roles:
            return await whisper(interaction, "Oyun permin zaten var.")
        try:
            await interaction.user.add_roles(role)
        except discord.Forbidden:
            return await whisper(interaction, f"Rolü veremedim: botun rolü `{ROLE}` rolünün üstünde olmalı ve Rolleri Yönet yetkisi bulunmalı.")
        await whisper(interaction, "Oyun permin verildi. Artık `/oyun` ile duyuru açabilirsin.")


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents(guilds=True))
        self.tree = app_commands.CommandTree(self)
        self.panels = {}  # sunucu -> oyun kanalı; açılışta sabitlenmiş panelden bulunur
        self.last = {}  # kullanıcı -> son duyuru zamanı

    async def setup_hook(self):
        # custom_id sabit olduğu için eski panelin butonu yeniden başlatınca da çalışır
        self.add_view(PanelView())
        await self.tree.sync()
        self.cleanup.start()

    async def on_ready(self):
        print(f"{self.user} hazır.")

    async def find_panel(self, guild):
        """Botun sabitlenmiş en yeni panelinin bulunduğu kanal."""
        newest = 0
        for channel in guild.text_channels:
            try:
                async for m in channel.pins():
                    if m.author.id == self.user.id and is_panel(m) and m.id > newest:
                        newest, self.panels[guild.id] = m.id, channel.id
            except discord.Forbidden:
                pass  # bot bu kanalı göremiyor
            except discord.HTTPException as e:
                print(f"#{channel.name} sabitlenmişleri okunamadı: {e}")

    async def tend(self, message):
        """Saati gelen duyuruyu siler, açık duyurunun emoji sayısını doğru tutar."""
        if message.author.id != self.user.id or (starts := start_of(message.content)) is None:
            return
        if starts.timestamp() <= time.time():
            return await message.delete()
        reaction = discord.utils.get(message.reactions, emoji=JOIN)
        if reaction is None:
            await message.add_reaction(JOIN)  # son katılan da vazgeçti: basılacak emoji geri gelsin
        elif reaction.me and reaction.count > 1:
            await message.remove_reaction(JOIN, self.user)  # botunki sayılmasın

    @tasks.loop(seconds=15)
    async def cleanup(self):
        for channel_id in list(self.panels.values()):
            try:
                # shortcut: son 200 mesaja bakılır, kanalda serbest sohbet açılırsa artırılmalı
                async for message in self.get_partial_messageable(channel_id).history(limit=200):
                    try:
                        await self.tend(message)
                    except discord.NotFound:
                        pass  # o sırada elle silinmiş
                    except discord.HTTPException as e:  # bir duyurudaki hata ötekileri durdurmasın
                        print(f"Duyuru işlenemedi, tekrar denenecek: {e}")
            except discord.HTTPException as e:
                print(f"Duyurular denetlenemedi, tekrar denenecek: {e}")

    @cleanup.before_loop
    async def before_cleanup(self):
        await self.wait_until_ready()
        for guild in self.guilds:
            await self.find_panel(guild)


bot = Bot()


@bot.tree.command(name="panel", description="Oyun permi butonunu bu kanala koyar")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
async def panel(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    try:
        message = await interaction.channel.send(
            "**Oyun kanalına hoş geldin!**\n"
            "Oyun permi almak için aşağıdaki butona bas.\n"
            "Permi aldıktan sonra `/oyun` yazarak oyun duyurusu açabilirsin.", view=PanelView())
    except discord.Forbidden:
        return await interaction.followup.send("Bu kanala mesaj yazamıyorum, bota Mesaj Gönder yetkisi ver.")
    try:
        await message.pin()  # bot yeniden başlayınca oyun kanalını sabitlenmiş panelden bulur
    except discord.HTTPException:
        await message.delete()
        return await interaction.followup.send("Paneli sabitleyemedim, bota Mesajları Sabitle yetkisi ver ve tekrar dene.")
    bot.panels[interaction.guild_id] = interaction.channel_id
    await interaction.followup.send("Panel kuruldu.")


@bot.tree.command(name="oyun", description="Oyun duyurusu açar")
@app_commands.guild_only()
@app_commands.describe(oyun="Oyunun adı", tarih="Gün.ay.yıl, ör. 31.12.2026", saat="Türkiye saati, ör. 21:00")
async def oyun(interaction: discord.Interaction, oyun: app_commands.Range[str, 1, 100], tarih: str, saat: str):
    channel_id = bot.panels.get(interaction.guild_id)
    if channel_id is None:
        return await whisper(interaction, "Oyun kanalı bulunamadı. Bir yönetici oyun kanalında `/panel` yazmalı.")
    if channel_id != interaction.channel_id:
        return await whisper(interaction, f"Bu komut yalnızca <#{channel_id}> kanalında çalışır.")
    oyun = " ".join(oyun.split())  # satır sonları duyurunun biçimini bozmasın
    if not oyun:
        return await whisper(interaction, "Oyunun adını yaz.")
    role = gamer_role(interaction.guild)
    if role is None or role not in interaction.user.roles:
        return await whisper(interaction, "Önce sabit mesajdaki butondan oyun permi almalısın.")
    try:
        starts = parse_time(tarih, saat)
    except ValueError:
        return await whisper(interaction, "Tarih ya da saat hatalı. Örnek: tarih `31.12.2026`, saat `21:00`")
    if starts.timestamp() <= time.time():
        return await whisper(interaction, "Bu tarih geçmişte kalmış.")
    key = (interaction.guild_id, interaction.user.id)
    now = time.monotonic()
    if key in bot.last and (left := bot.last[key] + COOLDOWN - now) > 0:
        return await whisper(interaction, f"Yeni duyuru için {int(left // 60) + 1} dakika beklemelisin.")
    bot.last[key] = now  # gönderim beklerken ikinci komut geçmesin diye önce yazılır

    try:
        await interaction.response.defer(ephemeral=True)
        message = await interaction.channel.send(
            announcement(role.mention, interaction.user.mention, discord.utils.escape_markdown(oyun), starts),
            allowed_mentions=discord.AllowedMentions(everyone=False, users=[interaction.user], roles=[role]))
    except discord.HTTPException as e:
        del bot.last[key]
        print(f"Duyuru gönderilemedi: {e}")
        return await interaction.followup.send("Duyuruyu gönderemedim, botun bu kanalda Mesaj Gönder yetkisi olmalı.")
    try:
        await message.add_reaction(JOIN)
    except discord.HTTPException as e:
        print(f"Emoji eklenemedi: {e}")
        return await interaction.followup.send("Duyurun açıldı ama emoji ekleyemedim, bota Tepki Ekle yetkisi ver.")
    await interaction.followup.send("Duyurun açıldı.")


if __name__ == "__main__":
    bot.run(read_token())
