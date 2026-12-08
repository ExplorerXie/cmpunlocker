# NVLink on CMP 170HX — what actually works

> Measured on 2026-12-04: `GPU0 01:00` <-> `GPU3 c6:00` trained **8 links** (`NV8`),
> 186 GB/s DMA vs 24 GB/s over PCIe, zero Xid. Module load took 15 s.
>
> **Read the "What does NOT work" section before trying anything else.** There is a
> patch in this repo (`driver/gen3post/apply_nvlink.py`) that looks like it should
> enable NVLink. It does not, and it never will on a GSP-based driver.

## Three layers, three separate gates

Enabling NVLink on a 170HX is not one problem, it is three, and they fail in
different places. Most failed attempts confuse them.

| # | Layer | Who controls it | How it fails |
|---|---|---|---|
| 1 | **Hardware** | the PCB | fuse `FUSE_NVLINK_DIS` still blown; missing `U11` (`GS7612S5MA-R`) AO gate / NVLink refclock; bridge not seated |
| 2 | **VBIOS** | the SPI ROM image | 12 link descriptors at `0xBDBE` are `0x79` (disabled) instead of `0x78` (enabled) |
| 3 | **Driver / GSP** | the kernel module + firmware | GSP reports `discoveredLinks=0x0` and rejects every NVLink RPC |

Layer 1 is out of scope here: if the board is not modified, no amount of software
helps. Units shipping with `FUSE_NVLINK_DIS` blown and no refclock will simply
never train a link. Check with `nvidia-smi nvlink --status` after doing layers 2+3:
still nothing means go back to the soldering iron.

## What does NOT work

### Patching `_knvlinkFilterDiscoveredLinks()` (this repo's old NVLink experiment)

`driver/gen3post/apply_nvlink.py` makes the kernel-side VBIOS-disable filter a
no-op for device IDs `0x20C2` / `0x2082`, so links the VBIOS marks disabled stay
in `pKernelNvlink->discoveredLinks`. The theory was that the mask was the only
thing hiding the links.

It is not. Measured behaviour:

* `discoveredLinks` stays `0x0` — GSP populates it, and GSP is the one applying
  the mask, in firmware, before the kernel ever sees the value.
* Every NVLink RPC then fails at the RPC boundary: `Error getting current link
  state`, `Error performing RXDET`, in ~15 ms round trips. A real dead PHY would
  time out in **seconds**, not milliseconds — the "fast fail" timing is the proof
  that the command never reaches the minion.
* Forcing RXDET first is a deadlock, not a workaround: `reinit` needs an existing
  connection, the connection needs RXDET discovery, RXDET needs a powered PHY, and
  powering the PHY is exactly what `reinit` was supposed to do.
* The `reinit status=0x7` that this produces is `NVL_ERR_GENERIC` returned by
  `nvlink_core_get_intranode_conn()` finding no peer connection — **before any PHY
  register is written**. It is not evidence of a dead U11. Diagnostics that read it
  as "reference clock missing" are wrong.

Conclusion: kernel-side patching cannot work on a GSP-based driver. The GSP owns
NVLink state and it does not consult the kernel's structures.

### Flashing an A100 VBIOS

Changes the device ID, breaks the unlock chain, and is not reversible without a
programmer. Not needed — see below.

### The GSP forced-config RPC

`NV2080_CTRL_CMD_INTERNAL_NVLINK_PROCESS_FORCED_CONFIGS` exists and can be driven
from the kernel, but it races GSP's own link bring-up and reliably produced
Xid 119 / PF FLR on this board.

## What works: override the VBIOS image in memory

GSP reads a VBIOS image at init. NVIDIA gave the open modules a documented way to
substitute that image per device:

```c
/* gsp_init_args.h */
typedef struct {
    NvU64 pa;      /* physical address of the replacement image */
    NvU64 size;
} vbiosOverrideArgs;
```

Combined with `RegistryBinaryFilePerDevice` (available natively in 615.71.09), the
driver can load a file from `/lib/firmware/nvidia/...` and hand it to GSP instead
of the SPI ROM contents. The ROM is never written. Drop the registry keys and the
next load is back to stock.

### Step 1 — dump the VBIOS

`/sys/bus/pci/devices/<BDF>/rom` is usually unavailable on these cards. Read BAR0
directly; the VBIOS sits at offset `0x300000` of a 16 MiB BAR0.

```bash
python3 - <<'PY'
import mmap, os
bdf = "0000:01:00.0"                      # the GPU you want to bridge
fd = os.open(f"/sys/bus/pci/devices/{bdf}/resource0", os.O_RDONLY | os.O_SYNC)
m = mmap.mmap(fd, 0x1000000, mmap.MAP_SHARED, mmap.PROT_READ)
open("cmp-full.rom", "wb").write(m[0x300000:0x300000 + 0xFF000])
PY
head -c 4 cmp-full.rom | xxd        # expect: 4e 56 47 49  ("NVGI")
```

Expect `1,044,480` bytes (`0xFF000`).

### Step 2 — build the payload

```bash
./driver/tools/make_nvlink_payload.py cmp-full.rom payload.bin --verify
```

For the 8 GB variant (`10de:20c2`) the default `--device-id 0x20c2` is right; the
10 GB variant (`10de:2082`) needs `--device-id 0x2082`.

What it does — 12 bytes plus a checksum:

```
VBIOS bank1 (first 0x60000 bytes)
  link descriptor i at 0xBDBE + 7*i, i = 0..11
      0x79 00 00 00 10 81 45   (disabled)
      0x78 00 00 00 10 81 45   (enabled)      <- flip byte 0 only
  legacy PCI ROM image: 0x5E00 .. 0xC000, checksum byte at 0xBFFF
      sum of the 0x6200-byte block must be 0 mod 256
      12 x (0x79 -> 0x78) lowers the sum by 0x0C, so 0x70 -> 0x7C
```

`--verify` reimplements the driver's own acceptance test
(`kgspVbiosOverrideFindLegacy`): it walks the buffer at `0x200` steps for `55 AA`,
requires `PCIR` at `image[off+0x18]|image[off+0x19]<<8`, indicator byte 0, the id
at `PCIR+4` equal to `(device << 16) | vendor`, a self-zeroing checksum, and
**exactly one** matching image. Get any of those wrong and the driver skips the
payload **silently** — you reboot, nothing happens, and nothing in the logs tells
you why. Always pass `--verify`.

Reference payload: 393,216 bytes,
sha256 `c93743e763fe95fcb3723aec1b173d07268c9820d0599fde89bb508b5fbb2d8d`.
If your `--verify` passes but the hash differs, your dump came from a different
VBIOS revision — that is fine, the structure is what matters.

### Step 3 — install the payload and the registry keys

The patch is `driver/patches/615.71.09/vbios-override-per-gpu.patch`, adopted from
[Panchovix/nvidia-linux-vbios-vix-loader](https://github.com/Panchovix/nvidia-linux-vbios-vix-loader)
(GPL-3.0). It is applied **last**, after every other patch, because the earlier
patches shift `kernel_gsp.c` enough that the hunks land with offsets up to ~700
lines. `build.sh` already picks it up from the per-version directory.

```bash
sudo install -D -m644 payload.bin /lib/firmware/nvidia/vbios/p1a-78.bin
```

Then add to `/etc/modprobe.d/99-cmp-unlock.conf`, keeping your existing options:

```
options nvidia \
  NVreg_RegistryDwordsPerDevice="pci=0000:01:00.0;RmLinuxVbiosOverride=0x2;RmLinuxVbiosOverrideSize=0x60000;pci=0000:c6:00.0;RmLinuxVbiosOverride=0x2;RmLinuxVbiosOverrideSize=0x60000" \
  NVreg_RegistryBinaryFilePerDevice="pci=0000:01:00.0;RmLinuxVbiosOverrideImage=vbios/p1a-78.bin;pci=0000:c6:00.0;RmLinuxVbiosOverrideImage=vbios/p1a-78.bin"
```

Notes:

* `RmLinuxVbiosOverrideSize` must equal the real payload size (`0x60000`).
* The image path is relative to `/lib/firmware/nvidia/` — that prefix is baked in
  as `NV_BINARY_REGISTRY_FIRMWARE_DIR`.
* **Only list the PCI addresses you want to override.** Cards left out are a free
  control group: they keep reporting `does not have or support Nvlink`, which
  proves the override is what made the difference.
* `RmLinuxVbiosOverride=0x2` is the required mode value.

Reload:

```bash
sudo depmod -a
sudo rmmod nvidia_drm nvidia_modeset nvidia_uvm nvidia
sudo modprobe nvidia
```

Module load takes ~15 s. **Do one experiment per cold boot.** A second
`rmmod`/`modprobe` in the same boot wedges `nv_pci_probe` (observed >122 s, module
stuck in `D`), and recovery needs an out-of-band reset.

## Verifying it actually trained

Work down this list; each level is stricter than the last.

| Level | Command | Pass criteria |
|---|---|---|
| 1 | `nvidia-smi nvlink --status` | the bridged cards list several `Link N: 25 GB/s`; links with no bridge show `<inactive>` |
| 2 | `nvidia-smi topo -m` | the bridged pair shows `NV8`, everything else `NODE`; unpatched cards still say `does not have or support Nvlink` |
| 3 | CUDA bandwidth | ~186 GB/s DMA / ~122 GB/s via SM kernels on the NVLink pair, vs ~24 / ~8.5 GB/s across PCIe |
| 4 | CUDA latency | 1 MiB copy ~9 µs vs ~47 µs; 16 MiB ~93 µs vs ~697 µs |

**Levels 1 and 2 can lie.** They are table reads; treat level 3 as the only
proof. Three ways to get a fake number:

1. **Forgetting `cudaDeviceEnablePeerAccess`.** Without it `cudaMemcpyPeerAsync`
   bounces through host memory and *every* pair measures ~20 GB/s, making a
   working NVLink look exactly like PCIe. Call it on the destination device
   before measuring.
2. **Recording CUDA events on the wrong stream.** Events must live on the same
   stream as the copy, and `torch.cuda.synchronize()` only syncs the *current*
   device — cross-device measurements with it produced a physically impossible
   831 GB/s.
3. **Judging small messages.** Below ~1 KiB the copy is launch-bound; NVLink and
   PCIe differ by well under 30%. Do not conclude anything from a 4-byte test.

Reference numbers, 64 MiB, idle:

| Path | DMA | SM kernel |
|---|---|---|
| NVLink pair | 186 GB/s | 122 GB/s |
| PCIe pair | 24 GB/s | 8.5 GB/s |

Latency (single-direction copy, peer access enabled): 4 B 3.1 vs 4.0 us, 64 KiB
3.7 vs 6.4 us, 1 MiB 9.1 vs 47 us, 64 MiB 361 vs 2778 us.

## Setting expectations: this rarely speeds up token generation

Measured on this board, 2-rank NCCL all-reduce, the NVLink pair vs a PCIe pair:

| Message size | NVLink | PCIe | Speedup |
|---|---:|---:|---:|
| 10 KiB (decode, batch 1) | 54 us | 48 us | **0.93x** |
| 80 KiB (decode, batch 8) | 39 us | 40 us | **1.00x** |
| 2.5 MiB | 63 us | 170 us | 2.7x |
| 10 MiB (prefill, 1k tokens) | 129 us | 656 us | 5.1x |
| 30 MiB (prefill, 3k tokens) | 306 us | 1821 us | 6.0x |

Decode-sized all-reduces are **latency-bound, not bandwidth-bound**. The wire
transfer is 0.1 us on NVLink versus 0.6 us on PCIe; both are noise next to the
~40-50 us of fixed launch and synchronisation cost. Going from 8 to 12 links does
not change that.

So: expect a long-prompt *prefill* / TTFT improvement, and expect
**nothing** in tokens-per-second for streaming decode. If someone tells you their
tok/s doubled after bridging, the measurement is wrong.

## Cards and bridges: read this before buying hardware

The 170HX uses the A100 **PCIe** PCB (PG100/PG101). Per NVIDIA's A100 80 GB
product brief, that board requires **all three bridges** between an adjacent
**pair** of cards — the three connectors are three parallel links to *one* peer,
not three peers. A single bridge is not a supported configuration and has been
reported to produce no visible NVLink at all.

| Bridges | Links | Unidirectional | Bidirectional |
|---|---:|---:|---:|
| 1 | 4 | 100 GB/s | 200 GB/s |
| 2 (measured here) | 8 | 200 GB/s | 400 GB/s |
| 3 (A100 PCIe spec) | 12 | 300 GB/s | 600 GB/s |

A100 PCIe supports **2 GPUs point-to-point**. You cannot chain
`0-1 / 1-2 / 2-3 / 3-0` into a ring: each card has exactly one NVLink peer, and
that is a silicon/board-level property, not something a patch can change. Only
SXM4 + NVSwitch (or DGX-1 style SXM2 cube-mesh) lets one GPU talk to several peers
over NVLink.

Practical consequence on a 4-card box: you get at most two independent fast
pairs, and cross-pair traffic still uses PCIe.

## Rollback

Remove the `NVreg_RegistryDwordsPerDevice` and `NVreg_RegistryBinaryFilePerDevice`
entries from the modprobe config, `depmod -a`, and reboot. The payload file is
inert once nothing references it. Nothing was written to the card.

## Known unknowns

* The exact meaning of the `0x78` vs `0x79` low bit is inferred from effect only.
* On one pair, GPU3->GPU0 small-message latency is ~5 us higher than the reverse
  (8.27 vs 3.10 us at 4 B), converging at large sizes. Not investigated.
* Long-term stability under sustained load is not characterised beyond several
  hours at idle-ish load with zero Xid.
* Only 2-of-3 and 8-of-12 link configurations have been observed. Whether 4 links
  (one bridge) trains at all is unverified here, and the A100 documentation
  suggests it will not.
