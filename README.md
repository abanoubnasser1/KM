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

## التسطيب (على الجهازين)
1. فك ضغط الملفات في أي فولدر.
2. دبل كليك على **`Install KM.cmd`**.
   - لو الويندوز (Smart App Control) منعه: افتح الفولدر، واكتب السطر ده في شريط العنوان فوق ودوس Enter:
     `powershell -ExecutionPolicy Bypass -File install_km.ps1`
   - لو Python مش موجود، بينزّله من python.org ويسطّبه لوحده (من غير صلاحيات أدمن).
   - بعدها بيسطّب KM، ويعمل أيقونة على سطح المكتب وفي Start، ويخليه يشتغل مع الويندوز، ويفتحه.
   - لو Python متسطّب أصلاً، تقدر بدل كده تعمل دبل كليك على `setup_km.pyw`.
3. اكتب **نفس الرقم السري** على الجهازين، واختار مكان الجهاز التاني.
4. أول مرة الويندوز هيسأل عن الـ Firewall: اختار **Allow** للشبكات الخاصة (Private).

للإزالة: Settings ← Apps ← KM ← Uninstall.

البرنامج من غير أي مكتبات خارجية — Python بس. شباك البرنامج بيستخدم WebView2 اللي جاي مع ويندوز 11، ولو مش موجود بيفتح في Microsoft Edge.

## For developers
- `km_core.py` — networking (TCP 24860, UDP discovery 24861), encryption (PBKDF2 key from the PIN, HMAC handshake, SHAKE-256 stream + BLAKE2b tags), input capture/injection, file transfer.
- `km_win.py` — icon drawing, clipboard, tray icon, hotkey, file pickers.
- `km_window.py` — frameless native window hosting WebView2 through ctypes; `km_page.html` — the interface.
- `KM.pyw` — the app; serves the interface on 127.0.0.1 with a random token.
- `python test_core.py` — self-test (no real input is touched).
- `python KM.pyw --preview --window` — demo window with a pretend second PC.
