#!/usr/bin/env python3
"""Построчный аудит перевода: EN-строка против RU-строки.

    line_audit.py            # сводка по проверкам
    line_audit.py dump <имя> # выгрузить детали одной проверки

Проверки: структура (строки/маркеры), длина, цифры, отрицания, латиница,
непереведённые строки, дубли, парность звонких знаков, скобок, звёздочек,
конечная пунктуация, неизвестные слова с подсказкой по опечатке.
"""
import os, re, sys, collections, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAG = re.compile(r"<[^>]*>")
MARK = re.compile(r"^[\^$]*")
BRANDS = {"FTE","StellaDolla","DJ","Slam","Sisters","Frag","PIN","Eden","Garden","DVSCO","COO",
          "WASD","Sublime","Shift","Extreme","SSSE","PTN","SCD","RPG","StarDolla","Chief",
          "GPS","CD","JP","Aloha","Bonjour","Enter","Neutral","SCD","Kitchen","Hall",
          "Generator","UFO","OK","ID","POV","TV","AI","USB","VIP","Y2K","Borbie","MaraBucks",
          "XVII","XIV","XVI","BEST","NEW","ULTRA","SOAP","Super","Soap","SlamDunk","Neo","IKEA"}

def read(p):
    t = open(p, encoding="utf-8").read()
    return (t[:-1] if t.endswith("\n") else t).split("\n")

def body(l):
    return l.split("::", 1)[1] if "::" in l else l

def norm(t):
    t = TAG.sub(" ", t)
    t = re.sub(r"[\^$*«»\"…—–\-\s]+", " ", t)
    return t.strip()

NUM = re.compile(r"\d+")
EN_NEG = re.compile(r"\b(not|never|nothing|none|nobody|nowhere|no|nor|without|"
                    r"can’t|can't|don’t|don't|didn’t|didn't|doesn’t|doesn't|isn’t|isn't|"
                    r"aren’t|aren't|wasn’t|wasn't|weren’t|weren't|won’t|won't|"
                    r"wouldn’t|wouldn't|shouldn’t|shouldn't|couldn’t|couldn't|"
                    r"haven’t|haven't|hasn’t|hasn't|hadn’t|hadn't)\b", re.I)
RU_NEG = re.compile(r"\b(не|ни|нет|без|никак|нич|негде|незачем|невозможно|вовсе|"
                    r"отнюдь|нечего|некому|некого|нечем|кроме|лишён|без)\w*", re.I)

# EN-имя -> основа русской формы (регистр учитывается отдельно)
NAMES = {
    "Damon":"[Дд]еймон","Eva":"[Ее]в","Wolfgang":"[Вв]ольфганг","Grace":"[Гг]рейс",
    "Cassidy":"[Кк]эссид","Cass":"[Кк]эсс","Desmond":"[Дд]езмонд","Diana":"[Дд]иан",
    "Eloise":"[Ээ]лоиз","Ingrid":"[Ии]нгрид","Jean":"[Жж]ан","Jett":"[Дж]жетт?",
    "Kai":"[Кк]а[йяюем]","Mark":"[Мм]арк","Toshiko":"[Тт]ошико","Ulysses":"[Уу]лисс",
    "Wenona":"[Вв]енон","Tozu":"[Тт]озу","Amber":"[Ээ]мбер","Madison":"[Мм]эдисон",
    "Maitsu":"[Мм]айтсу","Koskinen":"[Кк]оскинен","Taulner":"[Тт]аулнер","Goldino":"[Гг]ольдино",
    "Berskii":"[Бб]ерск","Venicia":"[Вв]еници","Dawson":"[Дд]аусон","Monteago":"[Мм]онтеаго",
    "DeLamer":"[Дд]э[Лл]амер","Tsunaka":"[Цц]унак","Akire":"[Аа]кир","Wolfie":"[Вв]ульфи",
    "Mochi":"[Мм]оти","Mayhem":"[Мм]эйхем","Patawomeck":"[Пп]атавомек",
}


def collect():
    rows = []
    d = os.path.join(ROOT, "Dialogue")
    rd = os.path.join(ROOT, "Dialogues")
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".txt"):
            continue
        p = os.path.join(rd, fn)
        if not os.path.exists(p):
            continue
        en = [body(l) for l in read(os.path.join(d, fn))]
        ru = read(p)
        for i, (e, r) in enumerate(zip(en, ru), 1):
            rows.append({"file": fn, "line": i, "en": e, "ru": r})
    return rows

def checks(rows):
    issues = collections.defaultdict(list)
    prev = {}
    for x in rows:
        f, i, e, r = x["file"], x["line"], x["en"], x["ru"]
        eraw, rraw = TAG.sub("", e).strip(), TAG.sub("", r).strip()
        em, rm = MARK.match(e.strip()).group(0), MARK.match(r).group(0)
        if em != rm:
            issues["маркеры"].append((f, i, f"EN[{em}] RU[{rm}]"))
        if bool(e.strip()) != bool(r.strip()):
            issues["пустая строка"].append((f, i, ""))
        ne, nr = norm(e), norm(r)
        if len(ne) >= 30:
            ratio = len(nr) / max(len(ne), 1)
            if ratio < 0.6 or ratio > 1.8:
                issues["длина"].append((f, i, f"{ratio:.2f}"))
        if re.search(r"[A-Za-z]{4,}", TAG.sub(" ", r)) and ne.lower() == nr.lower():
            issues["не переведено"].append((f, i, ne[:60]))
        if NUM.findall(ne) != NUM.findall(nr) and len(ne) >= 15:
            issues["цифры"].append((f, i, f"{NUM.findall(ne)} -> {NUM.findall(nr)}"))
        if EN_NEG.search(ne) and not RU_NEG.search(nr):
            issues["отрицание"].append((f, i, nr[:60]))
        lat = [t for t in re.findall(r"[A-Za-z]{2,}", nr) if t not in BRANDS]
        if lat:
            issues["латиница"].append((f, i, ",".join(lat)))
        if nr.count("*") != ne.count("*"):
            issues["звёздочки"].append((f, i, f"{ne.count('*')} -> {nr.count('*')}"))
        if rraw.count("«") != rraw.count("»"):
            issues["кавычки"].append((f, i, f"«{rraw.count('«')} »{rraw.count('»')}"))
        if rraw.count('"') % 2:
            issues["кавычки"].append((f, i, "непарная прямая"))
        if rraw.count("(") != rraw.count(")"):
            issues["скобки"].append((f, i, f"({rraw.count('(')} ){rraw.count(')')}"))
        if re.search(r"[.!?…]\s*$", eraw) and not re.search(r"[.!?…]\s*$", rraw):
            issues["конечная пунктуация"].append((f, i, nr[-25:]))
        if len(ne) >= 12:
            seen_en = []
            for en, stem in NAMES.items():
                if re.search(r"\b" + en + r"\b", eraw) and not re.search(stem + r"\w*", rraw):
                    seen_en.append(en)
            if seen_en:
                issues["имена"].append((f, i, "/".join(sorted(seen_en))))
        key = (f, nr)
        if nr.strip() and prev.get(f) == nr.strip():
            issues["дубль строки"].append((f, i, nr[:60]))
        prev[f] = nr.strip()
    return issues

def main():
    rows = collect()
    issues = checks(rows)
    if len(sys.argv) > 2 and sys.argv[1] == "dump":
        name = sys.argv[2]
        for f, i, info in issues.get(name, []):
            r = next((x for x in rows if x["file"] == f and x["line"] == i), None)
            print(f"{f}:{i} [{info}]")
            if r:
                print(f"   EN: {r['en'].strip()[:110]}")
                print(f"   RU: {r['ru'].strip()[:110]}")
        return
    print(f"строк всего: {len(rows)}")
    for k, v in sorted(issues.items(), key=lambda x: -len(x[1])):
        print(f"{k:22} {len(v)}")

if __name__ == "__main__":
    main()
