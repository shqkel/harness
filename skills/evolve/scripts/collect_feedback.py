#!/usr/bin/env python3
"""여러 프로젝트의 스펙에서 사용자 피드백을 모아 하네스별로 보여 준다. 읽기만 한다.

    collect_feedback.py <프로젝트 폴더>… [--all <상위 폴더>] [--harness 이름] [--source <하네스 원본 저장소>]
                        [--since YYYY-MM-DD] [--legacy] [--json] [--check]

보여 주는 것
  0. 반영 확인                 「반영」 칸에 적힌 근거 `경로「문구」` 가 하네스 원본에 실제로 있는지(--source),
                              프로젝트에 설치된 사본에도 있는지. 결과물에서 고쳤는지는 「고친 내용」 칸으로 본다
  1. 아직 정하지 않은 피드백   spec.md 「피드백」 표에서 「반영」 칸이 비었거나 `대기` 인 행
  2. 재발 확인                 이미 반영한 피드백과, 그 뒤 새 판을 설치한 프로젝트에서 나온 피드백
  3. 손으로 고친 설치본        `.claude/harness-lock.json` 의 지문과 달라진 사본 (사본에만 있는 수정)
  4. 표가 없는 옛 스펙 (--legacy)   결정 기록·실행 로그에서 사용자 지시로 보이는 행

같은 뜻의 피드백인지, 하네스로 올릴지는 판정하지 않는다. 그것은 읽는 쪽(evolve 스킬)의 일이다.
문구가 있다는 것까지만 확인한다. 그 규칙이 지켜지는지는 2번(재발)으로 본다.
하네스 파일은 Claude Code(`.claude/`)와 Codex(`.agents/`·`.codex/`) 배치를 모두 읽는다.
종료 코드: 0. 넘겨받은 폴더가 없으면 2. --check 를 주면 반영했다는데 확인되지 않은 행, 읽지 못한 반영 칸,
고친 내용이 빈 채 반영된 행이 있을 때 1. --harness·--since 로 가린 행도 센다.
"""
import argparse
import hashlib
import json
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
SAID = re.compile(r"사용자|승인자|발주자|피드백|지적|요청|지시|정정|user|feedback", re.I)
APPLIED = re.compile(r"^반영\s*(?:함\s*)?(\d{4}-\d{2}-\d{2})|^applied\s+(\d{4}-\d{2}-\d{2})", re.I)
OPEN = {"", "-", "—", "대기", "미정", "open", "pending"}
EVIDENCE = re.compile(r"(?:`([^`]+)`\s*|([^\s`「」·,]+))「([^」]*[^\s」][^」]*)」")   # `경로`「그 파일에 있어야 할 문구」
ROOTS = (".claude", ".agents", ".codex")
CLOCK_SLACK = 60   # 설치가 끝나는 동안 쓰인 파일을 손 수정으로 세지 않는다


def cells(line):
    """표 한 줄 → 칸 목록. 코드 안과 `\\|` 의 세로줄은 칸 경계가 아니다."""
    line = line.strip()
    out, cur, code, i = [], "", False, 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and line[i + 1:i + 2] == "|":
            cur += "|"
            i += 2
            continue
        if ch == "`":
            code = not code and "`" in line[i + 1:]
        if ch == "|" and not code:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
        i += 1
    out.append(cur.strip())
    return out[1:-1] if line.endswith("|") else out[1:]


def section_rows(text, title):
    """`## <title>…` 절의 표 행을 {머리글: 값} 으로. 표가 아예 없으면 None, 비어 있으면 [].
    코드 블록 안(템플릿 예시)은 건너뛴다."""
    rows, head, inside, fence, seen = [], None, False, False, False
    for n, l in enumerate(text.splitlines(), 1):
        if l.lstrip().startswith("```"):
            fence = not fence
            continue
        if fence:
            continue
        if l.startswith("## "):
            inside, head = l[3:].strip().startswith(title), None
            continue
        if not inside or not l.lstrip().startswith("|"):
            continue
        c = cells(l)
        if head is None:
            head, seen = c, True
        elif all(re.fullmatch(r":?-+:?", x) for x in c if x) and any(c):
            if rows and rows[-1][0] == n - 1:   # 절 안의 두 번째 표 — 바로 윗줄은 자료가 아니라 머리글이다
                head = list(cells(text.splitlines()[n - 2]))
                rows.pop()
        elif any(c):
            rows.append((n, dict(zip(head, c + [""] * (len(head) - len(c))))))
    return rows if seen else None


def pick(row, *names):
    for k, v in row.items():
        if any(k.startswith(n) for n in names):
            return v
    return ""


def spec_harness(project):
    """specs/index.md 대장 → {스펙 폴더 이름: 하네스}. 약칭은 범례 표로 풀고, 못 풀면 그대로 둔다."""
    f = project / "specs/index.md"
    if not f.is_file():
        return {}
    alias, out, head = {}, {}, None
    for l in f.read_text(encoding="utf-8", errors="replace").splitlines():
        if not l.lstrip().startswith("|"):
            head = None
            continue
        c = cells(l)
        if head is None:
            head = c
            continue
        row = dict(zip(head, c))
        if head[:1] == ["하네스"] and len(c) > 1:
            alias[c[1].strip("` ")] = c[0].strip("` ")
        m = re.search(r"\]\(\.?/?([^/)]+)/spec\.md", l)
        if m:
            h = pick(row, "하네스")
            names = re.findall(r"`([^`]+)`", h) or [h.strip()]
            out[m.group(1)] = " + ".join(dict.fromkeys(alias.get(x, x) for x in names if x))
    return out


def tree_hash(paths):
    """설치 도구가 lock 에 적는 지문과 같은 계산."""
    md = hashlib.sha256()
    for base in paths:
        if not base.exists():
            md.update(b"<missing>" + base.name.encode())
            continue
        for f in files_of(base):
            md.update(f.name.encode())
            md.update(f.read_bytes())
    return md.hexdigest()[:12]


def files_of(base):
    if base.is_file():
        return [base]
    # 지문 계산과 같은 목록이어야 하므로 여기서 더 빼지 않는다. 생성 캐시는 보고할 때 뺀다
    return sorted(p for p in base.rglob("*") if p.is_file() and "__pycache__" not in p.parts
                  and p.name != ".DS_Store" and p.suffix != ".pyc")


def load_lock(project):
    f = project / ".claude/harness-lock.json"
    if not f.is_file():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8")).get("harnesses", {})
    except (ValueError, AttributeError):
        print(f"⚠️ lock 을 읽지 못했다: {f}", file=sys.stderr)
        return {}


def names_of(harness):
    """하네스 칸 → 이름 목록. `a` + `b`, a + b, a, b 를 모두 받는다."""
    return [x for x in (y.strip("` ") for y in re.split(r"\s*[+,]\s*", harness)) if x]


def harness_home(source, name):
    """원본 저장소에서 하네스 폴더. 원본을 안 줬거나 못 찾으면 None."""
    return next((h for h in (source / name, source / "decks" / name)
                 if any((h / r).is_dir() for r in ROOTS)), None) if source and name else None


def has_phrase(base, rel, phrase):
    f = (base / rel).resolve()
    if not f.is_relative_to(base.resolve()) or not f.is_file():
        return False
    flat = lambda s: re.sub(r"\s+", " ", s).strip()
    return flat(phrase) in flat(f.read_text(encoding="utf-8", errors="replace"))


def applied_day(status):
    m = APPLIED.search(status.strip("` "))
    return next(filter(None, m.groups())) if m else None


def claims_applied(status):
    """반영했다고 적었거나, 대기·안 함 어느 쪽으로도 읽히지 않는 칸."""
    s = status.strip("` ").lower()
    return s not in OPEN and not s.startswith("안 함")


def installed_in(project, name, lock):
    # 진입 스킬 이름은 `{하네스}` 이거나 `{하네스}.{동작}` 이다
    return name in lock or any(d.name == name or d.name.startswith(name + ".")
                               for r in ROOTS for d in (project / r / "skills").glob("*"))


def verify(row, source, projects):
    """반영했다는 행 하나를 파일과 대조한다. projects = [(폴더, lock)]."""
    proof = [(a or b, x) for a, b, x in EVIDENCE.findall(row["status"])]
    names = names_of(row["harness"])
    homes = [h for h in (harness_home(source, x) for x in names) if h]
    missing = []
    if not row["applied"] or row["status"].count("「") != len(proof):
        state = "못 읽음"
    elif not proof:
        state = "근거 없음"
    elif not homes:
        state = "확인 못 함"
    else:   # 하네스가 여럿이면 근거마다 그중 한 곳에 있으면 된다
        missing = [f"{f}「{x}」" for f, x in proof if not any(has_phrase(h, f, x) for h in homes)]
        state = "원본에 없음" if missing else "확인됨"
    # 설치되는 파일의 문구만 사본에서 찾을 수 있다
    shipped = [(f, x) for f, x in proof if f.split("/")[0] in ROOTS]
    have, lack = [], []
    for p, lock in projects:
        if shipped and all(installed_in(p, x, lock) for x in names):
            (have if all(has_phrase(p, f, x) for f, x in shipped) else lack).append(p.name)
    return {"state": state, "missing": missing, "installed": have, "not_installed": lack}


def edited_copies(project, lock, source):
    out = []
    for name, e in lock.items():
        base = project / ".claude"
        paths = [base / "agents" / a for a in e.get("agents", [])] + [base / "skills" / s for s in e.get("skills", [])]
        if not e.get("hash") or not paths or tree_hash(paths) == e["hash"]:
            continue
        try:
            t0 = datetime.fromisoformat(e.get("installed_at", "")).timestamp() + CLOCK_SLACK
        except ValueError:
            t0 = None
        home = harness_home(source, name)
        changed = []
        for p in paths:
            if not p.exists():
                changed.append({"file": str(p.relative_to(base)), "state": "사본에서 없어짐"})
                continue
            for f in files_of(p):
                if t0 is not None and f.stat().st_mtime <= t0:
                    continue
                rel = f.relative_to(base)
                if "cache" in rel.parts:
                    continue
                state = "원본과 비교 안 함"
                if home:
                    o = home / ".claude" / rel
                    state = ("원본에 없음" if not o.is_file() else
                             "원본과 같음" if o.read_bytes() == f.read_bytes() else "원본과 다름")
                changed.append({"file": str(rel), "state": state})
        out.append({"project": project.name, "harness": name, "version": e.get("version"), "changed": changed})
    return out


def scan(project, source):
    lock, owner = load_lock(project), spec_harness(project)
    table, legacy = [], []
    for spec in sorted((project / "specs").glob("*/spec.md")):
        text = spec.read_text(encoding="utf-8", errors="replace")
        base = {"project": project.name, "spec": spec.parent.name, "path": str(spec)}
        rows = section_rows(text, "피드백")
        if rows is None:
            rows = section_rows(text, "Feedback")
        for n, r in rows or []:
            if not any(k.startswith(("원문", "Quote")) for k in r):
                continue   # 절 안에 둔 다른 표
            h = " + ".join(names_of(pick(r, "하네스", "Harness")))
            h = h if h not in OPEN else owner.get(spec.parent.name, "") or "(하네스 모름)"
            table.append({**base, "line": n, "date": pick(r, "날짜", "Date"), "quote": pick(r, "원문", "Quote"),
                          "fix": pick(r, "고친", "Fix"), "scope": pick(r, "범위", "Scope").strip("` "), "harness": h,
                          "status": pick(r, "반영", "Status"), "applied": applied_day(pick(r, "반영", "Status")),
                          "installed": lock.get(h, {}).get("version")})
        if rows is None:   # 표가 비어 있는 새 스펙은 옛 스펙이 아니다
            for title in ("결정 기록", "실행 로그"):
                for n, r in section_rows(text, title) or []:
                    body = " / ".join(v for k, v in r.items() if v and not k.startswith("날짜"))
                    if SAID.search(body):
                        legacy.append({**base, "line": n, "date": pick(r, "날짜"), "text": body,
                                       "harness": owner.get(spec.parent.name, "") or "(하네스 모름)"})
    return table, legacy, edited_copies(project, lock, source)


def short(s, n=160):
    s = re.sub(r"\s+", " ", s)
    return s if len(s) <= n else s[:n] + "…"


def report_applied(table):
    done = [r for r in table if r["applied"]]
    refused = [r for r in table if r["status"].strip("` ").startswith("안 함")]
    waiting = [r for r in table if r["status"].strip("` ").lower() in OPEN]
    odd = [r for r in table if r["check"] and not r["applied"]]
    print(f"# 0. 반영 확인 — 피드백 {len(table)}건: 하네스에 반영 {len(done)} · 안 함 {len(refused)} · 아직 {len(waiting)}"
          + (f" · 반영 칸을 못 읽음 {len(odd)}" if odd else ""))
    unfixed = [r for r in table if r["fix"].strip("` ") in OPEN]
    for r in unfixed:
        print(f"- 결과물을 고친 기록이 없다: {short(r['quote'], 90)} — {r['project']} · {r['spec']}:{r['line']}")
    for r in done + odd:
        c = r["check"]
        print(f"- [{c['state']}] {r['harness']} · {r['applied'] or short(r['status'], 40)} · {short(r['fix'] or r['quote'], 90)}")
        for m in c["missing"]:
            print(f"    원본에서 못 찾음: {m}")
        if c["installed"] or c["not_installed"]:
            print(f"    설치본: 들어 있음 {len(c['installed'])}곳, 아직 옛 판 {len(c['not_installed'])}곳"
                  + (f" (들어 있는 곳: {', '.join(c['installed'])})" if c["installed"] else ""))
    states = {r["check"]["state"] for r in done + odd}
    if "못 읽음" in states:
        print("  「못 읽음」 = 반영 칸을 `반영 YYYY-MM-DD · `경로`「문구」` 로 고친다. 문구마다 경로가 있어야 한다")
    if "근거 없음" in states:
        print("  「근거 없음」 = 날짜만 적혀 있다. 반영 칸에 `경로「문구」` 를 덧붙이면 대조한다")
    if "확인 못 함" in states:
        print("  「확인 못 함」 = `--source` 로 원본 저장소를 주지 않았거나 그 안에서 하네스를 찾지 못했다")
    print()


def report(table, legacy, edited, show_legacy):
    def by(rows):
        d = defaultdict(list)
        for r in rows:
            d[r["harness"]].append(r)
        return sorted(d.items())

    report_applied(table)
    waiting = [r for r in table if r["status"].strip("` ").lower() in OPEN]
    ups = [r for r in waiting if not r["scope"].startswith(("이 프로젝트", "이 과정", "project"))]
    print(f"# 1. 아직 정하지 않은 피드백 — {len(ups)}건 (이 프로젝트만으로 정한 {len(waiting) - len(ups)}건은 뺐다)")
    for h, rows in by(ups):
        print(f"\n## {h} — {len(rows)}건 · 프로젝트 {len({r['project'] for r in rows})}곳")
        for r in rows:
            print(f"- [{r['scope'] or '범위 안 적힘'}] {short(r['quote'])}\n  고친 내용: {short(r['fix'])}\n  {r['project']} · {r['spec']}:{r['line']} · {r['date']}")

    print("\n# 2. 재발 확인")
    any_done = False
    for h, rows in by(table):
        for r in (r for r in rows if r["applied"]):
            any_done, day = True, r["applied"]
            # 반영한 규칙을 쓴 프로젝트만 본다 — 그날 이후 판을 설치했거나 사본에 그 문구가 있다. 반영한 그 스펙 자신은 뺀다
            later = [x for x in rows if x["path"] != r["path"]
                     and ((x["installed"] or "") >= day or x["project"] in r["check"]["installed"])
                     and (DATE.search(x["date"]) or [""])[0] >= day]
            print(f"- {h} · {day} 반영 · {short(r['quote'], 90)} ({r['project']})")
            for x in later:
                print(f"    같은 지적인지 볼 것: {short(x['quote'], 110)} — {x['project']} · {x['spec']}:{x['line']}")
            if not later:
                print("    반영한 판을 쓴 프로젝트의 피드백이 아직 없다")
    if not any_done:
        print("반영했다고 적힌 피드백이 없다")

    print(f"\n# 3. 손으로 고친 설치본 — {len(edited)}건")
    if edited:
        print("설치 뒤 원본이 먼저 나아가서 달라진 파일도 섞여 있다. 내용을 보고 사본에만 있는 수정을 가려낸다")
    for e in edited:
        left = [c for c in e["changed"] if c["state"] != "원본과 같음"]
        blind = any(c["state"] == "원본과 비교 안 함" for c in left)
        tail = "원본과 비교 안 함(`--source` 로 원본 저장소를 준다)" if blind else f"원본과 다른 파일 {len(left)}개"
        print(f"\n- {e['project']} · {e['harness']} (설치 판 {e['version']}) — 고친 파일 {len(e['changed'])}개, {tail}")
        for c in left:
            print(f"    {c['file']}" + ("" if blind else f" · {c['state']}"))
        if not e["changed"]:
            print("    지문은 다르지만 설치 뒤 바뀐 파일을 시각으로 찾지 못했다 — 원본과 직접 비교한다")

    if show_legacy:
        print(f"\n# 4. 표가 없는 옛 스펙 — {len(legacy)}건 (낱말로 찾은 후보라 피드백이 아닌 행도 섞여 있다)")
        for h, rows in by(legacy):
            print(f"\n## {h} — {len(rows)}건")
            for r in rows:
                print(f"- {r['date']} {short(r['text'], 220)}  ({r['project']} · {r['spec']}:{r['line']})")
    elif legacy:
        print(f"\n「피드백」 표가 없는 스펙에서 후보 {len(legacy)}건을 더 찾았다 — `--legacy` 로 본다")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("projects", nargs="*")
    ap.add_argument("--all", action="append", default=[], help="이 폴더 바로 아래에서 specs/ 나 lock 이 있는 폴더를 모두 본다")
    ap.add_argument("--harness")
    ap.add_argument("--source", help="하네스 원본 저장소 — 손으로 고친 설치본을 원본과 비교한다")
    ap.add_argument("--since", help="이 날짜 이후 피드백만")
    ap.add_argument("--legacy", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--check", action="store_true", help="반영했다는데 확인되지 않은 행이 있으면 종료 코드 1")
    a = ap.parse_args()
    found = [Path(p).expanduser() for p in a.projects]
    for top in a.all:
        if not Path(top).expanduser().is_dir():
            print(f"폴더가 없다: {top}", file=sys.stderr)
            return 2
        found += [p for p in sorted(Path(top).expanduser().iterdir())
                  if (p / "specs").is_dir() or (p / ".claude/harness-lock.json").is_file() or (p / ".agents/skills").is_dir()]
    found = list(dict.fromkeys(p.resolve() for p in found))
    if not found or any(not p.is_dir() for p in found):
        print("볼 프로젝트 폴더가 없다: " + (", ".join(str(p) for p in found if not p.is_dir()) or "인자 없음"), file=sys.stderr)
        return 2
    source = Path(a.source).expanduser().resolve() if a.source else None
    if source and not source.is_dir():
        print(f"하네스 원본 폴더가 없다: {source}", file=sys.stderr)
        return 2
    table, legacy, edited = [], [], []
    for p in found:
        for acc, got in zip((table, legacy, edited), scan(p, source)):
            acc += got
    where = [(p, load_lock(p)) for p in found]
    for r in table:
        r["check"] = verify(r, source, where) if claims_applied(r["status"]) else None
    bad = [r for r in table if r["check"] and (r["check"]["state"] != "확인됨" or r["fix"].strip("` ") in OPEN)]
    if a.harness:
        table, legacy, edited = ([r for r in x if a.harness in r["harness"].split(" + ")] for x in (table, legacy, edited))
    if a.since:
        keep = lambda r: not (m := DATE.search(r["date"])) or m[0] >= a.since
        table, legacy = [r for r in table if keep(r)], [r for r in legacy if keep(r)]
    if a.json:
        print(json.dumps({"feedback": table, "legacy": legacy, "edited": edited}, ensure_ascii=False, indent=1))
    else:
        print(f"프로젝트 {len(found)}곳\n")
        report(table, legacy, edited, a.legacy)
    if a.check and bad:
        print(f"확인되지 않은 반영 {len(bad)}건: " + ", ".join(f"{r['project']}/{r['spec']}:{r['line']}" for r in bad), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
