#!/usr/bin/env python3
"""Build Russian .txt scripts in Dialogues/ from the English sources in Dialogue/.

Translation memory is harvested from the four xlsx workbooks (EN cell -> RU cell).
Anything the memory can't cover has to be supplied by hand in a TSV file:
    <filename without .txt>\t<1-based line number>\t<russian text>

Usage:
  txt_build.py pending [--tsv /tmp/txt_ru.tsv]   # list lines still missing
  txt_build.py write   [--tsv /tmp/txt_ru.tsv]   # write every complete file
"""
import os, re, sys, collections

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
try:
    import openpyxl
except ImportError:  # pragma: no cover
    sys.exit("openpyxl required")

BOOKS = ["Book.xlsx", "Eden Trial 1.xlsx", "Мирная жизнь.xlsx", "Фритаймы.xlsx"]
MARK = re.compile(r"^[\^$]+")


def idx(hdr, names):
    for i, h in enumerate(hdr):
        if h and any(h == n or h.startswith(n) or (len(h) >= 3 and n.startswith(h)) for n in names):
            return i
    return None


def norm(s):
    s = str(s).strip()
    return MARK.sub("", s).strip()


def prefix(s):
    s = str(s)
    m = MARK.match(s.strip())
    return m.group(0) if m else ""


def load_memory():
    mem = collections.defaultdict(collections.Counter)
    for book in BOOKS:
        path = os.path.join(ROOT, book)
        if not os.path.exists(path):
            continue
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        for ws in wb:
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                continue
            hdr = [str(c).strip().lower() if c else "" for c in rows[0]]
            ei, ri = idx(hdr, ("англ", "english")), idx(hdr, ("перевод",))
            if ei is None or ri is None:
                continue
            for r in rows[1:]:
                if len(r) > max(ei, ri) and isinstance(r[ei], str) and isinstance(r[ri], str):
                    k, v = norm(r[ei]), norm(r[ri])
                    if k and v:
                        mem[k][v] += 1
        wb.close()
    return {k: c.most_common(1)[0][0] for k, c in mem.items()}


def load_tsv(path):
    out = {}
    if not os.path.exists(path):
        return out
    for raw in open(path, encoding="utf-8"):
        raw = raw.rstrip("\n")
        if not raw or raw.startswith("#"):
            continue
        parts = raw.split("\t")
        if len(parts) < 3:
            continue
        out[(parts[0], int(parts[1]))] = "\t".join(parts[2:])
    return out


def sources():
    en = sorted(f[:-4] for f in os.listdir(os.path.join(ROOT, "Dialogue")) if f.endswith(".txt"))
    have = set(f[:-4] for f in os.listdir(os.path.join(ROOT, "Dialogues")) if f.endswith(".txt"))
    return [n for n in en if n not in have]


def body(line):
    return line.split("::", 1)[1] if "::" in line else line


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "pending"
    tsv = "/tmp/txt_ru.tsv"
    if "--tsv" in sys.argv:
        tsv = sys.argv[sys.argv.index("--tsv") + 1]
    mem, hand = load_memory(), load_tsv(tsv)
    stats = collections.Counter()
    pending = []
    for name in sources():
        path = os.path.join(ROOT, "Dialogue", name + ".txt")
        lines = [l.rstrip("\n") for l in open(path, encoding="utf-8")]
        out, unresolved = [], 0
        for n, line in enumerate(lines, start=1):
            text = body(line)
            if not text.strip():
                out.append(line if line.startswith(">>>") else "")
                continue
            if re.fullmatch(r"([0-9]{1,2}[a-zA-Z]{0,2}(NoTrinket)?|Neutral)", text.strip() or "-"):
                out.append(text)
                continue
            if text.strip() and set(text.strip()) <= {">", "^", "$"}:
                out.append(text)
                continue
            got = None
            if (name, n) in hand:
                got = prefix(text) + MARK.sub("", hand[(name, n)])
            else:
                k = norm(text)
                if k in mem:
                    got = prefix(text) + mem[k]
                elif text.strip().startswith(">>>") or line.startswith(">>>"):
                    got = None
            if got is None:
                unresolved += 1
                pending.append((name, n, text))
                out.append("")
            else:
                out.append(got)
        if unresolved:
            stats["files_pending"] += 1
        else:
            stats["files_ready"] += 1
            if mode == "write":
                dest = os.path.join(ROOT, "Dialogues", name + ".txt")
                with open(dest, "w", encoding="utf-8") as fh:
                    fh.write("\n".join(out) + ("\n" if out and out[-1] == "" else ""))
                stats["written"] += 1
    if mode == "pending":
        for name, n, text in pending:
            print("%s\t%d\t%s" % (name, n, text))
        sys.stderr.write("pending lines: %d\n" % len(pending))
    sys.stderr.write("%s\n" % dict(stats))


if __name__ == "__main__":
    main()
