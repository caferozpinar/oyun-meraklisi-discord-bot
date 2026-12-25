# oyun-meraklisi-discord-bot

Discord oyun kanalını düzenleyen bot.

- `/panel` (yönetici): kanala **Oyun permi al** butonlu sabit mesajı koyar. Butona basan `gamers` rolünü alır.
- `/oyun oyun tarih saat`: `gamers` rolünü etiketleyen bir oyun duyurusu açar. Yalnızca panelin olduğu kanalda ve bu role sahip olanlarda çalışır.
- Duyurudaki ✅ emojisine basan katılır, tekrar basan vazgeçer. Emojinin yanındaki sayı katılan sayısıdır.
- Oyun saati gelince duyuru silinir.

Veritabanı yoktur, bütün bilgi Discord mesajlarında durur.

## Kurulum

1. [Developer Portal](https://discord.com/developers/applications)'da bot oluştur, token'ı `token.txt` dosyasına yaz
   ya da `DISCORD_TOKEN` ortam değişkenine koy.
2. Botu `bot` ve `applications.commands` kapsamlarıyla davet et. Gereken izinler: Kanalları Görüntüle, Mesaj Gönder,
   Mesaj Geçmişini Oku, Tepki Ekle, Rolleri Yönet, Mesajları Sabitle, Herkesten Bahset.
3. `gamers` rolünü oluştur, botun rolünü onun üstüne taşı.
4. Çalıştır ve oyun kanalında `/panel` yaz:

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python bot.py
```

Test: `.venv/bin/python test_bot.py`
