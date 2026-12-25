"""簡轉繁（docs/prompts.md）。模型寫著寫著會混進簡體，靠提示詞壓不住，所以輸出時換掉。

只動「確定是簡體」的字，和旁邊被它帶到的模稜兩可字。整段丟給 OpenCC 會改壞本來正確的繁體：台灣→臺灣、游標→遊標、只→隻。
"""
from __future__ import annotations

import re

import opencc

_tw = opencc.OpenCC("s2tw")
# 單獨轉會變、但繁體文章裡也會正常出現的字（皇后、公里、若干）。取自 OpenCC 的字表：它們同時是別的字的繁體寫法
_MAYBE = set("万丑丰于云亘仆价伙余佣僞党准几凶划占厂厘台叶吁后咨咸啓喫夸嫺嬀尸岩岳峯帘干广征愿挂据斗朴杠杰极柜樑涂涌淀游潙熏爲牀癡皁确祕种竈筑糉繮纔羣胜脣腊腌膻苧苹范"
             "荐蔘蔿虫蚝蜡蝎衆裏覈跖辟适郁采里鉢鍼鮎麪齶")
_SURE = {c for c in map(chr, range(0x4E00, 0xA000)) if c not in _MAYBE and _tw.convert(c) != c}
_PART = re.compile(r"[\u4e00-\u9fff]+|\n|[^\u4e00-\u9fff\n]+")
_HOLD = 24  # 連續的中文最多壓著這麼多字，畫面才不會等太久
_WRONG = re.compile("(?P<馬鈴薯>[馬马](?:鈴{2,}|铃{2,})薯?)|(?P<卷積>捲積)")  # qwen4 常寫錯的詞：「馬鈴鈴薯」「馬鈴鈴資料集」「捲積神經網路」


def _han(c: str) -> bool:
    return "\u4e00" <= c <= "\u9fff"


class Stream:
    """一段一段送進來。連續的中文湊完再轉（要看前後字才知道「发」是發還是髮），其他字元立刻放行。"""

    def __init__(self) -> None:
        self._buf, self._recent, self._raw = "", "", False

    def feed(self, piece: str) -> str:
        self._buf += piece
        i = len(self._buf)
        while i and _han(self._buf[i - 1]):
            i -= 1
        if len(self._buf) - i > _HOLD:
            i = len(self._buf)
        out, self._buf = self._convert(self._buf[:i]), self._buf[i:]
        return out

    def end(self) -> str:
        out, self._buf = self._convert(self._buf), ""
        return out

    def _convert(self, text: str) -> str:
        out = []
        for part in _PART.findall(text):
            if part == "\n":
                self._raw = False
            elif _han(part[0]):
                part = part if self._raw else self._run(_WRONG.sub(lambda m: m.lastgroup, part))
            elif part.rstrip().endswith("@"):
                self._raw = True  # 「@找 …」是拿去搜尋論文的，簡體論文就要用簡體找
            out.append(part)
        return "".join(out)

    def _run(self, run: str) -> str:
        sure = [c in _SURE for c in run]
        many = sum(sure) + sum(c in _SURE for c in self._recent) >= 3  # 附近一直出現簡體＝整段都是簡體
        self._recent = (self._recent + run)[-30:]
        if not many and not any(sure):
            return run
        full = _tw.convert(run)
        if len(full) != len(run):
            return run
        return "".join(t if c != "台" and (many or any(sure[max(0, i - 2):i + 3])) else c for i, (c, t) in enumerate(zip(run, full)))


def convert(text: str) -> str:
    s = Stream()
    return s.feed(text) + s.end()
