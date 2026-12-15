# Iran Server Stack

قالب بازسازی‌پذیر برای استقرار Docker-based شامل Aether و پنل 3x-ui/Xray. مخزن فقط کد و تنظیمات عمومی را نگه می‌دارد؛ اطلاعات عملیاتی و محرمانه خارج از Git باقی می‌مانند.

## وضعیت نسخهٔ 0.2

- تولید Compose از روی تعداد دلخواه فایل‌های Aether در `aether/instances/`
- داده و WARP identity مستقل برای هر نمونه در `runtime/aether/<id>`
- انتشار پورت SOCKS هر نمونه فقط روی `127.0.0.1`
- فایل محیطی اختیاری و خصوصی برای هر نمونه در `runtime/env/<id>.env`
- پنل 3x-ui مستقل با Compose profile به نام `panel` و شبکهٔ host
- حفظ دیتابیس پنل، گواهی‌ها و وضعیت ACME در مسیرهای پایدار خارج از Git
- تولید خودکار قطعهٔ JSON شامل Xray SOCKS outbound برای تمام نمونه‌های تعریف‌شدهٔ Aether
- ابزار واردکردن فقط `AETHER_MASQUE_SNI` از پروفایل‌های پروژهٔ فعلی، بدون نمایش مقدار آن
- قفل نسخه‌ها با digest و بررسی انتشار پایدار بدون ارتقای خودکار
- تست‌های واحد و GitHub Actions

این مخزن clean-install است؛ دیتابیس، کاربران و کلاینت‌های پنل فعلی را migrate نمی‌کند. تا وقتی روی میزبان جداگانه آزمایش نشده، آن را جایگزین `/opt/aether-xray` نکن.

## نسخه‌های پایهٔ قفل‌شده

| مؤلفه | نسخه | سیاست |
|---|---:|---|
| Aether | `v2.5.0` | `latest-stable` |
| 3x-ui | `v3.12.0` | `latest-stable` |

قفل واقعی در `versions.lock.json` با digest ذخیره می‌شود. بنابراین Compose یک image ثابت را اجرا می‌کند، حتی وقتی سیاست بررسی نسخه روی `latest-stable` است. بررسی انتشار جدید، lock فعال را تغییر نمی‌دهد.

## نیازمندی‌ها

- Ubuntu 24.04 یا Linux سازگار
- Docker Engine و Docker Compose plugin نسخهٔ 2.24 یا بالاتر (برای `env_file.required: false`)
- Python 3.11 یا جدیدتر
- برای تشخیص digest نسخه‌های جدید: Docker Buildx

## نصب تمیز روی سرور جدید

```bash
git clone <YOUR_REPOSITORY_URL> iran-server-stack
cd iran-server-stack
cp .env.example .env
chmod 600 .env
```

در `.env`، مقدار `XUI_INIT_WEB_BASE_PATH` را با یک مسیر تصادفی و طولانی جایگزین کن. این متغیر مسیر پنل را در راه‌اندازی اولیه تنظیم می‌کند؛ نام کاربری و گذرواژهٔ پنل را از خود پنل/فرمان 3x-ui مدیریت کن و در Git قرار نده.

ابتدا فقط render و اعتبارسنجی انجام بده:

```bash
python3 scripts/stack.py render
python3 scripts/stack.py validate
python3 -m unittest discover -s tests -v
```

برای اجرای نمونه‌های Aether:

```bash
python3 scripts/stack.py up
```

برای اجرای Aether و پنل:

```bash
python3 scripts/stack.py up --panel
```

این دستورها فقط برای نصب تمیز روی سرور جدید نوشته شده‌اند. روی سروری که پروژهٔ دیگری با نام کانتینرهای یکسان دارد، قبل از استفاده باید نام پروژه/کانتینرها و پورت‌ها بررسی شوند.

## حفظ SNI سفارشی از پروژهٔ فعلی

در صورت نصب کنار پروژهٔ فعلی، پس از دریافت مخزن و پیش از `up` اجرا کن:

```bash
sudo python3 scripts/import_aether_sni.py --source /opt/aether-xray/profiles
```

این ابزار از فایل‌های `aether-h2.env` و `aether-psiphon.env` فقط متغیر `AETHER_MASQUE_SNI` را می‌خواند و در `runtime/env/` می‌نویسد. مقدارها را چاپ نمی‌کند و مجوز فایل‌ها را `0600` قرار می‌دهد. اگر نام فایل‌ها یا مسیر پروژهٔ فعلی متفاوت است، مسیر `--source` را اصلاح کن.

فایل‌های runtime در Git ذخیره نمی‌شوند. متغیرهای دیگر Aether در manifestهای عمومی هستند. هر SNI یا مقدار سفارشی جدید را فقط در فایل runtime همان instance قرار بده.

## تولید outbounds برای Xray

بعد از تعریف instanceها:

```bash
python3 scripts/xray.py
```

خروجی در `.generated/xray-outbounds.json` قرار می‌گیرد. این فایل فقط قطعهٔ `outbounds` است و باید در تنظیمات Xray مدیریت‌شده توسط 3x-ui ادغام شود؛ آن را جایگزین کل پیکربندی Xray نکن. تنظیمات inboundها، API، DNS و routing فعلی پنل باید حفظ شوند.

برای مسیردهی یک کاربر خاص به Psiphon، از الگوی `x-ui/xray/routing-rule.example.json` استفاده کن، ایمیل واقعی کلاینت را فقط در خود پنل قرار بده و rule را پیش از rule عمومی/catch-all قرار بده. ایمیل و اطلاعات کلاینت‌ها نباید وارد Git شوند.

## گواهی و تمدید ACME

پنل با `network_mode: host` اجرا می‌شود تا Xray بتواند به پورت‌های loopback مربوط به Aether متصل شود. مطابق پیکربندی فعلی، `XUI_ENABLE_FAIL2BAN=false` است؛ فعال‌کردن Fail2ban به مجوزهای شبکه‌ای `NET_ADMIN` و `NET_RAW` نیاز دارد و باید جداگانه آزمایش شود. وضعیت ACME در `runtime/acme` و فایل‌های گواهی پنل در `runtime/certs` نگهداری می‌شوند. این دو مسیر را حذف نکن؛ وضعیت acme.sh برای ادامهٔ تمدید پس از بازسازی کانتینر لازم است. این مخزن فایل گواهی خصوصی یا حساب ACME فعلی را حمل نمی‌کند.

به‌دلیل host networking، هر پورتی که پنل یا Xray باز کند روی فضای شبکهٔ میزبان قرار می‌گیرد. فایروال را فقط برای پورت‌هایی که واقعاً نیاز داری باز کن؛ صرفاً به خاطر فعال‌کردن profile پنل، پورت جدیدی را در فایروال عمومی باز نکن.

بعد از راه‌اندازی اولیه، مشخصات ورود را با این دستور در کانتینر ببین:

```bash
docker exec -it x-ui-panel x-ui setting -show
```

نام کاربری و گذرواژهٔ پیش‌فرض را فوراً تغییر بده و 2FA را فعال کن. اطلاعات دسترسی را خارج از مخزن نگهداری کن.

## افزودن instance جدید

یک فایل JSON جدید در `aether/instances/` بساز؛ نام فایل باید با `id` داخل JSON یکسان باشد و `host_port` باید یکتا باشد. مدیر مرکزی تمام فایل‌ها را خودکار می‌خواند:

```bash
python3 scripts/stack.py render
python3 scripts/xray.py
python3 scripts/stack.py validate
```

## سیاست نسخه‌ها

در `versions.policy.json` برای هر مؤلفه یکی از حالت‌های زیر را تعیین کن:

- `latest-stable`: آخرین Release پایدار رسمی GitHub
- `pinned`: نسخهٔ مشخص در فیلد `tag`
- `locked`: حفظ digest فعلی در lockfile

بررسی read-only:

```bash
python3 scripts/releases.py check
```

ساخت candidate بدون تغییر lock فعال یا کانتینرها:

```bash
python3 scripts/releases.py stage
```

فایل `versions.lock.candidate.json` را روی میزبان آزمایشی بررسی و تست کن؛ این ابزار سرویس‌ها را به‌روزرسانی یا restart نمی‌کند.

## مرز داده‌های محرمانه

به Git اضافه نکن:

- `.env`، رمزها، توکن‌ها و مسیر واقعی پنل
- `runtime/` شامل دیتابیس 3x-ui، کلیدها، WARP identity و state مربوط به Aether
- گواهی خصوصی، وضعیت حساب ACME و backupها
- ایمیل‌ها و اطلاعات کاربران/کلاینت‌ها

پیش از commit همیشه `git status --short` را بررسی کن. این پروژه در حال حاضر ارتقای خودکار production، snapshot یا rollback خودکار ارائه نمی‌کند.
