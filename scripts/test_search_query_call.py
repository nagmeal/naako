# 検索クエリ専用呼び出し（案C）の単体テスト（LLMは呼ばない）
# 実行: python scripts/test_search_query_call.py  （リポジトリ直下で）
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from agents import NaakoAgent


class FakeWS:
    def read(self, name):
        return "計画テキスト"

    def write(self, name, text):
        pass

    def append(self, name, text):
        pass


class FakeLLM:
    def __init__(self, query_text="LLM 軽量モデル 選び方 サイズ"):
        self.query_text = query_text
        self.calls = []

    def generate(self, agent, prompt, **kwargs):
        self.calls.append(prompt)
        if "クエリを1行だけ書いてください" in prompt:
            return self.query_text
        return "実行メモ／要点テキスト"


class FakeSkill:
    def __init__(self, input_kind):
        self.input = input_kind
        self.script = True  # execute() は真偽だけ見る


class FakeSkills:
    excluded = set()

    def __init__(self, input_kind):
        self.skill = FakeSkill(input_kind)
        self.captured = None

    def load_body(self, name):
        return ""

    def get(self, name):
        return self.skill

    def run_script(self, name, input_text):
        self.captured = input_text
        return 0, f"検索クエリ: {input_text}\n結果ダミー"


def make_agent(input_kind, query_text="LLM 軽量モデル 選び方 サイズ"):
    agent = NaakoAgent.__new__(NaakoAgent)
    agent.llm = FakeLLM(query_text)
    agent.ws = FakeWS()
    agent.skills = FakeSkills(input_kind)
    agent.goal = "Gemma 4とBonsai 2の違いを調べて、軽いモデルの選び方をまとめて"
    agent.ledger = []
    agent.points = []
    return agent


results = []
def check(label, cond):
    results.append(bool(cond))
    print(f"{'OK' if cond else 'NG'}: {label}")

# input: query のスキルには、生成したクエリが渡る
agent = make_agent("query")
entry = agent.execute("軽いモデルの選び方に関する情報を検索する", "nlp",
                      skill_name="web-search", task_name="選び方検索")
check("クエリが生成されてスクリプトに渡る",
      agent.skills.captured == "LLM 軽量モデル 選び方 サイズ")
check("台帳に ok で記録される", entry["status"] == "ok")

# クエリ生成が空ならタスク文にフォールバック
agent = make_agent("query", query_text="")
agent.execute("軽いモデルの選び方に関する情報を検索する", "nlp",
              skill_name="web-search", task_name="選び方検索")
check("空応答ではタスク文が渡る",
      agent.skills.captured == "軽いモデルの選び方に関する情報を検索する")

# 番号・引用符つきの応答は整形される
agent = make_agent("query", query_text="1. 「LLM 軽量モデル 選び方」")
agent.execute("軽いモデルの選び方に関する情報を検索する", "nlp",
              skill_name="web-search", task_name="選び方検索")
check("番号と引用符が取り除かれる",
      agent.skills.captured == "LLM 軽量モデル 選び方")

# input: task のスキルには従来どおりタスク文が渡る
agent = make_agent("task")
agent.execute("何かをする", "nlp", skill_name="some-skill", task_name="作業")
check("task 入力はタスク文のまま", agent.skills.captured == "何かをする")

print("PASS" if all(results) else "FAIL")
sys.exit(0 if all(results) else 1)
