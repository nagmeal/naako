# parse_plan 緩和の単体テスト（LLMは呼ばない）
# 実行: python scripts/test_parse_plan.py  （リポジトリ直下で）
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from main import SimpleEngine
from skills import SkillLoader

engine = SimpleEngine.__new__(SimpleEngine)
engine.skills = SkillLoader("skills")

CASES = [
    # (計画テキスト, 期待する (name, description, type, skill) のリスト)
    ("1. [挨拶文作成] 挨拶文を2つ考える (タイプ: nlp)",
     [("挨拶文作成", "挨拶文を2つ考える", "nlp", None)]),
    ("1. [検索] Gemma 4について調べる (タイプ: nlp) (スキル: web-search)",
     [("検索", "Gemma 4について調べる", "nlp", "web-search")]),
    # 実例1: スキル名がタイプ欄に入る
    ("1. 資料を取り込む (タイプ: wiki-ingest)",
     [("タスク1", "資料を取り込む", "nlp", "wiki-ingest")]),
    ("1. 違いを調べる (タイプ: web-search)",
     [("タスク1", "違いを調べる", "nlp", "web-search")]),
    # 実例2: スキルとタイプの順序が逆
    ("1. [取り込み] 資料を取り込む (スキル: wiki-ingest) (タイプ: nlp)",
     [("取り込み", "資料を取り込む", "nlp", "wiki-ingest")]),
    # 実例3: ひとつの括弧にまとめる
    ("1. [検索] 違いを調べる (タイプ: nlp, スキル: web-search)",
     [("検索", "違いを調べる", "nlp", "web-search")]),
    # 実例4: タイプ欄なし
    ("1. 検索 Gemma 4の最新情報について検索する (スキル: web-search)",
     [("タスク1", "検索 Gemma 4の最新情報について検索する", "nlp", "web-search")]),
    # code タイプは維持
    ("1. [実装] スクリプトを書く (タイプ: code)",
     [("実装", "スクリプトを書く", "code", None)]),
    # タスクでない行は捨てる／複数行
    ("計画は以下の通りです。\n1. [調査] 価格を調べる (タイプ: nlp)\n2. [まとめ] 結果をまとめる (タイプ: nlp)\n以上です。",
     [("調査", "価格を調べる", "nlp", None),
      ("まとめ", "結果をまとめる", "nlp", None)]),
]

failed = 0
for i, (text, expected) in enumerate(CASES, 1):
    got = [(t["name"], t["description"], t["type"], t["skill"])
           for t in engine.parse_plan(text)]
    if got == expected:
        print(f"case {i}: OK")
    else:
        failed += 1
        print(f"case {i}: NG\n  expected: {expected}\n  got:      {got}")

print("PASS" if failed == 0 else f"FAIL ({failed} cases)")
sys.exit(1 if failed else 0)
