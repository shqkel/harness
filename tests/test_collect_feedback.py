"""collect_feedback.py 시험 — `python3 -m unittest discover tests`"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/evolve/scripts/collect_feedback.py"
sys.path.insert(0, str(SCRIPT.parent))
from collect_feedback import cells, tree_hash  # noqa: E402

HEAD = "| 날짜 | 원문 | 고친 내용 | 범위 | 하네스 | 반영 |\n|---|---|---|---|---|---|\n"


def project(top, name, rows, version, day="2026-01-01", legacy=False):
    p = top / name
    (p / "specs/001-a").mkdir(parents=True)
    (p / "specs/index.md").write_text(
        "| 하네스 | 표기 | 산출물 |\n|---|---|---|\n| report-writer | `rw` | out/ |\n\n"
        "| 번호 | 제목 | 하네스 | 상태 |\n|---|---|---|---|\n| [001](001-a/spec.md) | 가 | `rw` | Done |\n", encoding="utf-8")
    body = f"## 실행 로그\n\n| 날짜 | 이벤트 | 결과 |\n|---|---|---|\n| {day} | 사용자 지적: 길다 | 줄임 |\n" if legacy else f"## 피드백\n\n{HEAD}{rows}\n"
    (p / "specs/001-a/spec.md").write_text(
        f"# 스펙 001\n\n```markdown\n## 피드백\n{HEAD}| x | 예시 | x | 하네스 | x | |\n```\n\n{body}", encoding="utf-8")
    sk = p / ".claude/skills/report-writer"
    sk.mkdir(parents=True)
    (sk / "SKILL.md").write_text("v1", encoding="utf-8")
    old = time.time() - 9999
    os.utime(sk / "SKILL.md", (old, old))
    (p / ".claude/harness-lock.json").write_text(json.dumps({"harnesses": {"report-writer": {
        "version": version, "hash": tree_hash([sk]), "agents": [], "skills": ["report-writer"],
        "installed_at": datetime.fromtimestamp(time.time() - 5000).isoformat(timespec="seconds")}}}), encoding="utf-8")
    return p


def run(*a):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, a)], capture_output=True, text=True, encoding="utf-8")


class Collect(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.top = Path(self.tmp.name)

    def data(self, *a):
        r = run("--all", self.top, "--json", *a)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_cells(self):
        self.assertEqual(cells(r"| a \| b | `x|y` | |"), ["a | b", "`x|y`", ""])

    def test_table_and_alias(self):
        project(self.top, "p1", "| 2026-01-02 | 서론이 길다 | 줄임 | 하네스 후보 | | |", "2026-01-01")
        got = self.data()["feedback"]
        self.assertEqual(len(got), 1)   # 코드 블록 안 템플릿 예시는 세지 않는다
        self.assertEqual((got[0]["harness"], got[0]["installed"]), ("report-writer", "2026-01-01"))

    def test_project_only_is_hidden(self):
        project(self.top, "p1", "| 2026-01-02 | 로고를 왼쪽에 | 옮김 | 이 프로젝트 | | |\n| 2026-01-02 | 표가 깨진다 | 고침 | 하네스 | | |", "2026-01-01")
        out = run("--all", self.top).stdout
        self.assertIn("표가 깨진다", out)
        self.assertNotIn("로고를 왼쪽에", out)

    def test_recurrence_needs_new_version(self):
        project(self.top, "p1", "| 2026-01-02 | 서론이 길다 | 줄임 | 하네스 | | 반영 2026-02-01 |", "2026-01-01")
        project(self.top, "p2", "| 2026-03-01 | 앞부분이 길다 | 줄임 | 하네스 후보 | | |", "2026-02-01")
        project(self.top, "p3", "| 2026-03-01 | 옛 판에서 길다 | 줄임 | 하네스 후보 | | |", "2026-01-01")
        part = run("--all", self.top).stdout.split("# 2.")[1].split("# 3.")[0]
        self.assertIn("앞부분이 길다", part)
        self.assertNotIn("옛 판에서 길다", part)

    def source(self, body):
        f = self.top / "src/report-writer/.claude/skills/report-writer/SKILL.md"
        f.parent.mkdir(parents=True)
        f.write_text(body, encoding="utf-8")
        return self.top / "src"

    def check(self, status, *a):
        project(self.top, "p1", f"| 2026-01-02 | 서론이 길다 | 줄임 | 하네스 | | {status} |", "2026-01-01")
        return self.data(*a)["feedback"][0]["check"]

    PROOF = "반영 2026-02-01 · `.claude/skills/report-writer/SKILL.md`「서론은 한 문단」"

    def test_applied_is_confirmed_in_source(self):
        src = self.source("- **서론은\n  한 문단**으로".replace("**", ""))
        got = self.check(self.PROOF, "--source", src)
        self.assertEqual((got["state"], got["not_installed"], got["installed"]), ("확인됨", ["p1"], []))
        self.assertEqual(run(self.top / "p1", "--source", src, "--check").returncode, 0)

    def test_applied_but_missing_in_source(self):
        src = self.source("다른 내용")
        got = self.check(self.PROOF, "--source", src)
        self.assertEqual((got["state"], len(got["missing"])), ("원본에 없음", 1))
        self.assertEqual(run(self.top / "p1", "--source", src, "--check").returncode, 1)
        self.assertEqual(run(self.top / "p1", "--source", src).returncode, 0)

    def test_applied_without_proof_or_source(self):
        self.assertEqual(self.check("반영 2026-02-01")["state"], "근거 없음")
        self.assertEqual(run(self.top / "p1", "--check").returncode, 1)

    def test_applied_without_source(self):
        self.assertEqual(self.check(self.PROOF)["state"], "확인 못 함")

    def test_every_proof_must_hold_and_stay_inside(self):
        src = self.source("서론은 한 문단")
        (self.top / "secret.md").write_text("비밀", encoding="utf-8")
        got = self.check(self.PROOF + ", ../../secret.md「비밀」", "--source", src)
        self.assertEqual((got["state"], got["missing"]), ("원본에 없음", ["../../secret.md「비밀」"]))

    def test_codex_layout_without_lock(self):
        proof = self.PROOF.replace(".claude/skills/report-writer/", ".agents/skills/report-writer.orchestrate/")
        f = self.top / "src/report-writer/.agents/skills/report-writer.orchestrate/SKILL.md"
        f.parent.mkdir(parents=True)
        f.write_text("서론은 한 문단", encoding="utf-8")
        src = self.top / "src"
        project(self.top, "p1", f"| 2026-01-02 | 서론이 길다 | 줄임 | 하네스 | | {proof} |", "2026-01-01")
        p2 = project(self.top, "p2", "| 2026-03-01 | 앞부분이 길다 | 줄임 | 하네스 후보 | | |", "2026-01-01")
        (p2 / ".claude/harness-lock.json").unlink()
        f = p2 / ".agents/skills/report-writer.orchestrate/SKILL.md"
        f.parent.mkdir(parents=True)
        f.write_text("서론은 한 문단", encoding="utf-8")
        self.assertEqual(self.data("--source", src)["feedback"][0]["check"]["installed"], ["p2"])
        part = run("--all", self.top, "--source", src).stdout.split("# 2.")[1].split("# 3.")[0]
        self.assertIn("앞부분이 길다", part)

    def test_unreadable_status_fails_check(self):
        src = self.source("서론은 한 문단")
        for i, s in enumerate(("반영", "반영 완료", self.PROOF.replace(" 2026-02-01", "함"), self.PROOF + "「하나 더」",
                               self.PROOF.replace("서론은 한 문단", " "))):
            p = project(self.top, f"q{i}", f"| 2026-01-02 | 길다 | 줄임 | 하네스 | | {s} |", "2026-01-01")
            r = run(p, "--source", src, "--check")
            self.assertEqual(r.returncode, 1, s)
            self.assertIn("[못 읽음]", r.stdout, s)

    def test_two_harnesses_in_one_row(self):
        src = self.source("서론은 한 문단")
        f = src / "other/.claude/skills/other/my dir/x.md"
        f.parent.mkdir(parents=True)
        f.write_text("둘째 규칙", encoding="utf-8")
        p = project(self.top, "p1", f"| 2026-01-02 | 길다 | 줄임 | 하네스 | `report-writer` + `other` | {self.PROOF}, `.claude/skills/other/my dir/x.md`「둘째 규칙」 |", "2026-01-01")
        r = run(p, "--source", src, "--check")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("[확인됨] report-writer + other", r.stdout)

    def test_filters_do_not_hide_failures(self):
        project(self.top, "p1", "| 2026-01-02 | 길다 | 줄임 | 하네스 | | 반영 2026-02-01 |", "2026-01-01")
        self.assertEqual(run(self.top / "p1", "--harness", "other", "--check").returncode, 1)
        self.assertEqual(run(self.top / "p1", "--since", "2027-01-01", "--check").returncode, 1)

    def test_applied_without_fix_fails_check(self):
        src = self.source("서론은 한 문단")
        p = project(self.top, "p1", f"| 2026-01-02 | 길다 | | 하네스 | | {self.PROOF} |", "2026-01-01")
        self.assertEqual(run(p, "--source", src, "--check").returncode, 1)

    def test_other_table_in_section(self):
        rows = "| 2026-01-02 | 길다 | 줄임 | 하네스 | | |\n\n| 2026-01-03 | 짧다 | 늘림 | 하네스 | | |\n\n| 말 | 뜻 |\n|---|---|\n| 대기 | 아직 |"
        project(self.top, "p1", rows, "2026-01-01")
        self.assertEqual([r["quote"] for r in self.data()["feedback"]], ["길다", "짧다"])

    def test_unfixed_result_is_listed(self):
        project(self.top, "p1", "| 2026-01-02 | 제목이 틀렸다 | | 이 프로젝트 | | |", "2026-01-01")
        self.assertIn("결과물을 고친 기록이 없다: 제목이 틀렸다", run("--all", self.top).stdout)

    def test_edited_copy(self):
        p = project(self.top, "p1", "", "2026-01-01")
        self.assertEqual(self.data()["edited"], [])
        (p / ".claude/skills/report-writer/SKILL.md").write_text("v1 + 손 수정", encoding="utf-8")
        out = run("--all", self.top).stdout
        self.assertIn("비교 안 함", out)
        self.assertNotIn("원본과 다른 파일", out)
        src = self.top / "src/report-writer/.claude/skills/report-writer"
        src.mkdir(parents=True)
        (src / "SKILL.md").write_text("v2", encoding="utf-8")
        e = self.data("--source", self.top / "src")["edited"]
        self.assertEqual(e[0]["changed"], [{"file": "skills/report-writer/SKILL.md", "state": "원본과 다름"}])

    def test_legacy(self):
        project(self.top, "p1", "", "2026-01-01", legacy=True)
        self.assertEqual(len(self.data()["legacy"]), 1)
        self.assertNotIn("길다", run("--all", self.top).stdout)

    def test_empty_table_is_not_legacy(self):
        p = project(self.top, "p1", "", "2026-01-01")
        with (p / "specs/001-a/spec.md").open("a", encoding="utf-8") as f:
            f.write("\n## 실행 로그\n\n| 날짜 | 이벤트 | 결과 |\n|---|---|---|\n| 2026-01-01 | 사용자 요청 | 시작 |\n")
        self.assertEqual(self.data()["legacy"], [])

    def test_scope_in_backticks(self):
        project(self.top, "p1", "| 2026-01-02 | 로고를 왼쪽에 | 옮김 | `이 과정` | | |", "2026-01-01")
        self.assertNotIn("로고를 왼쪽에", run("--all", self.top).stdout)

    def test_bad_input(self):
        self.assertEqual(run("--all", self.top / "none").returncode, 2)
        self.assertEqual(run(self.top, "--source", self.top / "none").returncode, 2)
        self.assertEqual(run().returncode, 2)
        self.assertEqual(run(self.top / "none").returncode, 2)

    def test_template_columns_match(self):
        t = (ROOT / "skills/harness/references/spec-tracking.md").read_text(encoding="utf-8")
        tpl = re.search(r"## spec\.md 템플릿\s*\n+```markdown\n(.*?)\n```", t, re.S).group(1)
        self.assertIn(HEAD.splitlines()[0], tpl)


if __name__ == "__main__":
    unittest.main()
