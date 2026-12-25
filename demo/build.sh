#!/bin/sh
# 組成展示網站：原本的前端（不含後台）+ 錄好的資料，index.html 多插 demo.js 和貼連結用的說明（share.html）。用法：sh demo/build.sh <輸出資料夾>
set -eu
cd "$(dirname "$0")/.."
mkdir -p "$1"
for f in frontend/*; do
  [ "$f" = frontend/console ] || cp -R "$f" "$1/"
done
cp -R demo/demo.js demo/data.json demo/lang demo/files demo/share.jpg "$1/"
sed -e 's|<script src="boot.js"|<script src="demo.js"></script>\n&|' -e '/<title>/r demo/share.html' frontend/index.html > "$1/index.html"
grep -q 'src="demo.js"' "$1/index.html" && grep -q 'og:image' "$1/index.html"
# 404 頁的路徑從網站的根開始寫；GitHub Pages 多一層 /lantern/
sed 's#="/#="/lantern/#g' frontend/404.html > "$1/404.html"
