import json
import re
import unicodedata
from datetime import datetime

import settings
from llm_client import LLMClient
from workspace_manager import WorkspaceManager
from typing import List, Optional

POINT_MAX_CHARS = 100  # 要点1つの最大文字数
POINTS_MAX = 10        # 保持する要点の最大件数
LOW_TEMP = 0.1         # 圧縮・検証・照合など「決める」仕事の温度
FAILURES_MAX = 20      # 保持する失敗の最大件数（要点より少し長く残す）
FAILURES_PROMPT = 3    # 計画プロンプトに渡す失敗の最大件数（検索で当たった分）
LESSONS_MAX = 20       # 保持する教訓（引き継ぎ文）の最大件数
LESSONS_PROMPT = 2     # 計画プロンプトに渡す教訓の最大件数（検索で当たった分）
# 文殊の知恵: 計画役を3モデルに分担させ、統合役（main）が1つにまとめる。
# 採点はしない（2026-12-14、孝浩の決定：採点は基準を考えるための手段で、
# 統合がうまくいけば目的は果たせる）。順番に呼ぶ（VRAM 8GB）。
# モデルが無い環境（会社のマシン等）では案が揃わず、単独計画に落ちる。
MONJU_PLANNERS = ["gemma4:e4b", "gemma4:e2b", "ministral-3:3b"]


# なあこ（単一エージェント版）
# 計画・実行・要約を一人で担う。PDCAの多段構成は廃止し、
# 必要になったら「スキル」として外付けする方針。
class NaakoAgent:
    def __init__(self, llm_client: LLMClient, workspace: WorkspaceManager, skills=None):
        self.llm = llm_client
        self.ws = workspace
        self.skills = skills
        self.name = settings.AGENT_SETTINGS["main"]["name"]
        # 結果台帳: 段階どうしの受け渡しはモデルの文章ではなく、
        # 検証可能な結果（スクリプト出力・終了コード）で行う。
        self.ledger: List[dict] = []
        # 要点リスト: 作業中の「頭」に残すのは圧縮した要点だけ。
        # 詳細は台帳（results.json）に置き、要点だけが段階間を受け継ぐ。
        self.points: List[str] = []
        self.goal: str = ""

    def plan(self, user_request: str, strict: bool = False,
             reset: bool = True) -> str:
        # 依頼を最小タスクに分解し、plan.txt に保存して返す。
        prompt = f"""
ユーザーの依頼を分析し、最小単位のタスクに分解して計画を立ててください。
各タスクは一度に実行できる最小限の範囲にしてください。

タスクの粒度のルール（小さいモデルでも実行できるように）:
- 1タスクには動詞を1つだけ入れること（「〜して、〜する」は2つのタスクに分ける）
- 1タスクの成果物は1つだけにすること（出力の形が一言で言える粒度にする）
- タスクの説明は40字以内で書くこと
- 前のタスクの結果が必要な場合は、その内容をタスクの説明に含めること
- 検索タスクの説明は、そのまま検索クエリとして使われます。対象の名前（依頼に出てくる固有名詞や LLM・モデルなど）を必ず含めた、具体的な文にすること

依頼: {user_request}

出力形式（この形式の行だけを出力すること）:
1. [タスク名] 内容 (タイプ: nlp/code)
2. [タスク名] 内容 (タイプ: nlp/code)
"""
        if strict:
            prompt += """
注意: 挨拶や前置き、説明文は一切書かないでください。
番号付きのタスク行だけを出力してください。各行は必ず [タスク名] で始めてください。
"""
        if self.skills and self.skills.catalog_text():
            prompt += f"""
利用可能なスキル（役立つタスクには行末に (スキル: スキル名) を付けること）:
{self.skills.catalog_text()}
"""
        failures = self._search_failures(user_request)
        if failures:
            past = "\n".join(
                f"- {self._failure_line(f)}" for f in failures)
            prompt += f"""
過去の失敗（同じ轍を踏まないこと）:
{past}
"""
        lessons = self._search_lessons(user_request)
        if lessons:
            past_lessons = "\n\n".join(l["text"] for l in lessons)
            prompt += f"""
過去の教訓（前回の引き継ぎ。次にやることを優先すること）:
{past_lessons}
"""
        if not reset and (self.ledger or self.points):
            # 再計画では「試したこととその結果」を計画役に渡す（B'）。
            # 問いは「不足を埋めよ」ではなく「失敗をふまえて次どうするか」。
            # 立て直し方そのものはハーネス側で指示せず、思考モードの
            # 計画役に考えさせる（2026-12-07、孝浩の案）。
            tried = []
            for e in self.ledger:
                line = f"- {e.get('name', 'タスク')}: {e.get('point', '')}"
                if e.get("status") == "error":
                    line += "（エラーで失敗）"
                tried.append(line)
            if not tried:
                tried = [f"- {p}" for p in self.points]
            done = "\n".join(tried)
            prompt += f"""
これは再計画です。前回の計画と実行では目標に届きませんでした。
前回と同じやり方の繰り返しではなく、試したこととその結果をふまえて、
次にどうするかを考え直してください。

試したこととその結果:
{done}
"""
        plan = self._monju_plan(prompt)
        self.ws.write("plan.txt", plan)
        if reset:
            # 実行の開始で台帳と要点をリセットする（段階の区切り）。
            # 最終チェック後の再計画（reset=False）では引き継ぐ。
            self.goal = user_request
            self.ledger = []
            self._save_ledger()
            self.points = []
            self._save_points()
        return plan

    def _monju_plan(self, prompt: str) -> str:
        """文殊の知恵で計画を立てる。

        3モデルに同じ計画プロンプトを順番に投げ、統合役（main）が
        良いところを取り入れて1つの計画にまとめる。案が2つ未満しか
        揃わなければ単独計画に落ちる（モデルが無い環境でも壊れない）。
        """
        plans = []
        for model in MONJU_PLANNERS:
            try:
                text = self.llm.generate(
                    "main", prompt, think=True, num_predict=2048,
                    model_override=model)
            except Exception:
                continue
            text = (text or "").strip()
            # call_local は失敗時に "Error calling Ollama: ..." を返す。
            if text and not text.startswith("Error calling Ollama"):
                plans.append(text)
        if len(plans) < 2:
            return self.llm.generate("main", prompt, think=True,
                                     num_predict=2048)
        plans_text = "\n\n".join(
            f"--- 案{i} ---\n{p}" for i, p in enumerate(plans, 1))
        integrate_prompt = f"""次の計画の依頼について、{len(plans)}つの計画案があります。
それぞれの良いところを取り入れ、重複や無駄を除いて、最も良い計画を1つ作ってください。
粒度のルールと出力形式は元の依頼に従うこと。

元の依頼:
{prompt}

計画案:
{plans_text}
"""
        try:
            integrated = self.llm.generate(
                "main", integrate_prompt, think=True, num_predict=2048)
        except Exception:
            integrated = ""
        integrated = (integrated or "").strip()
        if integrated and not integrated.startswith("Error calling Ollama"):
            return integrated
        return plans[0]

    def _save_ledger(self) -> None:
        self.ws.write("results.json",
                      json.dumps(self.ledger, ensure_ascii=False, indent=1))

    @staticmethod
    def _normalize_point(text: str) -> str:
        """要点の照合用に正規化する（全角半角・句読点・空白の差を消す）。"""
        text = unicodedata.normalize("NFKC", text).lower()
        return re.sub(r"[\W_]+", "", text)

    def _add_point(self, point: str) -> bool:
        """要点を追加する。既存と実質同じ内容なら追加しない（重複除去）。

        判定は正規化した形での完全一致、または十分な長さでの包含関係。
        あいまいな類似度判定は使わない：「価格は見つからなかった」と
        「発売日は見つからなかった」のような別物の要点まで消してしまう
        ため（2026-12-06 に bigram 類似度で実測して不採用）。
        戻り値は追加したかどうか。
        """
        norm = self._normalize_point(point)
        if not norm:
            return False
        for existing in self.points:
            other = self._normalize_point(existing)
            if norm == other:
                return False
            shorter, longer = sorted((norm, other), key=len)
            if len(shorter) >= 10 and shorter in longer:
                return False
        self.points.append(point)
        return True

    def _save_points(self) -> None:
        self.ws.write("points.json",
                      json.dumps(self.points, ensure_ascii=False, indent=1))

    def _points_context(self) -> str:
        """実行ステップへ渡す文脈。要点だけを渡し、詳細は台帳に置く。"""
        lines = [f"目標: {self.goal}"]
        if self.points:
            lines.append("これまでの要点:")
            lines += [f"- {p}" for p in self.points]
        else:
            lines.append("これまでの要点: （まだありません）")
        return "\n".join(lines)

    def _load_failures(self) -> list:
        """永続ファイル failures.json から失敗リストを読む（壊れていたら空）。"""
        try:
            data = json.loads(self.ws.read("failures.json") or "[]")
            return data if isinstance(data, list) else []
        except Exception:
            return []

    @staticmethod
    def _failure_search_text(f: dict) -> str:
        """失敗1件の検索対象テキスト（依頼文＋失敗タスク＋不足）。"""
        parts = [f.get("request", "")]
        parts += f.get("failed", [])
        if f.get("missing"):
            parts.append(f["missing"])
        return " ".join(parts)

    @staticmethod
    def _score_hits(entries: list, user_request: str, text_of,
                    limit: int) -> list:
        """依頼文でエントリを検索し、当たったものだけを返す（決定的）。

        wiki-search と同じスコア付け（キーワード一致＋文字 bigram）。
        「直近何件か」ではなく「今の依頼に当たるか」が基準で、
        当たらなければ空を返す。短い文同士の bigram だけの偶然の
        一致はノイズになるため、キーワード一致があるか、bigram の
        合計が一定以上ある場合だけを当たったことにする。
        """
        if not entries:
            return []
        toks = re.split(r"[\s、。，．・:：/／「」（）()]+", user_request or "")
        words = [t for t in toks if len(t) >= 2]
        grams = set()
        for t in toks:
            s = re.sub(r"[^0-9A-Za-zぁ-んァ-ヶ一-龥]", "", t)
            for i in range(len(s) - 1):
                grams.add(s[i:i + 2])
        scored = []
        for idx, e in enumerate(entries):
            text = text_of(e)
            word_hits = sum(text.count(w) for w in words)
            gram_hits = sum(text.count(g) for g in grams)
            if word_hits == 0 and gram_hits < 5:
                continue
            scored.append((word_hits * 2 + gram_hits, idx, e))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        return [e for _, _, e in scored[:limit]]

    def _search_failures(self, user_request: str) -> list:
        """失敗を依頼文で検索し、当たったものだけを返す（失敗のRAG）。"""
        return self._score_hits(self._load_failures(), user_request,
                                self._failure_search_text, FAILURES_PROMPT)

    # --- 教訓（引き継ぎ文）の保存と検索 ---

    def _load_lessons(self) -> list:
        """永続ファイル lessons.json から教訓リストを読む。"""
        try:
            data = json.loads(self.ws.read("lessons.json") or "[]")
            return data if isinstance(data, list) else []
        except Exception:
            return []

    @staticmethod
    def _lesson_search_text(l: dict) -> str:
        """教訓1件の検索対象テキスト（元の依頼文＋引き継ぎ文）。"""
        return f"{l.get('request', '')} {l.get('text', '')}"

    def _search_lessons(self, user_request: str) -> list:
        """教訓を依頼文で検索し、当たったものだけを返す。"""
        return self._score_hits(self._load_lessons(), user_request,
                                self._lesson_search_text, LESSONS_PROMPT)

    def record_lesson(self, request: str, text: str) -> None:
        """引き継ぎ文を教訓として lessons.json に残す（決定的）。

        同じ依頼文（正規化して一致）の教訓があれば新しいもので
        置き換え、上限を超えたら古いものから落とす。回転アーカイブ
        の対象外（failures.json と同じ扱い）。
        """
        if not text:
            return
        lessons = self._load_lessons()
        key = self._normalize_point(request)
        lessons = [l for l in lessons
                   if self._normalize_point(l.get("request", "")) != key]
        lessons.append({
            "date": datetime.now().isoformat(timespec="seconds"),
            "request": request,
            "text": text,
        })
        lessons = lessons[-LESSONS_MAX:]
        self.ws.write("lessons.json",
                      json.dumps(lessons, ensure_ascii=False, indent=1))

    def make_handover(self, request: str, results: list,
                      missing: str) -> str:
        """引き継ぎ役: 台帳の事実から次の挑戦への申し送り文を書く。

        材料は台帳の事実に限定し、出力の骨格（目的／分かったこと／
        うまくいかなかったやり方／次にやること）はこちらで決める。
        一般論の反省は書かせない。失敗したら空文字を返し、呼び出し
        側は従来のリトライにフォールバックする。
        """
        tried = []
        for e in results:
            mark = "失敗" if e.get("status") == "error" else "完了"
            tried.append(f"- {e.get('name', '')}（{mark}）")
        points = "\n".join(f"- {p}" for p in self.points) or "（なし）"
        prompt = f"""あなたは引き継ぎ役です。失敗した作業について、次の挑戦のための申し送り文を書いてください。

目的（元の依頼）:
{request}

やったこと:
{chr(10).join(tried) or '（なし）'}

分かったこと（要点）:
{points}

達成できなかった理由:
{missing or '（不明）'}

申し送り文は次の4つの見出しで書いてください。材料に無いことは書かないでください。一般論や感想は書かないでください。
目的:
分かったこと:
うまくいかなかったやり方:
次にやること:"""
        try:
            text = self.llm.generate("main", prompt, temperature=LOW_TEMP,
                                     num_predict=512)
        except Exception:
            return ""
        return (text or "").strip()

    @staticmethod
    def _failure_line(f: dict) -> str:
        """失敗1件を計画プロンプト用の1行に整形する（決定的）。"""
        parts = []
        if f.get("failed"):
            parts.append("失敗タスク: " + "、".join(f["failed"]))
        if f.get("missing"):
            parts.append(f"未達: {f['missing']}")
        return f"{f.get('request', '')} — " + "／".join(parts)

    def record_failure(self, request: str, results: list,
                       missing: str = "") -> None:
        """run の終わりに、失敗を最大1件だけ failures.json へ残す。

        台帳の error と最終チェックの「不足」から決定的に作る（LLMは
        使わない）。エラーも未達もない run では何も残さない。ファイルは
        回転アーカイブの対象外で、上限を超えたら古いものから捨てる。
        """
        failed = [e["name"] for e in results if e.get("status") == "error"]
        if not failed and not missing:
            return
        failures = self._load_failures()
        failures.append({
            "at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "request": request[:40],
            "failed": failed,
            "missing": missing,
        })
        self.ws.write("failures.json", json.dumps(
            failures[-FAILURES_MAX:], ensure_ascii=False, indent=1))

    def verify_output(self, task_description: str, entry: dict) -> tuple:
        """文章タスクの出力から、裏付けのない主張の行を取り除く。

        スクリプト系の出力はハーネスが作る事実なので対象外（呼び出し側で
        振り分ける）。成果物の本文（作ることが依頼された文章そのもの）は
        常に残し、行為・出典などの主張で台帳と要点に裏付けがない行だけを
        除く。検証が失敗したら原文のまま通す（フェイルオープン）。
        戻り値: (検証済み本文, 除いた行数)
        """
        output = (entry.get("output") or "").strip()
        if not output:
            return output, 0
        facts = []
        for e in self.ledger:
            if e.get("skill") and e.get("status") == "ok":
                facts.append(f"- [{e['name']}] {e['output'][:400]}")
        facts += [f"- 要点: {p}" for p in self.points]
        facts_text = "\n".join(facts) if facts else "（まだ事実はありません）"
        prompt = f"""あなたは成果物の検証役です。タスクの出力から「作り話の行」だけを特定してください。

大原則（絶対の事実）:
- このタスクの実行役は、文章を作ることしかできません。検索・取得・アクセス・ダウンロード・ファイル操作などの外部への行為は、一切していません。
- それなのに外部への行為を「した」と書いている行は、すべて作り話です。例外はありません。
- 調べた結果として具体的な情報源や数値を挙げている行も、この実行役には裏付けが無いので作り話です。
- ただし、下の「分かっている事実」に書かれている内容を言い換えた行は、裏付けがあるので残してください。

残す行:
- 成果物の本文（依頼されて作った文章・案・リスト・クエリそのもの）
- 意見・提案・一般的な説明

タスク: {task_description}

分かっている事実（結果台帳と要点）:
{facts_text}

出力:
{output[:2000]}

出力形式: 作り話の行が無ければ「OK」とだけ書いてください。ある場合は、作り話の行を、出力の文面そのままで1行ずつ列挙してください。説明は書かないでください。"""
        try:
            text = self.llm.generate("main", prompt, temperature=LOW_TEMP)
        except Exception:
            return output, 0
        text = (text or "").strip()
        if not text or text == "OK" or text.startswith("Error calling"):
            return output, 0

        def norm(s: str) -> str:
            return s.strip().lstrip("-*・ ").strip()

        targets = [norm(l) for l in text.splitlines() if norm(l)]
        kept, removed = [], 0
        for line in output.splitlines():
            n = norm(line)
            hit = bool(n) and any(
                n == t or (len(t) >= 10 and t in n) or (len(n) >= 10 and n in t)
                for t in targets)
            if hit:
                removed += 1
            else:
                kept.append(line)
        if removed == 0:
            return output, 0
        return "\n".join(kept).strip(), removed

    def _make_search_queries(self, task_description: str) -> list:
        """検索スキル用に、タスク文から検索クエリを3つ作る（案C改）。

        1つだけだとタスク文の曖昧さ（「軽いモデル」等）を写したまま
        検索が流れることが多かった（2026-12-21実測で3回中2回）。
        文殊と同じく数で補う：角度の違うクエリを3つ出させ、全部検索して
        結果を統合する。失敗したらタスク文1つにフォールバックする。
        """
        prompt = f"""次のタスクで Web 検索をします。検索エンジンに渡すクエリを3つ書いてください。

目標: {self.goal}
タスク: {task_description}

ルール:
- 3つのクエリは角度を変えること（対象そのもの／選び方・基準／具体的な数値や仕様、など）
- クエリは「キーワードをスペースで並べた形」にすること（文章にしない）
- 対象の分野が分かる語（LLM・AIモデル・パラメータ数など、タスクの文脈に合うもの）を必ず含めること
- 目標やタスクに出てくる固有名詞はそのまま使うこと
- クエリを1行に1つ、3行だけ出力すること（説明・前置き・引用符は不要）

例:
タスク「軽いモデルの選び方に関する情報を検索する」
→
LLM 軽量モデル 選び方 パラメータ数 VRAM
ローカルLLM 小さいモデル 比較 性能
AIモデル 量子化 サイズ 精度 トレードオフ
"""
        try:
            text = self.llm.generate("main", prompt, temperature=LOW_TEMP,
                                     num_predict=256)
        except Exception:
            return [task_description]
        queries = []
        seen = set()
        for line in (text or "").splitlines():
            line = line.strip()
            line = re.sub(r"^\d+[.、．]\s*", "", line)
            line = line.strip("「」\"'").strip()
            if not line:
                continue
            key = self._normalize_point(line)
            if key in seen:
                continue
            seen.add(key)
            queries.append(line[:100])
            if len(queries) >= 3:
                break
        return queries or [task_description]

    def _merge_search_outputs(self, outputs: list) -> str:
        """複数クエリの検索結果を、URL重複を除いて1つに統合する。

        各出力は web-search スクリプトの形式（検索クエリ行＋番号付き
        タイトル/URL/要約）を前提に、URLをキーに重複を落とす。
        形式が違う出力はそのまま後ろに付ける。
        """
        seen_urls = set()
        blocks = []
        for out in outputs:
            lines = (out or "").strip().splitlines()
            if not lines:
                continue
            head = [ln for ln in lines if ln.startswith("検索クエリ:")]
            items = []
            i = 0
            while i < len(lines):
                m = re.match(r"^\d+\.\s+(.*)$", lines[i])
                if m:
                    item = [lines[i]]
                    url = ""
                    j = i + 1
                    while j < len(lines) and lines[j].startswith("   "):
                        item.append(lines[j])
                        if lines[j].strip().startswith("http"):
                            url = lines[j].strip()
                        j += 1
                    if url and url in seen_urls:
                        pass  # 重複は落とす
                    else:
                        if url:
                            seen_urls.add(url)
                        items.append(item)
                    i = j
                else:
                    i += 1
            if items:
                block = head[:1]
                for n, item in enumerate(items, 1):
                    block.append(re.sub(r"^\d+\.", f"{n}.", item[0]))
                    block.extend(item[1:])
                blocks.append("\n".join(block))
            elif not head:
                blocks.append("\n".join(lines))
            else:
                blocks.append("\n".join(head + ["（新しい結果なし）"]))
        return "\n\n".join(blocks)

    def compress_point(self, entry: dict) -> str:
        """タスク結果を要点1つ（100字以内）に圧縮する専用呼び出し。

        「やる」と「要点に残す」を分けるための独立したワンショット。
        失敗したら決定的フォールバック（出力の先頭行を100字で切る）。
        圧縮の入力は検証済み本文（あれば）を優先し、作り話を要点に
        混ぜない。
        """
        output = entry.get("verified_output")
        if output is None:
            output = entry.get("output") or ""
        output = output.strip()
        fallback = ""
        for line in output.splitlines():
            if line.strip():
                fallback = line.strip().lstrip("# ").strip()
                break
        if entry.get("status") == "error" and not fallback:
            fallback = f"{entry.get('name', 'タスク')}: エラーで終了"
        fallback = fallback[:POINT_MAX_CHARS]
        if not output:
            return fallback or f"{entry.get('name', 'タスク')}: 結果なし"
        prompt = f"""次のタスク結果を、要点1つに圧縮してください。
条件: {POINT_MAX_CHARS}字以内、1行、事実だけを書くこと。
前置き・説明・「要点:」などの見出しは付けないこと。

タスク: {entry.get('name', '')}
結果:
{output[:1200]}"""
        try:
            text = self.llm.generate("main", prompt, temperature=LOW_TEMP)
        except Exception:
            text = ""
        for line in (text or "").splitlines():
            line = line.strip().lstrip("- ").strip()
            if line.startswith("要点:") or line.startswith("要点："):
                line = line[3:].strip()
            if line and not line.startswith("Error calling"):
                return line[:POINT_MAX_CHARS]
        return fallback

    def _prioritize_points(self) -> None:
        """要点が上限を超えたら、目標に照らして大事なものだけ残す。"""
        numbered = "\n".join(
            f"{i}. {p}" for i, p in enumerate(self.points, 1))
        prompt = f"""目標: {self.goal}

現在の要点リスト:
{numbered}

要点が多すぎます。目標に対して「今一番大事なもの」だけを最大{POINTS_MAX}件選び、
選んだ要点をそのままの文で、1行に1つずつ出力してください。
新しい文を作らないでください。"""
        try:
            text = self.llm.generate("main", prompt, temperature=LOW_TEMP)
        except Exception:
            text = ""
        kept = []
        for line in (text or "").splitlines():
            line = line.strip().lstrip("- ").strip()
            line = line.split(". ", 1)[-1] if ". " in line[:5] else line
            if line in self.points and line not in kept:
                kept.append(line)
        if kept:
            self.points = kept[:POINTS_MAX]
        else:
            # 選べなかったら新しいものを残す（決定的フォールバック）
            self.points = self.points[-POINTS_MAX:]

    def check_goal(self, results: Optional[List[dict]] = None) -> tuple:
        """最終チェック: 最初の目標を達成したかを要点と成否で照合する。

        戻り値: (達成したか, 不足の説明)。読み取れなければ達成扱いにし、
        無限にやり直さない。
        """
        entries = results if results is not None else self.ledger
        statuses = "\n".join(
            f"- [{e['name']}] status={e['status']}" for e in entries)
        points = "\n".join(f"- {p}" for p in self.points) or "（要点なし）"
        prompt = f"""依頼（目標）: {self.goal}

これまでの要点:
{points}

タスクの成否:
{statuses}

この目標は達成できましたか。次の形式だけで答えてください。
達成: はい、または いいえ
不足: （未達の場合だけ、何が足りないかを1行で）"""
        try:
            text = self.llm.generate("main", prompt, temperature=LOW_TEMP,
                              think=True, num_predict=2048)
        except Exception:
            return True, ""
        import re
        m = re.search(r"達成[:：]\s*(はい|いいえ)", text or "")
        if not m or m.group(1) == "はい":
            return True, ""
        m2 = re.search(r"不足[:：]\s*(.+)", text or "")
        return False, (m2.group(1).strip() if m2 else "目標の一部が未達")

    def execute(self, task_description: str, task_type: str,
                skill_name: Optional[str] = None,
                task_name: str = "") -> dict:
        # タスクを1件実行し、結果を台帳に記録して返す。
        # スクリプトを持つスキルでは、台帳の「出力」はスクリプトの生出力
        # （検証可能な事実）とし、モデルの文章は「補足」に分ける。
        if (skill_name and self.skills
                and skill_name in getattr(self.skills, "excluded", set())):
            # 封印スキル（APIモードの code-agent 等）は実行せず台帳に残す
            entry = {
                "name": task_name or task_description,
                "skill": skill_name,
                "status": "error",
                "output": f"スキル '{skill_name}' はこのモードでは封印されています。",
                "note": "",
            }
            entry["point"] = entry["output"][:POINT_MAX_CHARS]
            self._add_point(entry["point"])
            self._save_points()
            self.ledger.append(entry)
            self._save_ledger()
            self.ws.append("memo.txt",
                           f"[{task_description}] 封印スキルのため未実行: {skill_name}")
            return entry
        skill_block = ""
        script_result = None
        if skill_name and self.skills:
            body = self.skills.load_body(skill_name)
            if body:
                skill_block += f"\n\n【スキル手順: {skill_name}】\n{body}"
            skill = self.skills.get(skill_name)
            if skill and skill.script:
                # スクリプトへの入力は SKILL.md の input 宣言で切り替える
                # （task = タスク本文 / plan = 計画テキスト plan.txt /
                #   query = クエリ専用呼び出しで作った検索クエリ）
                input_text = task_description
                if getattr(skill, "input", "task") == "plan":
                    input_text = self.ws.read("plan.txt") or task_description
                    script_result = self.skills.run_script(skill_name, input_text)
                elif getattr(skill, "input", "task") == "query":
                    # クエリを3つ出させて全部検索し、結果を統合する
                    outputs = []
                    rcs = []
                    for q in self._make_search_queries(task_description):
                        rc_q, out_q = self.skills.run_script(skill_name, q)
                        rcs.append(rc_q)
                        outputs.append(out_q)
                    script_result = (0 if any(rc == 0 for rc in rcs) else 1,
                                     self._merge_search_outputs(outputs))
                else:
                    script_result = self.skills.run_script(skill_name, input_text)
                rc, out = script_result
                skill_block += f"\n\n【スクリプト実行結果 (終了コード {rc})】\n{out}"

        prompt = f"""
以下のタスクを実行してください。
要点は参考情報です。要点が無くても、タスク文だけで実行してください。{skill_block}

タスク: {task_description}
{self._points_context()}
"""
        note = self.llm.generate("main", prompt)

        if script_result is not None:
            rc, out = script_result
            entry = {
                "name": task_name or task_description,
                "skill": skill_name,
                "status": "ok" if rc == 0 else "error",
                "output": out.strip(),
                "note": note.strip(),
            }
        else:
            entry = {
                "name": task_name or task_description,
                "skill": skill_name,
                "status": "ok",
                "output": note.strip(),
                "note": "",
            }
        # 文章タスクの出力は、書き足しと圧縮の前に裏付けを検証する
        # （スクリプト系の出力はハーネスが作る事実なので検証しない）
        if script_result is None and entry["status"] == "ok":
            verified, removed = self.verify_output(task_description, entry)
            entry["verified_output"] = verified
            entry["removed_lines"] = removed
        # 要点は圧縮専用の呼び出しで作り、台帳と要点リストの両方に残す
        if entry.get("removed_lines") and not (entry.get("verified_output") or "").strip():
            entry["point"] = (f"{entry['name']}: 出力に裏付けのない記述があり"
                              "下書きから除いた")[:POINT_MAX_CHARS]
        else:
            entry["point"] = self.compress_point(entry)
        self._add_point(entry["point"])
        if len(self.points) > POINTS_MAX:
            self._prioritize_points()
        self._save_points()
        self.ledger.append(entry)
        self._save_ledger()
        self._append_draft(entry)
        self.ws.append("memo.txt",
                       f"[{task_description}] 完了: {entry['output'][:50]}...")
        return entry

    def _append_draft(self, entry: dict) -> None:
        """成果物の下書きに、この段階の書き足しを追記する。

        最終成果物は「最後に一気に生成するもの」ではなく、各段階が
        少しずつ書き足してきた蓄積として作る（下書きはディスクに置く
        ので、1回の生成量に縛られず大きくできる）。
        """
        removed = entry.get("removed_lines", 0)
        if entry.get("status") == "error":
            body = "（このタスクはエラーで終了しました）"
        else:
            body = (entry.get("verified_output")
                    if entry.get("verified_output") is not None
                    else entry.get("output") or "").strip()[:4000]
        if not body and not removed:
            return
        section = f"\n## {entry.get('name', 'タスク')}\n"
        if body:
            section += f"{body}\n"
        if removed:
            section += f"（裏付けのない記述 {removed}行を除いた）\n"
        self.ws.append("draft.md", section)

    def _draft_body(self) -> str:
        """下書きの本文（ヘッダ行を除いた書き足し部分）を返す。"""
        raw = self.ws.read("draft.md")
        lines = raw.splitlines()
        while lines and (lines[0].startswith("# 成果物下書き")
                         or lines[0].startswith("依頼:")):
            lines.pop(0)
        return "\n".join(lines).strip()

    def summarize(self, user_request: str,
                  results: Optional[List[dict]] = None) -> str:
        # 成果物は下書きの蓄積を「提出」する形を基本にする。
        # 報告役の仕事は全文の生成ではなく、導入を書いて提出すること。
        # 下書きが無い場合だけ、従来どおり台帳から生成する。
        draft = self._draft_body()
        if draft:
            points = "\n".join(f"- {p}" for p in self.points) or "（要点なし）"
            prompt = f"""
依頼に対する作業が終わりました。最終報告の導入だけを書いてください。
本文（各段階が書き足した成果物）はこの後にそのまま続きます。
導入は3〜5行で、要点をもとに何ができたかを伝えてください。
本文の内容を繰り返さないでください。要点に無い事実は書かないでください。

依頼: {user_request}

要点:
{points}
"""
            intro = self.llm.generate("report", prompt)
            return f"{intro.strip()}\n\n---\n\n{draft}"
        # 結果台帳をもとに最終報告をまとめる。
        # 「出力」（事実）を根拠にし、「補足」（実行役の解釈）は参考に留める。
        entries = results if results is not None else self.ledger
        lines = []
        for e in entries:
            line = f"- [{e['name']}] status={e['status']}\n  出力: {e['output'][:400]}"
            if e.get("note"):
                line += f"\n  補足（実行役の解釈）: {e['note'][:200]}"
            lines.append(line)
        joined = "\n".join(lines)
        prompt = f"""
依頼に対する作業が終わりました。結果台帳をもとに、最終報告を短くまとめてください。
「出力」は検証可能な事実、「補足」は実行役の解釈です。報告は出力を根拠にし、
補足だけにしか無い内容は事実として断定しないでください。
結果に無い推測はしないでください。

依頼: {user_request}

結果台帳:
{joined}
"""
        # 最終報告だけは性格付けありの "report" 設定で生成する
        return self.llm.generate("report", prompt)
