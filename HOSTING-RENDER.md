# الحل المختار: Render (واجهة) + GitHub Actions (توليد) + Cloudflare KV (جلسة)

لا بطاقة، لا دفع، دائم ضمن الحدود المجانية المنشورة (تحقق 2026-12-27).

## لماذا لا مضيف واحد؟
لا يوجد مضيف مجاني بلا بطاقة يعطي Docker + Chromium بذاكرة كافية +
Volume دائم + عدم نوم معًا (الجدول في تقرير المقارنة):
HF Docker صار باقة مدفوعة، Northflank/Koyeb/Modal/Oracle بطاقة،
Render/Railway/SnapDeploy/Back4app ‏512MB أو أقل وبلا Volume (Railway
‏0.5GB Volume لكن $5/شهر تنفد مع التشغيل الدائم وينام).

## التقسيم
- **Render free**: واجهة البوت فقط (شات/استقبال/إرسال أوامر).
  ‏512MB/0.1CPU، ‏750 ساعة/شهر تكفي خدمة واحدة 24/7، ينام بعد
  15 دقيقة بلا زيارة → Worker cron ينادي /health كل 10 دقائق.
  لا Volume: لا حالة هنا. Bandwidth ‏5GB/شهر — الفيديوهات تُرسل
  من Actions لتيليجرام مباشرة فلا تستهلكها.
- **GitHub Actions (مستودع عام)**: التوليد الثقيل. Runners قياسية
  مجانية بلا حد دقائق للمستودعات العامة، job حتى 6 ساعات،
  Chromium وإنترنت حقيقيان (يصل Google)، ذاكرة كبيرة للتوليد
  المتوازي. يُشغَّل من البوت عبر dispatch.py على نفس render.yml
  الحالي (الوضع مشفّر في map_url: ‏vids-login:// / vids-gen://).
- **Cloudflare KV (الحساب والـnamespace الحاليان)**: جلسة Vids/Flow
  مشفّرة Fernet بمفتاح STATE_KEY، مقسّمة chunks ‏<20MiB
  (حد قيمة KV ‏25MiB، ‏1000 كتابة/يوم، ‏1GB تخزين).
  لا جلسة ولا سر في المستودع العام أو سجلاته.

## خطوات المالك (مرة واحدة)
1. Render: حساب بـGitHub (بلا بطاقة) → New → Blueprint → مستودع
   nour-motion-bot (يقرأ render.yaml) → خطة Free.
2. متغيرات Render: TELEGRAM_BOT_TOKEN, GEMINI_API_KEY,
   LOGIN_WORKER_URL, LOGIN_PROXY_KEY.
   توكن GitHub (PAT دقيق: Actions write على هذا المستودع فقط) يُضاف
   مخفيًا داخل تيليجرام: «حسابي» ← «🔑 إضافة التوكن (مخفي)» —
   رسالته تُحذف فورًا ويُحفظ مشفّرًا في KV. GH_DISPATCH_TOKEN
   في Render بديل اختياري فقط.
3. أسرار Actions تضاف: STATE_KEY (أي عبارة سرية طويلة) +
   LOGIN_WORKER_URL + LOGIN_PROXY_KEY (الموجودان: التوكن وGemini).
4. إيقاف النسخة المحلية حتى لا يتصارع بوتان على نفس التوكن.
5. في البوت: «حسابي» → دخول Vids مرة واحدة (يفتح job في Actions
   متصفحه ويرسل رابط relay الحالي)، ثم الجلسة تُحفظ مشفّرة.

## حدود صادقة
- أتمتة Vids/Flow غير رسمية؛ Google قد يقيّد الحساب أو يغيّر الواجهة،
  وIP مراكز البيانات قد يطلب تحققًا إضافيًا عند الدخول.
- Render free غير مخصص للإنتاج رسميًا؛ إعادة تشغيل محتملة،
  والواجهة تستعيد نفسها (health_wrapper) والحالة خارجها.
- Actions job واحد لكل مهمة؛ التوازي داخل job واحد (3 مشاهد).
- Railway يبقى خطة بديلة: حذف المشروع التجريبي الثاني يحرّر خانة،
  لكن Free ‏0.5GB RAM/Volume و$5 شهريًا لا تكفي Chromium متوازيًا.

## تنبيه workflow (مرة واحدة، لصق يدوي)
تطبيق Muse لا يملك صلاحية Workflows، فإضافة أسرار Actions وحدها
لا تكفي: لازم تمريرها في env داخل `.github/workflows/render.yml`
تحت خطوة Render، بجانب TELEGRAM_BOT_TOKEN وGEMINI_API_KEY:

```yaml
          LOGIN_WORKER_URL: ${{ secrets.LOGIN_WORKER_URL }}
          LOGIN_PROXY_KEY: ${{ secrets.LOGIN_PROXY_KEY }}
          STATE_KEY: ${{ secrets.STATE_KEY }}
```

متغير RENDER_URL مضبوط في Worker على رابط الخدمة، وkeep-alive
ينادي /health كل 10 دقائق (الـcron مضبوط أصلًا).

## بلا PAT (الطابور) — الحل الحالي
لا حاجة لتوكن GitHub: البوت يحط المهمة في طابور Cloudflare KV، وتشغيل
Actions المجدول (cron كل ٥ دقائق في render.yml) يسحبها وينفّذها.
المصادقة بتوكن تيليجرام الموجود أصلًا كسرّ في المستودع ومتغير في Render،
وجلسة Vids تُشفّر بمفتاح مشتق منه — لا أسرار إضافية.
التوكن الصالح إن وُجد يعطي بدءًا فوريًا؛ الطابور بديل تلقائي (انتظار ≤٥ دقائق).
