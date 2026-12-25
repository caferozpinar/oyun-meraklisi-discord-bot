"""Oyun kayıtları ve kuralları: Discord bağlantısı yok, hepsi test edilebilir. Zamanlar unix saniyesidir."""
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Istanbul")
MAX_DAYS = 30            # en uzak başlangıç
MAX_OPEN = 2             # bir kişinin aynı sunucudaki açık oyun sınırı
FIELDS = ("role_id", "panel_channel_id", "announce_channel_id", "chat_channel_id", "category_id")
ALL_FIELDS = (*FIELDS, "mod_role_id")  # yönetim rolü isteğe bağlı


def resolve_start(tarih, saat, now):
    """Komuttaki tarih ve saatten başlangıç zamanı. Uygun değilse kullanıcıya gösterilecek mesajla ValueError."""
    if not tarih and not saat:
        return int(now)
    if not saat:
        raise ValueError("Tarih yazdığında saati de yazmalısın. Örnek: saat `21:00`")
    today = datetime.fromtimestamp(now, TZ)
    try:
        starts = datetime.strptime(f"{(tarih or f'{today:%d.%m.%Y}').strip()} {saat.strip()}", "%d.%m.%Y %H:%M").replace(tzinfo=TZ)
    except ValueError:
        raise ValueError("Tarih ya da saat hatalı. Örnek: tarih `31.12.2026`, saat `21:00`") from None
    if starts <= today:
        raise ValueError("Bu zaman geçmişte kalmış.")
    if starts > today + timedelta(days=MAX_DAYS):
        raise ValueError(f"Oyun en fazla {MAX_DAYS} gün sonrasına kurulabilir.")
    return int(starts.timestamp())


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS settings(
                guild_id INTEGER PRIMARY KEY, role_id INTEGER, panel_channel_id INTEGER, announce_channel_id INTEGER,
                chat_channel_id INTEGER, category_id INTEGER, panel_message_id INTEGER, mod_role_id INTEGER);
            CREATE TABLE IF NOT EXISTS games(
                id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, owner_id INTEGER NOT NULL, name TEXT NOT NULL,
                quota INTEGER, starts_at INTEGER NOT NULL, channel_id INTEGER NOT NULL, message_id INTEGER,
                started INTEGER NOT NULL DEFAULT 0, closing INTEGER NOT NULL DEFAULT 0,
                text_id INTEGER, voice_id INTEGER, category_id INTEGER, notified INTEGER NOT NULL DEFAULT 0, next_check INTEGER);
            CREATE TABLE IF NOT EXISTS participants(
                game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE, user_id INTEGER NOT NULL,
                joined_at INTEGER NOT NULL, PRIMARY KEY(game_id, user_id));
        """)
        # önceki test sürümlerinin dosyasındaki eksik sütunlar
        for table, column in (("settings", "mod_role_id INTEGER"), ("games", "text_id INTEGER"), ("games", "voice_id INTEGER"),
                              ("games", "category_id INTEGER"), ("games", "notified INTEGER NOT NULL DEFAULT 0"),
                              ("games", "next_check INTEGER")):
            if column.split()[0] not in [c["name"] for c in self._all(f"PRAGMA table_info({table})")]:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")

    def _all(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def _one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    # ayarlar
    def settings(self, guild_id):
        return self._one("SELECT * FROM settings WHERE guild_id = ?", guild_id)

    def save_settings(self, guild_id, values):
        self.db.execute(
            f"INSERT INTO settings(guild_id, {', '.join(ALL_FIELDS)}) VALUES(?, ?, ?, ?, ?, ?, ?) "
            f"ON CONFLICT(guild_id) DO UPDATE SET {', '.join(f'{f} = excluded.{f}' for f in ALL_FIELDS)}",
            (guild_id, *(values.get(f) for f in ALL_FIELDS)))

    def set_panel(self, guild_id, message_id):
        self.db.execute("UPDATE settings SET panel_message_id = ? WHERE guild_id = ?", (message_id, guild_id))

    # oyunlar
    def create(self, guild_id, owner_id, name, quota, starts_at, channel_id, now):
        """Oyunu açar ve oluşturanı katar; kişi açık oyun sınırındaysa None."""
        if len(self.owned(guild_id, owner_id)) >= MAX_OPEN:
            return None
        game_id = self.db.execute(
            "INSERT INTO games(guild_id, owner_id, name, quota, starts_at, channel_id, started) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (guild_id, owner_id, name, quota, starts_at, channel_id, starts_at <= now)).lastrowid
        self.db.execute("INSERT INTO participants VALUES(?, ?, ?)", (game_id, owner_id, int(now)))
        return game_id

    def set_message(self, game_id, message_id):
        self.db.execute("UPDATE games SET message_id = ? WHERE id = ?", (message_id, game_id))

    def game(self, game_id):
        return self._one("SELECT * FROM games WHERE id = ?", game_id)

    def by_message(self, guild_id, message_id):
        """Duyurunun açık oyunu; kapanıyorsa None."""
        return self._one("SELECT * FROM games WHERE guild_id = ? AND message_id = ? AND NOT closing", guild_id, message_id)

    def open_games(self, guild_id):
        return self._all("SELECT * FROM games WHERE guild_id = ? AND NOT closing ORDER BY starts_at", guild_id)

    def owned(self, guild_id, user_id):
        return [g for g in self.open_games(guild_id) if g["owner_id"] == user_id]

    def joined(self, guild_id, user_id):
        return self._all("SELECT g.* FROM games g JOIN participants p ON p.game_id = g.id "
                         "WHERE g.guild_id = ? AND p.user_id = ? AND NOT g.closing ORDER BY g.starts_at", guild_id, user_id)

    def count(self, game_id):
        return self._one("SELECT COUNT(*) FROM participants WHERE game_id = ?", game_id)[0]

    def join(self, game_id, user_id, now):
        """'ok', 'already', 'full' ya da 'closed'."""
        game = self.game(game_id)
        if game is None or game["closing"]:
            return "closed"
        if self._one("SELECT 1 FROM participants WHERE game_id = ? AND user_id = ?", game_id, user_id):
            return "already"
        if game["quota"] and self.count(game_id) >= game["quota"]:
            return "full"
        self.db.execute("INSERT INTO participants VALUES(?, ?, ?)", (game_id, user_id, int(now)))
        return "ok"

    def leave(self, game_id, user_id):
        """'ok', 'absent' ya da son katılımcı ayrıldıysa 'empty' (oyun kapanıyor olarak işaretlenir)."""
        if not self.db.execute("DELETE FROM participants WHERE game_id = ? AND user_id = ?", (game_id, user_id)).rowcount:
            return "absent"
        if self.count(game_id):
            return "ok"
        self.mark_closing(game_id)
        return "empty"

    def members(self, game_id):
        return [r["user_id"] for r in self._all("SELECT user_id FROM participants WHERE game_id = ? ORDER BY joined_at", game_id)]

    def set_room(self, game_id, column, channel_id, category_id):
        """column: 'text_id' ya da 'voice_id'. Kategori, kapanışta doğru kanalın silindiğini denetlemek için saklanır."""
        self.db.execute(f"UPDATE games SET {column} = ?, category_id = ? WHERE id = ?", (channel_id, category_id, game_id))

    def set_next_check(self, game_id, value):
        """Uzatılan oyunun sıradaki kapanış kontrolü; boşsa ilk kontrol henüz yapılmamıştır."""
        self.db.execute("UPDATE games SET next_check = ? WHERE id = ?", (value, game_id))

    def set_notified(self, game_id, value):
        self.db.execute("UPDATE games SET notified = ? WHERE id = ?", (value, game_id))

    def mark_started(self, game_id):
        self.db.execute("UPDATE games SET started = 1 WHERE id = ?", (game_id,))

    def mark_closing(self, game_id):
        """Bundan sonra kimse katılamaz; duyuru silinince kayıt delete() ile kalkar."""
        self.db.execute("UPDATE games SET closing = 1 WHERE id = ?", (game_id,))

    def delete(self, game_id):
        self.db.execute("DELETE FROM games WHERE id = ?", (game_id,))

    def delete_unsent(self):
        """Bot tam duyuru gönderirken kapandıysa kalan yarım kayıtlar. Yalnızca açılışta çağrılır."""
        self.db.execute("DELETE FROM games WHERE message_id IS NULL")

    def announced(self):
        """Bütün sunucuların duyurusu gönderilmiş oyunları, kapanışı yarım kalanlar dahil."""
        return self._all("SELECT * FROM games WHERE message_id IS NOT NULL")
