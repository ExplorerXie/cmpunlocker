#!/usr/bin/env python3
"""Build a NVLink-enabled VBIOS shadow image for CMP 170HX from a full VBIOS dump.

Why this exists
---------------
The CMP 170HX VBIOS (bank1, the first 0x60000 bytes) carries a table of 12
NVLink link descriptors at file offset 0xBDBE, one every 7 bytes:

    0x79 00 00 00 10 81 45      <- CMP: link disabled
    0x78 00 00 00 10 81 45      <- A100: link enabled

The region is part of the legacy PCI expansion ROM image that starts at 0x5E00
('55 AA'), spans 0x31 (49) x 512 = 0x6200 bytes and ends exactly at 0xC000. Its
last byte (0xBFFF) is a byte checksum: the whole 0x6200-byte block must sum to
0 mod 256.

Flipping twelve 0x79 bytes to 0x78 lowers the byte sum by 12 (0x0C), so the
checksum byte moves from 0x70 to 0x7C. That is the only arithmetic involved.

The result is handed to GSP at module load through the driver's
RegistryBinaryFilePerDevice / RmLinuxVbiosOverrideImage path. Nothing is
written to the SPI flash and the device ID is left alone, so this is fully
reversible: drop the two registry keys and reload.

Acceptance
----------
The driver's kgspVbiosOverrideFindLegacy() is strict. It walks the image at
0x200-byte steps looking for '55 AA', requires a sane PCIR header whose
indicator byte is 0, requires the id at PCIR+4 to equal (device << 16 | vendor)
for this GPU, requires the declared length to checksum to zero, and requires
EXACTLY ONE such image in the buffer. --verify replicates that logic in Python
so a bad payload is caught before it costs you a reboot.

Usage
-----
    # 1. dump the VBIOS (see README; BAR0 mmap at offset 0x300000, 0xFF000 bytes)
    ./make_payload.py dump.rom payload.bin
    ./make_payload.py dump.rom payload.bin --verify --device-id 0x20c2

    # 10 GB variant uses device id 0x2082
    ./make_payload.py dump.rom payload.bin --verify --device-id 0x2082

Exit codes: 0 success, 1 usage/input error, 2 verification failed.
"""

from __future__ import annotations

import argparse
import hashlib
import sys

# --- Fixed offsets for the CMP 170HX / A100 PCIe PG100-PG101 VBIOS ----------
BANK1_SIZE = 0x60000          # payload is bank1 only; bank2 + JFFS are not used
LINK_TABLE_OFF = 0xBDBE       # first of 12 link descriptors
LINK_STRIDE = 7               # bytes per descriptor
LINK_COUNT_OFF = 0xBDBA       # holds 0x0C
LINK_COUNT = 12
LINK_DISABLED = 0x79
LINK_ENABLED = 0x78
# Bytes 1..6 of every descriptor; they never change between CMP and A100.
LINK_TAIL = bytes([0x00, 0x00, 0x00, 0x10, 0x81, 0x45])

ROM_HDR = 0x5E00              # legacy image start ('55 AA')
ROM_END = 0xC000              # one past the image
CHECKSUM_OFF = ROM_END - 1    # 0xBFFF


def die(msg: str, code: int = 1) -> None:
    print(f"error: {msg}", file=sys.stderr)
    raise SystemExit(code)


def find_legacy_image(image: bytes, pci_id: int) -> int:
    """Replicate kgspVbiosOverrideFindLegacy(); return the accepted offset.

    Raises ValueError with a human-readable reason on any mismatch.
    """
    size = len(image)
    if size < 0x200:
        raise ValueError(f"image too small ({size} bytes, need >= 0x200)")
    found = []
    for off in range(0, size - 0x200 + 1, 0x200):
        if image[off] != 0x55 or image[off + 1] != 0xAA:
            continue
        rel = image[off + 0x18] | (image[off + 0x19] << 8)
        pcir = off + rel
        if pcir + 0x18 > size:
            continue
        if image[pcir:pcir + 4] != b"PCIR":
            continue
        if image[pcir + 0x14] != 0:          # indicator byte must be 0
            continue
        ident = (image[pcir + 4] | (image[pcir + 5] << 8)
                 | (image[pcir + 6] << 16) | (image[pcir + 7] << 24))
        if ident != pci_id:
            continue
        length = (image[pcir + 0x10] | (image[pcir + 0x11] << 8)) * 512
        if length == 0 or off + length > size:
            continue
        if sum(image[off:off + length]) & 0xFF:
            continue
        found.append((off, length))
    if not found:
        raise ValueError("no legacy image matched (magic/PCIR/id/checksum)")
    if len(found) > 1:
        raise ValueError(
            f"found {len(found)} legacy images at {[hex(o) for o, _ in found]}; "
            "driver requires exactly one")
    return found[0][0]


def build(dump: bytes, device_id: int) -> bytes:
    if len(dump) < BANK1_SIZE:
        die(f"dump is {len(dump)} bytes but bank1 alone needs {BANK1_SIZE}; "
            "did you pass the full VBIOS dump (0xFF000 bytes)?")
    img = bytearray(dump[:BANK1_SIZE])

    if img[LINK_COUNT_OFF] != LINK_COUNT:
        die(f"link count byte at {LINK_COUNT_OFF:#x} is "
            f"{img[LINK_COUNT_OFF]:#04x}, expected {LINK_COUNT:#04x}; "
            "this dump does not look like a CMP 170HX / A100 PCIe VBIOS")

    patched = 0
    for i in range(LINK_COUNT):
        off = LINK_TABLE_OFF + LINK_STRIDE * i
        if bytes(img[off + 1:off + LINK_STRIDE]) != LINK_TAIL:
            die(f"link {i} at {off:#x} has unexpected tail "
                f"{bytes(img[off + 1:off + LINK_STRIDE]).hex()}; refusing to patch")
        if img[off] == LINK_ENABLED:
            continue                      # already enabled (A100-sourced dump)
        if img[off] != LINK_DISABLED:
            die(f"link {i} at {off:#x} has unexpected prefix "
                f"{img[off]:#04x}; expected {LINK_DISABLED:#04x}")
        img[off] = LINK_ENABLED
        patched += 1

    if bytes(img[ROM_HDR:ROM_HDR + 2]) != b"\x55\xaa":
        die(f"no '55 AA' at {ROM_HDR:#x}; VBIOS layout unexpected")

    length = img[ROM_HDR + 2] * 512
    if ROM_HDR + length != ROM_END:
        die(f"legacy image length {length:#x} does not end at {ROM_END:#x}; "
            f"ends at {ROM_HDR + length:#x}")

    img[CHECKSUM_OFF] = 0
    img[CHECKSUM_OFF] = (-sum(img[ROM_HDR:ROM_END])) & 0xFF
    if sum(img[ROM_HDR:ROM_END]) & 0xFF:
        die("checksum did not converge; dump may be truncated or corrupt")

    print(f"patched {patched}/{LINK_COUNT} link descriptors "
          f"({LINK_DISABLED:#04x} -> {LINK_ENABLED:#04x}); "
          f"checksum byte at {CHECKSUM_OFF:#x} = {img[CHECKSUM_OFF]:#04x}")
    return bytes(img)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Build a NVLink-enabled VBIOS shadow image for CMP 170HX.")
    ap.add_argument("dump", help="full VBIOS dump (expects 0xFF000 bytes)")
    ap.add_argument("out", help="output payload path (write to "
                                "/lib/firmware/nvidia/vbios/<name>.bin)")
    ap.add_argument("--verify", action="store_true",
                    help="re-check the payload with the driver's acceptance rules")
    ap.add_argument("--device-id", default="0x20c2",
                    help="PCI device id: 0x20c2 = 8 GB variant (default), "
                         "0x2082 = 10 GB variant")
    ap.add_argument("--vendor-id", default="0x10de", help="PCI vendor id")
    args = ap.parse_args()

    try:
        addr = int(args.device_id, 0)
        vid = int(args.vendor_id, 0)
    except ValueError as exc:
        die(f"bad --device-id/--vendor-id: {exc}")

    try:
        with open(args.dump, "rb") as fh:
            dump = fh.read()
    except OSError as exc:
        die(f"cannot read {args.dump}: {exc}")

    payload = build(dump, addr)

    with open(args.out, "wb") as fh:
        fh.write(payload)

    sha = hashlib.sha256(payload).hexdigest()
    print(f"wrote {args.out}: {len(payload)} bytes  sha256={sha}")

    if args.verify:
        pci_id = (addr << 16) | vid
        try:
            skip = find_legacy_image(payload, pci_id)
        except ValueError as exc:
            print(f"VERIFY FAILED: {exc}", file=sys.stderr)
            print("The driver will silently skip this payload. Do not reboot "
                  "expecting NVLink.", file=sys.stderr)
            return 2
        print(f"VERIFY OK: exactly one legacy image, id {pci_id:#010x}, "
              f"accepted at offset {skip:#x} "
              f"(driver passes image[{skip:#x}:])")

    print()
    print("Next steps:")
    print(f"  install  sudo install -D -m644 {args.out} "
          "/lib/firmware/nvidia/vbios/p1a-78.bin")
    print("  modprobe see docs/NVLINK.md for the per-device registry keys")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
