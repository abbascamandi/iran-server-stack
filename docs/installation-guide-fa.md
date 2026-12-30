# راهنمای نصب گام‌به‌گام

این راهنما مسیر نصب تمیز مخزن را از یک سرور Ubuntu تازه تا بررسی اولیهٔ سرویس‌ها توضیح می‌دهد. برای نصب روی سرور دارای کاربران واقعی یا مهاجرت داده‌های نصب قبلی از این راهنما استفاده نکن.

> **دامنهٔ پشتیبانی:** نصب‌کنندهٔ اصلی مخزن برای Ubuntu 24.04 amd64 و Python 3.11+ طراحی شده است. نصب باید روی میزبان مستقل و تازه انجام شود.

## ۱. آماده‌سازی سرور

به سرور با کاربری دارای دسترسی sudo متصل شو. مطمئن شو سیستم‌عامل Ubuntu 24.04 amd64 است و پورت‌های موردنیاز برنامه از قبل توسط سرویس دیگری اشغال نشده‌اند.

به‌روزرسانی بسته‌ها و راه‌اندازی مجدد، در صورت نیاز:

```bash
sudo apt update
sudo apt upgrade -y
sudo reboot
```

پس از اتصال مجدد، ابزارهای پایه را بررسی کن:

```bash
lsb_release -a
uname -m
python3 --version
git --version
```

معماری باید `x86_64` باشد و Python باید نسخهٔ 3.11 یا جدیدتر باشد.

## ۲. دریافت مخزن

```bash
git clone https://github.com/abbascamandi/iran-server-stack.git
cd iran-server-stack
git status --short
```

اگر مخزن را قبلاً دریافت کرده‌ای، به‌جای clone وارد همان پوشه شو و پیش از ادامه مطمئن شو تغییر محلی ناخواسته‌ای نداری.

## ۳. بررسی اولیهٔ پیش‌نیازها

```bash
sudo python3 scripts/installer.py --check
```

این فرمان فقط‌خواندنی است و چیزی نصب یا مستقر نمی‌کند.

- اگر Docker، Compose و سایر پیش‌نیازها آماده باشند، بررسی باید با کد خروجی `0` تمام شود.
- اگر Docker روی سرور تازه نصب نیست، نمایش `MISSING` و کد خروجی `2` در این مرحله طبیعی است؛ به مرحلهٔ بعد برو.
- اگر سیستم‌عامل یا معماری پشتیبانی نمی‌شود، ادامه نده.

## ۴. نصب Docker و ابزارهای لازم

### مسیر معمول: مخزن رسمی Docker در دسترس است

اگر Docker نصب نیست، نصب‌کنندهٔ مرکزی را اجرا کن:

```bash
sudo python3 scripts/installer.py --with-prerequisites --modules h2 psiphon panel
```

اسکریپت پیش‌نیازها ابتدا مخزن رسمی پایدار Docker را امتحان می‌کند و Docker Engine، CLI، Compose و Buildx را نصب می‌کند.

### مسیر جایگزین: دسترسی به مخزن رسمی Docker مسدود است

اگر دریافت کلید GPG مخزن رسمی Docker با خطای شبکه یا HTTP (مانند 403) شکست بخورد، اسکریپت به بسته‌های امضاشدهٔ Ubuntu از مخازن APT تنظیم‌شده روی سرور برمی‌گردد:

- `docker.io`
- `docker-compose-v2`
- `docker-buildx`

این مسیر جایگزین به‌صورت خودکار در همان bootstrap اجرا می‌شود؛ نیازی به نصب دستی Docker یا اجرای دوبارهٔ گزینهٔ `--with-prerequisites` نیست. نسخهٔ Compose باید حداقل 2.24 باشد و وجود Buildx نیز بررسی می‌شود.

در صورت فعال‌شدن این fallback، Bootstrap علاوه بر نصب بسته‌ها، آدرس `https://docker.1ms.run` را به‌صورت خودکار به‌عنوان اولین mirror مربوط به Docker Hub در `/etc/docker/daemon.json` ثبت می‌کند و Docker را با تنظیم جدید راه‌اندازی مجدد می‌کند. این همان endpoint است که در آزمون این پروژه، دریافت image از Docker Hub با آن موفق شد. تنظیمات دیگر daemon و mirrorهای موجود حفظ می‌شوند.

**محدوده و ملاحظهٔ اعتماد:** این mirror فقط برای Docker Hub (`docker.io`) است و GHCR را پوشش نمی‌دهد. imageهای این مخزن از GHCR دریافت می‌شوند و همچنان باید با digest قفل‌شده در `versions.lock.json` تطبیق داده شوند. این سرویس شخص ثالث است؛ دسترس‌پذیری و اعتماد به آن وابستگی بیرونی محسوب می‌شود. این mirror فقط در مسیر جایگزین Ubuntu فعال می‌شود، نه وقتی مخزن رسمی Docker با موفقیت استفاده شده است.

### اگر Docker از قبل نصب است

گزینهٔ `--with-prerequisites` مخصوص میزبان تازه و بدون Docker است. اگر Docker از قبل نصب شده، این گزینه را اجرا نکن؛ ابتدا بررسی کن:

```bash
sudo docker info
sudo docker compose version
sudo docker buildx version
```

سپس مستقیماً به مرحلهٔ ۵ برو.

## ۵. انتخاب و استقرار ماژول‌ها

برای نصب هر دو نمونهٔ Aether و پنل 3x-ui/Xray:

```bash
sudo python3 scripts/installer.py --modules h2 psiphon panel
```

برای نصب فقط یک نمونهٔ Aether، بدون پنل:

```bash
sudo python3 scripts/installer.py --modules h2
```

برای نصب همهٔ ماژول‌های تعریف‌شده در مخزن:

```bash
sudo python3 scripts/installer.py --all
```

شناسه‌های Aether از فایل‌های `aether/instances/*.json` خوانده می‌شوند. `panel` ماژول اختیاری پنل 3x-ui/Xray است.

پیش از تغییر سیستم، نصب‌کننده طرح استقرار و ماژول‌های انتخابی را نمایش می‌دهد و یک عبارت تأیید دقیق می‌خواهد. عبارت را فقط پس از بررسی طرح وارد کن. اگر تأیید نکنی، استقرار لغو می‌شود.

## ۶. تنظیمات خصوصی پنل

اگر `.env` وجود نداشته باشد، نصب‌کننده آن را از روی `.env.example` می‌سازد و برای مسیر خصوصی پنل مقدار تصادفی تولید می‌کند. فایل با مجوز محدود `0600` ذخیره می‌شود و فایل موجود بازنویسی نمی‌شود.

پورت‌های پیش‌فرض پنل:

| تنظیم | کاربرد | پیش‌فرض |
|---|---|---:|
| `XUI_PORT` | رابط وب مدیریتی | `20530` |
| `XUI_SUB_PORT` | listener اشتراک | `18443` |

اگر لازم است این پورت‌ها را تغییر بدهی، پیش از نخستین نصب پنل، مقدارهای موردنظر را در فایل خصوصی `.env` قرار بده. پورت مدیریت پیش‌فرض `20530` است تا با پورت پیش‌فرض 3x-ui متفاوت باشد؛ این تغییر فقط اسکن‌های خودکار روی پورت شناخته‌شده را کاهش می‌دهد و جایگزین رمز قوی یا فایروال نیست. برای پنل موجود، تغییر `.env` به‌تنهایی مقدار `webPort` دیتابیس را تغییر نمی‌دهد؛ پورت را در Settings → General → Panel Port به‌صورت دستی تنظیم و پنل را restart کن. مقدار ثبت‌شدهٔ `subPort` نیز با تغییر `.env` عوض نمی‌شود؛ این مخزن مسیر clean-install است و دیتابیس موجود را migrate یا بازنویسی نمی‌کند.

اطلاعات `.env`، مسیر خصوصی پنل، رمزها و کلیدها را در Git، پیام‌ها یا گزارش‌های عمومی قرار نده.

پس از نصب پنل، با IP سرور و پورت مدیریت وارد شو؛ نشانی پیش‌فرض به شکل `http://SERVER_IP:20530/PRIVATE_WEB_BASE_PATH/` است. مقدار مسیر را از `.env` همان سرور بردار و آن را عمومی نکن. اگر گواهی معتبر برای IP یا دامنه تنظیم شده است، از `https://` استفاده کن. پورت مدیریت برای دیتابیس موجود فقط با تغییر `XUI_PORT` عوض نمی‌شود؛ مقدار `.env` و Settings → General → Panel Port باید هماهنگ باشند و پس از تغییر، پنل restart شود.

## ۷. بررسی استقرار

پس از پایان نصب:

```bash
sudo docker ps
sudo python3 scripts/operations.py health
```

برای بررسی جداگانه:

```bash
sudo python3 scripts/operations.py health aether-h2
sudo python3 scripts/operations.py health aether-psiphon
sudo python3 scripts/operations.py health x-ui
```

فقط ماژول‌هایی را بررسی کن که نصب کرده‌ای. برای Aether، موفقیت صرفاً به Running بودن کانتینر محدود نیست؛ listener، درخواست HTTPS از مسیر SOCKS5 و وضعیت مورد انتظار WARP باید بررسی شوند. برای پنل، listenerها، مقدار پورت اشتراک در SQLite و endpoint سلامت بررسی می‌شوند.

## ۸. اتصال Xray به Aether

اگر پنل نصب شده، fragment مربوط به outboundهای Aether را بساز:

```bash
python3 scripts/xray.py
```

خروجی در `.generated/xray-outbounds.json` قرار می‌گیرد. این فایل فقط fragment بخش `outbounds` است و نباید جایگزین کل پیکربندی Xray شود. آن را در تنظیمات Xray مدیریت‌شده توسط 3x-ui ادغام کن و inboundها، API، DNS و routing موجود را حفظ کن.

برای نمونهٔ routing و ترتیب ruleها، فایل `x-ui/xray/routing-rule.example.json` را ببین. ابتدا با یک کلاینت و اطلاعات کاملاً آزمایشی، مسیر واقعی را بررسی کن.

## ۸.۱. ساخت نمونه‌های بیشتر یا متفاوت Aether

هر فایل JSON در `aether/instances/` یک سرویس مستقل Aether تعریف می‌کند. تعداد نمونه‌ها ثابت نیست؛ نصب‌کننده و ابزارهای تولید Compose، health و outbound همهٔ فایل‌های معتبر این پوشه را پیدا می‌کنند.

### ساخت نمونهٔ جدید با کپی یک نمونهٔ موجود

برای مثال، اگر علاوه بر H2 فعلی بخواهی یک نمونهٔ مستقل H3 داشته باشی:

1. فایل `aether/instances/h2.json` را کپی کن و نام کپی را `h3.json` بگذار.
2. در فایل جدید، `id` را به `h3` تغییر بده.
3. برای `host_port` یک پورت آزاد و یکتا انتخاب کن؛ در این مثال `1820` است. `container_port` و آدرس listener داخل کانتینر را مطابق نمونهٔ اصلی نگه می‌داریم.
4. مقدار `AETHER_MASQUE_HTTP2` را از `"1"` به `"0"` تغییر بده تا نمونه از transport مربوط به H3 استفاده کند.
5. سایر پارامترهای Aether را مطابق نیازت و مستندات همان نسخه تنظیم کن. تنظیمات transport را با تنظیمات پروتکل یا Psiphon اشتباه نگیر.

نمونهٔ کامل فایل جدید:

```json
{
  "id": "h3",
  "description": "Aether MASQUE over HTTP/3",
  "host_port": 1820,
  "container_port": 1819,
  "environment": {
    "AETHER_PROTOCOL": "masque",
    "AETHER_SCAN": "balanced",
    "AETHER_MASQUE_HTTP2": "0",
    "AETHER_QUICK_RECONNECT": "1",
    "AETHER_IP": "4",
    "AETHER_NOIZE": "firewall",
    "AETHER_SOCKS": "0.0.0.0:1819",
    "AETHER_CONFIG": "/data/aether.toml"
  },
  "healthcheck": {
    "type": "cloudflare-trace",
    "expected_warp": "on"
  }
}
```

در این نمونه، پورت `1820` روی میزبان فقط روی `127.0.0.1` منتشر می‌شود و به پورت `1819` داخل کانتینر می‌رسد. مسیر دادهٔ پایدار آن نیز جداگانه در `runtime/aether/h3` ساخته می‌شود؛ بنابراین هویت و دادهٔ نمونه‌های دیگر را به اشتراک نمی‌گذارد. پورت میزبان باید با هیچ نمونهٔ دیگر یا سرویس دیگری تداخل نداشته باشد.

پیش از استقرار، فایل را بررسی و Compose را دوباره تولید و اعتبارسنجی کن:

```bash
python3 scripts/stack.py render
python3 scripts/stack.py validate
python3 scripts/xray.py
```

برای افزودن همین نمونه به میزبانی که مخزن روی آن نصب شده است، نصب‌کننده فقط ماژول جدید را هدف می‌گیرد:

```bash
sudo python3 scripts/installer.py --modules h3
```

طرح را بررسی کن و فقط پس از تأیید صریح نصب‌کننده ادامه بده. این فرمان نمونهٔ انتخاب‌شده را deploy می‌کند؛ نمونه‌های دیگر را برای نصب مجدد انتخاب نمی‌کند.

### تغییر تنظیمات یک نمونه بدون تغییر بقیه

تنظیمات عمومی هر نمونه در manifest خودش قرار دارد. برای مثال، تغییر transport، خانوادهٔ IP یا پارامترهای دیگر را فقط در فایل همان نمونه انجام بده. نام فایل باید دقیقاً با مقدار `id` برابر باشد و شناسه فقط از حروف کوچک انگلیسی، عدد، خط تیره و زیرخط تشکیل شود.

برای تنظیمی که نمی‌خواهی در Git ثبت شود، از فایل اختیاری و خصوصی `runtime/env/<id>.env` استفاده کن. برای نمونه:

```bash
sudo install -d -m 700 runtime/env
sudo nano runtime/env/h3.env
sudo chmod 600 runtime/env/h3.env
```

نمونهٔ محتوای این فایل برای SNI سفارشی:

```dotenv
AETHER_MASQUE_SNI=www.example.com,cdn.example.com
```

نام متغیر را دقیقاً مطابق نامی انتخاب کن که در manifest تعریف نشده باشد؛ مقدارهای موجود در بخش `environment` خود manifest بر مقدار هم‌نام در فایل `env` اولویت دارند. فایل‌های runtime از Git مستثنا هستند. هیچ identity، کلید خصوصی، token یا credential را در manifest عمومی قرار نده.

اگر می‌خواهی SNIهای پروژهٔ قدیمی را وارد کنی، ابزار `scripts/import_aether_sni.py` فقط `AETHER_MASQUE_SNI` را از فایل‌های متناظر `aether-<id>.env` در پوشهٔ منبع می‌خواند. برای هر manifest باید فایل منبع متناظر وجود داشته باشد؛ ابزار فقط همین متغیر را کپی می‌کند و مقدارش را چاپ نمی‌کند:

```bash
sudo python3 scripts/import_aether_sni.py --source /path/to/old/profiles
```

### ساخت چند نمونه با تنظیمات متفاوت

برای ساخت نمونه‌های بیشتر، همین روند را تکرار کن: یک manifest برای هر نمونه، شناسهٔ یکتا، پورت میزبان یکتا، مسیر دادهٔ مستقل و در صورت نیاز فایل runtime جداگانه. برای مثال می‌توان `h2`، `h3` و یک نمونهٔ دیگر با پارامترهای متفاوت داشت. هر نمونه در Compose سرویس و volume مستقل خواهد داشت.

برای نصب چند نمونهٔ مشخص، شناسه‌های آن‌ها را به نصب‌کننده بده:

```bash
sudo python3 scripts/installer.py --modules h2 h3
```

برای نصب همهٔ نمونه‌های تعریف‌شده به‌همراه پنل:

```bash
sudo python3 scripts/installer.py --all
```

برای نصب فقط یک نمونه بدون پنل، نام همان نمونه را انتخاب کن. برای نصب پنل بدون هیچ نمونهٔ Aether نیز می‌توان `panel` را انتخاب کرد، ولی outbound قابل استفاده فقط برای نمونه‌هایی وجود دارد که واقعاً نصب و در دسترس باشند.

### کم‌کردن تعداد نمونه‌ها

روی نصب تازه، ساده‌ترین راه این است که manifest نمونه‌هایی را که نمی‌خواهی در `aether/instances/` قرار ندهی؛ سپس فقط شناسه‌های موردنیاز را با `--modules` انتخاب کن. گزینهٔ `--all` همهٔ manifestهای موجود را انتخاب می‌کند.

اگر نمونه‌ای قبلاً deploy شده است، برای حذف کامل آن از فرمان اختصاصی زیر استفاده کن؛ manifest را دستی پاک نکن:

```bash
sudo python3 scripts/operations.py remove-instance aether-h3
```

فرمان پیش از هر تغییری:
- مالکیت کانتینر، مسیرهای mount و manifest را بررسی می‌کند؛
- از runtime data، فایل env خصوصی و خود manifest یک آرشیو بازیابی با checksum می‌سازد؛
- ساختار آرشیو را کامل اعتبارسنجی می‌کند؛
- عبارت دقیق `REMOVE INSTANCE h3` را برای تأیید می‌خواهد.

پس از تأیید، فقط کانتینر همان نمونه را متوقف و حذف می‌کند، فایل‌های runtime و env و manifest آن را پاک می‌کند و Compose و fragment مربوط به outboundهای Xray را دوباره می‌سازد. بکاپ در `backups/` باقی می‌ماند؛ شناسه و مسیر آن در خروجی فرمان نمایش داده می‌شود. برای بازگرداندن نمونه از همان بکاپ:

```bash
sudo python3 scripts/operations.py restore-removed-instance BACKUP_ID
```

به‌جای `BACKUP_ID` شناسه‌ای را قرار بده که هنگام حذف نمایش داده شد. بازیابی فقط وقتی انجام می‌شود که manifest یا کانتینر هم‌نام از قبل وجود نداشته باشد.

**محدودیت‌ها:** حذف آخرین نمونهٔ Aether فعلاً مجاز نیست، چون ساختار فعلی مخزن دست‌کم یک manifest می‌خواهد. اسکریپت فقط outbound تولیدشده در `.generated/xray-outbounds.json` را حذف می‌کند؛ اگر outbound یا routing را قبلاً دستی در دیتابیس زندهٔ 3x-ui ادغام کرده‌ای، باید آن ارجاع‌ها را جداگانه از پنل حذف کنی. image و شبکهٔ Docker مشترک حذف نمی‌شوند، چون ممکن است برای نمونه‌های دیگر لازم باشند. عملیات را فقط روی میزبان آزمایشی یا در پنجرهٔ نگهداری سرور عملیاتی اجرا کن.

## ۸.۲. اتصال outboundهای نمونه‌های جدید به 3x-ui/Xray

اسکریپت `scripts/xray.py` برای **تمام** manifestهای معتبر، یک SOCKS outbound تولید می‌کند. بنابراین پس از افزودن `h3.json`، اجرای دوبارهٔ اسکریپت به‌طور خودکار outbound جدیدی با tag برابر `aether-h3` می‌سازد:

```bash
python3 scripts/xray.py
```

در فایل `.generated/xray-outbounds.json` باید ورودی مشابه زیر ببینی:

```json
{
  "tag": "aether-h3",
  "protocol": "socks",
  "settings": {
    "servers": [
      {
        "address": "127.0.0.1",
        "port": 1820
      }
    ]
  }
}
```

پورت این outbound همان `host_port` در manifest است، نه لزوماً `container_port`. چون پنل/Xray با host networking اجرا می‌شود، اتصال به loopback میزبان برقرار می‌شود.

این فایل فقط fragment بخش `outbounds` است. محتوای آن را با پیکربندی کامل Xray جایگزین نکن. ورودی جدید را در تنظیمات Xray مدیریت‌شده توسط 3x-ui ادغام کن و inboundها، outboundهای دیگر، API، DNS و routing موجود را نگه دار. تولیدکننده فقط فایل fragment را می‌نویسد؛ دیتابیس 3x-ui را تغییر نمی‌دهد، تنظیمات را در پنل اعمال نمی‌کند و Xray را restart نمی‌کند.

### مسیردهی کاربر به outbound جدید

پس از اضافه‌کردن outbound، برای فرستادن ترافیک یک کاربر مشخص از آن، از الگوی `x-ui/xray/routing-rule.example.json` استفاده کن. برای مثال، مقدار `outboundTag` را به `aether-h3` تغییر بده:

```json
[
  {
    "type": "field",
    "user": ["REPLACE_WITH_CLIENT_EMAIL"],
    "outboundTag": "aether-h3"
  }
]
```

مقدار placeholder را با ایمیل دقیق همان کلاینت در پنل جایگزین کن. Rule را پیش از rule عمومی یا catch-all قرار بده؛ در غیر این صورت ممکن است rule عمومی زودتر match شود. برای چند کاربر، می‌توان چند ایمیل را در آرایهٔ `user` قرار داد یا rule جداگانه ساخت. ایمیل واقعی کاربران، export کلاینت‌ها و اطلاعات دسترسی را در Git commit نکن.

پس از ادغام outbound و rule، از قابلیت بررسی و Apply تنظیمات در پنل استفاده کن و ابتدا با یک کلاینت آزمایشی مسیر را بررسی کن. وجود outbound در فایل تولیدشده به‌تنهایی به معنی فعال‌شدن route نیست.

اگر مقدار `XUI_PORT` را در `.env` تغییر دادی، فقط اجرای `stack.py render` کافی نیست: باید سرویس پنل با Compose دوباره ایجاد شود تا متغیر محیطی جدید وارد کانتینر شود. تنظیم `XUI_PORT` در زمان اجرا بر مقدار ذخیره‌شدهٔ `webPort` اولویت دارد؛ تغییر تنظیمات پنل به‌تنهایی نمی‌تواند متغیر قدیمیِ داخل کانتینر را خنثی کند. فرمان‌های دقیق و روش بررسی در [راهنمای گواهی و دسترسی پنل](panel-tls-runbook-fa.md) آمده‌اند.

## ۹. دامنه، گواهی و فایروال

پس از نصب و تعیین Inboundهای Xray، راهنمای [فایروال UFW](firewall-runbook-fa.md) را دنبال کن. ابتدا `sudo python3 scripts/firewall.py plan` را اجرا و فهرست SSH، پورت مدیریت، Subscription و Inboundهای TCP/UDP را بازبینی کن؛ سپس با `sudo python3 scripts/firewall.py apply` و تأیید صریح، سیاست ورودی Default Deny را فعال کن. نشست SSH فعلی را تا زمان آزمایش اتصال از نشست دوم باز نگه دار. این ماژول قوانین UFW موجود و ناشناس را reset نمی‌کند و اگر سیاست قبلی با طرح ناسازگار باشد، متوقف می‌شود.

UFW در مسیر نصب پیش‌نیازها نصب می‌شود، اما خودکار فعال نمی‌شود. روی میزبان موجود اگر UFW نصب نیست، ابتدا آن را با `sudo apt-get install ufw` نصب کن. پورت‌های Inbound Xray را در `FIREWALL_EXTRA_TCP_PORTS` و `FIREWALL_EXTRA_UDP_PORTS` تعریف کن؛ پورت SSH و پورت‌های پنل در صورت وجود دیتابیس به‌صورت خودکار شناسایی می‌شوند. توجه کن Docker برای port publishing عمومی ممکن است از قواعد معمول UFW عبور کند؛ در این مخزن پورت‌های Aether فقط روی Loopback هستند و پنل/Xray از Host Networking استفاده می‌کنند.

برای فعال‌کردن HTTPS روی هر دو سرویس پنل و Subscription، راهنمای [گواهی IP برای پنل و Subscription](panel-tls-runbook-fa.md) را دنبال کن. 3x-ui برای این دو listener دو جفت تنظیم جداگانه (`webCertFile`/`webKeyFile` و `subCertFile`/`subKeyFile`) دارد؛ می‌توان هر دو را به همان فایل گواهی و کلید IP متصل کرد. دادهٔ ACME در `runtime/acme` و فایل‌های گواهی در `runtime/certs` نگهداری می‌شوند؛ این مسیرها را حذف نکن. آزمون تمدید و ماندگاری هر دو listener در [چک‌لیست پذیرش میزبان مستقل](final-clean-host-acceptance-checklist.md) ثبت شده است.

## ۱۰. Backup، Restore و نگهداری

برای دستورهای بکاپ، اعتبارسنجی، Restore، نگهداری و برخورد با خطای بازیابی، [راهنمای Backup و Restore](backup-restore-runbook.md) را دنبال کن. Restore و تمرین rollback را فقط روی میزبان آزمایشی مستقل انجام بده.

## ۱۱. به‌روزرسانی کنترل‌شدهٔ Aether و 3x-ui

این مخزن برای به‌روزرسانی از imageهای digest-pinned و فرمان‌های اختصاصی خودش استفاده می‌کند. **برای سرویس‌های این پروژه از `docker compose pull`، تغییر دستی image در Compose، اجرای `x-ui update` یا نصب مجدد با اسکریپت upstream استفاده نکن.** این روش‌ها مسیر backup، بررسی سلامت، rollback و مدیریت lock مخزن را دور می‌زنند. به‌روزرسانی خودکار زمان‌بندی‌شده‌ای وجود ندارد؛ هر مرحله را آگاهانه اجرا کن.

**چرا از منوی Update خود 3x-ui استفاده نمی‌کنیم؟** فرمان `docker exec -it x-ui-panel x-ui` برای مدیریت پنل، تنظیمات و گواهی کاربرد دارد؛ اما گزینهٔ Update در Docker روش مناسب این پروژه نیست. README رسمی 3x-ui بخش Docker را جدا از روش نصب/مدیریت پنل مستند می‌کند ([Docker و نصب 3x-ui](https://github.com/MHSanaei/3x-ui/tree/v3.13.0)). حتی اگر updater داخلی در یک کانتینر بتواند باینری را جایگزین کند، digest تصویر Docker و `versions.lock.json` را به‌روزرسانی نمی‌کند و تغییرش با Recreate بعدی از بین می‌رود. اجرای `x-ui update` داخل کانتینر می‌تواند لایهٔ موقت کانتینر را تغییر دهد و با نبود systemd/OpenRC کامل شود یا شکست بخورد؛ همچنین digest lock و snapshot/rollback مخزن را دور می‌زند.

**چرا از `./aether.sh update` استفاده نمی‌کنیم؟** README رسمی Aether، اسکریپت `aether.sh` را در بخش Termux و image را جداگانه در بخش Docker معرفی می‌کند ([راهنمای رسمی Aether](https://github.com/CluvexStudio/Aether)). خود اسکریپت نیز مسیر Termux را بررسی و باینری را در `$PREFIX/bin` نصب می‌کند؛ این دستور image مربوط به Aether در Docker را به‌روزرسانی نمی‌کند. در این پروژه هر دو سرویس با imageهای digest-pinned اجرا می‌شوند و باید از مسیر update مخزن ارتقا یابند.

در نتیجه، مسیر کوتاه و امن این پروژه همان دو فرمان اختصاصی زیر است: `operations.py update-aether` برای یک instance و `operations.py update-x-ui` برای پنل؛ این فرمان‌ها از مسیر candidate، snapshot، health check و rollback استفاده می‌کنند.

**مهاجرت یک‌بارهٔ پنل موجود به Cron پایدار:** این نسخه برای 3x-ui دو bind mount جدید و EntryPoint سازگار با Alpine/Docker اضافه می‌کند. پس از دریافت تغییرات مخزن، پیش از اجرای `operations.py health` یا هر Update، فقط سرویس پنل را با تنظیمات جدید بازسازی کن. این کار پنل را برای مدت کوتاهی قطع می‌کند، اما Aetherها را متوقف نمی‌کند:

```bash
python3 scripts/stack.py render
sudo python3 scripts/stack.py up panel
sudo python3 scripts/operations.py health x-ui
docker exec x-ui-panel crontab -l
```

پس از این مهاجرت باید در Crontab هم Job عمومی acme.sh (اگر قبلاً نصب شده) و هم Job `panel-ip-renewal.sh` را ببینی. مسیر `runtime/3xui-crontabs` را حذف نکن. اگر health سالم نیست، قبل از Update یا تغییر دیگر، log و Mountهای کانتینر را بررسی کن.

### ۱۱.۱. آماده‌سازی و دریافت تغییرات مخزن

به‌روزرسانی نرم‌افزار مخزن و به‌روزرسانی image سرویس‌ها دو کار جدا هستند. ابتدا در پوشهٔ همین checkout قرار بگیر و مطمئن شو تغییر محلیِ ثبت‌نشده‌ای نداری:

```bash
cd /path/to/iran-server-stack
git status --short
git fetch origin
git pull --ff-only
```

اگر `git status --short` خروجی دارد، قبل از pull یا هر عملیات deploy، تغییرها را بررسی و امن نگهداری کن؛ آن‌ها را کورکورانه حذف نکن. از همان checkout و مسیر runtimeای استفاده کن که کانتینرهای فعلی با آن ساخته شده‌اند. ابزارهای ارتقا مالکیت Compose و مسیرهای mount را کنترل می‌کنند و نباید کانتینر پروژهٔ دیگری را هدف بگیرند.

فایل Compose تولیدشده داخل `.generated` است. ابزار `stack.py` همیشه `--project-directory` را روی ریشهٔ checkout تنظیم می‌کند. اگر فرمان دستی Compose لازم شد، از `docker compose --project-directory "$PWD" --env-file .env -f .generated/compose.yaml ...` استفاده کن؛ حذف `--project-directory` باعث می‌شود مسیرهای نسبی Volume نسبت به `.generated` تفسیر شوند و ممکن است runtime جداگانه و خالی ساخته شود.

پیش از انتخاب نسخه، releaseها و وضعیت lock را فقط‌خواندنی بررسی کن:

```bash
python3 scripts/releases.py check
```

### ۱۱.۲. ساخت و بررسی candidate

candidate را بساز؛ این فرمان فقط اطلاعات نسخه و digest کاندید را آماده می‌کند و سرویس‌ها را pull، stop یا restart نمی‌کند:

```bash
python3 scripts/releases.py stage
```

فایل `versions.lock.candidate.json` را بازبینی کن. نام نسخه و digest هر مؤلفه باید همان چیزی باشد که قصد آزمایش آن را داری. candidate را با lock فعال اشتباه نگیر؛ تا پایان آزمون‌ها `versions.lock.json` نباید تغییر کند. اگر candidate مناسب نیست، ادامه نده.

### ۱۱.۳. به‌روزرسانی Aether، یک نمونه در هر نوبت

ابتدا سلامت همهٔ نمونه‌های فعلی را ثبت کن:

```bash
python3 scripts/operations.py health
```

اگر نمونه‌ای پیش از ارتقا سالم نیست، ابتدا علت را پیدا کن؛ ارتقا را راه‌حل حدسی برای سرویس ناسالم قرار نده. سپس فقط یک نمونه را هدف بگیر. برای نمونه:

```bash
sudo python3 scripts/operations.py update-aether aether-h2
```

شناسهٔ نمونه باید با نام سرویس Compose متناظر باشد؛ برای نمونهٔ دیگر، فرمان جداگانه اجرا کن:

```bash
sudo python3 scripts/operations.py update-aether aether-psiphon
```

ابزار image candidate را پیش از downtime دریافت می‌کند، فقط همان نمونه را متوقف می‌کند، از runtime data و فایل env خصوصی آن snapshot می‌گیرد و همان سرویس را با image جدید بازسازی می‌کند. سپس listener، مسیر HTTPS از طریق SOCKS5 و وضعیت مورد انتظار WARP را می‌سنجد. اگر آزمون شکست بخورد، تلاش می‌کند image و دادهٔ قبلی را خودکار برگرداند.

پس از هر نمونه، خروجی فرمان و شناسهٔ backup را نگه دار و health همان نمونه را دوباره اجرا کن. تا وقتی نمونهٔ فعلی سالم نشده، سراغ نمونهٔ بعدی نرو:

```bash
python3 scripts/operations.py health aether-h2
```

برای نمونهٔ دوم نیز شناسهٔ خودش را جایگزین کن. آزمون واقعی کلاینت و مسیر ترافیک را هم انجام بده؛ صرفاً Running بودن کانتینر پذیرش نهایی نیست.

### ۱۱.۴. به‌روزرسانی 3x-ui/Xray

پنل را جدا از Aether و فقط پس از سالم‌بودن وضعیت فعلی آن ارتقا بده:

```bash
python3 scripts/operations.py health x-ui
sudo python3 scripts/operations.py update-x-ui
```

این عملیات فقط سرویس `x-ui` را هدف می‌گیرد. ابزار candidate را پیش از توقف پنل pull می‌کند، از دیتابیس SQLite، وضعیت ACME و گواهی‌ها snapshot می‌سازد، سپس کانتینر را با image جدید بازسازی می‌کند. پس از startup، هر دو TCP listener مدیریت و Subscription، مقدار `subPort` در SQLite و endpoint مسیر خصوصی پنل بررسی می‌شوند. در صورت شکست، بازیابی خودکار با image و snapshot پیش از ارتقا آغاز می‌شود. شناسهٔ backup را نگه دار.

پس از ارتقا، علاوه بر health، ورود به پنل، وجود inboundها و clientها، تنظیمات Xray و routing، لینک Subscription و اتصال یک کلاینت آزمایشی را بررسی کن. آزمون HTTP داخلی یا سلامت listener به‌تنهایی HTTPS عمومی، سازگاری همهٔ تنظیمات Xray یا اتصال کلاینت واقعی را ثابت نمی‌کند. اگر از گواهی IP استفاده می‌کنی، HTTPS پنل و HTTPS Subscription را جداگانه آزمایش کن؛ تنظیم TLS این دو listener مستقل است.

**تغییر پورت پنل با ارتقای image فرق دارد.** اگر `XUI_PORT` را در `.env` تغییر داده‌ای، مقدار جدید فقط با render و recreate کانتینر وارد environment آن می‌شود:

```bash
python3 scripts/stack.py render
sudo python3 scripts/stack.py up panel
```

سپس مقدار واقعی environment، listenerها و health را بررسی کن:

```bash
sudo docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' x-ui-panel | grep '^XUI_PORT='
sudo ss -lntp | grep -E ':(20530|18443)\\b' || true
python3 scripts/operations.py health x-ui
```

پورت‌های نمونه در بالا مقدارهای پیش‌فرض هستند؛ اگر در `.env` مقدار دیگری انتخاب کرده‌ای، همان را بررسی کن. متغیر `XUI_PORT` در زمان اجرا بر مقدار `webPort` دیتابیس اولویت دارد؛ تغییر پورت در UI به‌تنهایی environment قدیمی کانتینر را اصلاح نمی‌کند. از طرف دیگر، تغییر `.env` به‌تنهایی نیز کانتینر در حال اجرا را تغییر نمی‌دهد.

اگر پس از recreate هیچ listenerای بالا نیامد یا health برابر `DOWN` شد، **promote نکن و عملیات تغییر دیگری انجام نده.** ابتدا وضعیت و log را ثبت کن:

```bash
sudo docker ps -a --filter name=x-ui-panel
sudo docker logs --tail=200 x-ui-panel
sudo docker inspect --format '{{.State.Status}} {{.State.ExitCode}} {{.State.Error}}' x-ui-panel
sudo ss -lntp
python3 scripts/operations.py health x-ui
```

علت را از log و تنظیمات مؤثر پیدا کن؛ نصب مجدد، حذف volume، پاک‌کردن دیتابیس یا اجرای `docker compose down -v` روش عیب‌یابی نیست. اگر این شکست هنگام ارتقای candidate رخ داده، ابتدا نتیجهٔ rollback خودکار و شناسه‌های backup را بررسی کن. اگر بازیابی خودکار هم شکست خورده، runtime و هر دو شناسهٔ backup را حفظ کن و طبق راهنمای Backup/Restore برای بازیابی دستی اقدام کن.

### ۱۱.۵. Promote کردن نسخهٔ آزمایش‌شده

Promote مرحله‌ای جدا و صریح است و فقط پس از پذیرش کامل انجام می‌شود. ابتدا پنل را promote کن، اگر candidate آن را با موفقیت آزمایش کرده‌ای:

```bash
python3 scripts/releases.py promote x-ui
```

این فرمان فقط lock فعال را تغییر می‌دهد؛ کانتینر را deploy یا restart نمی‌کند. برای Aether، فقط وقتی **تمام نمونه‌های Aether** به candidate ارتقا یافته و جداگانه آزمایش شده‌اند، اجرا کن:

```bash
python3 scripts/releases.py promote aether
```

اگر فقط یک نمونه را ارتقا داده‌ای، lock سراسری Aether را promote نکن؛ نمونه‌های دیگر ممکن است هنوز image قبلی را اجرا کنند. تا پیش از promote، نسخهٔ قبلی همچنان مرجع lock فعال است.

### ۱۱.۶. Rollback در صورت شکست

برای پنل، شناسهٔ snapshot پیش از ارتقا را به‌کار ببر:

```bash
sudo python3 scripts/operations.py rollback BACKUP_ID
```

این فرمان image قبلی را با دیتابیس و فایل‌های ACME/گواهی همان snapshot بازمی‌گرداند. اگر lock قبلاً promote شده باشد، فقط پس از موفقیت بازیابی و health check، lock نیز به نسخهٔ قبلی برمی‌گردد.

برای Aether، rollback هر نمونه باید با snapshot متناظر همان نمونه انجام شود. اگر چند نمونه candidate را اجرا می‌کنند یا lock سراسری Aether promote شده است، از rollback گروهی استفاده کن و برای هر نمونهٔ درگیر شناسهٔ `pre-update` خودش را بده:

```bash
sudo python3 scripts/operations.py rollback-release BACKUP_ID_H2 BACKUP_ID_PSIPHON
```

فقط نمونه‌هایی را وارد کن که واقعاً candidate را اجرا می‌کنند؛ شناسه‌ها را از خروجی update بردار. rollback دیتابیس 3x-ui باید همیشه همراه image دقیق همان زمان باشد؛ دیتابیس قدیمی را زیر image جدید اجرا نکن. اگر پیام شکست بازیابی ایمنی را دیدی، عملیات را پشت سر هم تکرار نکن و هیچ backup یا runtimeای را حذف نکن.

**محدودیت آزمون‌ها:** CI مهاجرت و rollback را با داده‌های ساختگی روی runner موقت آزمایش می‌کند. این آزمون جایگزین بررسی کلاینت‌های واقعی، تنظیمات خاص Xray، دسترسی GeoData، گواهی‌ها، شبکهٔ دیتاسنتر و تمرین Restore روی میزبان آزمایشی نیست. روی سرور دارای کاربران واقعی، آزمون ارتقا یا rollback انجام نده؛ ابتدا میزبان مستقل و پنجرهٔ نگهداری لازم است.

---

## ۱۲. پذیرش نهایی

نصب اولیه پایان کار نیست. پیش از استفادهٔ عملیاتی، مراحل ترافیک واقعی Aether، اتصال کلاینت، routing، صدور و تمدید گواهی، Backup/Restore، ارتقا و Rollback و reboot میزبان را در [چک‌لیست پذیرش نهایی](final-clean-host-acceptance-checklist.md) اجرا کن.

**این پروژه clean-install است:** دیتابیس پنل، کاربران و کلاینت‌ها، گواهی‌ها، وضعیت ACME یا WARP identity سرور قدیمی را منتقل نمی‌کند. تا زمانی که همهٔ آزمون‌های لازم روی میزبان مستقل موفق نشده‌اند، آن را جایگزین سرور عملیاتی نکن.
