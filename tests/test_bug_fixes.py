import io

from hbctool import hasm
from hbctool.hbc import HBC97, HBC98, HBC100
from hbctool.util import BitReader, BitWriter, readint, write


def test_bitcodec_and_readint_64bit_negative():
    raw = b"\x00\x00\x00\x00\x00\x00\x00\x80"
    reader = BitReader(io.BytesIO(raw))
    val = readint(reader, bits=64)
    assert val == -9223372036854775808

    minus_42 = (-42).to_bytes(8, byteorder="little", signed=True)
    reader2 = BitReader(io.BytesIO(minus_42))
    val2 = readint(reader2, bits=64)
    assert val2 == -42


def test_fast_batch_write_buffers():
    buf = io.BytesIO()
    writer = BitWriter(buf)
    data = [1, 2, 3, 4, 255]
    write(writer, data, ["uint", 8, len(data)])
    writer.flush()
    assert buf.getvalue() == bytes([1, 2, 3, 4, 255])


def test_fast_batch_write_exact_count_and_masking():
    # Only serialize n items even if input has more
    buf = io.BytesIO()
    writer = BitWriter(buf)
    write(writer, [1, 2, 3, 4, 5], ["uint", 8, 2])
    writer.flush()
    assert buf.getvalue() == bytes([1, 2])

    # Masking negative / overflowing values
    buf2 = io.BytesIO()
    writer2 = BitWriter(buf2)
    write(writer2, [-1, 256], ["uint", 8, 2])
    writer2.flush()
    assert buf2.getvalue() == bytes([255, 0])


def test_hasm_read_func_preserves_function_name():
    content = """Function<my_custom_function>0(1 params, 2 registers, 0 symbols):
\tRet                  Reg8:0
EndFunction
"""
    func = hasm.read_func([content], 0)
    functionName, paramCount, registerCount, symbolCount, _insts, _ = func
    assert functionName == "my_custom_function"
    assert paramCount == 1
    assert registerCount == 2
    assert symbolCount == 0


def test_hasm_parse_instruction_line_with_tabs_between_operands():
    from hbctool.hasm import _parse_instruction_line

    line = "Mov\tReg8:0,\tReg8:1"
    opcode, operands = _parse_instruction_line(line, 0)
    assert opcode == "Mov"
    assert len(operands) == 2
    assert operands[0] == ("Reg8", False, 0)
    assert operands[1] == ("Reg8", False, 1)


def test_hasm_parse_unnamed_function():
    content = """Function0(0 params, 1 registers, 0 symbols):
\tRet                  Reg8:0
EndFunction
"""
    class _StubHBC:
        def getFunctionCount(self):
            return 1

    parsed = hasm.parse_hasm_functions(content, _StubHBC())
    assert len(parsed) == 1
    assert parsed[0][0] == ""


def test_hbc97_hbc98_hbc100_get_string_id_allocates_new_string():
    for hbc_cls in (HBC97, HBC98, HBC100):
        inst = hbc_cls()
        inst.setObj({
            "header": {
                "functionCount": 0,
                "stringCount": 0,
                "overflowStringCount": 0,
                "stringStorageSize": 0,
                "stringKindCount": 0,
            },
            "stringKinds": [],
            "stringTableEntries": [],
            "stringTableOverflowEntries": [],
            "stringStorage": [],
            "functionHeaders": [],
            "instOffset": 0,
        })
        sid = inst.getStringId("new_dynamic_string")
        assert sid == 0
        val, _ = inst.getString(0)
        assert val == "new_dynamic_string"
        assert inst.getObj()["header"]["stringKindCount"] == 1
        assert len(inst.getObj()["stringKinds"]) == 1

        # Test UTF-16 string allocation
        utf16_str = "🚀 hermes"
        sid_utf16 = inst.getStringId(utf16_str)
        assert sid_utf16 == 1
        entry = inst.getObj()["stringTableEntries"][1]
        assert entry["isUTF16"] == 1
        val_utf16, _ = inst.getString(1)
        assert val_utf16 == utf16_str


def test_setstring_shrink_and_grow_all_versions():
    from hbctool import hbc

    for _version, hbc_cls in hbc.HBC.items():
        inst = hbc_cls()
        inst.setObj({
            "header": {
                "functionCount": 0,
                "stringCount": 0,
                "overflowStringCount": 0,
                "stringStorageSize": 0,
                "stringKindCount": 0,
                "identifierCount": 0,
            },
            "stringKinds": [],
            "stringTableEntries": [],
            "stringTableOverflowEntries": [],
            "identifierHashes": [],
            "stringStorage": [],
            "functionHeaders": [],
            "instOffset": 0,
        })
        sid = inst.getStringId("initial value")
        inst.setString(sid, "short")
        assert inst.getString(sid)[0] == "short"
        inst.setString(sid, "a much longer replacement value")
        assert inst.getString(sid)[0] == "a much longer replacement value"


def test_utf16_lone_surrogate_roundtrip_all_versions():
    from hbctool import hbc

    for _version, hbc_cls in hbc.HBC.items():
        inst = hbc_cls()
        inst.setObj({
            "header": {
                "functionCount": 0,
                "stringCount": 0,
                "overflowStringCount": 0,
                "stringStorageSize": 0,
                "stringKindCount": 0,
                "identifierCount": 0,
            },
            "stringKinds": [],
            "stringTableEntries": [],
            "stringTableOverflowEntries": [],
            "identifierHashes": [],
            "stringStorage": [],
            "functionHeaders": [],
            "instOffset": 0,
        })
        for value in ("\ud800", "\udbff", "🚀"):
            sid = inst.getStringId(value)
            assert inst.getString(sid)[0] == value


def test_hasm_json_write_preserves_lone_surrogates(tmp_path):
    path = tmp_path / "strings.json"
    data = [{"id": 0, "value": "\ud800"}]
    hasm._write_json_file(str(path), data, indent=4)
    raw = path.read_bytes()
    raw.decode("utf-8")
    with open(path, "r", encoding="utf-8") as f:
        import json as std_json
        assert std_json.load(f) == data


# ---------------------------------------------------------------------------
# Additional regression tests for the audit fixes
# ---------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

FIXTURE_BUNDLE = Path("Testfiles/index.android.bundle")


def _minimal_hbc_obj():
    return {
        "header": {
            "functionCount": 0,
            "stringCount": 0,
            "overflowStringCount": 0,
            "stringStorageSize": 0,
            "stringKindCount": 0,
            "identifierCount": 0,
        },
        "stringKinds": [],
        "stringTableEntries": [],
        "stringTableOverflowEntries": [],
        "identifierHashes": [],
        "stringStorage": [],
        "functionHeaders": [],
        "instOffset": 0,
    }


def test_string_kinds_use_hermes_bit_layout():
    from hbctool import hbc

    for version in (59, 96, 100):
        inst = hbc.HBC[version]()
        inst.setObj(_minimal_hbc_obj())
        inst.getStringId("a")
        inst.getStringId("b")
        inst.getStringId("unicodé")
        obj = inst.getObj()
        count_bits = 30 if version < 71 else 31
        low_mask = (1 << count_bits) - 1
        kinds = obj["stringKinds"]
        assert sum(entry & low_mask for entry in kinds) == inst.getStringCount()
        assert all((entry >> count_bits) == 0 for entry in kinds)
        assert obj["header"]["stringKindCount"] == len(kinds)


def test_bigint_segments_roundtrip():
    import io
    from hbctool import hbc

    original = FIXTURE_BUNDLE.read_bytes()
    bundle = hbc.load(io.BytesIO(original))
    obj = bundle.getObj()
    obj["header"]["bigIntCount"] = 2
    obj["header"]["bigIntStorageSize"] = 4
    obj["bigIntTable"] = [
        {"offset": 0, "length": 2},
        {"offset": 2, "length": 2},
    ]
    obj["bigIntStorage"] = [0x12, 0x34, 0x56, 0x78]

    out = io.BytesIO()
    hbc.dump(bundle, out)
    rebuilt = hbc.load(io.BytesIO(out.getvalue()))
    assert rebuilt.getObj()["bigIntTable"] == obj["bigIntTable"]
    assert rebuilt.getObj()["bigIntStorage"] == obj["bigIntStorage"]


def test_large_function_header_edit_roundtrip():
    import io
    from hbctool import hbc

    original = FIXTURE_BUNDLE.read_bytes()
    bundle = hbc.load(io.BytesIO(original))
    f0 = bundle.getFunction(0, disasm=False)
    new_func = (f0[0], 7, f0[2], f0[3], bytes(f0[4]), None)
    bundle.setFunction(0, new_func, disasm=False)

    out = io.BytesIO()
    hbc.dump(bundle, out)
    rebuilt = hbc.load(io.BytesIO(out.getvalue()))
    assert rebuilt.getFunction(0, disasm=False)[1] == 7


def test_string_growth_preserves_large_function_header_and_debug_offset():
    import io
    from hbctool import hbc

    original = FIXTURE_BUNDLE.read_bytes()
    bundle = hbc.load(io.BytesIO(original))
    s0, _ = bundle.getString(0)
    bundle.setString(0, s0 + "X" * 100)

    out = io.BytesIO()
    hbc.dump(bundle, out)
    data = out.getvalue()
    rebuilt = hbc.load(io.BytesIO(data))

    expected_offset = bundle.getObj()["functionHeaders"][0]["offset"]
    rebuilt_header = rebuilt.getObj()["functionHeaders"][0]
    assert rebuilt_header["offset"] == expected_offset
    assert rebuilt_header["bytecodeSizeInBytes"] == 113435
    assert rebuilt.getHeader()["debugInfoOffset"] == bundle.getHeader()["debugInfoOffset"]
    assert rebuilt.getHeader()["fileLength"] == len(data)


def test_function_resize_preserves_other_functions_and_tail():
    import io
    from hbctool import hbc

    original = FIXTURE_BUNDLE.read_bytes()
    bundle = hbc.load(io.BytesIO(original))
    old_debug_offset = bundle.getHeader()["debugInfoOffset"]
    before_f1 = bytes(bundle.getFunction(1, disasm=False)[4])
    f0 = bundle.getFunction(0, disasm=False)
    new_func = (f0[0], f0[1], f0[2], f0[3], bytes(f0[4][:-2]), None)

    delta = bundle.setFunction(0, new_func, disasm=False)
    assert delta == -2
    assert bytes(bundle.getFunction(1, disasm=False)[4]) == before_f1

    out = io.BytesIO()
    hbc.dump(bundle, out)
    data = out.getvalue()
    rebuilt = hbc.load(io.BytesIO(data))

    assert len(data) == len(original) - 2
    assert bytes(rebuilt.getFunction(1, disasm=False)[4]) == before_f1
    assert rebuilt.getHeader()["debugInfoOffset"] == old_debug_offset - 2
    assert rebuilt.getHeader()["fileLength"] == len(data)
    assert rebuilt.getFunction(0, disasm=False)[4] == list(f0[4][:-2])
