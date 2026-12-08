#!/usr/bin/env python3
"""CMP 170HX NVLink: DISPROVEN diagnostic. This does not enable NVLink.

    *** This approach has been tested on real hardware and does not work. ***
    *** For a method that does work, see docs/NVLINK.md (VBIOS override). ***

It is kept because the debug print is genuinely useful for confirming that GSP
knows nothing about NVLink on a given unit, but do not expect a single link to
train because of it.

Why it fails
------------
The theory (Kate's blog + driver source) was sound as far as it went:
  * The CMP VBIOS declares which NVLink links are disabled. GSP-RM reports that as
    params.vbiosDisabledLinkMask.
  * _knvlinkFilterDiscoveredLinks() (kernel_nvlinkstate.c) removes every link in
    that mask from pKernelNvlink->discoveredLinks.
  * So this patch turns that filter into a no-op for the CMP device IDs.

What the theory missed is *who runs the other filter*. GSP populates
discoveredLinks itself, in firmware, and it applies the VBIOS mask before the
kernel ever reads the value. On a nvidia-open driver GSP cannot be disabled
(NVreg_EnableGpuFirmware=0 is not supported), so the kernel-side list is never
consulted for NVLink state.

Measured, on a board with U11 fitted and two bridges installed:

  * discoveredLinks stays 0x0 on every card. This patch's filter bypass has
    nothing to act on because the set was already empty.
  * Every NVLink RPC fails at the RPC boundary: "Error getting current link
    state", "Error performing RXDET".
  * Round trips take ~15 ms. A genuinely dead PHY (unpowered minion) would take
    *seconds* to time out. Millisecond fast-fail is the evidence that the command
    never leaves GSP-RM.
  * Forcing RXDET first does not help; it is circular. reinit needs an existing
    connection, the connection needs RXDET discovery, RXDET needs a powered PHY,
    and powering the PHY is what reinit was going to do.
  * The "reinit status=0x7" that results is NVL_ERR_GENERIC from
    nvlink_core_get_intranode_conn() finding no peer connection, returned *before
    any PHY register is written*. It is NOT evidence that U11 is dead. Any
    diagnostic that reads it that way is misinterpreting it.

Also note: the forced-config route (NV2080_CTRL_CMD_INTERNAL_NVLINK_PROCESS_FORCED_
CONFIGS) does reach GSP, but races GSP's own bring-up and produced Xid 119 / PF FLR
every time on this board. Do not go there either.

What actually works is one layer down: substitute the VBIOS image GSP reads, so
the mask never says "disabled" in the first place. Only 12 bytes change, nothing is
written to flash, and the device ID is untouched. Full procedure, verification
steps and rollback in docs/NVLINK.md.

Hardware prerequisites are unchanged either way: the FUSE_NVLINK_DIS fuse must be
clear, U11 must be fitted to supply the NVLink reference clock, and the bridges
must be seated.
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
    print("nvlink: DIAGNOSTIC ONLY - kernel-side VBIOS filter bypassed for "
          "0x20C2/0x2082; this does NOT enable NVLink (see docs/NVLINK.md)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
