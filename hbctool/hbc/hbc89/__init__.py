from struct import unpack

from hbctool.util import *  # noqa: F403

from .parser import INVALID_LENGTH, export, functionHeaderS, parse
from .translator import assemble, disassemble

NullTag = 0
TrueTag = 1 << 4
FalseTag = 2 << 4
NumberTag = 3 << 4
LongStringTag = 4 << 4
ShortStringTag = 5 << 4
ByteStringTag = 6 << 4
IntegerTag = 7 << 4
TagMask = 0x70


class HBC89:
    def __init__(self, f=None):
        self._string_id_cache = {}
        self._last_string_id_searched = -1
        if f:
            self.obj = parse(f)
        else:
            self.obj = None

    def export(self, f):
        if getattr(self, "_large_headers_dirty", False):
            self._write_large_headers()
        export(self.getObj(), f)

    def getObj(self):
        assert self.obj, "Obj is not set."
        return self.obj

    def setObj(self, obj):
        self.obj = obj
        self._string_id_cache = {}
        self._last_string_id_searched = -1

    def getVersion(self):
        return 89

    def getHeader(self):
        return self.getObj()["header"]

    def getFunctionCount(self):
        return self.getObj()["header"]["functionCount"]

    def getFunction(self, fid, disasm=True):
        assert fid >= 0 and fid < self.getFunctionCount(), "Invalid function ID"

        functionHeader = self.getObj()["functionHeaders"][fid]
        offset = functionHeader["offset"]
        paramCount = functionHeader["paramCount"]
        registerCount = functionHeader["frameSize"]
        symbolCount = functionHeader["environmentSize"]
        bytecodeSizeInBytes = functionHeader["bytecodeSizeInBytes"]
        functionName = functionHeader["functionName"]

        instOffset = self.getObj()["instOffset"]
        start = offset - instOffset
        end = start + bytecodeSizeInBytes
        bc = self.getObj()["inst"][start:end]
        insts = bc
        if disasm:
            insts = disassemble(bc)

        functionNameStr, _ = self.getString(functionName)

        return (
            functionNameStr,
            paramCount,
            registerCount,
            symbolCount,
            insts,
            functionHeader,
        )

    def setFunction(self, fid, func, disasm=True, offset_shift=0, string_id_cache=None):
        assert fid >= 0 and fid < self.getFunctionCount(), "Invalid function ID"

        functionName, paramCount, registerCount, symbolCount, insts, _ = func

        functionHeader = self.getObj()["functionHeaders"][fid]

        functionHeader["paramCount"] = paramCount
        functionHeader["frameSize"] = registerCount
        if "environmentSize" in functionHeader:
            functionHeader["environmentSize"] = symbolCount

        functionHeader["functionName"] = self.getStringId(
            functionName, string_id_cache=string_id_cache
        )

        offset = functionHeader["offset"]
        bytecodeSizeInBytes = functionHeader["bytecodeSizeInBytes"]

        instOffset = self.getObj()["instOffset"]
        start = offset - instOffset + offset_shift

        bc = insts

        if disasm:
            bc = assemble(insts)

        if len(bc) > bytecodeSizeInBytes:
            self.getObj()["inst"][start : start + bytecodeSizeInBytes] = bc
        else:
            memcpy(self.getObj()["inst"], bc, start, len(bc))
            if len(bc) < bytecodeSizeInBytes:
                del self.getObj()["inst"][start + len(bc) : start + bytecodeSizeInBytes]

        new_size = len(bc)
        delta = new_size - bytecodeSizeInBytes
        functionHeader["bytecodeSizeInBytes"] = new_size

        if delta != 0:
            old_end = offset + bytecodeSizeInBytes
            for other in self.getObj()["functionHeaders"]:
                if other is functionHeader:
                    continue
                if other["offset"] >= old_end:
                    other["offset"] += delta
                if "small" in other:
                    location = self._large_header_location(other)
                    if location >= old_end:
                        self._set_large_header_location(other, location + delta)
                        if "infoOffset" in other:
                            other["infoOffset"] = location + delta
            if "small" in functionHeader:
                location = self._large_header_location(functionHeader)
                if location >= old_end:
                    self._set_large_header_location(functionHeader, location + delta)
                    if "infoOffset" in functionHeader:
                        functionHeader["infoOffset"] = location + delta
            debug_offset = self.getObj()["header"].get("debugInfoOffset")
            if debug_offset is not None and debug_offset >= old_end:
                self.getObj()["header"]["debugInfoOffset"] = debug_offset + delta

        self._large_headers_dirty = True
        return delta

    def _large_header_location(self, functionHeader):
        small = functionHeader.get("small")
        if small is None:
            return None
        if "infoOffset" in small:
            return (small["infoOffset"] << 16) | small["offset"]
        return (small["functionName"] << 24) | small["offset"]

    def _set_large_header_location(self, functionHeader, location):
        small = functionHeader["small"]
        if "infoOffset" in small:
            small["offset"] = location & 0xFFFF
            small["infoOffset"] = location >> 16
        else:
            small["offset"] = location & 0xFFFFFF
            small["functionName"] = location >> 24

    def _write_large_headers(self):
        obj = self.getObj()
        if "inst" not in obj or "functionHeaders" not in obj:
            return
        inst = obj["inst"]
        inst_offset = obj["instOffset"]
        from io import BytesIO

        for function_header in obj["functionHeaders"]:
            location = self._large_header_location(function_header)
            if location is None:
                continue
            if "infoOffset" in function_header and "infoOffset" in functionHeaderS:
                function_header["infoOffset"] = location
            buffer = BytesIO()
            writer = BitWriter(buffer)
            for key, spec in functionHeaderS.items():
                write(writer, function_header[key], spec)
            writer.flush()
            data = list(buffer.getvalue())
            start = location - inst_offset
            if start < 0 or start + len(data) > len(inst):
                raise ValueError("Large function header is out of range.")
            inst[start : start + len(data)] = data
        self._large_headers_dirty = False

    def _rebuild_function_offsets(self):
        self._write_large_headers()

    def _shift_function_offsets(self, delta):
        if delta == 0:
            return

        for function_header in self.getObj()["functionHeaders"]:
            function_header["offset"] += delta
            if "small" in function_header:
                location = self._large_header_location(function_header)
                self._set_large_header_location(function_header, location + delta)
                if "infoOffset" in function_header:
                    function_header["infoOffset"] = location + delta

        self._large_headers_dirty = True

    def _allocate_string_slot(self, byte_length):
        header = self.getObj()["header"]
        old_size = header["stringStorageSize"]
        new_size = old_size + byte_length
        old_aligned_size = (old_size + 3) & ~0x03
        new_aligned_size = (new_size + 3) & ~0x03
        delta = new_aligned_size - old_aligned_size

        string_storage = self.getObj()["stringStorage"]
        offset = len(string_storage)
        string_storage.extend([0] * byte_length)

        header["stringStorageSize"] = len(string_storage)
        if delta:
            old_inst_offset = self.getObj()["instOffset"]
            self.getObj()["instOffset"] += delta
            self._shift_function_offsets(delta)
            debug_offset = header.get("debugInfoOffset")
            if debug_offset is not None and debug_offset >= old_inst_offset:
                header["debugInfoOffset"] = debug_offset + delta

        return offset

    def getStringId(self, string_value, string_id_cache=None):
        from .parser import INVALID_LENGTH

        count = self.getStringCount()

        sid = self._string_id_cache.get(string_value)
        if sid is not None:
            if string_id_cache is not None:
                string_id_cache[string_value] = sid
            return sid

        if string_id_cache is not None:
            sid = string_id_cache.get(string_value)
            if sid is not None:
                return sid

        for i in range(self._last_string_id_searched + 1, count):
            try:
                s, _ = self.getString(i)
                self._string_id_cache.setdefault(s, i)
                self._last_string_id_searched = i
                if s == string_value:
                    if string_id_cache is not None:
                        string_id_cache[string_value] = i
                    return i
            except UnicodeDecodeError:
                self._last_string_id_searched = i
                continue

        is_utf16 = not string_value.isascii()
        if is_utf16:
            s = string_value.encode("utf-16-le", errors="surrogatepass")
            str_length = len(s) // 2
        else:
            s = string_value.encode("utf-8", errors="surrogateescape")
            str_length = len(s)

        offset = self._allocate_string_slot(len(s))

        stringTableEntry = {
            "isUTF16": 1 if is_utf16 else 0,
        }

        stringTableOverflowEntries = self.getObj()["stringTableOverflowEntries"]
        if str_length >= INVALID_LENGTH:
            stringTableEntry["length"] = INVALID_LENGTH
            stringTableEntry["offset"] = len(stringTableOverflowEntries)
            stringTableOverflowEntries.append({"offset": offset, "length": str_length})
            self.getObj()["header"]["overflowStringCount"] = len(
                stringTableOverflowEntries
            )
        else:
            stringTableEntry["length"] = str_length
            stringTableEntry["offset"] = offset

        self.getObj()["stringTableEntries"].append(stringTableEntry)
        self.getObj()["header"]["stringCount"] += 1

        if "stringKinds" in self.getObj():
            stringKinds = self.getObj()["stringKinds"]
            count_bits = 30 if self.getVersion() < 71 else 31
            max_count = (1 << count_bits) - 1
            if (
                stringKinds
                and (stringKinds[-1] >> count_bits) == 0
                and (stringKinds[-1] & max_count) < max_count
            ):
                stringKinds[-1] += 1
            else:
                stringKinds.append(1)
            if "stringKindCount" in self.getObj().get("header", {}):
                self.getObj()["header"]["stringKindCount"] = len(stringKinds)

        stringStorage = self.getObj()["stringStorage"]
        from hbctool.util import memcpy

        memcpy(stringStorage, s, offset, len(s))

        if string_id_cache is not None:
            string_id_cache[string_value] = count
        self._string_id_cache[string_value] = count

        return count

    def getStringCount(self):
        return self.getObj()["header"]["stringCount"]

    def getString(self, sid):
        assert sid >= 0 and sid < self.getStringCount(), "Invalid string ID"

        stringTableEntry = self.getObj()["stringTableEntries"][sid]
        stringStorage = self.getObj()["stringStorage"]
        stringTableOverflowEntries = self.getObj()["stringTableOverflowEntries"]

        isUTF16 = stringTableEntry["isUTF16"]
        offset = stringTableEntry["offset"]
        length = stringTableEntry["length"]

        if length >= INVALID_LENGTH:
            stringTableOverflowEntry = stringTableOverflowEntries[offset]
            offset = stringTableOverflowEntry["offset"]
            length = stringTableOverflowEntry["length"]

        if isUTF16:
            length *= 2

        s = bytes(stringStorage[offset : offset + length])
        return s.decode("utf-16-le", errors="surrogatepass") if isUTF16 else s.decode("utf-8", errors="surrogateescape"), (isUTF16, offset, length)

    def setString(self, sid, val):
        assert sid >= 0 and sid < self.getStringCount(), "Invalid string ID"

        self._string_id_cache = {}
        self._last_string_id_searched = -1

        stringTableEntry = self.getObj()["stringTableEntries"][sid]
        stringStorage = self.getObj()["stringStorage"]
        stringTableOverflowEntries = self.getObj()["stringTableOverflowEntries"]

        isUTF16 = stringTableEntry["isUTF16"]
        offset = stringTableEntry["offset"]
        length = stringTableEntry["length"]

        if length >= INVALID_LENGTH:
            stringTableOverflowEntry = stringTableOverflowEntries[offset]
            offset = stringTableOverflowEntry["offset"]
            length = stringTableOverflowEntry["length"]

        is_utf16 = isUTF16 or (not val.isascii() if isinstance(val, str) else False)
        if is_utf16:
            s = (
                val.encode("utf-16-le", errors="surrogatepass")
                if isinstance(val, str)
                else val
            )
            l = len(s) // 2
        else:
            s = (
                val.encode("utf-8", errors="surrogateescape")
                if isinstance(val, str)
                else val
            )
            l = len(s)

        if is_utf16 == isUTF16 and l == length:
            current_length = length * 2 if isUTF16 else length
            if bytes(stringStorage[offset : offset + current_length]) == s:
                return

        old_byte_len = length * 2 if isUTF16 else length
        new_byte_len = len(s)

        stringTableEntry["isUTF16"] = 1 if is_utf16 else 0

        if new_byte_len > old_byte_len:
            offset = self._allocate_string_slot(new_byte_len)
            if stringTableEntry["length"] >= INVALID_LENGTH:
                stringTableOverflowEntries[stringTableEntry["offset"]]["offset"] = (
                    offset
                )
                stringTableOverflowEntries[stringTableEntry["offset"]]["length"] = l
            elif l >= INVALID_LENGTH:
                stringTableEntry["length"] = INVALID_LENGTH
                stringTableEntry["offset"] = len(stringTableOverflowEntries)
                stringTableOverflowEntries.append({"offset": offset, "length": l})
                if "overflowStringCount" in self.getObj().get("header", {}):
                    self.getObj()["header"]["overflowStringCount"] = len(
                        stringTableOverflowEntries
                    )
            else:
                stringTableEntry["length"] = l
                stringTableEntry["offset"] = offset
        else:
            if stringTableEntry["length"] >= INVALID_LENGTH:
                stringTableOverflowEntries[stringTableEntry["offset"]]["length"] = l
            elif l >= INVALID_LENGTH:
                stringTableEntry["length"] = INVALID_LENGTH
                stringTableEntry["offset"] = len(stringTableOverflowEntries)
                stringTableOverflowEntries.append({"offset": offset, "length": l})
                if "overflowStringCount" in self.getObj().get("header", {}):
                    self.getObj()["header"]["overflowStringCount"] = len(
                        stringTableOverflowEntries
                    )
            else:
                stringTableEntry["length"] = l

        memcpy(stringStorage, s, offset, len(s))

        if sid < self.getObj()["header"]["identifierCount"]:
            self.getObj()["identifierHashes"][sid] = hash_string(val)

    def _checkBufferTag(self, buf, iid):
        keyTag = buf[iid]
        if keyTag & 0x80:
            return (((keyTag & 0x0F) << 8) | (buf[iid + 1]), keyTag & TagMask)
        else:
            return (keyTag & 0x0F, keyTag & TagMask)

    def _SLPToString(self, tag, buf, iid, ind):
        start = iid + ind
        if tag == ByteStringTag:
            type = "String"
            val = buf[start]
            ind += 1
        elif tag == ShortStringTag:
            type = "String"
            val = unpack("<H", bytes(buf[start : start + 2]))[0]
            ind += 2
        elif tag == LongStringTag:
            type = "String"
            val = unpack("<L", bytes(buf[start : start + 4]))[0]
            ind += 4
        elif tag == NumberTag:
            type = "Number"
            val = unpack("<d", bytes(buf[start : start + 8]))[0]
            ind += 8
        elif tag == IntegerTag:
            type = "Integer"
            val = unpack("<L", bytes(buf[start : start + 4]))[0]
            ind += 4
        elif tag == NullTag:
            type = "Null"
            val = None
        elif tag == TrueTag:
            type = "Boolean"
            val = True
        elif tag == FalseTag:
            type = "Boolean"
            val = False
        else:
            type = "Empty"
            val = None

        return type, val, ind

    def getArrayBufferSize(self):
        return self.getObj()["header"]["arrayBufferSize"]

    def getArray(self, aid):
        assert aid >= 0 and aid < self.getArrayBufferSize(), "Invalid Array ID"
        tag = self._checkBufferTag(self.getObj()["arrayBuffer"], aid)
        ind = 2 if tag[0] > 0x0F else 1
        arr = []
        t = None
        for _ in range(tag[0]):
            t, val, ind = self._SLPToString(
                tag[1], self.getObj()["arrayBuffer"], aid, ind
            )
            arr.append(val)

        return t, arr

    def getObjKeyBufferSize(self):
        return self.getObj()["header"]["objKeyBufferSize"]

    def getObjKey(self, kid):
        assert kid >= 0 and kid < self.getObjKeyBufferSize(), "Invalid ObjKey ID"
        tag = self._checkBufferTag(self.getObj()["objKeyBuffer"], kid)
        ind = 2 if tag[0] > 0x0F else 1
        keys = []
        t = None
        for _ in range(tag[0]):
            t, val, ind = self._SLPToString(
                tag[1], self.getObj()["objKeyBuffer"], kid, ind
            )
            keys.append(val)

        return t, keys

    def getObjValueBufferSize(self):
        return self.getObj()["header"]["objValueBufferSize"]

    def getObjValue(self, vid):
        assert vid >= 0 and vid < self.getObjValueBufferSize(), "Invalid ObjValue ID"
        tag = self._checkBufferTag(self.getObj()["objValueBuffer"], vid)
        ind = 2 if tag[0] > 0x0F else 1
        keys = []
        t = None
        for _ in range(tag[0]):
            t, val, ind = self._SLPToString(
                tag[1], self.getObj()["objValueBuffer"], vid, ind
            )
            keys.append(val)

        return t, keys
