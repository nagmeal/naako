# 失敗のRAG（依頼文で失敗を検索する）の単体テスト（LLMは呼ばない）
# 実行: python scripts/test_failure_search.py  （リポジトリ直下で）
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from agents import NaakoAgent


FAILURES = [
    {"at": "2026-12-04 10:00",
     "request": "Gemma 4とBonsai 2の違いを調べて、軽いモデルの選び方をまとめて",
     "failed": ["選び方検索"],
     "missing": "AIモデルの選び方に関する具体的なまとめが不足している"},
    {"at": "2026-12-05 09:00",
     "request": "短い挨拶文を2つ考えて",
     "failed": [],
     "missing": "挨拶文が1つしか作られなかった"},
    {"at": "2026-12-06 09:00",
     "request": "資料を取り込んでwikiページを作って",
     "failed": ["wiki取り込み"],
     "missing": "xlsx の読み取りに失敗した"},
]


class FakeWS:
    def read(self, name):
        if name == "failures.json":
            return json.dumps(FAILURES, ensure_ascii=False)
        return None

    def write(self, name, text):
        pass

    def append(self, name, text):
        pass


class FakeLLM:
    def __init__(self):
        self.prompts = []

    def generate(self, agent, prompt, **kwargs):
        self.prompts.append(prompt)
        return "1. [検索] 何かを調べる (タイプ: nlp)"


def make_agent():
    agent = NaakoAgent.__new__(NaakoAgent)
    agent.llm = FakeLLM()
    agent.ws = FakeWS()
    agent.skills = None
    agent.goal = ""
    agent.ledger = []
    agent.points = []
    return agent


results = []
def check(label, cond):
    results.append(bool(cond))
    print(f"{'OK' if cond else 'NG'}: {label}")

agent = make_agent()

hits = agent._search_failures("Gemma 4とBonsai 2の違いを調べて、軽いモデルの選び方をまとめて")
check("Gemma の依頼には Gemma の失敗が当たる",
      hits and "Gemma 4とBonsai 2" in hits[0]["request"])
check("関係ない失敗は混ざらない",
      all("挨拶" not in h["request"] and "wiki" not in h["request"] for h in hits))

hits2 = agent._search_failures("短い挨拶文を2つ考えて")
check("挨拶の依頼には挨拶の失敗が当たる",
      hits2 and "挨拶" in hits2[0]["request"])

hits3 = agent._search_failures("明日の天気を教えて")
check("無関係な依頼には何も当たらない", hits3 == [])

# plan() のプロンプト：当たった失敗だけが入る
agent.plan("Gemma 4とBonsai 2の違いを調べて")
p = agent.llm.prompts[-1]
check("計画に当たった失敗が入る", "過去の失敗" in p and "選び方検索" in p)
check("計画に無関係な失敗は入らない", "挨拶文が1つしか" not in p)

agent.plan("明日の天気を教えて")
p2 = agent.llm.prompts[-1]
check("当たらなければ失敗ブロック自体が無い", "過去の失敗" not in p2)

print("PASS" if all(results) else "FAIL")
sys.exit(0 if all(results) else 1)
