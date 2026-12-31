#!/usr/bin/env python3
"""Patch Assembly-CSharp.dll: complete TextTranslation export/import.

Fixes/additions on top of the game's built-in (partial/buggy) translation
system:

0. DialogueAssetReader.DialoguePlay export filename: the original export
   writes EngDialogues/<DialogueName field>.txt, and many dialogue assets
   share the same DialogueName value (or none), so different dialogues
   overwrite each other's files. The two path-building spots are switched
   from the DialogueName field to the asset's Object.name (same IL size).

1. Scene dialogue catcher (inserted at offset 0 of DialogueAssetReader.Awake,
   TrialDialogueManager.Awake, MultiTrialDialogueReader.Start and
   NSDManager.Awake - i.e. at every scene start): enumerates every loaded
   Dialogue / TrialDialogue / MultiTrialDialogue asset of the scene
   (Object.FindObjectsOfType) and writes each one's lines to
   StreamingAssets/TextTranslation/EngDialogues/<asset name>.txt, but only
   when that file does not exist yet.

2. Rebuttal Showdown phrase texts (RSPanelManager.<PlaySections>d__61):
   exported to / imported from
   StreamingAssets/TextTranslation/NSDText/<debate>.txt, mirroring
   NSDManager.PlayPanels (optional two-digit partlyHitable prefix).

Normal dialogue import, trial dialogue import (TrialDialogues/) and the
NSD import/export already in the game are left untouched.

NOTE: Directory.CreateDirectory(string) returns DirectoryInfo, not
void — the MemberRef signature must say so and callers must pop the
result (v4 got this wrong: void signature + no pop made Mono fail to
JIT the scene-load methods, hanging the game before the main menu).

Robustness: every inserted block is wrapped in EH try/catch (catch-all),
so an exporter failure can never break scene loading (v2 hung on New
Game). Missing EngDialogues/NSDText folders are created by the patch
itself: Directory.CreateDirectory is wired as the repurposed MemberRef
row 3 (original row unused) + a new TypeRef row for System.IO.Directory
added by expand_metadata(), which grows the #Strings heap and the
TypeRef table and fixes stream headers / row counts / CLI MetaDataSize.

Usage:  python3 tools/apply_translation_patch.py SRC.dll DST.dll
"""
import struct
import sys

import dnfile
import ilpatch

# Donor body RVAs (MoveNext of the state machines / plain methods), harvested
# from the original assembly. Tokens are copied byte-for-byte from these
# bodies so every MemberRef/TypeSpec keeps its exact original signature.
DAR = 143624    # DialogueAssetReader.DialoguePlay
NSD = 340184    # NSDManager.<PlayPanels>d__29.MoveNext
MTDR = 379504   # MultiTrialDialogueReader.<DialogueRoutine>d__0.MoveNext
TDM = 184396    # TrialDialogueManager.<TrialDialogueBegin>d__0.MoveNext
RS61 = 385632   # RSPanelManager.<PlaySections>d__61.MoveNext
PP = 383368     # RSPanelManager.PlayPhrases

US_ENG_DIALOGUES = 6002    # "/StreamingAssets/TextTranslation/EngDialogues/"
US_NSD_TEXT = 49047        # "/StreamingAssets/TextTranslation/NSDText/"
US_TRIAL_DIA = 14605       # "trialdialogue"
US_DASH = 6102             # " - "
US_TXT = 5992              # ".txt"
EXPECTED = {
    US_ENG_DIALOGUES: "/StreamingAssets/TextTranslation/EngDialogues/",
    US_NSD_TEXT: "/StreamingAssets/TextTranslation/NSDText/",
    US_TRIAL_DIA: "trialdialogue",
    US_DASH: " - ",
    US_TXT: ".txt",
}


def u16(b, o):
    return struct.unpack_from("<H", b, o)[0]


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def align(x, a):
    return (x + a - 1) // a * a


class PE:
    def __init__(self, data):
        self.data = data
        self.e_lfanew = u32(data, 0x3C)
        coff = self.e_lfanew + 4
        self.num_sections = u16(data, coff + 2)
        opt_size = u16(data, coff + 16)
        self.opt = coff + 20
        assert u16(data, self.opt) == 0x10B, "expected PE32"
        self.sections = []
        soff = self.opt + opt_size
        for i in range(self.num_sections):
            o = soff + 40 * i
            self.sections.append({
                "name": bytes(data[o:o + 8]).decode("ascii", "replace").rstrip("\0"),
                "vsize_off": o + 8, "va_off": o + 12,
                "rawsize_off": o + 16, "rawptr_off": o + 20,
                "vsize": u32(data, o + 8), "va": u32(data, o + 12),
                "rawsize": u32(data, o + 16), "rawptr": u32(data, o + 20),
            })
        self.dd = self.opt + 96  # data directories (PE32)

    def rva2off(self, rva):
        for s in self.sections:
            if s["va"] <= rva < s["va"] + max(s["vsize"], s["rawsize"]):
                return s["rawptr"] + (rva - s["va"])
        raise ValueError(f"RVA {rva:#x} not in any section")

    def sec(self, prefix):
        for s in self.sections:
            if s["name"].startswith(prefix):
                return s
        raise KeyError(prefix)


def user_string_check(pe_dn, data):
    us = pe_dn.net.user_strings
    raw = us.get_data_at_rva(us.rva, us.sizeof())

    def comp_len(off):
        b0 = raw[off]
        if b0 & 0x80 == 0:
            return b0, 1
        if b0 & 0xC0 == 0x80:
            return ((b0 & 0x3F) << 8) | raw[off + 1], 2
        return ((b0 & 0x1F) << 24) | (raw[off + 1] << 16) | (raw[off + 2] << 8) | raw[off + 3], 4

    for off, want in EXPECTED.items():
        ln, hdr = comp_len(off)
        got = raw[off + hdr:off + hdr + ln][:-1].decode("utf-16-le")
        assert got == want, f"user string @{off}: {got!r} != {want!r}"
    return True


def make_token_harvest(data, pe):
    def code_at(rva):
        fo = pe.rva2off(rva)
        assert data[fo] & 3 == 3, "fat header expected"
        cs = u32(data, fo + 4)
        return data[fo + 12:fo + 12 + cs]

    def tok(rva, iloff, expect_op):
        code = code_at(rva)
        assert code[iloff] == expect_op, \
            f"harvest @{rva:#x}+{iloff:#x}: opcode {code[iloff]:#x} != {expect_op:#x}"
        return u32(code, iloff + 1)

    return tok


def I(op, tok=None, imm=None, label=None):
    return {"op": op, "tok": tok, "imm": imm, "label": label}


def LBL(name):
    return {"op": "__label__", "name": name}


def LDSTR(usoff):
    return I("ldstr", tok=0x70000000 | usoff)


def BR(op, label):
    return I(op, label=label)


def build_tokens(data, pe, pe_dn):
    tok = make_token_harvest(data, pe)
    T = {
        "get_dataPath": tok(MTDR, 0x21, 0x28),
        "concat_params": tok(DAR, 0x6D, 0x28),
        "newarr_string": tok(DAR, 0x31, 0x8D),
        "streamwriter_ctor": tok(DAR, 0x117, 0x73),
        "writer_writeline": tok(DAR, 0x13F, 0x6F),
        "get_name": tok(MTDR, 0x31, 0x6F),
        "dispose": tok(MTDR, 0x7D, 0x6F),
        # MultiTrialDialogueReader.<DialogueRoutine>d__0 fields/methods
        "mtdr_curDia": tok(MTDR, 0xB2, 0x7B),
        "mtdr_i": tok(MTDR, 0x183, 0x7D),
        "mtdr_current": tok(MTDR, 0x1FB, 0x7D),
        "mtdr_lines": tok(MTDR, 0xB7, 0x7B),
        "mtdr_line_count": tok(MTDR, 0x137, 0x6F),
        "mtdr_line_item": tok(MTDR, 0xBE, 0x6F),
        "line_text": tok(MTDR, 0xCB, 0x7D),
        # TrialDialogueManager.<TrialDialogueBegin>d__0
        "tdm_curDia": tok(TDM, 0x137, 0x7B),
        "tdm_i": tok(TDM, 0x252, 0x7D),
        "tdm_current": tok(TDM, 0x2D4, 0x7D),
        "tdm_lines": tok(TDM, 0x1B4, 0x7B),
        "tdm_line_count": tok(TDM, 0x1E1, 0x6F),
        "tdm_line_item": tok(TDM, 0x1BB, 0x6F),
        # RSPanelManager.<PlaySections>d__61
        "rs61_debate": tok(RS61, 0x59, 0x7B),
        "rs61_i": tok(RS61, 0xB8, 0x7D),
        "rs61_current": tok(RS61, 0x137, 0x7D),
        "rs61_panelgroup": tok(RS61, 0xD4, 0x7B),
        "rs61_panel_count": tok(RS61, 0x2A2, 0x6F),
        "rs61_panel_item": tok(RS61, 0xDF, 0x6F),
        # RSPanelManager.PlayPhrases
        "pp_phrasegroup": tok(PP, 0x19, 0x7B),
        "pp_phrase_count": tok(PP, 0xFA, 0x6F),
        "pp_phrase_item": tok(PP, 0x1F, 0x6F),
        # BasePhrase fields + NSD helpers
        "phrase_text": tok(NSD, 0x1F1, 0x7D),
        "partly_start": tok(NSD, 0x195, 0x7D),
        "partly_count": tok(NSD, 0x1BF, 0x7D),
        "liststr_newobj": tok(NSD, 0x53, 0x73),
        "liststr_add": tok(NSD, 0x89, 0x6F),
        "liststr_item": tok(NSD, 0x126, 0x6F),
        "write_all_lines": tok(NSD, 0xD1, 0x28),
        "file_exists": tok(NSD, 0x49, 0x28),
        "streamreader_ctor": tok(NSD, 0xE3, 0x73),
        "readline": tok(NSD, 0xF7, 0x6F),
        "str_length": tok(NSD, 0x12B, 0x6F),
        "str_chars": tok(NSD, 0x140, 0x6F),
        "char_isdigit": tok(NSD, 0x15A, 0x28),
        "toint32": tok(NSD, 0x190, 0x28),
        "substring": tok(NSD, 0x1EC, 0x6F),
    }
    # DialogueAssetReader.DialoguePlay (regular Dialogue lists + name fields)
    T["dar_lines"] = tok(DAR, 0x51, 0x7B)
    T["dar_count"] = tok(DAR, 0x56, 0x6F)
    T["dar_item"] = tok(DAR, 0x1A1, 0x6F)
    T["dialogue_name_field"] = tok(DAR, 0x107, 0x7B)
    assert T["dialogue_name_field"] == tok(DAR, 0x86, 0x7B)
    # Object.FindObjectsOfType(Type) -> Object[]  (MemberRef row 1680)
    _mr = pe_dn.net.mdtables.MemberRef[1680 - 1]
    assert str(_mr.Name) == "FindObjectsOfType"
    T["find_objects"] = 0x0A000000 | 1680
    # typeof() tokens are TypeRef rows in this assembly
    for _row, _want in ((38, "Dialogue"), (101, "TrialDialogue"), (192, "MultiTrialDialogue")):
        assert str(pe_dn.net.mdtables.TypeRef[_row - 1].TypeName) == _want, _want
    T["typeof_dialogue"] = 0x01000000 | 38
    T["typeof_trial"] = 0x01000000 | 101
    T["typeof_multi"] = 0x01000000 | 192
    # Directory.CreateDirectory(string) — MemberRef row 3, repurposed and
    # filled in by expand_metadata() below (the original row is unused).
    assert str(pe_dn.net.mdtables.MemberRef[3 - 1].Name) == "get_Current"
    T["create_directory"] = 0x0A000000 | 3
    # System.Exception TypeRef (EH catch clauses)
    assert str(pe_dn.net.mdtables.TypeRef[329 - 1].TypeName) == "Exception"
    T["exception"] = 0x01000000 | 329
    # castclass target must be a TypeRef token for System.IO.StreamWriter
    mr = pe_dn.net.mdtables.MemberRef[581 - 1]
    assert str(mr.Class.row.TypeName) == "StreamWriter"
    T["castclass_streamwriter"] = 0x01000000 | int(mr.Class.row_index)
    return T


def concat_params(T, elems):
    """elems: list of instr-lists each leaving one string on the stack."""
    seq = [I("ldc.i4", imm=len(elems)), I("newarr", tok=T["newarr_string"])]
    for i, el in enumerate(elems):
        seq += [I("dup"), I("ldc.i4", imm=i)] + el + [I("stelem.ref")]
    seq += [I("call", tok=T["concat_params"])]
    return seq


def create_dir_instrs(T, us_str_off):
    """dataPath + <dir> ; Directory.CreateDirectory(dir) — stack only."""
    return concat_params(T, [
        [I("call", tok=T["get_dataPath"])],
        [LDSTR(us_str_off)],
    ]) + [I("call", tok=T["create_directory"]), I("pop")]  # returns DirectoryInfo


def scene_exporter_block(T):
    """Catch-all exporter run at scene start (see module docstring).

    Locals use StandaloneSig row 589 (0x1100024D, NSD PlayPanels):
    loc0=I4 (outer idx), loc2=STRING (path), loc3=I4 (inner j),
    loc4=List<string>. The Object[] from FindObjectsOfType is never stored
    in a local: each use re-queries it and indexes ldelem.ref on the stack.

    The inner loop is exception-terminated (List.get_Item past the end
    throws) to halve the number of FindObjectsOfType calls. Every pass is
    wrapped in EH clauses so any failure (missing EngDialogues folder,
    odd asset name, ...) skips that dialogue instead of killing the
    scene load. Clause order per pass: inner-loop catch first, then the
    whole-pass catch.
    """
    passes = [
        ("D", T["typeof_dialogue"], T["dar_lines"], T["dar_count"], T["dar_item"]),
        ("T", T["typeof_trial"], T["tdm_lines"], T["tdm_line_count"], T["tdm_line_item"]),
        ("M", T["typeof_multi"], T["mtdr_lines"], T["mtdr_line_count"], T["mtdr_line_item"]),
    ]

    def elem(ttok):
        return [I("ldtoken", tok=ttok), I("call", tok=T["find_objects"]),
                I("ldloc.0"), I("ldelem.ref"), I("castclass", tok=ttok)]

    def TRY(i):
        return {"op": "__try__", "id": i}

    def ENDTRY(i):
        return {"op": "__endtry__", "id": i}

    def HANDLER(i):
        return {"op": "__handler__", "id": i}

    seq = [{"op": "__try__", "id": "dir"}]
    seq += create_dir_instrs(T, US_ENG_DIALOGUES)
    seq += [{"op": "__endtry__", "id": "dir"}, LBL("DIRDONE")]
    catches = [{"try": "dir", "end": "dir", "handler": "dir",
                "tok": T["exception"]}]
    for sfx, ttok, lines, count, item in passes:
        seq += [TRY("pass" + sfx)]
        seq += [I("ldc.i4.0"), I("stloc.0")]
        seq += [LBL(f"OUT{sfx}")]
        seq += [I("ldloc.0"), I("ldtoken", tok=ttok),
                I("call", tok=T["find_objects"]), I("ldlen"), I("conv.i4"),
                BR("bge", f"DONE{sfx}")]
        seq += [I("newobj", tok=T["liststr_newobj"]), I("stloc.s", imm=4)]
        seq += [I("ldc.i4.0"), I("stloc.s", imm=3)]
        seq += [TRY("in" + sfx)]
        seq += [LBL(f"IN{sfx}")]
        seq += [I("ldloc.s", imm=4)] + elem(ttok) + \
               [I("ldfld", tok=lines), I("ldloc.s", imm=3),
                I("callvirt", tok=item), I("ldfld", tok=T["line_text"]),
                I("callvirt", tok=T["liststr_add"])]
        seq += [I("ldloc.s", imm=3), I("ldc.i4.1"), I("add"),
                I("stloc.s", imm=3), BR("br", f"IN{sfx}")]
        seq += [ENDTRY("in" + sfx)]
        seq += [LBL(f"IND{sfx}")]
        seq += concat_params(T, [
            [I("call", tok=T["get_dataPath"])],
            [LDSTR(US_ENG_DIALOGUES)],
            elem(ttok) + [I("callvirt", tok=T["get_name"])],
            [LDSTR(US_TXT)],
        ])
        seq += [I("stloc.2")]
        seq += [I("ldloc.2"), I("call", tok=T["file_exists"]),
                BR("brtrue", f"NEXT{sfx}")]
        seq += [I("ldloc.2"), I("ldloc.s", imm=4),
                I("call", tok=T["write_all_lines"])]
        seq += [I("leave", label=f"NEXT{sfx}")]
        seq += [ENDTRY("pass" + sfx)]
        seq += [LBL(f"NEXT{sfx}")]
        seq += [I("ldloc.0"), I("ldc.i4.1"), I("add"), I("stloc.0"),
                BR("br", f"OUT{sfx}")]
        seq += [LBL(f"DONE{sfx}")]
        catches.append({"try": "in" + sfx, "end": "in" + sfx,
                        "handler": "in" + sfx, "tok": T["exception"]})
        catches.append({"try": "pass" + sfx, "end": "pass" + sfx,
                        "handler": "pass" + sfx, "tok": T["exception"]})
    seq += [BR("br", "AFTERH")]
    seq += [{"op": "__handler__", "id": "dir"}, I("pop"),
            I("leave", label="DIRDONE")]
    for sfx, _tt, _l, _c, _i in passes:
        seq += [HANDLER("in" + sfx), I("pop"), I("leave", label=f"IND{sfx}")]
    for sfx, _tt, _l, _c, _i in passes:
        seq += [HANDLER("pass" + sfx), I("pop"), I("leave", label=f"NEXT{sfx}")]
    seq += [LBL("AFTERH")]
    return seq, catches


def rs_block(T):
    def debate():
        return [I("ldarg.0"), I("ldfld", tok=T["rs61_debate"])]

    def panelgroup():
        return debate() + [I("ldfld", tok=T["rs61_panelgroup"])]

    def panel_count():
        return panelgroup() + [I("callvirt", tok=T["rs61_panel_count"])]

    def phrase_expr():  # leaves phrase object; panel index = loc4, phrase index = loc7
        return (panelgroup() + [I("ldloc.s", imm=4),
                                I("callvirt", tok=T["rs61_panel_item"]),
                                I("ldfld", tok=T["pp_phrasegroup"]),
                                I("ldloc.s", imm=7),
                                I("callvirt", tok=T["pp_phrase_item"])])

    def phrasegroup_count():
        return (panelgroup() + [I("ldloc.s", imm=4),
                                I("callvirt", tok=T["rs61_panel_item"]),
                                I("ldfld", tok=T["pp_phrasegroup"]),
                                I("callvirt", tok=T["pp_phrase_count"])])

    seq = [{"op": "__try__", "id": "rsall"}]
    # path = dataPath + NSDText + debate.name + ".txt" -> loc2 (string)
    seq += concat_params(T, [
        [I("call", tok=T["get_dataPath"])],
        [LDSTR(US_NSD_TEXT)],
        debate() + [I("callvirt", tok=T["get_name"])],
        [LDSTR(US_TXT)],
    ])
    seq += [I("stloc.2")]
    seq += create_dir_instrs(T, US_NSD_TEXT)
    seq += [I("ldloc.2"), I("call", tok=T["file_exists"]), BR("brtrue", "LIMPORT")]
    # ---- export if missing (mirror NSDManager.PlayPanels) ----
    seq += [I("newobj", tok=T["liststr_newobj"]), I("stloc.3")]
    seq += [I("ldc.i4.0"), I("stloc.s", imm=4)]
    seq += [LBL("LEXPP")]
    seq += [I("ldloc.s", imm=4)] + panel_count() + [BR("bge", "LEXPDONE")]
    seq += [I("ldc.i4.0"), I("stloc.s", imm=7)]
    seq += [LBL("LEXPPH")]
    seq += [I("ldloc.s", imm=7)] + phrasegroup_count() + [BR("bge", "LEXPPHDONE")]
    seq += [I("ldloc.3")] + phrase_expr() + [I("ldfld", tok=T["phrase_text"]),
                                             I("callvirt", tok=T["liststr_add"])]
    seq += [I("ldloc.s", imm=7), I("ldc.i4.1"), I("add"), I("stloc.s", imm=7),
            BR("br", "LEXPPH")]
    seq += [LBL("LEXPPHDONE")]
    seq += [I("ldloc.s", imm=4), I("ldc.i4.1"), I("add"), I("stloc.s", imm=4),
            BR("br", "LEXPP")]
    seq += [LBL("LEXPDONE")]
    seq += [I("ldloc.2"), I("ldloc.3"), I("call", tok=T["write_all_lines"]),
            BR("br", "LDONE")]
    # ---- import ----
    seq += [LBL("LIMPORT")]
    seq += [I("newobj", tok=T["liststr_newobj"]), I("stloc.3")]
    seq += [I("ldloc.2"), I("newobj", tok=T["streamreader_ctor"]), I("stloc.s", imm=5)]
    seq += [LBL("LREAD")]
    seq += [I("ldloc.s", imm=5), I("callvirt", tok=T["readline"]), I("dup"),
            I("stloc.s", imm=6), BR("brfalse", "LREADDONE")]
    seq += [I("ldloc.3"), I("ldloc.s", imm=6), I("callvirt", tok=T["liststr_add"]),
            BR("br", "LREAD")]
    seq += [LBL("LREADDONE")]
    seq += [I("ldloc.s", imm=5), I("callvirt", tok=T["dispose"])]
    seq += [I("ldarg.0"), I("ldc.i4.0"), I("stfld", tok=T["rs61_i"])]
    seq += [I("ldc.i4.0"), I("stloc.s", imm=4)]
    seq += [LBL("LAPP")]
    seq += [I("ldloc.s", imm=4)] + panel_count() + [BR("bge", "LDONE")]
    seq += [I("ldc.i4.0"), I("stloc.s", imm=7)]
    seq += [LBL("LAPPH")]
    seq += [I("ldloc.s", imm=7)] + phrasegroup_count() + [BR("bge", "LAPPPHDONE")]
    seq += [I("ldloc.3"), I("ldarg.0"), I("ldfld", tok=T["rs61_i"]),
            I("callvirt", tok=T["liststr_item"]), I("stloc.s", imm=6)]
    seq += [I("ldloc.s", imm=6), I("callvirt", tok=T["str_length"]),
            I("ldc.i4.2"), BR("blt", "LPLAIN")]
    seq += [I("ldloc.s", imm=6), I("ldc.i4.0"), I("callvirt", tok=T["str_chars"]),
            I("call", tok=T["char_isdigit"]), BR("brfalse", "LPLAIN")]
    seq += [I("ldloc.s", imm=6), I("ldc.i4.1"), I("callvirt", tok=T["str_chars"]),
            I("call", tok=T["char_isdigit"]), BR("brfalse", "LPLAIN")]
    seq += [I("ldarg.0")] + phrase_expr() + [I("stfld", tok=T["rs61_current"])]
    seq += [I("ldarg.0"), I("ldfld", tok=T["rs61_current"]),
            I("ldloc.s", imm=6), I("ldc.i4.0"), I("callvirt", tok=T["str_chars"]),
            I("call", tok=T["toint32"]), I("stfld", tok=T["partly_start"])]
    seq += [I("ldarg.0"), I("ldfld", tok=T["rs61_current"]),
            I("ldloc.s", imm=6), I("ldc.i4.1"), I("callvirt", tok=T["str_chars"]),
            I("call", tok=T["toint32"]), I("stfld", tok=T["partly_count"])]
    seq += [I("ldarg.0"), I("ldfld", tok=T["rs61_current"]),
            I("ldloc.s", imm=6), I("ldc.i4.3"), I("callvirt", tok=T["substring"]),
            I("stfld", tok=T["phrase_text"])]
    seq += [BR("br", "LADV")]
    seq += [LBL("LPLAIN")]
    seq += phrase_expr() + [I("ldloc.s", imm=6), I("stfld", tok=T["phrase_text"])]
    seq += [LBL("LADV")]
    seq += [I("ldarg.0"), I("ldarg.0"), I("ldfld", tok=T["rs61_i"]),
            I("ldc.i4.1"), I("add"), I("stfld", tok=T["rs61_i"])]
    seq += [I("ldloc.s", imm=7), I("ldc.i4.1"), I("add"), I("stloc.s", imm=7),
            BR("br", "LAPPH")]
    seq += [LBL("LAPPPHDONE")]
    seq += [I("ldloc.s", imm=4), I("ldc.i4.1"), I("add"), I("stloc.s", imm=4),
            BR("br", "LAPP")]
    seq += [LBL("LDONE"), BR("br", "AFTERRS"),
            {"op": "__endtry__", "id": "rsall"},
            {"op": "__handler__", "id": "rsall"}, I("pop"),
            I("leave", label="AFTERRS"), LBL("AFTERRS")]
    return seq, [{"try": "rsall", "end": "rsall", "handler": "rsall",
                  "tok": T["exception"]}]


def _compressed_uint(n):
    if n < 0x80:
        return bytes([n])
    if n < 0x4000:
        return bytes([0x80 | (n >> 8), n & 0xFF])
    return bytes([0xC0 | (n >> 24), (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF])


def expand_metadata(data, orig, pe, pe_dn, body_delta):
    """Wire Directory.CreateDirectory(string) into MemberRef row 3.

    Directory.CreateDirectory returns DirectoryInfo (NOT void!) — the
    signature blob must encode that return type, and callers must pop
    the result. (v4 shipped a void(string) signature borrowed from
    Application.OpenURL: Mono failed to JIT every scene-load method
    containing the call, so the game hung before the main menu.)

    Appends whatever is missing (each only if not already present):
    #Strings entries "CreateDirectory"/"Directory"/"DirectoryInfo",
    TypeRef rows for System.IO.Directory / System.IO.DirectoryInfo
    (scope = mscorlib AssemblyRef), and the signature blob
    `static DirectoryInfo (string)` at the end of the #Blob heap.
    Fixes stream header offsets/sizes, the TypeRef row count and (via
    the returned growth) CLI MetaDataSize. MemberRef row 3 (unused in
    the original) is retargeted to Directory.CreateDirectory.
    """
    md = pe_dn.net.mdtables
    meta_rva = pe_dn.net.metadata.rva
    meta_fo = pe.rva2off(meta_rva)

    def U32(b, o):
        return struct.unpack_from("<I", b, o)[0]

    def U16(b, o):
        return struct.unpack_from("<H", b, o)[0]

    # --- parse metadata root stream headers from the original bytes ---
    verlen = U32(orig, meta_fo + 12)
    p = meta_fo + 16 + ((verlen + 3) & ~3)
    nstreams = U16(orig, p + 2)
    p += 4
    entries = {}
    order = []
    for _ in range(nstreams):
        efo = p
        off, size = U32(orig, p), U32(orig, p + 4)
        ns = p + 8
        end = orig.index(b"\x00", ns)
        name = orig[ns:end].decode("ascii")
        entries[name] = {"entry_fo": efo, "offset": off, "size": size}
        order.append(name)
        p = ns + ((end - ns + 1 + 3) & ~3)
    assert order == ["#~", "#Strings", "#US", "#GUID", "#Blob"], order

    sh = pe_dn.net.strings
    strings_size = sh.sizeof()
    strings_end = int(sh.file_offset) + strings_size
    sdata = sh.get_data_at_rva(sh.rva, strings_size)
    ns_idx = sdata.find(b"System.IO\x00")
    assert ns_idx >= 0, "System.IO string not found in #Strings heap"
    bh = pe_dn.net.blobs
    blob_size = bh.sizeof()
    blob_end = int(bh.file_offset) + blob_size

    def find_str(st):
        i = sdata.find(st + b"\x00")
        return i if i >= 0 else None

    append = b""
    idxs = {}
    for nm in (b"CreateDirectory", b"Directory", b"DirectoryInfo"):
        i = find_str(nm)
        if i is None:
            i = strings_size + len(append)
            append += nm + b"\x00"
        idxs[nm] = i

    def find_typeref(tname, tns):
        for i, row in enumerate(md.TypeRef, start=1):
            if str(row.TypeName) == tname and str(row.TypeNamespace) == tns:
                return i
        return None

    dir_row = find_typeref("Directory", "System.IO")
    di_row = find_typeref("DirectoryInfo", "System.IO")

    mscorlib_row = None
    for i, ar in enumerate(md.AssemblyRef, start=1):
        if str(ar.Name) == "mscorlib":
            mscorlib_row = i
    assert mscorlib_row, "mscorlib AssemblyRef not found"
    scope_coded = (mscorlib_row << 2) | 2

    tr_tab = md.TypeRef
    assert int(tr_tab.row_size) == 10
    tr_count = len(tr_tab)
    tr_insert_fo = int(tr_tab.file_offset) + tr_count * 10
    new_rows = b""
    next_row = tr_count
    if dir_row is None:
        next_row += 1
        dir_row = next_row
        new_rows += struct.pack("<HII", scope_coded, idxs[b"Directory"], ns_idx)
    if di_row is None:
        next_row += 1
        di_row = next_row
        new_rows += struct.pack("<HII", scope_coded, idxs[b"DirectoryInfo"], ns_idx)
    rows_added = len(new_rows) // 10

    # signature: static DirectoryInfo CreateDirectory(string)
    di_coded = (di_row << 1) | 1  # TypeDefOrRef tag 1 = TypeRef
    sig = bytes([0x00, 0x01, 0x12]) + _compressed_uint(di_coded) + bytes([0x0E])
    blob_index = blob_size
    blob_append = _compressed_uint(len(sig)) + sig

    growth = len(new_rows) + len(append) + len(blob_append)

    # --- apply insertions (descending patched-file position) ---
    data[blob_end + body_delta:blob_end + body_delta] = blob_append
    if append:
        data[strings_end + body_delta:strings_end + body_delta] = append
    if new_rows:
        data[tr_insert_fo + body_delta:tr_insert_fo + body_delta] = new_rows

    # --- stream header fixes (positions shifted by body_delta) ---
    def entry_fields(name):
        efo = entries[name]["entry_fo"] + body_delta
        return efo, efo + 4  # offset field, size field

    shifts = {"#~": (0, len(new_rows)),
              "#Strings": (len(new_rows), len(append)),
              "#US": (len(new_rows) + len(append), 0),
              "#GUID": (len(new_rows) + len(append), 0),
              "#Blob": (len(new_rows) + len(append), len(blob_append))}
    for name, (doff, dsize) in shifts.items():
        ofo, sfo = entry_fields(name)
        if doff:
            struct.pack_into("<I", data, ofo, U32(data, ofo) + doff)
        if dsize:
            struct.pack_into("<I", data, sfo, U32(data, sfo) + dsize)

    # --- #~ header: TypeRef (table 1) row count ---
    if rows_added:
        tilde_fo = meta_fo + entries["#~"]["offset"] + body_delta
        mask_valid = int(md.header.MaskValid)
        below = bin(mask_valid & ((1 << 1) - 1)).count("1")
        cnt_fo = tilde_fo + 24 + 4 * below
        assert U32(data, cnt_fo) == tr_count, "TypeRef row count field not where expected"
        struct.pack_into("<I", data, cnt_fo, tr_count + rows_added)

    # --- MemberRef row 3 -> Directory.CreateDirectory ---
    mr_tab = md.MemberRef
    assert int(mr_tab.row_size) == 10
    mr3_fo = int(mr_tab.file_offset) + 2 * 10 + body_delta + len(new_rows)
    class_coded = (dir_row << 3) | 1  # MemberRefParent: tag 1 = TypeRef, 3 bits
    struct.pack_into("<H", data, mr3_fo + 0, class_coded)
    struct.pack_into("<I", data, mr3_fo + 2, idxs[b"CreateDirectory"])
    struct.pack_into("<I", data, mr3_fo + 6, blob_index)

    meta_ins = []
    if new_rows:
        meta_ins.append((tr_insert_fo, len(new_rows)))
    if append:
        meta_ins.append((strings_end, len(append)))
    meta_ins.append((blob_end, len(blob_append)))
    return growth, meta_ins


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    src, dst = sys.argv[1], sys.argv[2]
    orig = open(src, "rb").read()
    pe_dn = dnfile.dnPE(src)
    pe = PE(orig)
    assert user_string_check(pe_dn, orig)

    T = build_tokens(orig, pe, pe_dn)

    SCENE_LOCALS = 0x1100024D  # StandaloneSig row 589 (NSD PlayPanels locals)
    _sb1, _sc1 = scene_exporter_block(T)
    _sb2, _sc2 = scene_exporter_block(T)
    _sb3, _sc3 = scene_exporter_block(T)
    _sb4, _sc4 = scene_exporter_block(T)
    _sb5, _sc5 = scene_exporter_block(T)
    _rsb, _rsc = rs_block(T)
    blocks = [
        # (name, body RVA, insert offset, block, localtok override, catches)
        ("scene_dar", 25599, 0, _sb1, SCENE_LOCALS, _sc1),
        ("scene_tdm", 170880, 0, _sb2, SCENE_LOCALS, _sc2),
        ("scene_mtdr", 376996, 0, _sb3, SCENE_LOCALS, _sc3),
        ("scene_nsd", 335660, 0, _sb4, SCENE_LOCALS, _sc4),
        ("scene_roomloader", 55867, 0, _sb5, SCENE_LOCALS, _sc5),
        ("rs_export_import", RS61, 0x63, _rsb, None, _rsc),
    ]

    method_rvas = sorted({int(m.Rva) for m in pe_dn.net.mdtables.MethodDef if int(m.Rva)})
    jobs = []
    for name, rva, insert_off, block, localtok, catches in blocks:
        fo = pe.rva2off(rva)
        succ = min(r for r in method_rvas if r > rva)
        region = orig[fo:fo + (succ - rva)]
        new_region, delta = ilpatch.rebuild_region(
            region, block, insert_off, new_localtok=localtok, catches=catches)
        jobs.append({"name": name, "rva": rva, "fo": fo,
                     "old_len": len(region), "new_region": new_region,
                     "delta": delta})
        print(f"{name}: RVA={rva:#x} region {len(region)} -> {len(new_region)} (delta {delta:+d})")

    data = bytearray(orig)
    for job in sorted(jobs, key=lambda j: -j["fo"]):
        data[job["fo"]:job["fo"] + job["old_len"]] = job["new_region"]
    # DialoguePlay export/fallback filenames: DialogueName field -> asset.name
    # (both spots are `ldloc.2; ldfld DialogueName`, 6 bytes; becomes
    #  `ldloc.2; callvirt Object.get_name`, also 6 bytes).
    _dar_fo = pe.rva2off(DAR)
    _shift = sum(j["delta"] for j in jobs if j["fo"] < _dar_fo)
    for _off in (0x86, 0x107):
        _oc = _dar_fo + 12 + _off
        assert orig[_oc] == 0x7B, f"DialoguePlay IL_{_off:04X} opcode {orig[_oc]:#x} != ldfld"
        assert u32(orig, _oc + 1) == T["dialogue_name_field"]
        _pc = _dar_fo + _shift + 12 + _off
        data[_pc] = 0x6F  # callvirt
        struct.pack_into("<I", data, _pc + 1, T["get_name"])
    print("dialogueplay_export_name: 2 spots switched DialogueName -> asset.name")

    body_delta = sum(j["delta"] for j in jobs)
    growth, meta_ins = expand_metadata(data, orig, pe, pe_dn, body_delta)
    total_delta = body_delta + growth
    print(f"metadata_expand: +{growth} bytes (TypeRef row + strings)")

    # ---- PE fixups ----
    text = pe.sec(".text")
    rsrc = pe.sec(".rsrc")
    reloc = pe.sec(".reloc")
    sec_align = u32(orig, pe.opt + 32)
    file_align = u32(orig, pe.opt + 36)
    text_vsize_new = text["vsize"] + total_delta
    # .rsrc raw data shifts by total_delta; bump it to the next FileAlignment
    # boundary and let .text raw size absorb the slack.
    rsrc_rawptr_new = align(rsrc["rawptr"] + total_delta, file_align)
    pad = rsrc_rawptr_new - (rsrc["rawptr"] + total_delta)
    assert pad >= 0
    text_rawsize_new = rsrc_rawptr_new - text["rawptr"]
    assert text_rawsize_new >= text_vsize_new
    if pad:
        at = rsrc["rawptr"] + total_delta
        data[at:at] = b"\x00" * pad
    reloc_rawptr_new = reloc["rawptr"] + total_delta + pad
    rsrc_va_new = align(text["va"] + text_vsize_new, sec_align)
    reloc_va_new = align(rsrc_va_new + rsrc["vsize"], sec_align)
    size_of_image_new = align(reloc_va_new + reloc["vsize"], sec_align)

    struct.pack_into("<I", data, text["vsize_off"], text_vsize_new)
    struct.pack_into("<I", data, text["rawsize_off"], text_rawsize_new)
    struct.pack_into("<I", data, rsrc["va_off"], rsrc_va_new)
    struct.pack_into("<I", data, rsrc["rawptr_off"], rsrc_rawptr_new)
    struct.pack_into("<I", data, reloc["va_off"], reloc_va_new)
    struct.pack_into("<I", data, reloc["rawptr_off"], reloc_rawptr_new)
    struct.pack_into("<I", data, pe.opt + 4,
                     u32(data, pe.opt + 4) + (text_rawsize_new - text["rawsize"]))
    struct.pack_into("<I", data, pe.opt + 56, size_of_image_new)

    def dd(i):
        return pe.dd + 8 * i

    meta_rva_old = u32(data, dd(1))
    assert all(meta_rva_old > j["rva"] for j in jobs)
    struct.pack_into("<I", data, dd(1), meta_rva_old + total_delta)
    struct.pack_into("<I", data, dd(2), rsrc_va_new)
    struct.pack_into("<I", data, dd(5), reloc_va_new)

    # CLI header: MetaData RVA shift, Resources RVA follows .rsrc VA
    cli_fo = pe.rva2off(u32(data, dd(14)))
    struct.pack_into("<I", data, cli_fo + 8, u32(data, cli_fo + 8) + body_delta)
    struct.pack_into("<I", data, cli_fo + 12, u32(data, cli_fo + 12) + growth)
    if u32(data, cli_fo + 24):  # only if the original actually uses CLI resources
        struct.pack_into("<I", data, cli_fo + 24,
                         u32(data, cli_fo + 24) + (rsrc_va_new - rsrc["va"]))

    # MethodDef RVA fixups (metadata shifted by total_delta)
    def shifted_off(orig_off):
        return orig_off + body_delta + sum(
            sz for (o, sz) in meta_ins if o < orig_off)

    mdtab = pe_dn.net.mdtables.MethodDef
    md_off = shifted_off(int(mdtab.file_offset))
    for i, m in enumerate(pe_dn.net.mdtables.MethodDef):
        rva = int(m.Rva)
        if rva:
            new_rva = rva + sum(j["delta"] for j in jobs if rva > j["rva"])
            struct.pack_into("<I", data, md_off + i * int(mdtab.row_size), new_rva)
    # FieldRva fixups
    frtab = pe_dn.net.mdtables.FieldRva
    if len(frtab):
        fr_off = shifted_off(int(frtab.file_offset))
        for i in range(len(frtab)):
            rva = u32(data, fr_off + i * int(frtab.row_size))
            if rva:
                new_rva = rva + sum(j["delta"] for j in jobs if rva > j["rva"])
                struct.pack_into("<I", data, fr_off + i * int(frtab.row_size), new_rva)

    # ---- verify on the patched bytes ----
    markers = {
        "scene_dar": struct.pack("<I", 0x70000000 | US_ENG_DIALOGUES),
        "scene_tdm": struct.pack("<I", 0x70000000 | US_ENG_DIALOGUES),
        "scene_mtdr": struct.pack("<I", 0x70000000 | US_ENG_DIALOGUES),
        "scene_nsd": struct.pack("<I", 0x70000000 | US_ENG_DIALOGUES),
        "scene_roomloader": struct.pack("<I", 0x70000000 | US_ENG_DIALOGUES),
        "rs_export_import": struct.pack("<I", 0x70000000 | US_NSD_TEXT),
    }
    for job in jobs:
        # body file offset in patched bytes = original + deltas of insertions below it
        shift = sum(j["delta"] for j in jobs if j["fo"] < job["fo"])
        fo = job["fo"] + shift
        chunk = bytes(data[fo:fo + len(job["new_region"]) + 4096])
        rebuilt = ilpatch.parse_body(chunk)
        assert markers[job["name"]] in rebuilt["code"], f"marker missing in {job['name']}"
        _eh = rebuilt["eh"]
        _nc = len(_eh["clauses"]) if _eh else 0
        print(f"verify {job['name']}: parses OK, codesize={rebuilt['codesize']}, EH clauses={_nc}")

    with open(dst, "wb") as f:
        f.write(data)
    print(f"wrote {dst}: {len(orig)} -> {len(data)} bytes (total Delta {total_delta:+d}, pad {pad})")

    # final sanity: dnfile must be able to re-read the patched assembly
    check = dnfile.dnPE(dst)
    n = len(check.net.mdtables.MethodDef)
    cmdt = check.net.mdtables
    _mr3 = cmdt.MemberRef[3 - 1]
    assert str(_mr3.Name) == "CreateDirectory"
    assert str(_mr3.Class.row.TypeName) == "Directory"
    assert str(_mr3.Class.row.TypeNamespace) == "System.IO"
    _di = None
    for _i, _r in enumerate(cmdt.TypeRef, start=1):
        if str(_r.TypeName) == "DirectoryInfo" and str(_r.TypeNamespace) == "System.IO":
            _di = _i
    assert _di, "System.IO.DirectoryInfo TypeRef missing"
    _expect_sig = bytes([0x00, 0x01, 0x12]) + _compressed_uint((_di << 1) | 1) + bytes([0x0E])
    assert _mr3.Signature.value == _expect_sig, \
        f"CreateDirectory sig {_mr3.Signature.value.hex()} != {_expect_sig.hex()}"
    print(f"dnfile re-read OK: {n} methods, {len(cmdt.TypeDef)} types, "
          f"Directory.CreateDirectory(string)->DirectoryInfo MemberRef wired")
    return 0


if __name__ == "__main__":
    sys.exit(main())
