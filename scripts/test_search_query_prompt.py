# 検索クエリ具体性の単体テスト（LLMは呼ばない）
# 実行: python scripts/test_search_query_prompt.py  （リポジトリ直下で）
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
        return "1. [検索] LLMの軽いモデルの選び方 (タイプ: nlp)"


agent = NaakoAgent.__new__(NaakoAgent)
agent.llm = FakeLLM()
agent.ws = FakeWS()
agent.skills = None
agent.goal = ""
agent.ledger = []
agent.points = []

agent.plan("Gemma 4とBonsai 2の違いを調べて、軽いモデルの選び方をまとめて")
p = agent.llm.prompts[-1]

results = []
def check(label, cond):
    results.append(bool(cond))
    print(f"{'OK' if cond else 'NG'}: {label}")

check("検索クエリの1行が入っている", "そのまま検索クエリとして使われます" in p)
check("対象の名前を含める指示がある", "対象の名前" in p)
check("従来のルール（動詞1つ）が残っている", "1タスクには動詞を1つだけ入れること" in p)
check("従来のルール（40字以内）が残っている", "タスクの説明は40字以内で書くこと" in p)
check("従来のルール（成果物1つ）が残っている", "1タスクの成果物は1つだけにすること" in p)

print("PASS" if all(results) else "FAIL")
sys.exit(0 if all(results) else 1)
