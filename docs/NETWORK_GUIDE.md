# دليل إعداد الشبكة — C-UAS SENTINEL
# Network Setup Guide

## المشكلة الأساسية
الـ Pi عنده سلكان:
- `wlan0` — WiFi (الإنترنت والتحكم عن بُعد)
- `eth0`  — Ethernet (الكاميرا فقط — 192.168.1.64)

المشكلة: الـ Pi بيعتقد إن سلك الكاميرا هو بوابة الإنترنت، فيروح يحاول يوصل إنترنت عليه ويفشل.

## الحل: 3 خطوات تعملها مرة واحدة

### الخطوة 1 — على الـ Pi افتح Terminal

```bash
cd /sentinel-cuas
sudo bash fix_network.sh
```

**قبل التشغيل، عدّل المتغيرات دي في أول الملف:**
```bash
nano fix_network.sh
```
```
PI_STATIC_IP="192.168.1.30"   ← IP ثابت للـ Pi على WiFi (اختار رقم مش موجود على شبكتك)
WIFI_GATEWAY="192.168.1.1"    ← IP الراوتر بتاعك (عادة 192.168.1.1)
```

بعدين:
```bash
sudo reboot
```

### الخطوة 2 — بعد الـ reboot، تحقق

```bash
# فحص الـ interfaces
ip addr show

# المتوقع:
# wlan0: 192.168.1.30  (static - WiFi)
# eth0:  192.168.1.50  (static - camera subnet)

# فحص الـ routing
ip route show

# المتوقع:
# default via 192.168.1.1 dev wlan0   ← internet عبر WiFi فقط
# 192.168.1.0/24 dev eth0             ← camera عبر Ethernet
# 192.168.1.0/24 dev wlan0            ← WiFi subnet

# تجربة الكاميرا
ping -c 3 192.168.1.64

# تجربة الإنترنت
ping -c 3 8.8.8.8
```

### الخطوة 3 — تشخيص البث

```bash
cd /sentinel-cuas
venv/bin/python3 fix_rtsp_stream.py
```

هيجرب كل الـ URLs الممكنة ويعدّل الـ config تلقائياً بالـ URL الصح.

---

## إيه اللي بيحصل تقنياً

### قبل الإصلاح:
```
Ethernet (eth0) ← DHCP من كاميرا Hikvision (أو assigned تلقائي)
Pi بيحدد: "eth0 ليه default route" 
Pi بيحاول يوصل إنترنت عبر eth0
فشل → Terminal بيوقف → Pi بيزعل
```

### بعد الإصلاح:
```
wlan0: 192.168.1.30  + default gateway = WiFi router  (metric 100)
eth0:  192.168.1.50  + NO gateway                     (metric 300)

كل الـ internet traffic: wlan0 ✔
Camera traffic:          eth0 → 192.168.1.64 ✔
```

---

## المشكلة الثانية: تقطيع الصورة

### السبب:
الـ RTSP عبر UDP بيخسر packets لما الشبكة مشغولة.

### الحل (تلقائي في الكود):
```python
# dashboard.py — _gen_frames()
url_tcp = url + "?tcp"   # Force TCP transport
```

TCP بيضمن وصول كل الـ packets بالترتيب → صورة ثابتة بدون تقطيع.

---

## المشكلة الثالثة: IP الـ Pi بيتغير

### بعد `fix_network.sh`:
```
IP ثابت دايماً: 192.168.1.30
Dashboard دايماً: http://192.168.1.30:5000
```

مش محتاج تغير في الكود أبداً.

---

## أوامر مفيدة للـ Pi

```bash
# شوف كل الـ IPs
hostname -I

# شوف الـ routing
ip route show

# اعرف WiFi متوصل فين
iwconfig wlan0

# فحص الكاميرا
ping -c 3 192.168.1.64
curl -s --digest -u admin:es6543456 http://192.168.1.64/ISAPI/System/deviceInfo | grep -o '<model>[^<]*'

# تشغيل السيستم
cd /sentinel-cuas
sudo pkill -9 python3 2>/dev/null
sudo venv/bin/python3 core/main.py
```
