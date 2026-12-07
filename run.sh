#!/data/data/com.termux/files/usr/bin/bash
cd ~ || exit 1
SITE="https://jonessteph589-ai.github.io/Shop"
ENVF="$HOME/.shop_env"

if [ "$1" = "stop" ]; then
  pkill -f server.py; pkill cloudflared; termux-wake-unlock 2>/dev/null
  echo "تم إيقاف الخادم والنفق"; exit 0
fi

if [ ! -f "$ENVF" ]; then
  echo "أول مرة فقط: اكتب البيانات بلوحة إنجليزية"
  read -r -p "BOT_TOKEN: " T
  read -r -p "ADMIN_ID: " A
  printf 'export BOT_TOKEN="%s"\nexport ADMIN_ID="%s"\n' "$T" "$A" > "$ENVF"
  chmod 600 "$ENVF"
fi
. "$ENVF"

pkill -f server.py; pkill cloudflared; sleep 1
termux-wake-lock 2>/dev/null
nohup python server.py > server.log 2>&1 &
nohup cloudflared tunnel --url http://localhost:8080 > tunnel.log 2>&1 &
echo "جاري تشغيل الخادم والنفق..."

U=""
for i in $(seq 1 40); do
  U=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' tunnel.log | head -1)
  [ -n "$U" ] && break
  sleep 2
done
if [ -z "$U" ]; then
  echo "ما ظهر رابط للنفق. جرّب VPN وأعد التشغيل."; exit 1
fi
sleep 3
if ! pgrep -f server.py > /dev/null; then
  echo "الخادم توقف. آخر الأخطاء:"; tail -n 8 server.log; exit 1
fi

echo
echo "الخادم شغّال."
echo "رابط النفق: $U"
echo
echo "ضع هذا السطر بملف products.json بدل القديم:"
echo "\"api\": \"$U\","
echo

for i in $(seq 1 60); do
  A=$(curl -s "$SITE/products.json?v=$RANDOM" | grep -o '"api"[^,]*' | grep -o 'https://[^"]*')
  if [ "$A" = "$U" ]; then
    echo "المتجر مربوط بالخادم. جاهز للاستخدام."; exit 0
  fi
  [ "$i" -eq 1 ] && echo "بانتظار تحديث products.json بالرابط الجديد..."
  sleep 5
done
echo "لم يتحدّث الرابط بعد. تأكد أنك حفظت التعديل (Commit) بنفس الرابط."
