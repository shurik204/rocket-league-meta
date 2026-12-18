#!/usr/bin/env python3

"""Rocket League build secret extractor.

Introduced in the PrimeUpdate60 version (Sep 23 2026)
UnrealScript: `native static final function string PsyNet_X.GetBuildSecret()` in ProjectX
Native: XOR-encrypted per-version blob compiled into the executable

Run: python extract_build_secret.py [path_to_RocketLeague.exe]
"""
import struct
import sys

import pefile
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
from capstone.x86 import X86_OP_IMM

executable=sys.argv[1] if len(sys.argv) > 1 else "RocketLeague.exe"
pe = pefile.PE(executable, fast_load=True)
base = pe.OPTIONAL_HEADER.ImageBase
data = open(executable, "rb").read()
sections = [
    (s.Name.decode().rstrip("\x00"), s.VirtualAddress,
        max(s.Misc_VirtualSize, s.SizeOfRawData), s.PointerToRawData)
    for s in pe.sections
]

def va_to_file(va):
    rva = va - base
    for _, sva, size, raw in sections:
        if sva <= rva < sva + size:
            return raw + (rva - sva)
    return None

def file_to_va(off):
    for _, sva, size, raw in sections:
        if raw <= off < raw + size:
            return base + sva + (off - raw)
    return None

def qword(va):
    off = va_to_file(va)
    return struct.unpack_from("<Q", data, off)[0]

# 1. The native registration table stores "UPsyNet_XexecGetBuildSecret"
#    with a pointer to the DECLARE_FUNCTION thunk.
needle = b"UPsyNet_XexecGetBuildSecret\x00"
str_off = data.find(needle)
if str_off < 0:
    raise SystemExit(f"Failed to find {needle[:-1]}.")
name_va = file_to_va(str_off)

entry = None
pat = struct.pack("<Q", name_va)
off = 0
while True:
    off = data.find(pat, off)
    if off < 0:
        break
    candidate = file_to_va(off + 8)
    if candidate is not None:
        target = qword(candidate)
        if va_to_file(target) is not None:
            entry = candidate
            break
    off += 1
if entry is None:
    raise SystemExit("Native registration entry not found")

thunk = qword(entry)

# 2. The thunk calls the real implementation (`call rel32`).
md = Cs(CS_ARCH_X86, CS_MODE_64)
md.detail = True
real = None
thunk_off = va_to_file(thunk)
for ins in md.disasm(data[thunk_off:thunk_off + 256], thunk):
    if ins.mnemonic == "call" and ins.operands and ins.operands[0].type == X86_OP_IMM:
        dest = ins.operands[0].imm
        if va_to_file(dest) is not None and dest != thunk:
            real = dest
            break
    if ins.mnemonic == "ret":
        break
if real is None:
    raise SystemExit("Implementation not found")

# 3. The implementation has `lea r8,[blob]` / `lea r9,[blob_end]`.
real_off = va_to_file(real)
blob = end = None
for ins in md.disasm(data[real_off:real_off + 512], real):
    if ins.mnemonic == "lea" and ins.op_str.startswith("r8, [rip"):
        blob = ins.address + ins.size + ins.operands[1].mem.disp
    if ins.mnemonic == "lea" and ins.op_str.startswith("r9, [rip"):
        end = ins.address + ins.size + ins.operands[1].mem.disp
    if blob is not None and end is not None:
        break

length = end - blob
if length <= 0 or length > 0x400:
    raise SystemExit(f"Unexpected blob size {length}")

# 4. Blob is <length> cipher bytes followed by a 4-byte rolling key.
off = va_to_file(blob)
cipher = data[off:off + length]
key = data[off + length:off + length + 4]
plain = bytes(cipher[i] ^ key[i & 3] for i in range(length))

print(f"Thunk        {thunk:#x}", file=sys.stderr)
print(f"Implementation {real:#x}", file=sys.stderr)
print(f"Blob         {blob:#x} ({length} bytes) + key {key.hex()}", file=sys.stderr)
print(plain.decode('ascii', 'replace'))