#!/usr/bin/env python3
"""Helper for the Eden's Garden translation workbooks.

Usage:
  xlsx_tx.py report  <book.xlsx>
  xlsx_tx.py dump    <book.xlsx> <sheet> [--only-empty] [--limit N] [--offset M] [--mt]
  xlsx_tx.py apply   <book.xlsx> <sheet> <tsv>      # tsv lines: row<TAB>russian
  xlsx_tx.py fill-mt <book.xlsx> <sheet> [--rows 5,6,7]
  xlsx_tx.py check   <book.xlsx>
"""
import sys, os

try:
    import openpyxl
except ImportError:  # pragma: no cover
    sys.exit("openpyxl is required (pip install openpyxl)")

EN_HDRS = ("англ", "английский", "english")
RU_HDR = "перевод"
MT_HDR = "машинный"


def col_index(headers, names):
    for i, h in enumerate(headers):
        if h is None:
            continue
        hs = str(h).strip().lower()
        for n in names:
            if hs == n or hs.startswith(n) or (len(hs) >= 3 and n.startswith(hs)):
                return i
    return None


def sheet_cols(ws):
    headers = [c.value for c in ws[1]]
    return (col_index(headers, EN_HDRS), col_index(headers, (RU_HDR,)), col_index(headers, (MT_HDR,)))


def cmd_report(path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    total = done = 0
    for sn in wb.sheetnames:
        ws = wb[sn]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue
        ei, ri, mi = sheet_cols(ws)
        if ei is None or ri is None:
            continue
        st = sf = 0
        for r in rows[1:]:
            if len(r) > ei and r[ei] and str(r[ei]).strip():
                st += 1
                if len(r) > ri and r[ri] and str(r[ri]).strip():
                    sf += 1
        total += st
        done += sf
        flag = "" if sf == st else "  <== TODO %d" % (st - sf)
        print(f"{sn:35s} {sf:5d}/{st:<5d}{flag}")
    print(f"TOTAL {done}/{total}")
    wb.close()


def cmd_dump(path, sheet, only_empty, limit, offset, want_mt):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb[sheet]
    rows = list(ws.iter_rows(values_only=True))
    ei, ri, mi = sheet_cols(ws)
    out = []
    n = 0
    for idx, r in enumerate(rows[1:], start=2):
        if len(r) <= ei or not r[ei] or not str(r[ei]).strip():
            continue
        ru = r[ri] if len(r) > ri else None
        if only_empty and ru and str(ru).strip():
            continue
        n += 1
        if n <= offset:
            continue
        if limit is not None and len(out) >= limit:
            break
        mt = r[mi] if (want_mt and mi is not None and len(r) > mi and r[mi]) else ""
        eng = str(r[ei]).replace("\t", " ")
        out.append(f"{idx}\t{eng}\t{mt}")
    print("\n".join(out))
    wb.close()


def cmd_apply(path, sheet, tsv):
    wb = openpyxl.load_workbook(path)
    ws = wb[sheet]
    ei, ri, mi = sheet_cols(ws)
    if ri is None:
        sys.exit("no translation column in " + sheet)
    applied = 0
    with open(tsv, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line.strip() or line.startswith("#"):
                continue
            try:
                row_s, text = line.split("\t", 1)
                row = int(row_s)
            except ValueError:
                print("SKIP (bad line):", line[:80])
                continue
            ws.cell(row=row, column=ri + 1).value = text if text.strip() else None
            applied += 1
    wb.save(path)
    print(f"applied {applied} rows -> {path}:{sheet}")


def cmd_fill_mt(path, sheet, only_rows):
    wb = openpyxl.load_workbook(path)
    ws = wb[sheet]
    ei, ri, mi = sheet_cols(ws)
    if mi is None:
        sys.exit("no machine column")
    n = 0
    for row in ws.iter_rows(min_row=2):
        if only_rows and row[0].row not in only_rows:
            continue
        ru = row[ri].value if len(row) > ri else None
        if ru and str(ru).strip():
            continue
        mt = row[mi].value if len(row) > mi else None
        if mt and str(mt).strip():
            row[ri].value = mt
            n += 1
    wb.save(path)
    print(f"filled {n} rows from machine column in {sheet}")


def cmd_check(path):
    """Structural QC of existing translations."""
    import re
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    for sn in wb.sheetnames:
        ws = wb[sn]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue
        ei, ri, mi = sheet_cols(ws)
        if ei is None or ri is None:
            continue
        problems = []
        for idx, r in enumerate(rows[1:], start=2):
            if len(r) <= max(ei, ri):
                continue
            en = r[ei]
            ru = r[ri]
            if not en or not str(en).strip():
                continue
            if not ru or not str(ru).strip():
                continue
            en, ru = str(en), str(ru)
            # prefix markers
            pe = re.match(r"^[\^$]*(=+)?", en).group(0)
            pr = re.match(r"^[\^$]*(=+)?", ru).group(0)
            if pe != pr:
                problems.append((idx, "marker %r -> %r" % (pe, pr)))
            if re.search(r"[A-Za-z]{4,}", ru) and not re.search(r"[А-Яа-яЁё]", ru):
                problems.append((idx, "no cyrillic: " + ru[:60]))
            if en.count("*") != ru.count("*"):
                problems.append((idx, "asterisk count"))
        if problems:
            print(f"--- {sn}: {len(problems)} issues")
            for p in problems[:15]:
                print("   ", p)
    wb.close()


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    cmd = sys.argv[1]
    path = sys.argv[2]
    args = [a for a in sys.argv[3:]]
    flags = {a for a in args if a.startswith("--")}
    pos = []
    for a in args:
        if a.startswith("--"):
            continue
        pos.append(a)
    opt = {}
    for i, a in enumerate(args):
        if a in ("--limit", "--offset", "--rows") and i + 1 < len(args):
            opt[a] = args[i + 1]
    if cmd == "report":
        cmd_report(path)
    elif cmd == "check":
        cmd_check(path)
    elif cmd == "dump":
        cmd_dump(path, pos[0], "--only-empty" in flags,
                 int(opt["--limit"]) if "--limit" in opt else None,
                 int(opt["--offset"]) if "--offset" in opt else 0,
                 "--mt" in flags)
    elif cmd == "apply":
        cmd_apply(path, pos[0], pos[1])
    elif cmd == "fill-mt":
        rows = set(int(x) for x in opt["--rows"].split(",")) if "--rows" in opt else None
        cmd_fill_mt(path, pos[0], rows)
    else:
        sys.exit(__doc__)
