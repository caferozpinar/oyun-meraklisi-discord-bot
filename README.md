# oyun-meraklisi-discord-bot

Discord'da oyun duyurularını ve katılımı yöneten bot. Aynı bot birden çok sunucuda çalışır, her sunucunun ayarları ve
oyunları ayrıdır.

| Komut | İş |
| --- | --- |
| `/setup` | Oyun rolünü, üç kanalı ve oda kategorisini seçer, rol panelini kurar, eksik izinleri gösterir. |
| `/oyun oyun [saat] [tarih] [kontenjan]` | Sohbet kanalında kullanılır, duyuruyu duyuru kanalına koyar. Saat yoksa oyun hemen başlar, tarih yoksa bugün sayılır. |
| `/oyunlar` | Açık oyunları yalnızca sana gösterir. |
| `/iptal` | Açtığın bir oyunu onayla kapatır. |

- Duyurudaki **Katıl** ve **Ayrıl** butonlarıyla katılım yönetilir. Son kişi ayrılınca oyun kapanır.
- Bir kişinin aynı sunucuda en fazla 2 açık oyunu olabilir. Oyun en fazla 30 gün sonrasına kurulur.
- Her oyun için yalnızca katılanların (ve seçildiyse yönetim rolünün) gördüğü bir metin ve bir ses odası açılır. Oyun
  kapanınca odalar mesajlarıyla birlikte silinir.
- Sunucudan ayrılan ya da oyun rolü alınan kişi en geç 5 dakikada oyundan çıkarılır.
- Oyun başladıktan 2 saat sonra, seste kimse yoksa ve son 30 dakikada metin odasına yazılmadıysa kapanır. Hareket
  varsa 30 dakika uzar ve yeniden bakılır. Botlar sayılmaz.

## Kurulum

1. [Developer Portal](https://discord.com/developers/applications)'da bot oluştur, token'ı `token.txt` dosyasına yaz
   ya da `DISCORD_TOKEN` ortam değişkenine koy.
2. Botu `bot` ve `applications.commands` kapsamlarıyla davet et. Gereken izinler: Kanalları Görüntüle, Mesaj Gönder,
   Bağlantı Yerleştir, Mesaj Geçmişini Oku, Rolleri Yönet, Kanalları Yönet, Bağlan, Konuş. Duyuruda role bildirim gitmesi için rolü etiketlenebilir yap.
3. Rolü ve kanalları `/setup` içindeki **Eksikleri otomatik kur** oluşturur (botta **Kanalları Yönet** izni gerekir).
   Elle oluşturduysan botun rolünü oyun rolünün üstüne taşı, izinler için **İzinleri düzelt**'i kullan. **Yönetim rolü**
   seçilirse o role gizli kanalları görme, yazma, mesaj silme ve kanalı düzenleme izni verilir.
4. Çalıştır, sonra sunucuda `/setup` yaz:

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python bot.py
```

`/setup` için **Sunucuyu Yönet** izni gerekir. Başka birine açmak için: Sunucu Ayarları → Entegrasyonlar → bot → `/setup`.

Kayıtlar `oyun.db` dosyasındadır. `/data` klasörü varsa (FadeHost) orada, yoksa bot klasöründe durur.

Test: `.venv/bin/python test_bot.py`
