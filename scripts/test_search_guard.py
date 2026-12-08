# 決定的ガード（流れた検索の繰り返し防止）の単体テスト（LLMは呼ばない）
# 実行: python scripts/test_search_guard.py  （リポジトリ直下で）
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from agents import NaakoAgent


class FakeWS:
    def __init__(self):
        self.files = {}

    def read(self, name):
        return self.files.get(name)

    def write(self, name, text):
        self.files[name] = text

    def append(self, name, text):
        self.files[name] = self.files.get(name, "") + text


class FakeLLM:
    def generate(self, agent, prompt, **kwargs):
        if "クエリを1行だけ書いてください" in prompt:
            return "軽いモデルの選び方に関する情報を検索する"
        return "実行メモ／要点テキスト"


class FakeSkill:
    input = "query"
    script = True


class FakeSkills:
    excluded = set()

    def __init__(self):
        self.ran = []

    def load_body(self, name):
        return ""

    def get(self, name):
        return FakeSkill()

    def run_script(self, name, input_text):
        self.ran.append(input_text)
        return 0, f"検索クエリ: {input_text}\n結果ダミー"


def make_agent():
    agent = NaakoAgent.__new__(NaakoAgent)
    agent.llm = FakeLLM()
    agent.ws = FakeWS()
    agent.skills = FakeSkills()
    agent.goal = "Gemma 4とBonsai 2の違いを調べて、軽いモデルの選び方をまとめて"
    agent.ledger = []
    agent.points = []
    return agent


results = []
def check(label, cond):
    results.append(bool(cond))
    print(f"{'OK' if cond else 'NG'}: {label}")

# --- _same_query の照合規則 ---
check("完全一致は同じ", NaakoAgent._same_query("軽いモデルの選び方", "軽いモデルの選び方"))
check("包含（長い側に短い側）は同じ",
      NaakoAgent._same_query("LLMの軽量モデルの選び方", "LLMの軽量モデルの選び方に関する情報"))
check("別物は違う", not NaakoAgent._same_query("Gemma 4の技術仕様", "Bonsai 2の技術仕様"))
check("短すぎる包含は同じにしない", not NaakoAgent._same_query("価格", "価格と発売日"))

# --- _parse_search_output ---
out = ("検索クエリ: 軽いモデルの選び方に関する情報を検索する\n"
       "1. 軽自動車の選び方｜プロが教える比較検討ポイント\n"
       "   https://example.com\n"
       "2. 軽いキャリーケースのおすすめと選び方\n")
q, titles = NaakoAgent._parse_search_output(out)
check("クエリが抜ける", q == "軽いモデルの選び方に関する情報を検索する")
check("タイトルが抜ける", titles and titles[0].startswith("軽自動車の選び方"))

# --- 記録：未達＋印ありのときだけ ---
agent = make_agent()
entry = {
    "name": "選び方検索", "skill": "web-search", "status": "ok",
    "output": out,
    "point": "検索結果は軽自動車に関するもので、AIモデルの情報は含まれていなかった",
    "note": "",
}
agent.record_failure("依頼", [entry], missing="選び方の調査が不足")
misses = json.loads(agent.ws.files.get("search_misses.json", "[]"))
check("流れた検索が記録される", len(misses) == 1 and misses[0]["query"] == q)

agent2 = make_agent()
agent2.record_failure("依頼", [entry], missing="")
check("未達でなければ記録されない",
      "search_misses.json" not in agent2.ws.files)

agent3 = make_agent()
entry_ok = dict(entry, point="Gemma 4の仕様が取れた")
agent3.record_failure("依頼", [entry_ok], missing="不足あり")
check("印がなければ記録されない",
      "search_misses.json" not in agent3.ws.files)

# --- ガード：記録済みクエリは実行しない ---
agent4 = make_agent()
agent4.ws.files["search_misses.json"] = json.dumps(
    [{"at": "x", "query": q, "titles": []}], ensure_ascii=False)
e4 = agent4.execute("軽いモデルの選び方に関する情報を検索する", "nlp",
                    skill_name="web-search", task_name="選び方検索")
check("ガード発動時はスクリプトを実行しない", agent4.skills.ran == [])
check("台帳に error で残る", e4["status"] == "error")
check("出力に検索ガードの印がある", "検索ガード" in e4["output"])

# --- ガード：記録にないクエリは実行する ---
agent5 = make_agent()
e5 = agent5.execute("軽いモデルの選び方に関する情報を検索する", "nlp",
                    skill_name="web-search", task_name="選び方検索")
check("記録がなければ通常実行", agent5.skills.ran != [] and e5["status"] == "ok")

# --- アンカー抽出 ---
anchors = NaakoAgent._extract_anchors(
    "Gemma 4とBonsai 2の違いを調べて、なあこに混ぜる軽いモデルの選び方をまとめて")
check("アンカーに gemma が入る", "gemma" in anchors)
check("アンカーに bonsai が入る", "bonsai" in anchors)
check("汎用語モデルはアンカーに入らない", "モデル" not in anchors)
check("数字だけの語は入らない", "4" not in anchors and "2" not in anchors)

# --- アンカー判定：タイトルにアンカー無し → 記録（印がなくても） ---
agent6 = make_agent()
drift_out = ("検索クエリ: 軽いモデルの選び方に関する情報を検索する\n"
             "1. 軽自動車の選び方｜プロが教える比較検討ポイント\n"
             "2. 軽いキャリーケースのおすすめと選び方\n"
             "3. 買ってよかった軽自動車15選\n")
e6 = {"name": "選び方検索", "skill": "web-search", "status": "ok",
      "output": drift_out, "point": "上位5件はすべて軽自動車の選び方に関するものであった",
      "note": ""}
agent6.record_failure(
    "Gemma 4とBonsai 2の違いを調べて、軽いモデルの選び方をまとめて",
    [e6], missing="選び方の調査が不足")
misses6 = json.loads(agent6.ws.files.get("search_misses.json", "[]"))
check("アンカー無しタイトルは印なしでも記録される", len(misses6) == 1)

# --- アンカー判定：タイトルにアンカー有り → 記録されない ---
agent7 = make_agent()
hit_out = ("検索クエリ: Gemma 4とBonsai 2の違いを検索する\n"
           "1. Gemma 4 vs Bonsai 2 徹底比較\n"
           "2. Bonsai 2とは？Gemma 4と比較\n")
e7 = {"name": "比較検索", "skill": "web-search", "status": "ok",
      "output": hit_out, "point": "比較情報は含まれていなかった", "note": ""}
agent7.record_failure(
    "Gemma 4とBonsai 2の違いを調べて、軽いモデルの選び方をまとめて",
    [e7], missing="不足あり")
check("タイトルにアンカーがあれば記録されない",
      "search_misses.json" not in agent7.ws.files)

# --- アンカー無しの run は旧ルール（印）に倒れる ---
agent8 = make_agent()
e8 = {"name": "検索", "skill": "web-search", "status": "ok",
      "output": out, "point": "関係ない結果ばかりで、情報は含まれていなかった",
      "note": ""}
agent8.record_failure("短い挨拶文を考えて", [e8], missing="不足あり")
check("アンカー無し run は印で記録される",
      "search_misses.json" in agent8.ws.files)

print("PASS" if all(results) else "FAIL")
sys.exit(0 if all(results) else 1)
