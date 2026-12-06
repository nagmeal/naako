# 要点の重複除去（C）の単体テスト（LLMは呼ばない）
# 実行: python scripts/test_points_dedup.py  （リポジトリ直下で）
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from agents import NaakoAgent

agent = NaakoAgent.__new__(NaakoAgent)
agent.points = []

results = []
def check(label, point, expected_added):
    added = agent._add_point(point)
    results.append(added == expected_added)
    print(f"{'OK' if added == expected_added else 'NG'}: {label} "
          f"(added={added}, expected={expected_added})")

#  literal な重複は落とす
check("初回は追加", "Gemma 4の価格は見つからなかった。", True)
check("完全一致は重複", "Gemma 4の価格は見つからなかった。", False)
check("句読点・空白の差だけなら重複", "Gemma 4の価格は見つからなかった", False)
check("包含関係は重複", "Gemma 4の価格は見つからなかった。追加の検索でも同様だった。", False)
# 別物は残す（類似度で消してはいけない例）
check("対象が違う要点は残す", "Gemma 4の発売日は見つからなかった。", True)
check("数値が違う要点は残す", "Gemma 4のコンテキスト長は256K。", True)
check("数値が違う要点は残す2", "Gemma 4のコンテキスト長は128K。", True)
check("無関係な要点は残す", "挨拶文を2つ作成した。", True)

print("points:", len(agent.points))
print("PASS" if all(results) and len(agent.points) == 5 else "FAIL")
sys.exit(0 if all(results) and len(agent.points) == 5 else 1)
