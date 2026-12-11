#!/usr/bin/env python3
"""Static panel safety audit for FreeInkDisplay drivers.

Inspired by kuslota/InkBoy & kuslota/esp32-ws154's tools/check_safety.py.
Guards against accidentally shipping one-time-programmable (OTP) waveform-burn
commands or raw ESP32 eFuse write calls in display drivers, which can
permanently damage an e-paper controller or lock a development board.

Controller-specific forbidden command opcodes:
  - SSD16xx / SSD26xx drivers:
      0x30 (Program WS OTP)
      0x36 (Program OTP selection)
      0x38 (Write Register for User ID -> OTP burn sequence)
      0x39 (OTP program mode)
  - UC81xx / UC82xx drivers:
      0xA0 (Program OTP)
      0xA1 (Active Programming / OTP burn)
  - All FreeInkDisplay sources:
      esp_efuse_write_* / esp_efuse_batch_write_* / esp_efuse_set_key*
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DRIVER_DIR = ROOT / "libs" / "display" / "FreeInkDisplay" / "src"

SSD_FORBIDDEN_OPCODES = {0x30, 0x36, 0x38, 0x39}
UC_FORBIDDEN_OPCODES = {0xA0, 0xA1}

# Match bus.cmd(0x..), bus.cmdData(0x.., ...), bus.cmdData2(0x.., ...), txn.cmd(0x..),
# and constexpr uint8_t CMD_* = 0x.. definitions.
CMD_CALL_RE = re.compile(r"\b(?:cmd|cmdData|cmdData2)\s*\(\s*(0[xX][0-9a-fA-F]+)\b")
CMD_CONST_RE = re.compile(
    r"\b(?:constexpr|static\s+const|const)\s+uint8_t\s+(CMD_[A-Z0-9_]+)\s*=\s*(0[xX][0-9a-fA-F]+)\b"
)
EFUSE_WRITE_RE = re.compile(
    r"\b(?:esp_efuse_write_[a-zA-Z0-9_]+|esp_efuse_batch_write_[a-zA-Z0-9_]+|esp_efuse_set_key[a-zA-Z0-9_]*)\s*\("
)


def strip_comments(src: str) -> str:
    """Remove C/C++ // and /* */ comments while preserving line count."""
    out: list[str] = []
    i = 0
    n = len(src)
    in_str = False
    quote = ""
    while i < n:
        ch = src[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if ch == quote:
                in_str = False
            i += 1
            continue
        if ch in ('"', "'"):
            in_str = True
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                if src[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def controller_family(path: Path) -> str | None:
    name = path.name.lower()
    if name.startswith("ssd"):
        return "ssd"
    if name.startswith("uc"):
        return "uc"
    return None


def audit_source(path: Path, src: str) -> list[str]:
    violations: list[str] = []
    clean = strip_comments(src)
    family = controller_family(path)
    forbidden = (
        SSD_FORBIDDEN_OPCODES
        if family == "ssd"
        else UC_FORBIDDEN_OPCODES
        if family == "uc"
        else set()
    )

    for line_no, line in enumerate(clean.splitlines(), start=1):
        if EFUSE_WRITE_RE.search(line):
            violations.append(f"{path}:{line_no}: forbidden eFuse write call: {line.strip()}")

        if not forbidden:
            continue

        for match in CMD_CALL_RE.finditer(line):
            opcode = int(match.group(1), 16)
            if opcode in forbidden:
                violations.append(
                    f"{path}:{line_no}: forbidden {family.upper()} OTP opcode 0x{opcode:02X} in command call: {line.strip()}"
                )

        for match in CMD_CONST_RE.finditer(line):
            const_name, raw = match.group(1), match.group(2)
            opcode = int(raw, 16)
            if opcode in forbidden:
                violations.append(
                    f"{path}:{line_no}: forbidden {family.upper()} OTP opcode 0x{opcode:02X} ({const_name}): {line.strip()}"
                )

    return violations


def audit_tree(root_dir: Path) -> list[str]:
    violations: list[str] = []
    for path in sorted(root_dir.rglob("*")):
        if not path.is_file() or path.suffix not in {".h", ".hpp", ".c", ".cpp"}:
            continue
        violations.extend(audit_source(path, path.read_text(encoding="utf-8", errors="replace")))
    return violations


def run_self_test() -> int:
    # 1. SSD OTP burn opcode must be caught.
    v1 = audit_source(Path("Ssd1677Driver.cpp"), "void f() { bus.cmd(0x30); }\n")
    assert len(v1) == 1 and "0x30" in v1[0], f"Expected SSD 0x30 violation, got {v1}"

    # 2. UC8179 PLL command 0x30 must NOT be flagged (valid on UC controllers).
    v2 = audit_source(Path("Uc8179Driver.cpp"), "void f() { bus.cmd(0x30); }\n")
    assert v2 == [], f"Unexpected violation on UC 0x30: {v2}"

    # 3. UC OTP burn opcode 0xA0 / 0xA1 must be caught.
    v3 = audit_source(
        Path("Uc8253X3Driver.cpp"),
        "constexpr uint8_t CMD_OTP_PROGRAM = 0xA0;\nvoid f() { bus.cmd(0xA1); }\n",
    )
    assert len(v3) == 2, f"Expected 2 UC OTP violations, got {v3}"

    # 4. Comment mentioning 0x30 must NOT be flagged.
    v4 = audit_source(Path("Ssd1677Driver.cpp"), "// Never send bus.cmd(0x30) OTP burn\n")
    assert v4 == [], f"Comment should not trigger violation: {v4}"

    # 5. eFuse write anywhere must be caught.
    v5 = audit_source(Path("EpdBus.cpp"), "void f() { esp_efuse_write_field_bit(ESP_EFUSE_FOO); }\n")
    assert len(v5) == 1, f"Expected eFuse violation, got {v5}"

    print("check_epd_otp_safety self-test PASSED")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit FreeInkDisplay sources for OTP-burn / eFuse writes.")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DRIVER_DIR, help="Directory to scan.")
    parser.add_argument("--self-test", action="store_true", help="Run built-in unit self-test and audit repo.")
    args = parser.parse_args()

    if args.self_test:
        run_self_test()

    if not args.dir.exists():
        print(f"ERROR: scan directory does not exist: {args.dir}", file=sys.stderr)
        return 2

    violations = audit_tree(args.dir)
    if violations:
        print("EPD OTP SAFETY AUDIT FAILED:", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        return 1

    print(f"EPD OTP safety audit passed: {args.dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
