<div align="center" style="text-align: center;">
  <img width="1280" height="300" alt="cmpunlocker banner" src="https://github.com/user-attachments/assets/6edceb8e-afcb-43a4-b5b2-4321d81284d1" />
</div>

---

## What is cmpunlocker?

<p>
  cmpunlocker restores numerous features that are restricted in firmware/OTP configuration of the NVIDIA CMP 170HX. cmpunlocker has been featured by multiple outlets like wccftech, Tom's Hardware and LinusTechTips.
</p>

<table>
  <tr>
    <td><a href="https://www.youtube.com/watch?v=pvSdeU13hKc" title=""><img src="https://github.com/user-attachments/assets/be0a9cab-19b6-47c4-91cd-cb6a98be406f"></a></td>
    <td><a href="https://www.tomshardware.com/pc-components/gpus/nvidia-crypto-mining-gpus-hacked-to-restore-locked-away-vram-in-order-to-feed-ai-boom-software-mod-unlocks-64gb-of-vram-on-usd250-cmp-170hx" title="Article by Tom's Hardware"><img src="https://github.com/user-attachments/assets/e801b2b3-3002-4346-a9ad-6b228ef62b6a"></a></td>
    <td><a href="https://wccftech.com/nvidia-cmp-170hx-8-10-gb-prices-explode-over-1000-usd-as-tool-unlocks-hidden-64-80gb-vram/" title="Article by wccftech"><img src="https://github.com/user-attachments/assets/475b5acf-999b-430c-8ede-1c39e9fd6b97"></a></td>
  </tr>
</table>

**[Join our Discord community](https://discord.gg/CdHSakKSFv)** for support and discussions.

---

## Proof of Concept

Below are memory and performance results after applying the unlock:

<table>
  <tr>
    <td><b>Memory Unlock Results</b></td>
  </tr>
  <tr>
    <td><img alt="memory unlock" src="https://github.com/user-attachments/assets/ae062bd8-e3a7-4e73-b9a4-fbcde53f3c7b" width="100%" style="max-width: 900px;" /></td>
  </tr>
</table>

<table>
  <tr>
    <td><b>Performance Benchmarks (<a href="https://github.com/ProjectPhysX/OpenCL-Benchmark">OpenCL-Benchmark</a>)</b></td>
  </tr>
  <tr>
    <td><img alt="performance benchmarks" src="https://github.com/user-attachments/assets/2501506d-420f-4014-9574-b1bd0290eb60" width="100%" style="max-width: 900px;" /></td>
  </tr>
</table>

---

## Requirements

- Linux (x86-64)
- Root access
- NVIDIA CMP 170HX
- **nvidia-open 610.xx.xx+ already installed** (libs + firmware)
- Kernel headers matching the running kernel (`linux-headers-$(uname -r)` / `kernel-devel`)
- Secure Boot disabled (patched modules are unsigned)
- Network access on first install (downloads matching stock `open-gpu-kernel-modules` sources)
- Python 3 (used at build time to select 8GB/10GB geometry)

---

## Install

To install cmpunlocker, run the following command:

```bash
sudo ./install.sh
```

To force a certain memory profile, use the `--profile` option:

```bash
sudo ./install.sh --profile=8gb    # 8GB card → 64GB unlock
sudo ./install.sh --profile=10gb   # 10GB card → 40GB unlock
```

Then perform a reboot.

## What Gets Unlocked

<table>
  <tr>
    <th>Feature</th>
    <th>Status</th>
  </tr>
  <tr>
    <td>Full SM compute throughput (SS0/SS1)</td>
    <td>Working ✓</td>
  </tr>
  <tr>
    <td>Memory geometry (64GB on 8GB cards, 40GB on 10GB cards)</td>
    <td>Working ✓</td>
  </tr>
  <tr>
    <td>PCIe Gen 2 speeds</td>
    <td>Working ✓</td>
  </tr>
    <tr>
    <td>Error-Correcting Code (ECC) DRAM and SRAM </td>
    <td>Working ✓</td>
  </tr>
  <tr>
    <td>Full BAR1 Size (64GB)</td>
    <td>Working ✓</td>
  </tr>
  <tr>
    <td>JTAG (Host2Jtag register access)</td>
    <td>Working ✓</td>
  </tr>
  <tr>
    <td>VFIO-based passthrough</td>
    <td>Working ✓</td>
  </tr>
  <tr>
    <td>GPU profiling</td>
    <td>Working ✓</td>
  </tr>
  <tr>
    <td>Persistence across reboot (patched modules)</td>
    <td>Working ✓</td>
  </tr>
  <tr>
    <td>NVLink (needs U11 fitted + bridges + a VBIOS payload)</td>
    <td>Working ✓ (since 2026-12-04, see <a href="docs/NVLINK.md">docs/NVLINK.md</a>)</td>
  </tr>
</table>

---

## NVLink

NVLink on a 170HX is a three-layer problem: the **fuse and U11 refclock** on the
board, the **VBIOS link table**, and the **GSP firmware**. This repo can only
help with the last two, and only through one specific route: overriding the VBIOS
image GSP reads, in memory, per device.

Measured 2026-12-04 on a modified pair: 8 links trained (`NV8`), **186 GB/s** DMA
versus 24 GB/s over PCIe, zero Xid.

```bash
./driver/tools/make_nvlink_payload.py dump.rom payload.bin --verify
```

Full procedure — dumping the VBIOS, building the payload, the exact registry
keys, four levels of verification, the measurement traps that produce fake
numbers, and rollback — is in **[docs/NVLINK.md](docs/NVLINK.md)**.

Two things worth knowing before you start:

* **`driver/gen3post/apply_nvlink.py` does not work.** It is a diagnostic only.
  Kernel-side patching cannot enable NVLink because GSP owns NVLink state and
  never consults the kernel's structures. The file's docstring explains what was
  measured and why, so nobody has to walk into that dead end again.
* **Bridging rarely helps token throughput.** Decode-sized all-reduces are
  latency-bound; NVLink measured 0.93x-1.00x of PCIe below 80 KiB and 2.7x-6.0x
  from 2.5 MiB up. Expect long-prompt prefill/TTFT gains and essentially nothing
  in decode tok/s.

---


## Driver version support (measured)

`driver/VERSION` lists the supported releases in priority order; the first line
is the default. Verified on CMP 170HX (GA100, `10de:20c2`):

| Driver | Status | Notes |
|---|---|---|
| **615.71.09** | **recommended, in production** | 4 cards on 50.2 for 9+ days; 1 card on 50.4 with Gen4 x16, 81920 MiB, P2P and ECC Enabled |
| 615.71.10 | untested | carries the same patch set |
| 615.78.08 | **not usable on CMP 170HX** | see below |
| 610.57.04 / 610.43.03 / 610.43.02 | untested | older upstream targets |

### Why 615.78.08 fails

The 615.78.08 booter returns a different error code on this part, and every
privilege-level mask write is rejected:

```
s_executeBooterUcode_TU102: Booter failed with non-zero error code: 0x1c
PLM[0] WPR_CFG(0x1fa7cc) attempt=0 status=0xffff reg=0x0004cb8f
PLM[1] FBPA(0x9a0148)    attempt=0 status=0xffff reg=0xffffff8f
RmInitAdapter failed! (0x62:0x40:2130)
```

Compare a healthy 615.71.09 boot, which also reports a non-zero booter code but
keeps going and converges:

```
s_executeBooterUcode_TU102: Booter failed with non-zero error code: 0x31
PLM[0] WPR_CFG ... reg=0xfffff0ff   -> opens
PLM[1] FBPA    ... reg=0xffffffff   -> opens (13 PLMs open on first attempt)
```

`0x1c` versus `0x31` and the PLM registers never reaching their target means the
78 booter refuses the SEC2 payload on this device. 615.78.08 builds cleanly and
installs; it just cannot bring the card up. Use 615.71.09.

### A failed PLM open is not fatal

Do not turn a failed `PLM[...]` open into a hard error. On 615.71.09 the
booter still reports a non-zero code and a first-pass PLM can read back
partially, yet the sequence converges. Aborting there converts a recoverable
first pass into `-EIO` at probe time.

## PCIe generation patches

`gen3post/apply.py` brings the link up in three phases: a Gen3 step
(`LINK_CONFIG` rate=1 -> 8 GT/s), a replay of the A100 E1 PHY-init block that the
CMP VBIOS suppresses, then a retrain to Gen4 on both ends. A link parked at
5 GT/s cannot retrain straight to 16 GT/s, which is why the Gen3 step exists.
Module parameters: `cmp_pcie_gen` (3 or 4), `cmp_pcie_rate`, `cmp_pcie_e1`.

## Uninstall

To uninstall cmpunlocker, run the following command:

```bash
sudo ./remove.sh --yes
```

Then perform a reboot.

## Contributions

Please read [docs/CONTRIBUTING.md](https://github.com/amoghmunikote/cmpunlocker/blob/master/docs/CONTRIBUTING.md) before opening a PR.

## Support & Community

Having issues? Need help? Join our [Discord community](https://discord.gg/CdHSakKSFv) to discuss with other users and get support.
