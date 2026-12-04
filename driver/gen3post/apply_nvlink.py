#!/usr/bin/env python3
"""CMP 170HX NVLink: ignore the VBIOS-declared NVLink disable mask.

Background (Kate's blog + driver source):
  * The CMP VBIOS declares which NVLink links are disabled. GSP-RM returns that as
    params.vbiosDisabledLinkMask from
    NV2080_CTRL_CMD_NVLINK_SYNC_LINK_MASKS_AND_VBIOS_INFO.
  * _knvlinkFilterDiscoveredLinks() (kernel_nvlinkstate.c) removes every link in
    that mask from pKernelNvlink->discoveredLinks, so no link ever comes up.
  * This patch makes that filter a no-op for the CMP device IDs and prints what
    GSP reported.

Experimental, unvalidated:
  * needs the U11 pin bridge on the PCB (the CMP board is missing U11, so the
    NVLink bridge reference clock never powers up), and
  * needs a second GA100 card plus an NVLink bridge to test anything.

The NV_PRINTF is the point: it reports maxNumLinks and whether GSP returned any
VBIOS-disabled links, which tells us whether GSP knows about NVLink at all.
"""
import sys

OLD = """    // Ensure any vbios disabled links are removed from discovered
    if (!bitVectorTestAllCleared(&pKernelNvlink->vbiosDisabledLinkMask))
    {"""

NEW = """    /* CMP 170HX NVLink experiment: report what GSP-RM returned, then skip the
     * VBIOS disable filter so those links stay in discoveredLinks.
     * Needs the U11 pin bridge + a second card + an NVLink bridge to validate. */
    if ((pGpu->idInfo.PCIDeviceID >> 16) == 0x20C2 ||
        (pGpu->idInfo.PCIDeviceID >> 16) == 0x2082)
    {
        NV_PRINTF(LEVEL_ERROR,
                  "CMP nvlinkdbg: maxNumLinks=%u vbiosDisabledMaskSet=%u vbiosFilterBypassed=1\\n",
                  pKernelNvlink->maxNumLinks,
                  (NvU32)!bitVectorTestAllCleared(&pKernelNvlink->vbiosDisabledLinkMask));
    }

    // Ensure any vbios disabled links are removed from discovered
    if ((pGpu->idInfo.PCIDeviceID >> 16) != 0x20C2 &&
        (pGpu->idInfo.PCIDeviceID >> 16) != 0x2082 &&
        !bitVectorTestAllCleared(&pKernelNvlink->vbiosDisabledLinkMask))
    {"""


def main(path):
    s = open(path, encoding="utf-8", errors="surrogateescape").read()
    if "nvlinkdbg" in s:
        print("nvlink: already applied")
        return 0
    if OLD not in s:
        print("nvlink: anchor not found")
        return 1
    s = s.replace(OLD, NEW, 1)
    open(path, "w", encoding="utf-8", errors="surrogateescape").write(s)
    print("nvlink: VBIOS filter bypassed for 0x20C2/0x2082 + debug print")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
