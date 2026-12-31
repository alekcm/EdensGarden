"""Minimal IL body patcher for .NET assemblies (fat-header methods).

Used by apply_translation_patch.py to insert new IL blocks into existing
method bodies without disturbing the rest of the assembly layout:
- branch targets (including switch tables) are recomputed,
- short branches (br.s etc.) are upgraded to long forms when the inserted
  block pushes them out of i8 range,
- EH clause offsets are remapped,
- a body region (up to the next method) is rebuilt with preserved tail
  padding; the caller accounts for the resulting size delta.
"""
import struct

OPS = {}
def _o(code, name, kind='none'): OPS[code] = (name, kind)
for code, name, kind in [
(0x00,'nop','none'),(0x01,'break','none'),(0x02,'ldarg.0','none'),(0x03,'ldarg.1','none'),(0x04,'ldarg.2','none'),(0x05,'ldarg.3','none'),
(0x06,'ldloc.0','none'),(0x07,'ldloc.1','none'),(0x08,'ldloc.2','none'),(0x09,'ldloc.3','none'),(0x0A,'stloc.0','none'),(0x0B,'stloc.1','none'),(0x0C,'stloc.2','none'),(0x0D,'stloc.3','none'),
(0x0E,'ldarg.s','u1'),(0x0F,'ldarga.s','u1'),(0x10,'starg.s','u1'),(0x11,'ldloc.s','u1'),(0x12,'ldloca.s','u1'),(0x13,'stloc.s','u1'),
(0x14,'ldnull','none'),(0x15,'ldc.i4.m1','none'),(0x16,'ldc.i4.0','none'),(0x17,'ldc.i4.1','none'),(0x18,'ldc.i4.2','none'),(0x19,'ldc.i4.3','none'),(0x1A,'ldc.i4.4','none'),(0x1B,'ldc.i4.5','none'),(0x1C,'ldc.i4.6','none'),(0x1D,'ldc.i4.7','none'),(0x1E,'ldc.i4.8','none'),
(0x1F,'ldc.i4.s','i1'),(0x20,'ldc.i4','i4'),(0x21,'ldc.i8','i8'),(0x22,'ldc.r4','r4'),(0x23,'ldc.r8','r8'),
(0x25,'dup','none'),(0x26,'pop','none'),(0x27,'jmp','token'),(0x28,'call','token'),(0x29,'calli','token'),(0x2A,'ret','none'),
(0x2B,'br.s','br1'),(0x2C,'brfalse.s','br1'),(0x2D,'brtrue.s','br1'),(0x2E,'beq.s','br1'),(0x2F,'bge.s','br1'),(0x30,'bgt.s','br1'),(0x31,'ble.s','br1'),(0x32,'blt.s','br1'),(0x33,'bne.un.s','br1'),(0x34,'bge.un.s','br1'),(0x35,'bgt.un.s','br1'),(0x36,'ble.un.s','br1'),(0x37,'blt.un.s','br1'),
(0x38,'br','br4'),(0x39,'brfalse','br4'),(0x3A,'brtrue','br4'),(0x3B,'beq','br4'),(0x3C,'bge','br4'),(0x3D,'bgt','br4'),(0x3E,'ble','br4'),(0x3F,'blt','br4'),(0x40,'bne.un','br4'),(0x41,'bge.un','br4'),(0x42,'bgt.un','br4'),(0x43,'ble.un','br4'),(0x44,'blt.un','br4'),
(0x45,'switch','switch'),
(0x46,'ldind.i1','none'),(0x47,'ldind.u1','none'),(0x48,'ldind.i2','none'),(0x49,'ldind.u2','none'),(0x4A,'ldind.i4','none'),(0x4B,'ldind.u4','none'),(0x4C,'ldind.i8','none'),(0x4D,'ldind.i','none'),(0x4E,'ldind.r4','none'),(0x4F,'ldind.r8','none'),(0x50,'ldind.ref','none'),
(0x51,'stind.ref','none'),(0x52,'stind.i1','none'),(0x53,'stind.i2','none'),(0x54,'stind.i4','none'),(0x55,'stind.i8','none'),(0x56,'stind.r4','none'),(0x57,'stind.r8','none'),
(0x58,'add','none'),(0x59,'sub','none'),(0x5A,'mul','none'),(0x5B,'div','none'),(0x5C,'div.un','none'),(0x5D,'rem','none'),(0x5E,'rem.un','none'),(0x5F,'and','none'),(0x60,'or','none'),(0x61,'xor','none'),(0x62,'shl','none'),(0x63,'shr','none'),(0x64,'shr.un','none'),(0x65,'neg','none'),(0x66,'not','none'),
(0x67,'conv.i1','none'),(0x68,'conv.i2','none'),(0x69,'conv.i4','none'),(0x6A,'conv.i8','none'),(0x6B,'conv.r4','none'),(0x6C,'conv.r8','none'),(0x6D,'conv.u4','none'),(0x6E,'conv.u8','none'),(0x6F,'callvirt','token'),
(0x72,'ldstr','token'),(0x73,'newobj','token'),(0x74,'castclass','token'),(0x75,'isinst','token'),(0x76,'conv.r.un','none'),(0x77,'unbox','token'),(0x78,'throw','none'),(0x79,'ldobj','token'),(0x7A,'cpobj','token'),(0x7B,'ldfld','token'),(0x7C,'ldflda','token'),(0x7D,'stfld','token'),(0x7E,'ldsfld','token'),(0x7F,'ldsflda','token'),(0x80,'stsfld','token'),(0x81,'stobj','token'),
(0x82,'conv.ovf.i1.un','none'),(0x83,'conv.ovf.u1.un','none'),(0x84,'conv.ovf.i2.un','none'),(0x85,'conv.ovf.u2.un','none'),(0x86,'conv.ovf.i4.un','none'),(0x87,'conv.ovf.u4.un','none'),(0x88,'conv.ovf.i8.un','none'),(0x89,'conv.ovf.u8.un','none'),(0x8A,'conv.ovf.i.un','none'),(0x8B,'conv.ovf.u.un','none'),
(0x8C,'box','token'),(0x8D,'newarr','token'),(0x8E,'ldlen','none'),(0x8F,'ldelema','token'),
(0x90,'ldelem.i1','none'),(0x91,'ldelem.u1','none'),(0x92,'ldelem.i2','none'),(0x93,'ldelem.u2','none'),(0x94,'ldelem.i4','none'),(0x95,'ldelem.u4','none'),(0x96,'ldelem.i8','none'),(0x97,'ldelem.i','none'),(0x98,'ldelem.r4','none'),(0x99,'ldelem.r8','none'),(0x9A,'ldelem.ref','none'),
(0x9B,'stelem.i','none'),(0x9C,'stelem.i1','none'),(0x9D,'stelem.i2','none'),(0x9E,'stelem.i4','none'),(0x9F,'stelem.i8','none'),(0xA0,'stelem.r4','none'),(0xA1,'stelem.r8','none'),(0xA2,'stelem.ref','none'),
(0xA3,'ldelem','token'),(0xA4,'stelem','token'),(0xA5,'unbox.any','token'),
(0xB3,'conv.ovf.i1','none'),(0xB4,'conv.ovf.u1','none'),(0xB5,'conv.ovf.i2','none'),(0xB6,'conv.ovf.u2','none'),(0xB7,'conv.ovf.i4','none'),(0xB8,'conv.ovf.u4','none'),(0xB9,'conv.ovf.i8','none'),(0xBA,'conv.ovf.u8','none'),
(0xC2,'refanyval','token'),(0xC3,'ckfinite','none'),(0xC6,'mkrefany','token'),
(0xD0,'ldtoken','token'),(0xD1,'conv.u2','none'),(0xD2,'conv.u1','none'),(0xD3,'conv.i','none'),(0xD4,'conv.ovf.i','none'),(0xD5,'conv.ovf.u','none'),
(0xD6,'add.ovf','none'),(0xD7,'add.ovf.un','none'),(0xD8,'mul.ovf','none'),(0xD9,'mul.ovf.un','none'),(0xDA,'sub.ovf','none'),(0xDB,'sub.ovf.un','none'),
(0xDC,'endfinally','none'),(0xDD,'leave','br4'),(0xDE,'leave.s','br1'),(0xDF,'stind.i','none'),(0xE0,'conv.u','none'),
]: _o(code, name, kind)
for code, name, kind in [
(0x00,'arglist','none'),(0x01,'ceq','none'),(0x02,'cgt','none'),(0x03,'cgt.un','none'),(0x04,'clt','none'),(0x05,'clt.un','none'),
(0x06,'ldftn','token'),(0x07,'ldvirtftn','token'),(0x08,'ldarg','u2'),(0x09,'ldarga','u2'),(0x0A,'starg','u2'),(0x0B,'ldloc','u2'),(0x0C,'ldloca','u2'),(0x0D,'stloc','u2'),
(0x0E,'localloc','none'),(0x11,'endfilter','none'),(0x13,'volatile','none'),(0x14,'tail.','none'),(0x15,'initobj','token'),(0x16,'cpblk','none'),(0x17,'initblk','none'),(0x19,'sizeof','token'),(0x1A,'rethrow','none'),
]: OPS[0xFE00+code] = (name, kind)

NAME2CODE = {}
for _code, (_name, _kind) in OPS.items():
    NAME2CODE.setdefault(_name, []).append((_code, _kind))

# opcode byte that must be used when *emitting* an instruction by name
NAME2OPBYTE = {}
for _name, _lst in NAME2CODE.items():
    _cands = [(c, k) for (c, k) in _lst if c < 0x100]
    if not _cands:
        continue  # two-byte (0xFE..) opcodes only; never emitted by name
    assert len(_cands) == 1, f"name {_name} ambiguous: {_lst}"
    NAME2OPBYTE[_name] = _cands[0]

SHORT2LONGCODE = {
    0x2B: 0x38, 0x2C: 0x39, 0x2D: 0x3A, 0x2E: 0x3B, 0x2F: 0x3C, 0x30: 0x3D,
    0x31: 0x3E, 0x32: 0x3F, 0x33: 0x40, 0x34: 0x41, 0x35: 0x42, 0x36: 0x43,
    0x37: 0x44, 0xDE: 0xDD,
}


def parse_instructions(code):
    """Parse an IL code stream into instruction dicts."""
    instrs = []
    i = 0
    n = len(code)
    while i < n:
        off = i
        op = code[i]
        i += 1
        if op == 0xFE:
            op2 = code[i]
            i += 1
            name, kind = OPS.get(0xFE00 + op2, (f"fe.{op2:02x}", "none"))
            codekey = 0xFE00 + op2
        else:
            name, kind = OPS.get(op, (f"op.{op:02x}", "none"))
            codekey = op
        ins = {"off": off, "name": name, "kind": kind, "code": codekey,
               "target": None, "targets": None, "upgraded": False}
        if kind == "none":
            pass
        elif kind in ("u1", "i1"):
            i += 1
        elif kind == "br1":
            d = struct.unpack_from("<b", code, i)[0]
            i += 1
            ins["target"] = i + d
        elif kind == "u2":
            i += 2
        elif kind == "i4":
            i += 4
        elif kind == "br4":
            d = struct.unpack_from("<i", code, i)[0]
            i += 4
            ins["target"] = i + d
        elif kind == "i8":
            i += 8
        elif kind == "r4":
            i += 4
        elif kind == "r8":
            i += 8
        elif kind == "token":
            ins["tok"] = struct.unpack_from("<I", code, i)[0]
            i += 4
        elif kind == "switch":
            cnt = struct.unpack_from("<I", code, i)[0]
            i += 4
            base = i + 4 * cnt
            ins["targets"] = [base + struct.unpack_from("<i", code, i + 4 * k)[0]
                              for k in range(cnt)]
            i += 4 * cnt
        else:
            raise ValueError(f"unknown operand kind {kind!r} at {off}")
        ins["size"] = i - off
        ins["raw"] = code[off:i]
        instrs.append(ins)
    if i != n:
        raise ValueError("instruction parse did not consume the whole code stream")
    return instrs


def _align4(x):
    return (x + 3) & ~3


def parse_eh(region, eh_start):
    """Parse an EH section. Layout (verified against this assembly):

    header (4 bytes): [kind, DataSize u16 LE, reserved]
      kind 0x01 = small clauses (12 bytes each), 0x41 = fat (24 bytes each)
    small clause: flags@0, pad@1, offset u16@2, length u8@4, handler u16@5,
      pad@7, token u32@8
    fat clause: flags u32@0, offset u32@4, length u32@8, handler u32@12,
      token u32@16, reserved u32@20
    All other clause bytes are preserved verbatim on rebuild.
    """
    kind = region[eh_start]
    size = struct.unpack_from("<H", region, eh_start + 1)[0]
    fat = bool(kind & 0x40)
    csize = 24 if fat else 12
    n = (size - 4) // csize
    assert size == 4 + csize * n, "EH DataSize mismatch"
    clauses = []
    for k in range(n):
        o = eh_start + 4 + csize * k
        raw = bytearray(region[o:o + csize])
        if fat:
            off, ln, hoff = struct.unpack_from("<III", raw, 4)
        else:
            off = struct.unpack_from("<H", raw, 2)[0]
            ln = raw[4]
            hoff = struct.unpack_from("<H", raw, 5)[0]
        clauses.append({"offset": off, "length": ln, "handler": hoff, "raw": raw})
    return ("fat" if fat else "small"), clauses, size, kind


def build_eh(fmt, clauses, kind_byte):
    csize = 24 if fmt == "fat" else 12
    out = bytearray([kind_byte]) + struct.pack("<H", 4 + csize * len(clauses)) + b"\x00"
    for c in clauses:
        raw = bytearray(c["raw"])
        if fmt == "fat":
            struct.pack_into("<III", raw, 4, c["offset"], c["length"], c["handler"])
        else:
            assert c["offset"] <= 0xFFFF and c["length"] <= 0xFF and c["handler"] <= 0xFFFF, \
                "clause does not fit small EH format"
            struct.pack_into("<H", raw, 2, c["offset"])
            raw[4] = c["length"]
            struct.pack_into("<H", raw, 5, c["handler"])
        out += raw
    return bytes(out)


def parse_body(region):
    """Parse a method body region (fat or tiny header, code, EH, tail)."""
    if region[0] & 3 == 2:  # tiny header: 1 byte, no EH, no locals
        codesize = region[0] >> 2
        code = region[1:1 + codesize]
        return {"flags": 0x13, "maxstack": 8, "hdr_mid": b"\x00\x00",
                "codesize": codesize, "localtok": 0, "code": code,
                "instrs": parse_instructions(code), "eh": None,
                "tail": region[1 + codesize:], "tiny": True}
    assert region[0] & 3 == 3, "bad method header"
    flags = region[0]
    maxstack = region[1]
    hdr_mid = region[2:4]
    codesize = struct.unpack_from("<I", region, 4)[0]
    localtok = struct.unpack_from("<I", region, 8)[0]
    code = region[12:12 + codesize]
    instrs = parse_instructions(code)
    eh = None
    consumed_end = 12 + codesize
    if flags & 0x08:
        eh_start = _align4(12 + codesize)
        fmt, clauses, ehlen, ekind = parse_eh(region, eh_start)
        eh = {"fmt": fmt, "clauses": clauses, "start": eh_start, "len": ehlen,
              "kind": ekind}
        consumed_end = eh_start + ehlen
    return {"flags": flags, "maxstack": maxstack, "hdr_mid": hdr_mid,
            "codesize": codesize, "localtok": localtok, "code": code,
            "instrs": instrs, "eh": eh, "tail": region[consumed_end:],
            "tiny": False}


def _new_size(ins):
    if ins["op"] == "__label__":
        return 0
    _, kind = NAME2OPBYTE[ins["op"]]
    if kind == "token":
        return 5
    if kind in ("u1", "i1"):
        return 2
    if kind == "u2":
        return 3
    if kind in ("i4", "r4", "br4"):
        return 5
    if kind == "none":
        return 1
    raise ValueError(f"cannot size new instr {ins['op']} kind {kind}")


def _emit_new(ins, off, label_offsets):
    opbyte, kind = NAME2OPBYTE[ins["op"]]
    out = bytearray([opbyte])
    if kind == "token":
        out += struct.pack("<I", ins["tok"])
    elif kind == "u1":
        out.append(ins["imm"] & 0xFF)
    elif kind == "i1":
        out.append(ins["imm"] & 0xFF)
    elif kind == "u2":
        out += struct.pack("<H", ins["imm"])
    elif kind == "i4":
        out += struct.pack("<i", ins["imm"])
    elif kind == "br4":
        tgt = label_offsets[ins["label"]]
        out += struct.pack("<i", tgt - (off + 5))
    elif kind == "none":
        pass
    else:
        raise ValueError(kind)
    return bytes(out)


def insert_block(parsed, new_instrs, insert_old_off):
    """Insert new_instrs before the old instruction at insert_old_off.

    Returns (new_code_bytes, old_offset -> new_offset map, new_codesize).
    New instrs are dicts: {"op": name, "tok": int, "imm": int,
    "label": str} and {"op": "__label__", "name": str} markers.
    """
    old = parsed["instrs"]
    old_codesize = parsed["codesize"]
    idx = next(i for i, x in enumerate(old) if x["off"] == insert_old_off)
    seq = old[:idx] + new_instrs + old[idx:]

    def is_old_branch1(ins):
        return ins.get("kind") == "br1"

    def cur_size(ins):
        if ins.get("op") in ("__label__", "__try__", "__endtry__", "__handler__"):
            return 0
        if "off" in ins:  # old instr
            if ins["kind"] == "br1":
                return 5 if ins["upgraded"] else 2
            return ins["size"]
        return _new_size(ins)

    for _round in range(64):
        # assign offsets
        pos = 0
        label_offsets = {}
        new_codesize = None
        for ins in seq:
            if ins.get("op") == "__label__":
                label_offsets[ins["name"]] = pos
                continue
            ins["_new_off"] = pos
            pos += cur_size(ins)
        new_codesize = pos
        old_by_off = {x["off"]: x for x in old}

        def resolve_old(t):
            if t == old_codesize:
                return new_codesize
            return old_by_off[t]["_new_off"]

        upgraded_any = False
        for ins in seq:
            if "off" in ins and is_old_branch1(ins) and not ins["upgraded"]:
                d = resolve_old(ins["target"]) - (ins["_new_off"] + 2)
                if d < -128 or d > 127:
                    ins["upgraded"] = True
                    upgraded_any = True
        if not upgraded_any:
            break
    else:
        raise RuntimeError("branch sizing did not converge")

    # final offsets (upgrades applied above changed sizes in last round;
    # recompute once more with final sizes)
    pos = 0
    label_offsets = {}
    markers = {}
    for ins in seq:
        if ins.get("op") == "__label__":
            label_offsets[ins["name"]] = pos
            continue
        if ins.get("op") in ("__try__", "__endtry__", "__handler__"):
            markers[(ins["op"], ins["id"])] = pos
            continue
        ins["_new_off"] = pos
        pos += cur_size(ins)
    new_codesize = pos
    old_by_off = {x["off"]: x for x in old}

    def resolve_old(t):
        if t == old_codesize:
            return new_codesize
        return old_by_off[t]["_new_off"]

    out = bytearray()
    for ins in seq:
        if ins.get("op") in ("__label__", "__try__", "__endtry__", "__handler__"):
            continue
        noff = ins["_new_off"]
        assert len(out) == noff
        if "off" not in ins:  # new instr
            out += _emit_new(ins, noff, label_offsets)
        elif ins["kind"] == "br1" and not ins["upgraded"]:
            d = resolve_old(ins["target"]) - (noff + 2)
            assert -128 <= d <= 127
            out += bytes([ins["code"], d & 0xFF])
        elif ins["kind"] in ("br1", "br4"):
            longcode = SHORT2LONGCODE[ins["code"]] if ins["kind"] == "br1" else ins["code"]
            d = resolve_old(ins["target"]) - (noff + 5)
            out += bytes([longcode]) + struct.pack("<i", d)
        elif ins["kind"] == "switch":
            base = noff + ins["size"]
            out += bytes([0x45]) + struct.pack("<I", len(ins["targets"]))
            for t in ins["targets"]:
                out += struct.pack("<i", resolve_old(t) - base)
        else:
            out += ins["raw"]
    assert len(out) == new_codesize
    old2new = {x["off"]: x["_new_off"] for x in old}
    old2new[old_codesize] = new_codesize
    return bytes(out), old2new, new_codesize, markers


def _fat_clause_bytes(flags, off, ln, handler, tok):
    return struct.pack("<IIIIII", flags, off, ln, handler, tok, 0)


def rebuild_region(region, new_instrs, insert_old_off, new_localtok=None,
                   catches=None):
    """Return (new_region_bytes, delta) with new_instrs inserted.

    new_localtok: optionally replace the LocalVarSigTok (only safe when the
    original body declares no locals).
    catches: list of {"try": id, "end": id, "handler": id, "tok": token}
    referring to __try__/__endtry__/__handler__ markers in new_instrs.
    Output EH section is always rebuilt in fat format.
    """
    parsed = parse_body(region)
    new_code, old2new, new_codesize, markers = insert_block(
        parsed, new_instrs, insert_old_off)

    clauses = []
    if parsed["eh"] is not None:
        for c in parsed["eh"]["clauses"]:
            off = old2new[c["offset"]]
            ln = old2new[c["offset"] + c["length"]] - off
            hoff = old2new[c["handler"]]
            raw = c["raw"]
            if parsed["eh"]["fmt"] == "fat":
                cflags = struct.unpack_from("<I", raw, 0)[0]
                ctok = struct.unpack_from("<I", raw, 16)[0]
            else:
                cflags = raw[0]
                ctok = struct.unpack_from("<I", raw, 8)[0]
            clauses.append((cflags, off, ln, hoff, ctok))
    for ct in (catches or []):
        s_off = markers[("__try__", ct["try"])]
        e_off = markers[("__endtry__", ct["end"])]
        h_off = markers[("__handler__", ct["handler"])]
        clauses.append((0, s_off, e_off - s_off, h_off, ct["tok"]))

    eh_bytes = b""
    if clauses:
        eh_bytes = bytearray(b"\x41") + struct.pack("<H", 4 + 24 * len(clauses)) + b"\x00"
        for (cflags, off, ln, hoff, ctok) in clauses:
            eh_bytes += _fat_clause_bytes(cflags, off, ln, hoff, ctok)
        eh_bytes = bytes(eh_bytes)

    flags_out = parsed["flags"]
    if clauses:
        flags_out |= 0x08
    elif parsed["eh"] is not None:
        flags_out &= ~0x08

    hdr = bytearray(12)
    hdr[0] = flags_out
    hdr[1] = parsed["maxstack"]
    hdr[2:4] = parsed["hdr_mid"]
    struct.pack_into("<I", hdr, 4, new_codesize)
    struct.pack_into("<I", hdr, 8,
                     parsed["localtok"] if new_localtok is None else new_localtok)

    new_region = bytes(hdr) + new_code
    new_region += b"\x00" * ((-len(new_region)) % 4)
    new_region += eh_bytes
    new_region += parsed["tail"]
    return new_region, len(new_region) - len(region)
