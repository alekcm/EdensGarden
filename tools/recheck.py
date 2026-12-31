#!/usr/bin/env python3
"""Перепроверка корпуса: структура EN↔RU и все правки, сделанные в ветке.

Использование:
    python tools/recheck.py struct        # структурная сверка всех 1030 файлов
    python tools/recheck.py edits [<rev>] # все изменённые RU-строки и ячейки с EN
"""
import glob
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RU_DIR = os.path.join(ROOT, "Dialogues")
EN_DIR = os.path.join(ROOT, "Dialogue")

MARK = re.compile(r"^(?:\^+\$?|\$+\^?|(\^?\$?\^?)$)")
GRAD = re.compile(r'<gradient="([^"]*)">')


def txt_files():
    for p in sorted(glob.glob(os.path.join(RU_DIR, "*.txt"))):
        name = os.path.basename(p)
        en = os.path.join(EN_DIR, name)
        if os.path.exists(en):
            yield name, en, p


def markers(line):
    """Маркеры после префикса 'Имя::' — последовательность ^ и $ в начале текста."""
    body = line.split("::", 1)[1] if "::" in line else line
    m = re.match(r"^[\^$]*", body)
    return m.group(0)


def struct():
    bad = 0
    for name, en_p, ru_p in txt_files():
        en_raw = open(en_p, encoding="utf-8").read()
        ru_raw = open(ru_p, encoding="utf-8").read()
        if ru_raw.startswith("\ufeff"):
            print(f"[BOM] {name}")
            bad += 1
        en = en_raw.split("\n")
        ru = ru_raw.split("\n")
        en_body = en[:-1] if en and en[-1] == "" else en
        ru_body = ru[:-1] if ru and ru[-1] == "" else ru
        if len(en_body) != len(ru_body):
            print(f"[строки] {name}: EN {len(en_body)} ≠ RU {len(ru_body)}")
            bad += 1
            continue
        if ru_raw.endswith("\n") and not en_raw.endswith("\n"):
            print(f"[перевод строки в конце] {name}")
            bad += 1
        for i, (e, r) in enumerate(zip(en_body, ru_body), 1):
            me, mr = markers(e), markers(r)
            if me != mr:
                print(f"[маркеры] {name}:{i}: EN «{me}» ≠ RU «{mr}»")
                bad += 1
            if GRAD.findall(e) != GRAD.findall(r):
                print(f"[gradient] {name}:{i}: {GRAD.findall(e)} ≠ {GRAD.findall(r)}")
                bad += 1
            if e.count("*") != r.count("*"):
                print(f"[*…*] {name}:{i}: звёздочек EN {e.count('*')} ≠ RU {r.count('*')}")
                bad += 1
            if r.strip() and not r.strip().endswith((" ", "  ")) and "  " in r.strip():
                pass
    print(f"\nструктурных проблем: {bad}")


def changed_lines(rev="master"):
    """Все RU-строки, изменённые в ветке относительно rev, с текущим EN."""
    out = subprocess.run(
        ["git", "-C", ROOT, "log", "--no-merges", "--reverse", "--format=%h %s", f"{rev}..HEAD", "--", "Dialogues/"],
        capture_output=True, text=True,
    ).stdout.strip().split("\n")
    commits = [l for l in out if l.strip()]
    seen = set()
    for c in commits:
        h = c.split(" ")[0]
        diff = subprocess.run(
            ["git", "-C", ROOT, "show", "--unified=0", "--format=", h, "--", "Dialogues/"],
            capture_output=True, text=True,
        ).stdout
        f = None
        new_ln = 0
        for line in diff.split("\n"):
            if line.startswith("+++ b/"):
                f = line[6:]
            elif line.startswith("@@"):
                m = re.search(r"\+(\d+)", line)
                new_ln = int(m.group(1)) if m else 0
            elif line.startswith("+") and not line.startswith("+++"):
                key = (f, new_ln)
                if f and key not in seen:
                    seen.add(key)
                    print(f"{h} {os.path.basename(f)}:{new_ln}")
                new_ln += 1


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "struct"
    struct() if cmd == "struct" else changed_lines(*sys.argv[2:])
