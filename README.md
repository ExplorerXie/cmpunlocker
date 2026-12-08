<div align="center" style="text-align: center;">

# cmpunlocker — 50.2 fork

**CMP 170HX unlock, extended for 4-card inference: 80 GiB / PCIe Gen4 / P2P / NVLink**

Fork of [amoghmunikote/cmpunlocker](https://github.com/amoghmunikote/cmpunlocker) · branch `nvlink` (also merged into `master`)

</div>

---

## What this fork adds

Upstream cmpunlocker unlocks SM throughput, memory geometry, PCIe Gen 2, ECC,
BAR1 and passthrough. It is built around **one card at a time**.

This fork exists because we run **four** CMP 170HX cards in one box as a tensor
parallel inference node, and four cards expose problems that one card never
shows: cross-root-complex PCIe, peer DMA that silently corrupts, and an NVLink
fabric that is physically present but firmware-disabled.

Everything here was measured on real hardware. Where something is not verified,
it says so instead of implying it works.

| Capability | Upstream | This fork | Evidence |
|---|---|---|---|
| **Memory** | 64 GiB (`0x1000000000`) | **80 GiB** (`0x1400000000`) | 4/4 cards report `81920 MiB` |
| **PCIe link** | Gen 2 (5 GT/s) | **Gen 4** (16 GT/s x16) | `LNKSTA=0x1103` step then retrain; 4/4 at 16 GT/s |
| **Multi-GPU** | not addressed | **P2P across all pairs** + **NVLink NV8** | 12/12 P2P pairs; `NV8` 186 GB/s |
| **NVLink** | absent (0 mentions) | **working** | 8 links trained, 186 GB/s, 0 Xid |

---

## The three things we had to solve

### 1. 80 GiB instead of 64 GiB

Upstream rewrites memory geometry to `0x0000001000000000` (64 GiB) for the 8 GB
part. The GA100 on these cards has more HBM attached than the CMP firmware
declares, and 64 GiB leaves usable capacity on the table.

`sec2-postbl-plm-ss-cfg.patch` now targets `0x0000001400000000` = **80 GiB** for
device `0x20C2`, keyed on the device ID at runtime:

```c
NvU64 targetFbBytes = (devId == SEC2_POSTBL_TIMING_CMP_170HX_8GB_PCI_DEVICE_ID)
                        ? 0x0000001400000000ULL     // 80 GiB, was 0x1000000000
                        : 0x0000000A00000000ULL;    // 40 GiB (10 GB part, unchanged)
```

**This is not free.** 80 GiB only works if the physical HBM is really there. A
card with fewer stacks will fail to bring up or lose memory under load. Use the
read-only audit to check a given card before committing — see
`cmp170hx-unlock-audit` in our ops notes, or verify with `nvidia-smi -q -d MEMORY`
plus the FBPA register read.

If you want the safer upstream behaviour, build with the `8gb` profile, which
keeps 64 GiB.

### 2. PCIe Gen 4

The CMP VBIOS suppresses the A100 Gen4 PHY-init block, so raising `LINK_CONFIG`
alone leaves the PHY uninitialised and the retrain never lands. Upstream stops at
Gen 2.

`gen3post/apply.py` runs a three-phase bring-up **from driver post-init**, after
GSP is up:

| Phase | What | Why |
|---|---|---|
| A | `LINK_CONFIG` rate=1 → link trains at 8 GT/s (Gen3) | a link parked at 5 GT/s cannot retrain straight to 16 GT/s |
| B | Replay the A100 E1 PHY-init block the CMP VBIOS suppresses | without it the PHY stays in a state Gen4 retrain cannot use |
| C | `LnkCtl2` target = Gen4 on both ends, then Retrain Link | reaches 16 GT/s |

Note the encoding trap: `LINK_CONFIG_0[19:18]` is **reverse**-encoded
(0=Gen4, 1=Gen3), while `LNKCTL2` / `PL_LINK_RATE` are **forward**-encoded
(1=Gen1 … 4=Gen4).

Module parameters: `cmp_pcie_gen` (3 or 4), `cmp_pcie_rate`, `cmp_pcie_e1`.
The retrain itself goes through config space, bypassing RM/GSP.

### 3. NVLink

This is the part with the most misinformation around it, so the principle is
spelled out below.

---

## NVLink: how it works and who it comes from

### Attribution, up front

| Contribution | Source |
|---|---|
| **Per-GPU VBIOS override patch** — the mechanism that makes this possible | [Panchovix/nvidia-linux-vbios-vix-loader](https://github.com/Panchovix/nvidia-linux-vbios-vix-loader), file `patches/615-vbios-override-per-gpu.patch`, redistributed here **unmodified** (sha256 `5b7bd9b4…`) |
| **The underlying NVIDIA mechanism** (`RmLinuxVbiosOverride*`, `vbiosOverrideArgs`, `RegistryBinaryFilePerDevice`) | NVIDIA `open-gpu-kernel-modules`. The patch's own new file carries `SPDX-License-Identifier: MIT` because it is derived from MIT-licensed NVIDIA source |
| **The NVLink link-table layout** (`0xBDBE`, 12 descriptors, `0x79` vs `0x78`) | Our own VBIOS diff against an A100 80 GB PCIe VBIOS |
| **The disproven kernel-side approach** (kept as a diagnostic) | Kate's reverse-engineering of the CMP feature-gate chain, via `gen3post/apply_nvlink.py` |

Full licensing detail in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
**No part of this is our invention.** We found the patch, worked out which 12
bytes to change, and verified the result. Panchovix built the loader; NVIDIA
shipped the override hook.

### The principle

NVLink on a 170HX is blocked at **three independent layers**. Most failed
attempts confuse them and then blame the hardware.

| Layer | Controlled by | How it blocks |
|---|---|---|
| 1. **Hardware** | the PCB | `FUSE_NVLINK_DIS` still blown; `U11` (`GS7612S5MA-R`) missing so the NVLink refclock never comes up; bridges not seated |
| 2. **VBIOS** | the SPI ROM image | 12 link descriptors at `0xBDBE` are `0x79` (disabled) instead of `0x78` (enabled) |
| 3. **GSP firmware** | the kernel module + firmware | GSP applies the VBIOS mask itself and reports `discoveredLinks=0x0`; every NVLink RPC is rejected at the RPC boundary |

**Layer 1 is soldering. Layers 2 and 3 are one problem, solved in one place.**

The naive fix is to attack layer 3 in the kernel: the VBIOS-disabled mask is
filtered out of `discoveredLinks` by `_knvlinkFilterDiscoveredLinks()`, so patch
that filter to a no-op. **This does not work and cannot work.** GSP populates
`discoveredLinks` in firmware *before* the kernel reads it, and on a nvidia-open
driver GSP cannot be switched off (`NVreg_EnableGpuFirmware=0` is unsupported).
You are filtering an already-empty set. Measured: every RPC then fails in ~15 ms
— a genuinely dead PHY times out in *seconds*, so millisecond fast-fail is proof
the command never left GSP. `apply_nvlink.py` is kept only as a diagnostic.

**The working approach is one layer down.** Don't fight GSP's decision — change
what GSP reads at boot. NVIDIA gave the open modules a documented hook:

```c
/* gsp_init_args.h */
typedef struct {
    NvU64 pa;      /* physical address of the replacement image */
    NvU64 size;
} vbiosOverrideArgs;
```

Combined with `RegistryBinaryFilePerDevice` (native in 615.71.09), the driver
loads a file from `/lib/firmware/nvidia/…` and hands it to GSP **instead of the
SPI ROM**. GSP then reads a VBIOS whose link table says "enabled", so it
populates `discoveredLinks` normally and link training proceeds.

The entire change is **12 bytes plus a checksum**:

```
VBIOS bank1 (first 0x60000 bytes)
  descriptor i at 0xBDBE + 7*i, i = 0..11
      0x79 00 00 00 10 81 45   disabled (CMP)
      0x78 00 00 00 10 81 45   enabled  (A100)     <- flip byte 0 only
  legacy PCI ROM image 0x5E00..0xC000, checksum byte at 0xBFFF
      12 x (0x79->0x78) lowers the byte sum by 0x0C, so 0x70 -> 0x7C
```

Nothing is written to flash. The device ID is untouched. Drop two registry keys
and the next boot is stock — **no brick risk, no programmer needed**. That is why
this is strictly better than flashing an A100 VBIOS.

Why the mask must be neutralised rather than bypassed afterwards: by the time
the kernel runs, GSP has already decided there are zero links and never
initialised any link object. There is nothing downstream left to enable.

### Quick start

```bash
# 1. dump the VBIOS (BAR0 mmap, offset 0x300000, 0xFF000 bytes)
#    see docs/NVLINK.md for the exact snippet

# 2. build the payload — --verify is not optional
./driver/tools/make_nvlink_payload.py cmp-full.rom payload.bin --verify

# 3. install it
sudo install -D -m644 payload.bin /lib/firmware/nvidia/vbios/p1a-78.bin

# 4. add the per-device registry keys to /etc/modprobe.d/, then
sudo depmod -a && sudo modprobe -r nvidia_drm nvidia_modeset nvidia_uvm nvidia
sudo modprobe nvidia
```

`--verify` is important: it reimplements the driver's own acceptance test
(`kgspVbiosOverrideFindLegacy`). A payload that fails it is skipped **silently** —
you reboot, nothing happens, and no log tells you why.

**Read [docs/NVLINK.md](docs/NVLINK.md) before you start.** It covers the exact
registry keys, four levels of verification, the three measurement mistakes that
produce fake bandwidth numbers, the bridge topology limits, and rollback.

### Set expectations before buying hardware

Measured, 2-rank NCCL all-reduce, NVLink pair vs PCIe pair:

| Message size | NVLink | PCIe | Speedup |
|---|---:|---:|---:|
| 10 KiB (decode, batch 1) | 54 µs | 48 µs | **0.93×** |
| 80 KiB (decode, batch 8) | 39 µs | 40 µs | **1.00×** |
| 2.5 MiB | 63 µs | 170 µs | 2.7× |
| 30 MiB (prefill, 3k tokens) | 306 µs | 1821 µs | 6.0× |

Decode-sized all-reduce is **latency-bound, not bandwidth-bound** — the wire
transfer is 0.1 µs on NVLink versus 0.6 µs on PCIe, both noise next to ~40-50 µs
of fixed launch cost. Expect **long-prompt prefill / TTFT** gains and
**nothing** in streaming decode tok/s.

Also: the 170HX uses the A100 **PCIe** PCB, which supports **one NVLink peer per
card** and requires **all three bridges** between a pair. You cannot chain
`0-1 / 1-2 / 2-3` into a ring. 2 bridges = 8 links = 200 GB/s; 3 = 12 links =
300 GB/s (A100 spec). One bridge is not a supported configuration.

---

## What Gets Unlocked

| Feature | Upstream | This fork |
|---|---|---|
| Full SM compute throughput (SS0/SS1) | Working ✓ | Working ✓ |
| Memory geometry | 64 GB / 40 GB ✓ | **80 GiB** / 40 GB ✓ |
| PCIe Gen 2 speeds | Working ✓ | Working ✓ |
| **PCIe Gen 4 (16 GT/s x16)** | — | **Working ✓** |
| **P2P across all card pairs** | — | **Working ✓** (12/12) |
| **NVLink** | — | **Working ✓** (NV8, 186 GB/s) |
| ECC DRAM and SRAM | Working ✓ | Working ✓ |
| Full BAR1 Size (64GB) | Working ✓ | Working ✓ |
| JTAG (Host2Jtag register access) | Working ✓ | Working ✓ |
| VFIO-based passthrough | Working ✓ | Working ✓ |
| GPU profiling | Working ✓ | Working ✓ |
| Persistence across reboot | Working ✓ | Working ✓ |

---

## P2P: the part that bites

GSP reports PCIe P2P as unsupported on a CMP 170HX even though the GA100 mailbox
P2P hardware is present. `p2p-unlock.patch` forces both caps to OK for device IDs
`0x20C2` / `0x2082` only.

**Forcing the caps is not the same as P2P working.** Where the path cannot
actually carry traffic, this converts a clean "not supported" into transfers that
report success while moving garbage — measured on one part: `cuMemcpyPeer`
returned success and 33,423,360 of 33,554,432 bytes matched. The patch therefore
only claims P2P if the **PRI decode trap** (`TRAP31`) it depends on can actually
be armed. The trap's `PRIV_LEVEL_MASK` is fused per part; `0xFFFFFFFF` means
level 0 may write it, anything else means it cannot be armed.

Arming is best-effort on purpose: if the trap is unavailable the mailbox setup
runs unmodified, exactly as stock would, and P2P stays off rather than
corrupting.

**Always verify P2P data integrity, never just `cudaDeviceCanAccessPeer`.** On
our four cards all 12 pairs pass, confirmed byte-for-byte over 8 rounds × 16 MB.

---

## IOMMU: `iommu=pt`

`install.sh` appends `intel_iommu=on` / `amd_iommu=on` **plus `iommu=pt`** to the
kernel command line by default; it takes effect on the next reboot. Disable with
`--no-iommu`.

Why it matters, measured on our 50.2 host (Huananzhi H12D-8D, dual EPYC):

> **Source note:** from our deployment notes, not a controlled experiment in this
> repo. Reproduce on your own board before relying on it.

In translated mode, NCCL / FlashInfer peer DMA triggered
`AMD-Vi: IO_PAGE_FAULT` — 46 faults logged, with vLLM hanging in NCCL init for
about four minutes before being killed. With `iommu=pt`: zero faults, and P2P
data integrity confirmed across all 12 pairs.

If NCCL hangs at init on a multi-card CMP box, check
`dmesg | grep -i IO_PAGE_FAULT` first.

---

## Driver version support (measured)

`driver/VERSION` lists supported releases in priority order; the first line is
the default. Verified on CMP 170HX (GA100, `10de:20c2`):

| Driver | Status | Notes |
|---|---|---|
| **615.71.09** | **only supported version** | 4 cards in production; 81920 MiB, Gen4 x16, P2P, NVLink, ECC all verified |
| 615.78.08 | **not usable on CMP 170HX** | see below; anchors archived to `patches/archive-615.78.08/` |
| 610.57.04 / 610.43.03 / 610.43.02 | unmaintained | `p2p-unlock.patch` does not apply; do not expect a clean build |

### Why 615.78.08 fails

The 78 booter returns a different error code on this part and every
privilege-level mask write is rejected:

```
s_executeBooterUcode_TU102: Booter failed with non-zero error code: 0x1c
PLM[0] WPR_CFG(0x1fa7cc) attempt=0 status=0xffff reg=0x0004cb8f
PLM[1] FBPA(0x9a0148)    attempt=0 status=0xffff reg=0xffffff8f
RmInitAdapter failed! (0x62:0x40:2130)
```

A healthy 615.71.09 boot also reports a non-zero booter code but converges:

```
s_executeBooterUcode_TU102: Booter failed with non-zero error code: 0x31
PLM[0] WPR_CFG ... reg=0xfffff0ff   -> opens
PLM[1] FBPA    ... reg=0xffffffff   -> opens
```

`0x1c` versus `0x31`, and PLM registers never reaching their target, means the 78
booter refuses the SEC2 payload on this device. It builds and installs cleanly;
it just cannot bring the card up.

### A failed PLM open is not fatal

Do not turn a failed `PLM[...]` open into a hard error. On 615.71.09 the booter
reports a non-zero code and a first-pass PLM can read back partially, yet the
sequence converges. Aborting there turns a recoverable first pass into `-EIO` at
probe time. A previous PR tried exactly this; it was reverted.

---

## Requirements

- Linux (x86-64), kernel headers matching the running kernel
- Root, Secure Boot disabled (patched modules are unsigned)
- NVIDIA CMP 170HX (`10de:20c2` 8 GB, or `10de:2082` 10 GB)
- **nvidia-open 615.71.09 already installed** (libs + firmware)
- Python 3 with PyYAML at build time
- Network access on first install (downloads matching `open-gpu-kernel-modules` sources)

For NVLink additionally: `FUSE_NVLINK_DIS` cleared, `U11` fitted, bridges seated.

---

## Install

```bash
sudo ./install.sh
```

Force a memory profile label if you want the older naming:

```bash
sudo ./install.sh --profile=8gb    # 8 GB card
sudo ./install.sh --profile=10gb   # 10 GB card
```

**Note:** `--profile` only sets a metadata label. Geometry is chosen per PCI
device ID at runtime *from the compiled patch*, and this fork compiles the 8 GB
path to **80 GiB**. To get upstream's 64 GiB back you must edit
`sec2-postbl-plm-ss-cfg.patch` (`0x0000001400000000ULL` → `0x0000001000000000ULL`)
and rebuild — a flag will not do it.

PCIe generation is a module parameter, default Gen4 in this fork:

```bash
options nvidia cmp_pcie_gen=4
```

NVLink is configured per device in `/etc/modprobe.d/` — see
[docs/NVLINK.md](docs/NVLINK.md).

Then reboot.

---

## Uninstall

```bash
sudo ./remove.sh --yes
```

---

## Contributions

Read [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md) before opening a PR.

Because this fork diverges in ways that matter for correctness — 80 GiB assumes
real HBM, forced P2P caps can corrupt silently, NVLink depends on a third-party
patch — please **measure on hardware** and include the command output you used.
"Works for me" without evidence is how the P2P corruption bug got shipped.

---

## Upstream

Original project: [amoghmunikote/cmpunlocker](https://github.com/amoghmunikote/cmpunlocker),
featured by Tom's Hardware, wccftech and LinusTechTips.
Community: [Discord](https://discord.gg/CdHSakKSFv).
