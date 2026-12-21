# 検索クエリ専用呼び出し（案C改：3クエリ）の単体テスト（LLMは呼ばない）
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
    def __init__(self, query_text="LLM 軽量モデル 選び方 サイズ\nローカルLLM 小さいモデル 比較\nAIモデル 量子化 精度"):
        self.query_text = query_text
        self.calls = []

    def generate(self, agent, prompt, **kwargs):
        self.calls.append(prompt)
        if "クエリを3つ書いてください" in prompt:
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
        self.captured_all = []

    def load_body(self, name):
        return ""

    def get(self, name):
        return self.skill

    def run_script(self, name, input_text):
        self.captured = input_text
        self.captured_all.append(input_text)
        return 0, (f"検索クエリ: {input_text}\n上位1件:\n"
                   f"1. ダミー記事 {input_text}\n   https://example.com/{len(self.captured_all)}")


def make_agent(input_kind, query_text="LLM 軽量モデル 選び方 サイズ\nローカルLLM 小さいモデル 比較\nAIモデル 量子化 精度"):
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
check("クエリが3つ生成されて全部スクリプトに渡る",
      agent.skills.captured_all == ["LLM 軽量モデル 選び方 サイズ",
                                     "ローカルLLM 小さいモデル 比較",
                                     "AIモデル 量子化 精度"])
check("台帳に ok で記録される", entry["status"] == "ok")

# クエリ生成が空ならタスク文にフォールバック
agent = make_agent("query", query_text="")
agent.execute("軽いモデルの選び方に関する情報を検索する", "nlp",
              skill_name="web-search", task_name="選び方検索")
check("空応答ではタスク文が1つ渡る",
      agent.skills.captured_all == ["軽いモデルの選び方に関する情報を検索する"])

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

# 同じクエリの重複は除かれる
agent = make_agent("query", query_text="LLM 選び方\nLLM 選び方\nAIモデル 比較")
agent.execute("軽いモデルの選び方に関する情報を検索する", "nlp",
              skill_name="web-search", task_name="選び方検索")
check("重複クエリは除かれる",
      agent.skills.captured_all == ["LLM 選び方", "AIモデル 比較"])

# 統合時にURL重複は落ちる
agent = make_agent("query")
merged = agent._merge_search_outputs([
    "検索クエリ: q1\n上位2件:\n1. 記事A\n   https://example.com/a\n2. 記事B\n   https://example.com/b",
    "検索クエリ: q2\n上位2件:\n1. 記事A再掲\n   https://example.com/a\n2. 記事C\n   https://example.com/c",
])
check("URL重複が統合で落ちる",
      merged.count("https://example.com/a") == 1 and "記事C" in merged)

print("PASS" if all(results) else "FAIL")
sys.exit(0 if all(results) else 1)
