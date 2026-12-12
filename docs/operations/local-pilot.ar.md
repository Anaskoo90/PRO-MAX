# تشغيل تجربة GuildDesk على جهازك (مجانًا)

الدليل ده بيشغّل GuildDesk كامل على جهازك: الموقع، والـ API، وقاعدة البيانات، وبوت Discord.
وبيطلعه على الإنترنت برابط `https://` مجاني من Cloudflare Quick Tunnel.
مش محتاج فيزا، ولا سيرفر، ولا دومين.

> **الملفات:** `infrastructure/pilot/`
> **أمر التشغيل:**
> - على Windows: افتح `start-pilot.cmd` (دبل كليك).
> - على Linux أو macOS: `./pilot.sh start`.

---

## 1) قبل ما تبدأ: إيه اللي بيحصل بالظبط؟

| الجزء | بيعمل إيه | إعداد الأمان |
| --- | --- | --- |
| `pilot-init` | أول مرة بس: بيعمل شهادات تشفير وكلمات سر عشوائية | الأسرار متخزنة جوه Docker volume، ومفيش ولا سر بيتطبع |
| PostgreSQL | قاعدة البيانات | تشفير TLS مع التحقق من الشهادة واسم السيرفر (`verify-full`)، والاتصال بدون تشفير مرفوض |
| Redis | الجلسات والكاش | `rediss://` بكلمة سر، والبورت العادي مقفول |
| RabbitMQ | الرسائل بين الأجزاء | `amqps://` بمستخدم خاص (مش guest)، والبورت 5672 مقفول |
| MinIO | تخزين المرفقات | HTTPS |
| Mailpit | صندوق بريد محلي للإيميلات اللي بيبعتها النظام | STARTTLS إجباري. صفحته على جهازك بس: `http://127.0.0.1:8025` |
| API | قلب النظام | بيشتغل بـ `ENVIRONMENT=staging`، يعني بيرفض يشتغل لو أي إعداد ضعيف |
| web | الموقع (nginx) | مش مفتوح على جهازك. Cloudflare بس هو اللي بيوصله |
| cloudflared | النفق المجاني | بيديك رابط `https://...trycloudflare.com` |
| discord-bot | البوت | بيقرا التوكن من ملف إنت بتكتبه بإيدك، ومبيظهرش في أي إعداد ولا سجل |

**مهم: حدود التجربة دي.**

- **الجهاز لازم يفضل شغال ومتصل بالنت.** لو قفلته أو نام، الموقع والبوت بيقفوا.
- **الرابط بيتغير كل مرة تشغّل فيها.** النفق المجاني بيدي اسم عشوائي جديد كل مرة، فلازم تبعت الرابط الجديد للناس اللي بتجرب.
- **النفق المجاني ملوش ضمان تشغيل.** Cloudflare بتقدمه للتجربة والتطوير، مش للإنتاج.
- **الإيميلات مبتوصلش لأصحابها.** بتنزل في صندوق Mailpit على جهازك. لو حد محتاج رابط تفعيل أو دعوة، افتح الصندوق وابعتله الرابط بنفسك.
- **دي تجربة (pilot)، مش تشغيل رسمي.** متدخلش بيانات دفع ولا بيانات حساسة لعملاء حقيقيين. خليها لمجموعة صغيرة بتجرب ومتفقين معاك.
- **أي حد معاه الرابط يقدر يفتح صفحة الدخول.** الحسابات محمية بكلمات السر، بس متنشرش الرابط على العام.

---

## 2) المتطلبات

- Windows 10 أو 11 (64-bit)، أو Linux، أو macOS.
- رامات 8 جيجا على الأقل، و15 جيجا مساحة فاضية.
- إنترنت (أول تشغيل بينزّل حوالي 2 جيجا).
- حساب Discord، وسيرفر إنت أدمن فيه.

---

## 3) الخطوات

### الخطوة 1: نزّل Docker Desktop (مجاني)

1. من الموقع الرسمي، نزّل Docker Desktop لـ Windows: https://www.docker.com/products/docker-desktop/
2. سطّبه. لو سألك عن **WSL 2**، وافق.
3. افتح Docker Desktop. **إنت بنفسك** اقرا الشروط ووافق عليها. Docker Desktop مجاني للاستخدام الشخصي والشركات الصغيرة.
4. استنى لحد ما تلاقي تحت كلمة **Engine running** بلون أخضر.

### الخطوة 2: نزّل المشروع

استخدم طريقة من دول:

- **بـ Git:**
  ```
  git clone https://github.com/Anaskoo90/PRO-MAX.git
  ```
- **من غير Git:** من صفحة المشروع على GitHub، دوس **Code ← Download ZIP**، وفك الضغط في مكان زي `C:\GuildDesk`.

### الخطوة 3: رقم تطبيق Discord (Application ID)

1. افتح https://discord.com/developers/applications
2. استخدم تطبيق التجربة اللي عملناه "GuildDesk Staging"، أو اعمل تطبيق جديد من **New Application**.
3. من **General Information**، انسخ **Application ID**. ده رقم طويل، ومش سر.
4. من **Bot**، فعّل **Message Content Intent** ودوس **Save Changes**.
5. جوه فولدر المشروع، روح لـ `infrastructure\pilot`. اعمل نسخة من `pilot.env.example` وسمّيها `pilot.env`. (أو شغّل `start-pilot.cmd` مرة، وهو هيعملها لوحده.)
6. افتح `pilot.env` بـ Notepad واكتب الرقم:
   ```
   DISCORD_APPLICATION_ID=1581244806175137824
   ```
7. اختياري: لو حطيت رقم السيرفر بتاعك في `DISCORD_GUILD_ID`، أوامر البوت هتظهر فورًا بدل ما تستنى لحد ساعة.
   - عشان تجيب رقم السيرفر: Discord ← الإعدادات ← Advanced ← فعّل Developer Mode، وبعدين كليك يمين على السيرفر ← Copy Server ID.

### الخطوة 4: توكن البوت (إنت بس اللي تعمل الخطوة دي)

التوكن ده **سر**، أي حد معاه يقدر يتحكم في البوت.
**متبعتهوش لحد**، ولا لي، ولا في شات، ولا في صورة شاشة.

1. من صفحة **Bot** في Developer Portal، دوس **Reset Token** وانسخ التوكن.
2. في `infrastructure\pilot`، اعمل ملف اسمه `bot-token.txt`. (أو شغّل `start-pilot.cmd` مرة، وهو هيعمله فاضي.)
3. افتحه بـ Notepad، والصق التوكن **لوحده** في أول سطر، واحفظ.
4. الملف ده متسجل في `.gitignore`، يعني مش هيترفع على GitHub.

> لو التوكن اتسرب في أي وقت، ارجع للصفحة دي ودوس **Reset Token** فورًا. التوكن القديم هيبطل يشتغل.

### الخطوة 5: شغّل

- **Windows:** دبل كليك على `infrastructure\pilot\start-pilot.cmd`.
- **Linux أو macOS:**
  ```
  cd infrastructure/pilot
  ./pilot.sh start
  ```

أول مرة هتاخد من 5 لـ 15 دقيقة، لأنها بتبني البرامج. المرات اللي بعدها أسرع بكتير.
في الآخر هتشوف حاجة زي كده:

```
M1 check 1/2: the API started with staging settings and /health/ready passed.
M1 check 2/2: field-key checker says: OK
GuildDesk pilot is running at: https://quiet-river-1234.trycloudflare.com
Mailbox for emails the pilot sends: http://127.0.0.1:8025 (this PC only)
```

- **السطرين بتوع M1** هما فحص الأمان الإجباري. لازم تشوف `OK`. لو ظهر أي حاجة تانية، شوف جدول المشاكل تحت.
- **الرابط** ده اللي تفتحه وتبعته للناس اللي بتجرب.
  - لو الرابط فتح صفحة خطأ في أول دقيقة، استنى شوية وجرب تاني. الاسم الجديد بياخد وقت لحد ما يتعرف على الإنترنت.

### الخطوة 6: اعمل حسابك

1. افتح الرابط واعمل حساب جديد.
2. إيميل التفعيل هينزل في `http://127.0.0.1:8025`. افتحه من نفس الجهاز ودوس على الرابط.
3. هتعمل منظمتك (Organization) وتبقى المالك.

### الخطوة 7: اربط سيرفر Discord

1. في الموقع، افتح صفحة **Discord**، ومنها دوس على رابط دعوة البوت وضيفه للسيرفر.
2. من نفس الصفحة، اعمل **setup code**. وفي Discord اكتب:
   ```
   /guilddesk-setup
   ```
   والصق الكود. السيرفر هيظهر في الموقع تحت "linked servers".
3. اعمل قسم تذاكر من الموقع، أو بالأمر `/ticket-category-create`، واختار:
   - كاتيجوري **📂 OPEN TICKETS**؛
   - رتبة **Moderator** كفريق دعم.
4. في قناة **#🎫open-a-ticket**، اكتب `/ticket-panel-post`.
5. جرّب من حساب تاني: افتح تذكرة، وابعت رسالة وصورة، وتابعهم من صفحة التذكرة في الموقع.

### الخطوة 8: افحص إن كل حاجة شغالة

```
.\pilot.ps1 check        (Windows، من PowerShell جوه فولدر infrastructure\pilot)
./pilot.sh check         (Linux/macOS)
```

كل سطر لازم يبدأ بـ `PASS`. الفحص بيتأكد من حاجتين:
- التشفير شغال في الاتصالات كلها.
- الاتصالات اللي من غير تشفير مرفوضة.

---

## 4) التشغيل اليومي

| عايز | Windows (PowerShell في `infrastructure\pilot`) | Linux/macOS |
| --- | --- | --- |
| أشغّل أو أعيد التشغيل | `start-pilot.cmd` أو `.\pilot.ps1 start` | `./pilot.sh start` |
| أعرف الرابط الحالي | `.\pilot.ps1 url` | `./pilot.sh url` |
| أشوف حالة الخدمات | `.\pilot.ps1 status` | `./pilot.sh status` |
| أشوف سجل خدمة | `.\pilot.ps1 logs api` (أو `discord-bot`، أو `cloudflared`) | `./pilot.sh logs api` |
| أوقف | `.\pilot.ps1 stop` | `./pilot.sh stop` |

- الإيقاف مبيمسحش البيانات، كل حاجة بترجع زي ما هي في التشغيل الجاي.
- **متستخدمش** أمر `docker compose down -v` إلا لو عايز تمسح كل بيانات التجربة نهائيًا، لأن مفيش رجوع.

### نسخة احتياطية (Backup)

لو التجربة فيها بيانات ليها قيمة، خد نسخة كل يوم. شغّل الأمرين دول جوه `infrastructure/pilot`:

```
docker compose --env-file pilot.env exec -T postgres pg_dump -U guilddesk -Fc guilddesk -f /tmp/backup.dump
docker compose --env-file pilot.env cp postgres:/tmp/backup.dump ./backup.dump
```

(إحنا مش بنستخدم `>` هنا، لأن PowerShell بيبوّظ الملفات الـ binary لما تتحول بيها.)

الملف ده فيه كل بيانات التجربة، فاحفظه في مكان آمن ومتشاركوش.

---

## 5) لو حصلت مشكلة

| الرسالة أو المشكلة | الحل |
| --- | --- |
| `Docker is not running` | افتح Docker Desktop واستنى لحد ما يكتب Engine running. |
| `DISCORD_APPLICATION_ID must be the numeric Application ID` | راجع `pilot.env`: لازم يكون رقم بس، ومن غير مسافات ولا علامات تنصيص. |
| `bot-token.txt looks empty or too short` | الصق التوكن كامل في الملف واحفظه. |
| `The API did not become healthy` | شغّل `logs api`. لو قال إن فيه إعداد مرفوض، الرسالة بتقول اسم الإعداد. ابعتلي **اسم الإعداد بس**، من غير أي قيمة. |
| `Pool overlaps with other one on this host` | فيه شبكة تانية على جهازك بنفس الأرقام. في `pilot.env` شيل `#` من قدام `PILOT_SUBNET_PREFIX` وغيّر الرقم، مثلًا `172.29.77`. |
| الرابط مبيفتحش خالص بعد 3 دقايق | شغّل `logs cloudflared`. ممكن الخدمة المجانية تكون واقفة أو الشبكة عندك حاجباها. جرب تعيد التشغيل. |
| البوت مش بيرد | شغّل `logs discord-bot`. اتأكد إن Message Content Intent متفعّل، وإن التوكن صح وجديد. |
| أوامر البوت مش ظاهرة | حط رقم السيرفر في `DISCORD_GUILD_ID` وأعد التشغيل، أو استنى لحد ساعة. |
| `pilot-init: the secrets volume is partly filled` | أول تشغيل اتقطع في النص. لو لسه مفيش بيانات تهمك، شغّل `docker volume rm guilddesk-pilot_pilot_secrets` وبعدين شغّل تاني. |

---

## 6) الخطوة الجاية بعد التجربة

لما التجربة تنجح، وتلاقي متاجر مستعدة تدفع، ننقل لسيرفر حقيقي. الخطوات في `docs/operations/staging.md`:
- استضافة شغالة 24 ساعة؛
- دومين ثابت؛
- إيميل حقيقي؛
- نسخ احتياطي تلقائي.

المشروع جاهز لده، بنفس فحوصات الأمان.
