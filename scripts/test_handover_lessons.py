"""引き継ぎ役と教訓（lessons.json）の単体テスト。

検証すること:
- make_handover が骨格つきの文を返し、材料（タスク名・不足）が
  プロンプトに入っている
- LLM が失敗したら空文字（フォールバック可能）
- record_lesson で保存でき、同じ依頼文は置き換わる
- _search_lessons が当たる依頼には教訓を返し、無関係な依頼には
  何も返さない
- plan() のプロンプトに教訓ブロックが入り、無関係な教訓は入らない
"""
import sys

sys.path.insert(0, ".")

from agents import NaakoAgent
from workspace_manager import WorkspaceManager


class FakeLLM:
    def __init__(self, reply="", fail=False):
        self.reply = reply
        self.fail = fail
        self.prompts = []

    def generate(self, role, prompt, **kw):
        self.prompts.append(prompt)
        if self.fail:
            raise RuntimeError("boom")
        if "引き継ぎ役" in prompt:
            return self.reply
        return "1. 調べる (タイプ: nlp)"


def make_agent(tmp, llm):
    ws = WorkspaceManager(workspace_dir=tmp)
    return NaakoAgent(llm, ws, skills=None)


HANDOVER = ("目的:\nGemma 4とBonsai 2の違いを調べる\n"
            "分かったこと:\n直接比較の資料は見つからなかった\n"
            "うまくいかなかったやり方:\n違いをまとめて検索した\n"
            "次にやること:\nモデルごとに仕様を調べる")


def main():
    import tempfile
    tmp = tempfile.mkdtemp()
    results = [{"name": "違いを検索する", "status": "ok"},
               {"name": "選び方を検索する", "status": "error"}]

    # 1. make_handover が文を返し、材料がプロンプトに入っている
    llm = FakeLLM(reply=HANDOVER)
    agent = make_agent(tmp, llm)
    text = agent.make_handover("Gemma 4とBonsai 2の違いを調べて",
                               results, "比較表が不足")
    assert text == HANDOVER, text
    p = llm.prompts[-1]
    assert "違いを検索する" in p and "比較表が不足" in p, p
    print("OK: 引き継ぎ文が返り、材料がプロンプトに入っている")

    # 2. LLM 失敗時は空文字
    agent2 = make_agent(tmp, FakeLLM(fail=True))
    assert agent2.make_handover("依頼", results, "不足") == ""
    print("OK: LLM失敗時は空文字（フォールバック可能）")

    # 3. record_lesson の保存と置き換え
    agent.record_lesson("Gemma 4とBonsai 2の違いを調べて", HANDOVER)
    lessons = agent._load_lessons()
    assert len(lessons) == 1 and lessons[0]["text"] == HANDOVER
    agent.record_lesson("Gemma 4とBonsai 2の違いを調べて", "新しい教訓")
    lessons = agent._load_lessons()
    assert len(lessons) == 1 and lessons[0]["text"] == "新しい教訓"
    print("OK: 教訓が保存され、同じ依頼文は置き換わる")

    # 4. 検索: 当たる依頼には返り、無関係な依頼には返らない
    agent.record_lesson("短い挨拶文を考えて", "目的:\n挨拶文\n次にやること:\n短くする")
    hits = agent._search_lessons("Gemma 4とBonsai 2の違いを調べて")
    assert hits and hits[0]["text"] == "新しい教訓", hits
    assert agent._search_lessons("明日の天気を教えて") == []
    print("OK: 教訓の検索が当たり外れを正しく分ける")

    # 5. plan() のプロンプトに教訓ブロックが入り、無関係な教訓は入らない
    llm3 = FakeLLM()
    agent3 = make_agent(tmp, llm3)
    agent3.plan("Gemma 4とBonsai 2の違いを調べて")
    prompt = llm3.prompts[-1]
    assert "過去の教訓" in prompt and "新しい教訓" in prompt, prompt
    assert "挨拶文" not in prompt.split("過去の教訓")[1], prompt
    print("OK: 計画に当たった教訓だけが入る")

    print("PASS")


if __name__ == "__main__":
    main()
