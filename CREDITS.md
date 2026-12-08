# Credits

Thanks to: 
| Person | Feature |
|---|---|
| [asm64-hooligan](https://github.com/asm64-hooligan/) | Full BAR1 size (64GB) |
| [lesj0610](https://github.com/lesj0610/) | GPU profiling |
| [Panchovix](https://github.com/Panchovix/) | [nvidia-linux-vbios-vix-loader](https://github.com/Panchovix/nvidia-linux-vbios-vix-loader) — the per-GPU VBIOS override patch (`driver/patches/615.71.09/vbios-override-per-gpu.patch`, GPL-3.0) that makes NVLink reachable on the 170HX |
| Kate | Reversing the CMP feature-gate chain, including the NVLink link-mask path that this repo's `apply_nvlink.py` diagnostic is based on |

## Third-party code

`driver/patches/615.71.09/vbios-override-per-gpu.patch` is redistributed
unmodified from [Panchovix/nvidia-linux-vbios-vix-loader](https://github.com/Panchovix/nvidia-linux-vbios-vix-loader)
(`patches/615-vbios-override-per-gpu.patch`, sha256
`5b7bd9b402e5a51fb075ad5283ce07b558680b18d44124f346feb093f3591917`).

Licensing, in the upstream project's own words
([THIRD_PARTY_NOTICES.md](https://github.com/Panchovix/nvidia-linux-vbios-vix-loader/blob/main/THIRD_PARTY_NOTICES.md)):

> `patches/*.patch` contain code copied from or derived from NVIDIA
> open-gpu-kernel-modules ... They are used under the **MIT** license.

That matches the patch contents: the only new file it creates carries
`SPDX-License-Identifier: MIT`, and every file it modifies is MIT-licensed NVIDIA
source to begin with. The upstream *repository* is GPL-3.0 overall, but that
covers its own toolchain (`src/nvidia_vbios/`), not the patch. MIT content may be
combined into this GPL-2.0 project, so there is no licence conflict here.

If you redistribute this repository, keep the attribution above. The patch is
applied last in `driver/build.sh` because the earlier patches shift
`kernel_gsp.c` significantly; see `docs/NVLINK.md`.
