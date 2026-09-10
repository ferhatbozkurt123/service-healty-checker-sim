# 🛡️ Paymio Service Healthy Checker

[![Python Version](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![Framework](https://img.shields.io/badge/framework-FastAPI-009688.svg)](https://fastapi.tiangolo.com/)
[![Database](https://img.shields.io/badge/database-SQLite%20Async-003B57.svg)](https://www.sqlalchemy.org/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-6%20passed%20%7C%20100%25-brightgreen.svg)](tests/)

**Paymio Service Healthy Checker**, modern bulut altyapıları, mikroservisler, web sunucuları ve kritik veritabanı portları için geliştirilmiş; **SSH/Root yetkisi gerektirmeyen (Black-Box / Dışarıdan İzleme)**, yüksek performanslı, asenkron bir servis sağlık, gecikme (latency) izleme ve çok kanallı bildirim sistemidir.

> 🔗 **GitHub Deposu**: `https://github.com/ferhatbozkurt123/service-healty-checker-sim`  
> 📚 **Staj Proje Raporu & Jüri Savunma Rehberi**: Detaylı mimari şemalar ve jüri mülakat rehberi için **[STAJ_RAPORU.md](STAJ_RAPORU.md)** dokümanını inceleyebilirsiniz.

---

## 📋 İçindekiler

- [Öne Çıkan Özellikler](#-öne-çıkan-özellikler)
- [Neden Black-Box İzleme?](#-neden-black-box-izleme)
- [Sistem Mimarisi ve Akış Diyagramı](#-sistem-mimarisi-ve-akış-diyagramı)
- [Dizin Yapısı](#-dizin-yapısı)
- [Kurulum ve Hızlı Başlangıç](#-kurulum-ve-hızlı-başlangıç)
  - [Gereksinimler](#gereksinimler)
  - [Yerel Kurulum (Venv)](#yerel-kurulum-venv)
  - [Docker ile Çalıştırma](#docker-ile-çalıştırma)
- [Bildirim Kurulumu (Telegram & Discord)](#-bildirim-kurulumu-telegram--discord)
- [REST API ve CSV Raporu Uç Noktaları](#-rest-api-ve-csv-raporu-uç-noktaları)
- [Test ve Doğrulama](#-test-ve-doğrulama)
- [Özelleştirme ve Ayarlar](#-özelleştirme-ve-ayarlar)
- [Katkıda Bulunma ve Lisans](#-katkıda-bulunma-ve-lisans)

---

## 🚀 Öne Çıkan Özellikler

- 📊 **Canlı Yönetim Paneli (Dashboard)**:
  - Sunucuların **Aktif (Up)**, **Yavaş (Slow)** ve **Pasif (Down)** durumlarının anlık takibi.
  - Ortalama ICMP Ping gecikmesi ve HTTP **TTFB (Time-To-First-Byte)** metrikleri.
  - Chart.js ve TailwindCSS destekli, 10 saniyede bir otomatik yenilenen performans grafiği.
- 🔄 **Sıralı Turlama (Round-Robin) İzleme Motoru**:
  - İzlenen sunucular dairesel bir kuyrukta (**Circular Queue**) işlenir.
  - Tüm sunuculara aynı anda topluca istek atılmayarak ağda yük patlaması (bursting) önlenir.
  - Hedef sunucularda WAF, Fail2ban ve Rate-Limit engellerine takılmayı önleyen **Anti-Block** mimarisi.
- ⚡ **Asenkron Metrik Ölçüm Motoru (Python `asyncio` & `aiohttp`)**:
  - **ICMP Echo Ping**: Paket kaybı ve RTT (Round Trip Time) milisaniye ölçümü.
  - **TCP Port Socket Probing**: Servis portlarının (80, 443, 22, 3306, 5432 vb.) erişilebilirlik ve bağlantı süresi kontrolü.
  - **HTTP/HTTPS TTFB**: Özel `User-Agent: HealthCheckMonitor/1.0` başlığı ve Vhost Host desteği ile milisaniye bazlı ilk bayt süresi.
- 🔔 **Akıllı Çoklu Bildirim Motoru**:
  - **Telegram Bot** ve **Discord Webhook** entegrasyonu.
  - **Cooldown (Spam Önleme)**: Sorun devam ederken belirlenen aralıklarla tekrar uyarı gönderme.
  - **Düzeldi (Recovery) Bildirimi**: Servis normale döndüğünde otomatik yeşil durum mesajı.
- 💾 **Hafif & Verimli Veritabanı (Zero-Bloat & Auto-Purge)**:
  - Başarılı kontroller için veritabanında satır biriktirilmez (In-place update).
  - Yavaş/Hatalı olay logları 7 gün boyunca saklanır, saatlik arka plan görevi ile silinir ve `VACUUM` çalıştırılarak SQLite dosya boyutu küçük tutulur.
- 📥 **REST API ve CSV Rapor Export**:
  - Sistem verilerinin dış sistemlerle entegrasyonu için JSON REST API'leri.
  - Tüm sağlık ve gecikme verilerinin tek tıkla **CSV Raporu** olarak indirilebilmesi.

---

## 🔒 Neden Black-Box İzleme?

Paymio Service Healthy Checker, **Black-Box (Dışarıdan) İzleme** prensibiyle çalışır:
1. **Sıfır Yetki Maliyeti**: İzlenen sunucularda root/admin yetkisi, SSH anahtarı veya parola **gerekmez**.
2. **Gerçek Kullanıcı Deneyimi**: Ölçümler tamamen dış ağ üzerinden gerçekleştirildiği için kullanıcıların servise erişirken yaşadığı gerçek gecikmeyi (latency) ölçer.
3. **Kolay Yaygınlaştırma**: Yeni bir servis veya IP adresini sisteme eklemek sadece birkaç saniye sürer.

---

## 🏗️ Sistem Mimarisi ve Akış Diyagramı

```mermaid
graph TD
    A[Background Monitor Worker] -->|Round-Robin Kuyruğu| B(Sıradaki Sunucunun Seçilmesi)
    B --> C{Asenkron Kontrol Motoru}
    C -->|ICMP Packet| D[Ping Latency & Loss]
    C -->|TCP Socket| E[Port Connection Time]
    C -->|aiohttp GET| F[HTTP TTFB & Status Code]
    D & E & F --> G[Sonuç Değerlendirme Katmanı]
    G -->|In-Place Status Update| H[(SQLite - database.db)]
    G --> I{Olay & Cooldown Denetleyicisi}
    I -->|Yeni Hata / Recovery| J[Telegram Bot API]
    I -->|Yeni Hata / Recovery| K[Discord Webhook]
```

---

## 📁 Dizin Yapısı

```
paymio-service-healthy-checker/
├── main.py              # FastAPI web uygulaması, REST API uç noktaları & background worker
├── database.py           # SQLAlchemy async modelleri & Auto-Purge VACUUM görevi
├── checker.py             # Async ICMP ping, TCP port & HTTP TTFB kontrol motoru
├── notifier.py            # Telegram & Discord bildirim motoru (cooldown & recovery)
├── STAJ_RAPORU.md        # Staj Proje Raporu & Jüri Sunumu Savunma Rehberi
├── requirements.txt      # Proje bağımlılıkları (FastAPI, SQLAlchemy, Pytest vb.)
├── Dockerfile            # Container imaj yapılandırması
├── run.sh                # Hızlı başlatma betiği
├── tests/                # Otomatik test paketi
│   ├── test_checker.py   # Ağ kontrolörleri için birim testler
│   └── test_api.py       # REST API uç noktaları için entegrasyon testleri
├── templates/            # Jinja2 HTML şablonları
│   ├── base.html         # Ana düzen ve navigasyon
│   ├── index.html        # Canlı Dashboard ve grafikler
│   ├── servers.html      # Sunucu listesi ve yönetim
│   ├── server_form.html  # Sunucu ekleme/düzenleme formu
│   ├── settings.html     # Bildirim ve eşik ayarları paneli
│   └── logs.html         # Olay geçmişi ve hata kayıtları
└── static/               # Statik görsel ve CSS varlıkları
```

---

## 🛠️ Kurulum ve Hızlı Başlangıç

### Gereksinimler
- Python 3.10 veya üzeri
- `pip` ve `virtualenv`
- Linux, macOS veya Windows (WSL2 önerilir)

### Yerel Kurulum (Venv)

1. **Depoyu Klonlayın**:
   ```bash
   git clone https://github.com/ferhatbozkurt123/service-healty-checker-sim.git
   cd service-healty-checker-sim
   ```

2. **Sanal Ortamı Oluşturun ve Aktifleştirin**:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate  # Windows için: .venv\Scripts\activate
   ```

3. **Bağımlılıkları Yükleyin**:
   ```bash
   pip install -r requirements.txt
   ```

4. **Uygulamayı Başlatın**:
   ```bash
   uvicorn main:app --host 0.0.0.0 --port 8000 --reload
   ```

5. **Panele Erişin**:  
   Tarayıcınızdan **`http://localhost:8000`** adresine gidin.

---

### Docker ile Çalıştırma

Docker kullanarak sistemi kolayca ayağa kaldırabilirsiniz:

```bash
# Docker Imajını Derleyin
docker build -t paymio-healthy-checker .

# Container'ı Çalıştırın
docker run -d \
  --name paymio-checker \
  -p 8000:8000 \
  -v $(pwd)/data:/app/data \
  paymio-healthy-checker
```

---

## 🔔 Bildirim Kurulumu (Telegram & Discord)

### Telegram Bot Entegrasyonu
1. Telegram'da **[@BotFather](https://t.me/BotFather)** ile iletişime geçip yeni bir bot oluşturun ve `Bot Token` edinin.
2. Botunuzu bildirim almak istediğiniz kanala/gruba ekleyin veya doğrudan kendi kullanıcınızın `Chat ID` değerini öğrenin.
3. Web panelindeki **Ayarlar** sekmesinden token ve chat ID bilgilerini kaydedin. **"Telegram Test Mesajı"** butonu ile bağlantıyı doğrulayın.

### Discord Webhook Entegrasyonu
1. Discord sunucunuzda bildirimlerin düşeceği kanalın ayarlarından **Entegrasyonlar -> Webhook Oluştur** adımlarını takip edin.
2. Oluşturulan **Webhook URL** adresini kopyalayın.
3. Web panelindeki **Ayarlar** sekmesine yapıştırıp kaydedin ve **"Discord Test Mesajı"** butonu ile doğrulayın.

---

## 🔌 REST API ve CSV Raporu Uç Noktaları

Sistem, dış yazılımların ve izleme araçlarının entegrasyonu için JSON tabanlı bir REST API sunar:

| Metot | Uç Nokta | Açıklama |
| :--- | :--- | :--- |
| `GET` | `/api/v1/health` | Sistemin aktif çalışma durumunu döndürür. |
| `GET` | `/api/v1/servers` | Tanımlı tüm sunucuların liste ve konfigürasyonunu döndürür. |
| `GET` | `/api/v1/status` | Servislerin son durumlarını, milisaniye cinsinden gecikme metriklerini döndürür. |
| `GET` | `/api/v1/export/csv` | Tüm sağlık ve performans kayıtlarını içeren **CSV raporu** indirir. |

#### Örnek Sağlık Yanıtı (`GET /api/v1/health`):
```json
{
  "status": "ok",
  "timestamp": "2026-09-10T11:10:00.000000"
}
```

---

## 🧪 Test ve Doğrulama

Proje bünyesinde `pytest` ve `pytest-asyncio` ile hazırlanmış birim ve entegrasyon testleri bulunmaktadır.

Testleri çalıştırmak için:

```bash
PYTHONPATH=. .venv/bin/pytest tests/
```

**Test Kapsamı**:
- `test_check_tcp_port_success`: TCP Port erişilebilirlik ve zamanlama testleri.
- `test_check_tcp_port_failure`: Zaman aşımı ve erişilememe durum testleri.
- `test_run_checks_for_server`: Tam kontrol motoru iş akışı doğrulaması.
- `test_api_health`: `/api/v1/health` API uç noktası doğrulaması.
- `test_api_servers_and_status`: Sunucu ve durum listesi API uç noktaları.
- `test_api_export_csv`: CSV Raporu oluşturma ve header doğrulaması.

---

## ⚙️ Özelleştirme ve Ayarlar

Web panelindeki **Ayarlar** sekmesinden aşağıdaki parametreleri kod değiştirmeden dinamik olarak güncelleyebilirsiniz:

- **Bekleme Süresi (Check Interval)**: Sunucular arası geçiş süresi (varsayılan: 180 saniye).
- **TTFB Eşiği (ms)**: HTTP yanıt süresi bu değeri aşarsa servis **"Yavaş"** olarak işaretlenir.
- **Ping Eşiği (ms)**: Ping gecikmesi bu değeri aşarsa servis **"Yavaş"** olarak işaretlenir.
- **Paket Kaybı Eşiği (%)**: Paket kaybı bu oranı aşarsa servis **"Pasif"** kabul edilir.
- **Cooldown (Dakika)**: Devam eden arızalarda kaç dakikada bir tekrar bildirim gönderileceğini belirler.

---

## 📄 Katkıda Bulunma ve Lisans

Bu proje **MIT Lisansı** ile lisanslanmıştır. Detaylar için `LICENSE` dosyasına göz atabilirsiniz.

Katkıda bulunmak isterseniz lütfen bir **Issue** açın veya **Pull Request** gönderin.

---
<p align="center">  Paymio Service Healthy Checker ile altyapınız her zaman güvende ve yüksek performanslı! 🚀  </p>
