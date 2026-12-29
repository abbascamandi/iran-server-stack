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
- بررسی وضعیت مستقل سرویس‌ها و listener محلی Aether
- پشتیبان‌گیری خصوصی از داده‌های runtime یک سرویس در هر نوبت
- ارتقای مرحله‌ای هر نمونه Aether با backup، smoke test و rollback خودکار در صورت شکست listener
- تست‌های واحد و GitHub Actions

این مخزن clean-install است؛ دیتابیس، کاربران و کلاینت‌های پنل فعلی را migrate نمی‌کند. تا وقتی روی میزبان جداگانه آزمایش نشده، آن را جایگزین `/opt/aether-xray` نکن. پیش از اعلام آمادگی نهایی، [چک‌لیست پذیرش روی میزبان مستقل](docs/final-clean-host-acceptance-checklist.md) را کامل کن.

## نسخه‌های پایهٔ قفل‌شده

| مؤلفه | نسخه | سیاست |
|---|---:|---|
| Aether | `v2.5.0` | `latest-stable` |
| 3x-ui | `v3.13.0` | `latest-stable` |

قفل واقعی در `versions.lock.json` با digest ذخیره می‌شود. بنابراین Compose یک image ثابت را اجرا می‌کند، حتی وقتی سیاست بررسی نسخه روی `latest-stable` است. بررسی انتشار جدید، lock فعال را تغییر نمی‌دهد.

## نیازمندی‌ها

- Ubuntu 24.04 amd64 برای مسیر نصب‌کنندهٔ مرکزی
- Docker Engine و Docker Compose plugin نسخهٔ 2.24 یا بالاتر (برای `env_file.required: false`)
- Python 3.11 یا جدیدتر
- برای تشخیص digest نسخه‌های جدید: Docker Buildx

## نصب تمیز روی سرور جدید

نصب‌کنندهٔ مرکزی فعلاً برای **Ubuntu 24.04 amd64** طراحی شده است. این مسیر برای نصب تمیز روی میزبان جدید است و دیتابیس یا کاربران پنل، گواهی‌ها، وضعیت ACME یا هویت Aether یک سرور موجود را مهاجرت نمی‌دهد.

برای مسیر کامل از آماده‌سازی Ubuntu تا استقرار و بررسی سرویس‌ها، [راهنمای نصب گام‌به‌گام فارسی](docs/installation-guide-fa.md) را دنبال کن. این راهنما مسیر جایگزین نصب Docker از بسته‌های Ubuntu را نیز در صورت مسدودبودن مخزن رسمی Docker توضیح می‌دهد.

ابتدا مخزن را روی سرور جدید دریافت کن:

```bash
git clone <YOUR_REPOSITORY_URL> iran-server-stack
cd iran-server-stack
```

بررسی اولیه بدون تغییر سیستم:

```bash
sudo python3 scripts/installer.py --check
```

روی Ubuntu تازه‌ای که Docker هنوز نصب نشده، می‌توان پیش‌نیازها را نیز با همان نصب‌کننده آماده کرد. این گزینه فقط در نبود Docker پذیرفته می‌شود و هرگز Docker موجود را ارتقا یا جایگزین نمی‌کند:

```bash
sudo python3 scripts/installer.py --with-prerequisites --modules h2 psiphon panel
```

اگر Docker از قبل نصب و آماده است، گزینهٔ `--with-prerequisites` را حذف کن:

```bash
sudo python3 scripts/installer.py --modules h2 panel
```

برای انتخاب تعاملی ماژول‌ها:

```bash
sudo python3 scripts/installer.py
```

برای نصب همهٔ نمونه‌های Aether و پنل:

```bash
sudo python3 scripts/installer.py --all
```

شناسه‌های Aether به‌صورت خودکار از فایل‌های `aether/instances/*.json` خوانده می‌شوند؛ `panel` ماژول اختیاری 3x-ui/Xray است. نصب‌کننده پیش از استقرار، پیش‌نیازها، فایل‌های manifest و digest نسخه‌ها را بررسی می‌کند، Compose را render و validate می‌کند و برای ادامه تأیید دقیق می‌خواهد. اگر نام کانتینری از قبل متعلق به پروژه یا مسیر دیگری باشد، نصب متوقف می‌شود.

در صورت نبودن `.env`، نصب‌کننده یک مسیر تصادفی و خصوصی برای `XUI_INIT_WEB_BASE_PATH` می‌سازد و مجوز فایل را `0600` قرار می‌دهد. `.env` موجود را بازنویسی نمی‌کند. مقدار مسیر محرمانه را در Git یا خروجی ترمینال قرار نده.

### پورت مدیریتی پنل و پورت اشتراک

دو پورت 3x-ui کاربرد متفاوتی دارند و مستقل از یکدیگر تنظیم می‌شوند:

- `XUI_PORT` پورت رابط وب مدیریتی پنل است؛ مقدار پیش‌فرض این مخزن `2053` است.
- `XUI_SUB_PORT` پورت TCP listener اشتراک است؛ مقدار پیش‌فرض این مخزن `18443` است.

نمونهٔ تنظیم این دو مقدار در فایل خصوصی `.env`:

```dotenv
XUI_PORT=2053
XUI_SUB_PORT=18443
```

اگر `.env` وجود نداشته باشد، نصب‌کننده آن را از روی `.env.example` می‌سازد؛ بنابراین برای استفاده از مقدارهای پیش‌فرض، ساخت دستی این فایل لازم نیست. اگر می‌خواهی پورت اشتراک را تغییر بدهی، مقدار `XUI_SUB_PORT` را پیش از نخستین نصب پنل در `.env` قرار بده. این مقدار باید یک پورت TCP معتبر و آزاد روی میزبان باشد.

نصب‌کننده مقدار `XUI_SUB_PORT` را پیش از راه‌اندازی نخستین کانتینر پنل، در setting با نام `subPort` در دیتابیس `runtime/3xui/x-ui.db` ثبت می‌کند. این تنظیم از طریق متغیر محیطی کانتینر اعمال نمی‌شود؛ 3x-ui آن را از دیتابیس خود می‌خواند.

**این تنظیم فقط برای مقداردهی اولیهٔ دیتابیس تازه است.** اگر دیتابیس پنل از قبل وجود داشته باشد، نصب‌کننده فقط وقتی ادامه می‌دهد که مقدار ثبت‌شدهٔ `subPort` دقیقاً با `XUI_SUB_PORT` برابر باشد. اگر مقدار متفاوت باشد، setting وجود نداشته باشد یا ساختار دیتابیس غیرمنتظره باشد، نصب متوقف می‌شود و دیتابیس را بازنویسی یا migrate نمی‌کند. تغییر `.env` پس از نصب نیز پورت اشتراک پنل موجود را تغییر نمی‌دهد.

در نتیجه، این گزینه راهی برای تغییر پورت اشتراک یک پنل مستقرشده یا تغییر لینک‌های اشتراک کاربران فعلی نیست. برای پنل موجود، مقدار فعلی دیتابیس و تنظیمات شبکه باید جداگانه بررسی شوند؛ این مسیر clean-install را برای تغییر آن به کار نبر.

این ابزار فایروال، SSH، DNS، کاربران سیستم، دیتابیس پنل یا گواهی‌های میزبان را تغییر نمی‌دهد. پس از استقرار Aether، سلامت و خروجی واقعی هر نمونه را با `scripts/operations.py health` بررسی کن. برای پنل با `network_mode: host`، پیش از بازکردن هر پورت، فایروال و پورت‌های موردنیاز را جداگانه بررسی کن.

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

فایل `versions.lock.candidate.json` را بررسی کن؛ ساخت candidate سرویس‌ها را به‌روزرسانی یا restart نمی‌کند.

### سلامت، پشتیبان‌گیری و ارتقای کنترل‌شده

برای روند گام‌به‌گام بررسی و بازیابی بکاپ، محدودیت‌های Restore و اقدامات لازم هنگام شکست بازیابی، [راهنمای عملیاتی Backup و Restore](docs/backup-restore-runbook.md) را ببین.

این فرمان‌ها را فقط روی نمونه‌ای از مخزن اجرا کن که با همین checkout و مسیرهای `runtime/` ساخته شده باشد. ابزار پیش از هر عملیات تغییردهنده، برچسب‌های Compose و مسیر volumeهای کانتینر را بررسی می‌کند؛ کانتینر متعلق به `/opt/aether-xray` یا هر پروژهٔ دیگری باید رد شود.

```bash
# بررسی فقط‌خواندنی؛ برای Aether آزمون HTTPS واقعی از مسیر SOCKS5 را هم اجرا می‌کند
python3 scripts/operations.py health

# backup هر سرویس؛ سرویس برای snapshot متوقف و سپس دوباره start می‌شود
sudo python3 scripts/operations.py backup aether-h2
sudo python3 scripts/operations.py backup aether-psiphon
sudo python3 scripts/operations.py backup x-ui

# فهرست بکاپ‌ها و وضعیت checksum آن‌ها
python3 scripts/operations.py backup-list
# بررسی checksum و خوانایی آرشیو یک بکاپ یا همهٔ بکاپ‌ها
python3 scripts/operations.py backup-verify
python3 scripts/operations.py backup-verify BACKUP_ID
# پیش‌نمایش پاک‌سازی؛ پنج بکاپ دستی آخر هر سرویس نگه داشته می‌شود
python3 scripts/operations.py backup-prune --keep 5
# حذف واقعی فقط با --apply و تأیید صریح
sudo python3 scripts/operations.py backup-prune --keep 5 --apply

# بازیابی یک backup دستی (سرویس هنگام بازیابی متوقف می‌شود)
sudo python3 scripts/operations.py restore-backup BACKUP_ID

# دریافت candidate و به‌روزرسانی هر نمونه Aether به‌صورت جداگانه
python3 scripts/releases.py stage
sudo python3 scripts/operations.py update-aether aether-h2
sudo python3 scripts/operations.py update-aether aether-psiphon
```

`update-aether` فقط همان instance را تغییر می‌دهد. قبل از downtime، image قفل‌شدهٔ candidate را pull می‌کند؛ سپس سرویس را متوقف، داده و فایل env خصوصی همان نمونه را backup و فقط همان سرویس را recreate می‌کند. پس از راه‌اندازی، هم listener و هم درخواست HTTPS از مسیر SOCKS5 و انتظار `warp` همان نمونه بررسی می‌شوند. اگر آزمون شکست بخورد، ابزار ابتدا از وضعیت ناموفق یک safety snapshot می‌گیرد و سپس تلاش می‌کند داده و image قبلی را خودکار بازیابی کند. image و lock فعال تا زمان promote تغییر نمی‌کنند.

می‌توان نمونه‌ها را یکی‌یکی به‌روزرسانی کرد؛ بعد از به‌روزرسانی اول، نمونهٔ بعدی نیز candidate یا image فعلی lock را می‌پذیرد. به همین دلیل در طول rollout، `versions.lock.json` را هنوز promote نکن.

برای ارتقای پنل 3x-ui نیز پس از ساخت candidate، ابتدا سلامت نسخهٔ فعلی را بررسی کن و سپس فقط سرویس پنل را ارتقا بده:

```bash
python3 scripts/operations.py health x-ui
sudo python3 scripts/operations.py update-x-ui
```

این دستور پیش از توقف پنل، image کاندید را pull می‌کند؛ سپس از دیتابیس پنل، ACME و گواهی‌ها snapshot می‌گیرد و فقط سرویس `x-ui` را recreate می‌کند. موفقیت ارتقا به اجرای کانتینر محدود نیست: هر دو TCP listener، مقدار `subPort` در SQLite و پاسخ HTTP مسیر خصوصی پنل باید سالم باشند. در صورت شکست این بررسی‌ها، ابزار تلاش می‌کند دیتابیس و هر دو پوشهٔ گواهی را همراه image قبلی به‌صورت خودکار بازیابی کند. شناسهٔ بکاپ پیش از ارتقا را نگه دار.

پس از بررسی پنل و تست اشتراک‌ها، lock را promote کن:

```bash
python3 scripts/releases.py promote x-ui
```

این فرمان فقط وقتی lock را تغییر می‌دهد که کانتینر candidate را با مالکیت Compose، شبکهٔ host، هر سه mount مورد انتظار و health check موفق اجرا کند. برای rollback قبل یا بعد از promote، از شناسهٔ بکاپ ارتقا استفاده کن:

```bash
sudo python3 scripts/operations.py rollback BACKUP_ID
```

اگر lock قبلاً به candidate ارتقا یافته باشد، rollback موفق پنل را به image قبلی برمی‌گرداند و سپس lock مربوط به 3x-ui را نیز به نسخهٔ قبلی بازمی‌گرداند. این مسیر فقط سرویس پنل را هدف می‌گیرد و Aether را تغییر نمی‌دهد.

بعد از اینکه **تمام نمونه‌های Aether** به candidate ارتقا یافتند و جداگانه آزمایش شدند، نسخه را در lock فعال ثبت کن:

```bash
python3 scripts/releases.py promote aether
```

این فرمان با تأیید متنی، فقط `versions.lock.json` را تغییر می‌دهد؛ هیچ کانتینری را اجرا یا restart نمی‌کند. تا قبل از promote، برای rollback یک نمونه از شناسهٔ snapshot چاپ‌شده استفاده کن:

```bash
sudo python3 scripts/operations.py rollback BACKUP_ID
```

Rollback تک‌نمونه‌ای پس از promote مسدود است. برای بازگرداندن همهٔ نمونه‌هایی که candidate را اجرا می‌کنند (چه rollout هنوز کامل نشده باشد و چه lock قبلاً promote شده باشد)، از دستور گروهی استفاده کن و یک شناسهٔ `pre-update` برای هر نمونهٔ در حال اجرای candidate بده:

```bash
sudo python3 scripts/operations.py rollback-release BACKUP_ID_H2 BACKUP_ID_PSIPHON
```

این عملیات ابتدا image قبلی را برای همهٔ نمونه‌های درگیر pull می‌کند، سپس از وضعیت فعلی هرکدام safety snapshot می‌سازد و بعد rollback را انجام می‌دهد. در صورت شکست، سعی می‌کند همهٔ نمونه‌های درگیر را به image و دادهٔ candidate برگرداند. اگر lock قبلاً promote شده باشد، فقط پس از موفقیت rollback همهٔ نمونه‌ها، lock نیز به نسخهٔ قبلی بازمی‌گردد. شناسه‌ها را از خروجی update بردار؛ نمونه‌هایی که هنوز روی image قبلی هستند نباید در فهرست باشند.

پشتیبان‌ها در `backups/` با مجوزهای محدود ذخیره و از Git حذف می‌شوند. پیش از ساخت snapshot، فضای آزاد با تخمین محافظه‌کارانه (اندازهٔ دادهٔ خام + حاشیهٔ ثابت) بررسی می‌شود؛ آرشیو ابتدا با نام موقت نوشته و فقط پس از تکمیل به نام نهایی منتقل می‌شود. `backup-list` فهرست و checksumها را نمایش می‌دهد و `backup-verify` checksum و خوانایی gzip/tar را بررسی می‌کند. `backup-prune` در حالت پیش‌فرض فقط پیش‌نمایش است؛ با `--apply` و تأیید صریح، فقط بکاپ‌های `manual-backup` قدیمی‌تر از تعداد نگهداری‌شده برای هر سرویس حذف می‌شوند. بکاپ‌های safety و update، فایل‌های ناقص یا نامعتبر هرگز توسط این پاک‌سازی حذف نمی‌شوند. آن‌ها را در مقصدی جداگانه و امن نیز کپی کن. `restore-backup` فقط backup دستی/ایمنی با همان image فعلی را می‌پذیرد، پیش از بازیابی یک snapshot ایمنی می‌سازد و در صورت شکست تلاش می‌کند وضعیت قبلی را برگرداند. Snapshotهای ایمنی حاصل از rollback ناموفق نیز برای بازیابی دستی قابل استفاده‌اند. اگر runtime شامل symlink باشد، backup برای جلوگیری از دنبال‌کردن مسیرهای نامطمئن متوقف می‌شود.

در خروجی `health`، پنل 3x-ui با بررسی مالکیت کانتینر و mountها، وضعیت اجرا، دسترسی TCP به پورت مدیریت و اشتراک، مقدار `subPort` در SQLite با اتصال فقط‌خواندنی، و پاسخ HTTP مسیر اختصاصی پنل ارزیابی می‌شود. وضعیت‌ها `HEALTHY`، `DEGRADED`، `DOWN` و `UNVERIFIED` هستند. مسیر خصوصی پنل، محتوای دیتابیس و مقادیر محرمانه در خروجی چاپ نمی‌شوند. اگر پروفایل اختیاری پنل deploy نشده باشد، نتیجه `UNVERIFIED` است و به‌تنهایی فرمان health را ناموفق نمی‌کند. این بررسی هیچ تغییری در کانتینر، دیتابیس، پورت یا فایل‌های runtime ایجاد نمی‌کند.

**وضعیت ارتقای 3x-ui:** مسیر کنترل‌شدهٔ `update-x-ui` و `promote x-ui` اکنون فعال است. CI ارتقای واقعی کانتینر را از v3.12.0 به v3.13.0 روی runner موقت و با دیتابیس و دادهٔ ساختگی آزمایش می‌کند؛ شامل migration دیتابیس، حفظ داده‌های نمونه، endpointهای اشتراک، سلامت listenerها، snapshot و rollback. نسخهٔ پایهٔ فعلی مخزن v3.13.0 است و image آن با digest ثابت قفل شده است. این آزمون تضمین همهٔ دیتابیس‌ها و تنظیمات واقعی را نمی‌دهد؛ پیش از هر ارتقای عملیاتی باید وضعیت داده‌ها، سازگاری تنظیمات Xray و دسترسی GeoData جداگانه بررسی شود. جزئیات و محدودیت‌ها در `docs/xui-upgrade-safety.md` آمده است.


## مرز داده‌های محرمانه

به Git اضافه نکن:

- `.env`، رمزها، توکن‌ها و مسیر واقعی پنل
- `runtime/` شامل دیتابیس 3x-ui، کلیدها، WARP identity و state مربوط به Aether
- گواهی خصوصی، وضعیت حساب ACME و backupها
- ایمیل‌ها و اطلاعات کاربران/کلاینت‌ها

پیش از commit همیشه `git status --short` را بررسی کن. هیچ قابلیت update به‌صورت خودکار اجرا نمی‌شود و هر عملیات تغییردهنده نیازمند فرمان صریح و تأیید است.
