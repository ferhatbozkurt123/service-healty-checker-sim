# Black-Box Servis Sağlık ve Gecikme İzleme Sistemi (Staj Proje Raporu)

## 📌 1. Proje Özeti
Bu proje; kurum ve kuruluşların sunucu ve ağ altyapısındaki servislerin (Web sunucuları, API'lar, veritabanı portları, ICMP erişimi) kesintisizliğini (Up/Down) ve performansını (Latency / TTFB) dışarıdan (**Black-Box / Kimlik Doğrulamasız**) izleyen, olası kesinti ve performans kayıplarında **Telegram Bot** ve **Discord Webhook** üzerinden anlık ve akıllı bildirimler gönderen yüksek performanslı bir izleme sistemidir.

Proje; modern **Python 3.10+**, **FastAPI**, **asyncio/aiohttp**, **SQLAlchemy Async ORM** ve **SQLite** teknolojileri kullanılarak asenkron yapıda geliştirilmiştir.

---

## 🎯 2. Projenin Amacı ve Kapsamı
- **Erişilebilirlik İzleme**: ICMP Ping, TCP Port bağlantısı ve HTTP/HTTPS yanıt kontrolleri.
- **Hız ve Performans Ölçümü**: Milisaniye cinsinden Ağ Gecikmesi (Ping latency) ve İlk Bayt Alma Süresi (**TTFB - Time to First Byte**).
- **Güvenli (Black-Box) Yaklaşım**: Hedef sistemlerde hiçbir agent, SSH, Root veya parola gerektirmeden tamamen pasif ağ ölçümleriyle analiz yapılması.
- **Yük ve Firewall Koruması (Round-Robin Motoru)**: Sunucuların dairesel kuyruk yapısıyla sırayla turlanması (hedef sunucularda rate-limit / WAF engeline takılmama).
- **Akıllı Bildirim & Cooldown**: Kesinti tespit edildiğinde Telegram/Discord bildirimleri, sorun devam ederken cooldown süresince spam önleme ve servis düzeldiğinde (**Recovery**) otomatik bilgi mesajı.
- **Hafif Veritabanı Yapısı (Zero-Bloat)**: Başarılı kontroller için log biriktirmeyip sadece anlık durumu güncelleme; hatalı logları ise 7 günde bir otomatik temizleyip `VACUUM` ile disk alanını koruma.
- **Raporlama & REST API**: JSON uç noktaları ve **CSV Rapor Dışa Aktarımı**.

---

## 💻 3. Kullanılan Teknolojiler ve Tercih Nedenleri

| Teknoloji | Kullanım Amacı | Tercih Nedeni |
| :--- | :--- | :--- |
| **Python 3.10+ & asyncio** | Asenkron Çekirdek & Ağ İşlemleri | Yüksek I/O beklemeli ağ isteklerinde (Network I/O bound) thread maliyeti olmadan binlerce bağlantıyı tek event loop ile yönetme. |
| **FastAPI & Uvicorn** | Web Yönetim Paneli ve REST API | Asenkron native desteği, yüksek işlem hızı ve otomatik OpenAPI dokümantasyonu. |
| **SQLAlchemy 2.0 (Async)** | Veritabanı ORM Katmanı | Asenkron SQLite (`aiosqlite`) entegrasyonu ile veritabanı işlemlerinde event loop'un kilitlenmesini engelleme. |
| **aiohttp** | Asenkron HTTP/HTTPS Kontrolü | Eşzamanlı HTTP isteklerini yüksek hızda gerçekleştirme ve TTFB süresini milisaniye hassasiyetinde ölçme. |
| **SQLite + Auto-Purge** | Veri Depolama | Harici veritabanı sunucusu kurulumu gerektirmeyen hafif yapı; saatlik temizlik görevi ile sınırsız büyümenin önüne geçilmesi. |
| **TailwindCSS & Chart.js** | Ön Yüz (UI) ve Canlı Grafikler | Modern, responsive arayüz ve 10 saniyede bir güncellenen canlı performans grafiği. |
| **Telegram & Discord API** | Çoklu Bildirim Entegrasyonu | Anlık olay uyarılarının mobil ve masaüstü platformlara gecikmesiz ulaştırılması. |
| **Pytest & Pytest-Asyncio** | Birim ve Entegrasyon Testleri | Kod kalitesinin ve API güvenilirliğinin otomatik testlerle doğrulanması. |

---

## 🏗️ 4. Sistem Mimarisi ve Çalışma Mantığı

```mermaid
graph TD
    A[Background Worker - Round Robin Loop] -->|Dairesel Kuyruk| B(Sıradaki Sunucu Seçimi)
    B --> C{Asenkron Kontrol Motoru}
    C -->|ICMP Echo| D[Ping Latency & Loss]
    C -->|TCP Socket| E[Port Connectivity]
    C -->|aiohttp GET| F[HTTP TTFB & Status]
    D & E & F --> G[Sonuç Değerlendirme]
    G --> H[SQLAlchemy Async ORM / SQLite]
    G --> I{Alert Evaluator & Cooldown}
    I -->|Yeni Hata veya Düzeldi| J[Telegram Bot API]
    I -->|Yeni Hata veya Düzeldi| K[Discord Webhook]
```

### 4.1. Sıralı Turlama (Round-Robin) Algoritması
Geleneksel izleme araçları tüm sunuculara aynı anda topluca istek atarak ağda anlık yük patlamalarına (burst load) ve hedef sunucu güvenlik duvarlarında (WAF/Fail2ban) engellenmelere yol açabilir. Projemizde sunucular dairesel bir kuyrukta (**Circular Queue**) işlenir. Her adımda yalnızca tek bir sunucu kontrol edilir, belirlenen bekleme süresi sonrasında bir sonraki sunucuya geçilir.

### 4.2. Black-Box (Dışarıdan) İzleme Metodu
Sistem, izlenen makinelere agent kurulmasını veya SSH/Root yetkisi verilmesini **gerektirmez**.
- **Ping Kontrolü**: Sistem `ping` komutu ile kök (root) yetkisine ihtiyaç duymadan ICMP paket kaybı ve RTT değerini ölçer.
- **TCP Port Kontrolü**: Belirtilen portlara (örn. 80, 443, 22, 3306, 5432) hiyerarşik socket bağlantısı denenerek portun açık/kapalı durumu tespit edilir.
- **HTTP TTFB Kontrolü**: `User-Agent: HealthCheckMonitor/1.0` başlığıyla özel HTTP isteği atılarak ilk baytın ulaşma süresi (TTFB) hesaplanır.

### 4.3. Zero-Bloat ve Auto-Purge Veritabanı Mantığı
Sistemde veritabanının kontrol verileriyle şişmesini önlemek amacıyla 2 aşamalı mimari uygulanmıştır:
1. **Anlık Durum Tablosu (`server_status`)**: Başarılı veya başarısız tüm durumlar bu tabloda güncellenir (In-place update). Başarılı durumlar için yeni log satırı eklenmez.
2. **Olay Log Tablosu (`check_log`)**: Sadece `Down` veya `Slow` durumları kaydedilir.
3. **Otomatik Temizlik (Auto-Purge)**: Arka planda saatlik çalışan görev, 7 günden eski olay loglarını siler ve veritabanı dosyasını ufaltmak için `VACUUM` çalıştırır.

---

## 🔌 5. REST API Uç Noktaları

Sistem dış entegrasyonlar için standart RESTful API sunmaktadır:

- **`GET /api/v1/health`**: Sistem çalışma durumunu döndürür.
- **`GET /api/v1/servers`**: Tanımlı sunucuların listesini döndürür.
- **`GET /api/v1/status`**: Tüm servislerin anlık erişilebilirlik ve gecikme (ms) durumlarını sunar.
- **`GET /api/v1/export/csv`**: Tüm performans ve erişilebilirlik raporunu CSV formatında indirir.

---

## 🧪 6. Test ve Doğrulama

Sistemde `pytest` ve `pytest-asyncio` kullanılarak yazılmış birim ve entegrasyon testleri mevcuttur.

Testleri çalıştırmak için:
```bash
PYTHONPATH=. .venv/bin/pytest tests/
```
Test Kapsamı:
- Asenkron TCP Port yanıt ve zaman aşımı durumları.
- Checker turlama motorunun tam fonksiyon testi.
- FastAPI `/api/v1/health`, `/api/v1/servers`, `/api/v1/status` uç noktaları.
- CSV Rapor oluşturma ve indirme başlık doğrulama testi.

---

## 🎓 7. Jüri / Mülakat Savunma Rehberi (Sıkça Sorulan Sorular)

Staj sunumunda veya jüri değerlendirmesinde gelebilecek muhtemel teknik sorular ve yanıtları:

### **S1: Neden Agent tabanlı (White-Box) izleme yerine Black-Box izlemeyi tercih ettiniz?**
> **Cevap:** Black-Box izleme, hedef sunucuya müdahale etmeden, herhangi bir güvenlik riski (SSH anahtarı veya parola paylaşımı) oluşturmadan gerçek bir kullanıcının veya dış ağın servisi nasıl deneyimlediğini ölçer. Sunucuya agent yükleme zorunluluğunu ortadan kaldırdığı için kurulumu saniyeler sürer.

### **S2: Neden Python `asyncio` ve `aiohttp` kullandınız? Senkron mimariye göre avantajı nedir?**
> **Cevap:** Ağ izleme projeleri "I/O Bound" (giriş/çıkış bekleme ağırlıklı) iş yükleridir. Senkron mimaride her bir HTTP/Ping isteği için bir thread bekletilir ve thread oluşturma maliyeti yüksek olur. `asyncio` tek bir Event Loop üzerinde socket yanıt beklerken diğer işleri yürütür. Bu sayede minimum bellek ve CPU kullanımıyla yüksek performans elde edilir.

### **S3: Round-Robin (Sıralı Turlama) mekanizmasını neden tasarladınız?**
> **Cevap:** Aynı anda onlarca sunucuya eşzamanlı istek atmak, izleme yapılan makinenin bant genişliğini anlık olarak doldurabilir veya hedef sunucuların WAF/Firewall sistemleri tarafından DoS saldırısı olarak algılanıp IP engellenmesine sebep olabilir. Round-Robin ile her kontrol arasında belirlenen süre kadar beklenerek istekler zamana yayılır.

### **S4: Veritabanında zamanla oluşacak şişmeyi (disk dolmasını) nasıl engellediniz?**
> **Cevap:** "Zero-Bloat" mimarisi uyguladık. Başarılı kontroller için log satırı üretilmeyip mevcut durum satırı güncellenir. Yalnızca hata/yavaşlık durumları loglanır. Ayrıca saatlik arka plan görevi ile 7 günü geçen loglar temizlenip SQLite `VACUUM` komutu çalıştırılarak disk alanı geri kazanılır.

---

## 🚀 8. Kurulum ve Çalıştırma

```bash
# Bağımlılıkları yükleyin
pip install -r requirements.txt

# Uygulamayı başlatın
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```
Web Paneli: `http://localhost:8000`
