"""文殊の知恵（計画の3モデル統合）の単体テスト。

検証すること:
- 3モデルに順番に計画を出させ、統合役の結果が plan() の戻り値になる
- 統合プロンプトに元の依頼と3案が入っている
- モデルが欠けても（エラー文字列）残りで統合する
- 案が2つ未満なら単独計画に落ちる
- 統合が失敗したら1つ目の案を使う
"""
import sys
import tempfile

sys.path.insert(0, ".")

from agents import NaakoAgent, MONJU_PLANNERS
from workspace_manager import WorkspaceManager


class FakeLLM:
    """model_override ごとに違う案を返し、統合呼び出しでは統合結果を返す。"""

    def __init__(self, missing=(), integrate_fail=False):
        self.missing = set(missing)
        self.integrate_fail = integrate_fail
        self.calls = []  # (model_override, prompt)

    def generate(self, role, prompt, **kw):
        model = kw.get("model_override")
        self.calls.append((model, prompt))
        if "計画案があります" in prompt:
            if self.integrate_fail:
                return "Error calling Ollama: boom"
            return "1. [統合] まとめた計画 (タイプ: nlp)"
        if model in self.missing:
            return "Error calling Ollama: model not found"
        return f"1. [{model}] の案 (タイプ: nlp)"


def make_agent(llm):
    ws = WorkspaceManager(workspace_dir=tempfile.mkdtemp())
    return NaakoAgent(llm, ws, skills=None)


def main():
    # 1. 3モデル＋統合で、統合結果が返る
    llm = FakeLLM()
    agent = make_agent(llm)
    plan = agent.plan("何か調べてまとめて")
    assert "統合" in plan, plan
    models = [m for m, _ in llm.calls]
    assert models[:3] == MONJU_PLANNERS, models
    assert models[3] is None, models  # 統合役は main（上書きなし）
    integrate_prompt = llm.calls[3][1]
    for m in MONJU_PLANNERS:
        assert f"[{m}] の案" in integrate_prompt, integrate_prompt
    assert "何か調べてまとめて" in integrate_prompt
    print("OK: 3案を統合した計画が返り、統合プロンプトに材料が入っている")

    # 2. 1モデル欠けても残り2案で統合する
    llm = FakeLLM(missing={"ministral-3:3b"})
    agent = make_agent(llm)
    plan = agent.plan("何か調べてまとめて")
    assert "統合" in plan, plan
    assert "2つの計画案" in llm.calls[-1][1]
    print("OK: 1モデル欠けても2案で統合する")

    # 3. 案が2つ未満なら単独計画に落ちる
    llm = FakeLLM(missing={"gemma4:e2b", "ministral-3:3b"})
    agent = make_agent(llm)
    plan = agent.plan("何か調べてまとめて")
    assert "の案" in plan and "統合" not in plan, plan
    assert not any("計画案があります" in p for _, p in llm.calls)
    print("OK: 案が揃わなければ単独計画に落ちる")

    # 4. 統合が失敗したら1つ目の案を使う
    llm = FakeLLM(integrate_fail=True)
    agent = make_agent(llm)
    plan = agent.plan("何か調べてまとめて")
    assert "の案" in plan and "統合" not in plan, plan
    print("OK: 統合失敗時は1つ目の案を使う")

    print("PASS")


if __name__ == "__main__":
    main()
