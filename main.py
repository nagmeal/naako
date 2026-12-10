import re
import sys

import settings
from llm_client import LLMClient
from workspace_manager import WorkspaceManager
from agents import NaakoAgent
from skills import SkillLoader

MAX_STEPS = 10  # 1回の依頼で実行するタスク数の上限


class SimpleEngine:
    """
    単一ループの実行エンジン。
    計画 → 実行（スキル対応） → 要約、だけを行う。
    """
    def __init__(self, excluded_skills=None):
        self.llm = LLMClient()
        self.ws = WorkspaceManager()
        self.skills = SkillLoader(getattr(settings, "SKILLS_DIR", "skills"),
                                  exclude=set(excluded_skills or ()))
        self.naako = NaakoAgent(self.llm, self.ws, self.skills)

    def parse_plan(self, plan_text: str):
        """
        計画テキストをタスクのリストに変換する。
        形式: 1. [タスク名] 内容 (タイプ: nlp/code) [(スキル: name)]
        小さいモデルは [タスク名] を落とすことがあるので、括弧なしも許容する。
        書式のゆらぎにも読む側で耐える（2026-12-05 緩和。出す側は変えない）:
        - (タイプ: X) の X がスキル名ならスキルとして扱い、タイプは nlp
        - (スキル: name) は行内のどこにあっても拾う（1つの括弧に
          まとまっていても可）
        - タイプ欄が無くても番号付きの行は拾い、タイプは nlp とする
        """
        tasks = []
        for line in plan_text.strip().split("\n"):
            head = re.match(r"\d+\.\s+(?:\[(.*?)\]\s+)?(.*)$", line.strip())
            if not head:
                continue
            rest = head.group(2).strip()

            # スキルは行内のどこからでも拾う
            skill = None
            m = re.search(r"スキル:\s*([a-z0-9-]+)", rest)
            if m:
                skill = m.group(1)

            # タイプ。値がスキル名ならスキルとして扱う
            task_type = "nlp"
            m = re.search(r"タイプ:\s*([A-Za-z0-9-]+)", rest)
            if m:
                value = m.group(1)
                if value in ("nlp", "code"):
                    task_type = value
                elif self.skills.get(value) is not None and skill is None:
                    skill = value

            # 説明文から、タイプ/スキルを含む括弧書きを取り除く
            description = re.sub(
                r"\([^()]*?(?:タイプ:|スキル:)[^()]*?\)", "", rest).strip()
            description = re.sub(r"\s{2,}", " ", description)
            if not description:
                continue
            tasks.append({
                "name": head.group(1) or f"タスク{len(tasks) + 1}",
                "description": description,
                "type": task_type,
                "skill": skill,
            })
        return tasks

    def _run_tasks(self, tasks, results) -> None:
        """タスクのリストを実行し、結果台帳のエントリを results に追加する。"""
        for task in tasks:
            i = len(results) + 1
            skill_note = f" (スキル: {task['skill']})" if task.get("skill") else ""
            print(f"\n[実行 {i}] 「{task['name']}」{skill_note} を実行中...")
            entry = self.naako.execute(task["description"], task["type"],
                                       task.get("skill"), task["name"])
            print(f"結果: {entry['output'][:100]}...")
            print(f"要点: {entry.get('point', '')}")
            if entry["status"] == "error":
                print("⚠️ このタスクはエラーで終わりました（結果台帳に記録済み）。")
            results.append(entry)

    def run(self, user_request: str) -> str | None:
        """依頼を1件実行し、最終報告の文字列を返す（失敗時は None）。"""
        print(f"🚀 依頼を受信しました: {user_request}")

        # 実行ごとにメモを区切る（前回のメモは archive/ に退避）
        self.ws.rotate_memo(user_request)

        print("\n[計画] なあこが計画を立てています...")
        plan_text = self.naako.plan(user_request)
        print(f"計画:\n{plan_text}")

        tasks = self.parse_plan(plan_text)
        if not tasks:
            # 形式が崩れていたら、厳しめの指示でもう一度だけ計画させる
            print("⚠️ 計画を読み取れなかったため、形式を厳しくして再計画します。")
            plan_text = self.naako.plan(user_request, strict=True)
            print(f"計画:\n{plan_text}")
            tasks = self.parse_plan(plan_text)
        if not tasks:
            print("⚠️ 計画を読み取れませんでした。")
            # 計画が読めないのも失敗の一種として残す
            self.naako.record_failure(
                user_request, [], missing="計画の形式が崩れて読み取れなかった")
            return None
        if len(tasks) > MAX_STEPS:
            print(f"⚠️ タスクが {len(tasks)} 件あるため、先頭 {MAX_STEPS} 件だけ実行します。")
            tasks = tasks[:MAX_STEPS]

        results = []
        self._run_tasks(tasks, results)

        # 最終チェック: 最初の目標を達成したか照合する。
        # 未達なら台帳の詳細を見返し、残りステップでもう1周だけ計画し直す。
        achieved, missing = self.naako.check_goal(results)
        handover = ""
        if not achieved:
            print(f"⚠️ 目標チェック: 未達の可能性があります（{missing}）")
            if len(results) < MAX_STEPS:
                # 引き継ぎ役が申し送り文を書き、それを新しい依頼文として
                # 計画からやり直す。書けなければ従来の不足分リトライ。
                handover = self.naako.make_handover(
                    user_request, results, missing)
                if handover:
                    print("引き継ぎ文をもとに再計画します。")
                    retry_request = handover
                else:
                    print("失敗をふまえて再計画します。")
                    retry_request = f"{user_request}（前回の不足: {missing}）"
                retry_text = self.naako.plan(retry_request, reset=False)
                retry_tasks = self.parse_plan(retry_text)
                room = MAX_STEPS - len(results)
                if retry_tasks:
                    self._run_tasks(retry_tasks[:room], results)

        # 失敗を残す: エラーか未達があった run は failures.json に
        # 1件だけ記録する（次の計画で同じ轍を踏まないため）
        self.naako.record_failure(user_request, results,
                                  "" if achieved else missing)
        # 引き継ぎ文は教訓として残す（別日の同じ依頼で検索に当てる）
        if handover:
            self.naako.record_lesson(user_request, handover)

        print("\n[報告] なあこがまとめています...")
        summary = self.naako.summarize(user_request, results)
        print(f"\n✨ 完了報告:\n{summary}")
        return summary


if __name__ == "__main__":
    engine = SimpleEngine()
    if len(sys.argv) > 1:
        # 引数があれば1回だけ実行: python main.py "依頼文"
        engine.run(" ".join(sys.argv[1:]))
    else:
        # 引数なしは対話モード（/bye で終了）
        print("なあこ: ご依頼をどうぞ（/bye で終了します）")
        while True:
            try:
                user_input = input("あなた: ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if user_input in ("/bye", "exit", "quit"):
                print(settings.MESSAGES["exit"])
                break
            if user_input:
                engine.run(user_input)
