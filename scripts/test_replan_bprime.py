# 再計画 B' の単体テスト（LLMは呼ばない。generate を差し替えて捕まえる）
# 実行: python scripts/test_replan_bprime.py  （リポジトリ直下で）
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from agents import NaakoAgent


class FakeWS:
    def read(self, name):
        return None

    def write(self, name, text):
        pass


class FakeLLM:
    def __init__(self):
        self.prompts = []

    def generate(self, agent, prompt, **kwargs):
        self.prompts.append(prompt)
        return "1. [再試行] 別の方法で調べる (タイプ: nlp)"


agent = NaakoAgent.__new__(NaakoAgent)
agent.llm = FakeLLM()
agent.ws = FakeWS()
agent.skills = None
agent.goal = "Gemma 4とBonsai 2の違いを調べて"
agent.ledger = [
    {"name": "比較情報検索", "status": "ok",
     "point": "直接比較情報は得られなかった。"},
    {"name": "選び方情報検索", "status": "error",
     "point": "検索がエラーになった。"},
]
agent.points = ["直接比較情報は得られなかった。"]

results = []
def check(label, cond):
    results.append(bool(cond))
    print(f"{'OK' if cond else 'NG'}: {label}")

# 再計画（reset=False）: 新しい問いと材料が入る
agent.plan("依頼（前回の不足: 比較情報が不足）", reset=False)
p = agent.llm.prompts[-1]
check("新しい問い（考え直してください）が入っている", "考え直してください" in p)
check("試したこととその結果ブロックがある", "試したこととその結果:" in p)
check("タスク名＋要点が材料に入っている",
      "- 比較情報検索: 直接比較情報は得られなかった。" in p)
check("エラーのタスクに失敗の印がある", "（エラーで失敗）" in p)
check("旧来の問い（足りない分だけ）は残っていない",
      "足りない分だけを計画してください" not in p)

# 初回計画（reset=True）: 再計画ブロックは入らない
agent.plan("依頼", reset=True)
p = agent.llm.prompts[-1]
check("初回計画には再計画ブロックが入らない", "これは再計画です" not in p)

print("PASS" if all(results) else "FAIL")
sys.exit(0 if all(results) else 1)
