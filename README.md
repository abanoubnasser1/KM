<p align="center"><img src="KM.png" width="96" alt="KM"></p>

# KM

ماوس وكيبورد واحد لجهازين على نفس الشبكة — كأن الشاشتين جنب بعض.
One mouse and keyboard for two Windows PCs on the same network.

## المميزات
- **مفيش جهاز رئيسي:** نفس البرنامج على الجهازين، وأي ماوس يروح لأي شاشة، وأي كيبورد يكتب في الجهاز اللي الماوس عليه.
- الجهازين بيلاقوا بعض لوحدهم على الشبكة (أو اكتب الـ IP بإيدك).
- تغيير مكان الجهاز التاني (يمين / شمال / فوق / تحت) والبرنامج شغال، والجهاز التاني بيتظبط لوحده.
- نسخ ولصق النص بين الجهازين.
- نقل ملفات وفولدرات في الاتجاهين: سحب وإفلات، أو اختيار، أو `Ctrl+Alt+C` للملفات المنسوخة. اللي بيوصل بيتحفظ في `Downloads\KM` وبيتنسخ لوحده (`Ctrl+V`).
- الاتصال متشفّر بالرقم السري.
- `Ctrl+Alt+Q` يرجّع الماوس والكيبورد لجهازك في أي وقت.
- أيقونة جنب الساعة بتتغير لونها حسب الحالة، ويقدر يشتغل مع الويندوز.

## التشغيل
1. سطّب Python 3.10 أو أحدث من [python.org](https://www.python.org/downloads/) على **الجهازين**.
2. حط الملفات `KM.pyw` و `km_core.py` و `km_win.py` في فولدر واحد.
3. دبل كليك على `KM.pyw` (أو `pythonw KM.pyw`).
4. اكتب **نفس الرقم السري** على الجهازين، واختار مكان الجهاز التاني.
5. أول مرة الويندوز هيسأل عن الـ Firewall: اختار **Allow** للشبكات الخاصة (Private).

البرنامج من غير أي مكتبات خارجية — Python بس. الشباك بيفتح في Microsoft Edge كشباك برنامج.

## For developers
- `km_core.py` — networking (TCP 24860, UDP discovery 24861), encryption (PBKDF2 key from the PIN, HMAC handshake, SHAKE-256 stream + BLAKE2b tags), input capture/injection, file transfer.
- `km_win.py` — icon drawing, clipboard, tray icon, hotkey, file pickers.
- `KM.pyw` — the app and its window (local web page on 127.0.0.1 with a random token).
- `python test_core.py` — self-test (no real input is touched).
- `pythonw KM.pyw --preview` — demo window with a pretend second PC.
