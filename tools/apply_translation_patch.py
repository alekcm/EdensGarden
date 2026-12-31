#!/usr/bin/env python3
"""Patch Assembly-CSharp.dll: complete TextTranslation export/import.

What this adds on top of the game's built-in (partial) translation system:

1. Trial dialogues export (MultiTrialDialogueReader.DialogueRoutine and
   TrialDialogueManager.<TrialDialogueBegin>): the original English lines
   are written to  StreamingAssets/TextTranslation/EngDialogues/<name> - trialdialogue.txt
   every time a trial dialogue is loaded (mirrors the existing EngDialogues
   export for normal dialogues). Import from TrialDialogues/<name>.txt
   already existed in the game and is left untouched.

2. Rebuttal Showdown phrase texts (RSPanelManager.<PlaySections>d__61):
   the debate phrase texts (debate.PanelGroup[].PhraseGroup[].phraseText)
   are exported to StreamingAssets/TextTranslation/NSDText/<debate>.txt when
   that file does not exist yet, and imported back (with the same optional
   two-digit partlyHitableWordStart/Count prefix format as NSD) when it does.
   this mirrors NSDManager.PlayPanels behaviour exactly.

Everything else (normal dialogue import/export, NSD import/export, the
hardcoded MainMenu.TranslateMenuText) is left as-is.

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


def trial_export_block(T, curDia, lines, line_count, line_item, i_field, cur_field):
    seq = [I("ldarg.0")]
    seq += concat_params(T, [
        [I("call", tok=T["get_dataPath"])],
        [LDSTR(US_ENG_DIALOGUES)],
        [I("ldarg.0"), I("ldfld", tok=curDia), I("callvirt", tok=T["get_name"])],
        [LDSTR(US_DASH)],
        [LDSTR(US_TRIAL_DIA)],
        [LDSTR(US_TXT)],
    ])
    seq += [I("ldc.i4.0"), I("newobj", tok=T["streamwriter_ctor"]),
            I("stfld", tok=cur_field)]
    seq += [I("ldarg.0"), I("ldc.i4.0"), I("stfld", tok=i_field)]
    seq += [LBL("EXP_TOP")]
    seq += [I("ldarg.0"), I("ldfld", tok=i_field),
            I("ldarg.0"), I("ldfld", tok=curDia), I("ldfld", tok=lines),
            I("callvirt", tok=line_count),
            BR("bge", "EXP_DONE")]
    seq += [I("ldarg.0"), I("ldfld", tok=cur_field),
            I("castclass", tok=T["castclass_streamwriter"]),
            I("ldarg.0"), I("ldfld", tok=curDia), I("ldfld", tok=lines),
            I("ldarg.0"), I("ldfld", tok=i_field),
            I("callvirt", tok=line_item), I("ldfld", tok=T["line_text"]),
            I("callvirt", tok=T["writer_writeline"])]
    seq += [I("ldarg.0"), I("ldarg.0"), I("ldfld", tok=i_field),
            I("ldc.i4.1"), I("add"), I("stfld", tok=i_field)]
    seq += [BR("br", "EXP_TOP")]
    seq += [LBL("EXP_DONE")]
    seq += [I("ldarg.0"), I("ldfld", tok=cur_field),
            I("castclass", tok=T["castclass_streamwriter"]),
            I("callvirt", tok=T["dispose"])]
    return seq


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

    seq = []
    # path = dataPath + NSDText + debate.name + ".txt" -> loc2 (string)
    seq += concat_params(T, [
        [I("call", tok=T["get_dataPath"])],
        [LDSTR(US_NSD_TEXT)],
        debate() + [I("callvirt", tok=T["get_name"])],
        [LDSTR(US_TXT)],
    ])
    seq += [I("stloc.2")]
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
    seq += [LBL("LDONE")]
    return seq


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

    blocks = [
        ("mtdr_export", MTDR, 0x41,
         trial_export_block(T, T["mtdr_curDia"], T["mtdr_lines"],
                            T["mtdr_line_count"], T["mtdr_line_item"],
                            T["mtdr_i"], T["mtdr_current"])),
        ("tdm_export", TDM, 0x14D,
         trial_export_block(T, T["tdm_curDia"], T["tdm_lines"],
                            T["tdm_line_count"], T["tdm_line_item"],
                            T["tdm_i"], T["tdm_current"])),
        ("rs_export_import", RS61, 0x63, rs_block(T)),
    ]

    method_rvas = sorted({int(m.Rva) for m in pe_dn.net.mdtables.MethodDef if int(m.Rva)})
    jobs = []
    for name, rva, insert_off, block in blocks:
        fo = pe.rva2off(rva)
        succ = min(r for r in method_rvas if r > rva)
        region = orig[fo:fo + (succ - rva)]
        new_region, delta = ilpatch.rebuild_region(region, block, insert_off)
        jobs.append({"name": name, "rva": rva, "fo": fo,
                     "old_len": len(region), "new_region": new_region,
                     "delta": delta})
        print(f"{name}: RVA={rva:#x} region {len(region)} -> {len(new_region)} (delta {delta:+d})")

    data = bytearray(orig)
    for job in sorted(jobs, key=lambda j: -j["fo"]):
        data[job["fo"]:job["fo"] + job["old_len"]] = job["new_region"]
    total_delta = sum(j["delta"] for j in jobs)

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
    struct.pack_into("<I", data, cli_fo + 8, u32(data, cli_fo + 8) + total_delta)
    if u32(data, cli_fo + 24):  # only if the original actually uses CLI resources
        struct.pack_into("<I", data, cli_fo + 24,
                         u32(data, cli_fo + 24) + (rsrc_va_new - rsrc["va"]))

    # MethodDef RVA fixups (metadata shifted by total_delta)
    mdtab = pe_dn.net.mdtables.MethodDef
    md_off = int(mdtab.file_offset) + total_delta
    for i, m in enumerate(pe_dn.net.mdtables.MethodDef):
        rva = int(m.Rva)
        if rva:
            new_rva = rva + sum(j["delta"] for j in jobs if rva > j["rva"])
            struct.pack_into("<I", data, md_off + i * int(mdtab.row_size), new_rva)
    # FieldRva fixups
    frtab = pe_dn.net.mdtables.FieldRva
    if len(frtab):
        fr_off = int(frtab.file_offset) + total_delta
        for i in range(len(frtab)):
            rva = u32(data, fr_off + i * int(frtab.row_size))
            if rva:
                new_rva = rva + sum(j["delta"] for j in jobs if rva > j["rva"])
                struct.pack_into("<I", data, fr_off + i * int(frtab.row_size), new_rva)

    # ---- verify on the patched bytes ----
    markers = {
        "mtdr_export": struct.pack("<I", 0x70000000 | US_ENG_DIALOGUES),
        "tdm_export": struct.pack("<I", 0x70000000 | US_ENG_DIALOGUES),
        "rs_export_import": struct.pack("<I", 0x70000000 | US_NSD_TEXT),
    }
    for job in jobs:
        # body file offset in patched bytes = original + deltas of insertions below it
        shift = sum(j["delta"] for j in jobs if j["fo"] < job["fo"])
        fo = job["fo"] + shift
        chunk = bytes(data[fo:fo + len(job["new_region"]) + 4096])
        rebuilt = ilpatch.parse_body(chunk)
        assert markers[job["name"]] in rebuilt["code"], f"marker missing in {job['name']}"
        print(f"verify {job['name']}: parses OK, codesize={rebuilt['codesize']}")

    with open(dst, "wb") as f:
        f.write(data)
    print(f"wrote {dst}: {len(orig)} -> {len(data)} bytes (total Delta {total_delta:+d}, pad {pad})")

    # final sanity: dnfile must be able to re-read the patched assembly
    check = dnfile.dnPE(dst)
    n = len(check.net.mdtables.MethodDef)
    print(f"dnfile re-read OK: {n} methods, {len(check.net.mdtables.TypeDef)} types")
    return 0


if __name__ == "__main__":
    sys.exit(main())
