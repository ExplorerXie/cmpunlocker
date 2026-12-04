#!/usr/bin/env python3
"""Insert the full Gen4 bring-up (Gen3 step + E1 PHY init + retrain) into nv.c.

Why this exists:
  The CMP 170HX VBIOS suppresses the Gen4 PHY-init block that the A100 DevInit
  runs, so LINK_CONFIG alone leaves the PHY un-initialised and the retrain lands
  on 5 GT/s. The sequence below is a runtime replay of that suppressed block,
  plus a Gen3 step in front of it (a link sitting at 5 GT/s cannot be retrained
  straight to 16 GT/s -- measured LNKSTA=0x1102).

  Doing it here (driver post-init) removes the need for the out-of-tree
  `xptest` + `xpe1` modules and the boot-time `pcie-gen4` service entirely.

Sequence (all XP writes are capability-only; none of them touch guarded regs):
  Phase A  Gen3 step   : LINK_CONFIG rate=1 -> link trains 8 GT/s
  Phase B  E1 replay   : CYA / CE0 / CE4 / PL / LINK_CONFIG rate=0 / 0x88610
  Phase C  retrain     : LnkCtl2 target=Gen4 on both ends + Retrain Link
"""
import sys, io

FUNC = r"""
int cmp_pcie_gen = 4;
module_param(cmp_pcie_gen, int, 0644);
MODULE_PARM_DESC(cmp_pcie_gen, "CMP 170HX target PCIe generation (3 or 4)");
int cmp_pcie_rate = 0;
module_param(cmp_pcie_rate, int, 0644);
MODULE_PARM_DESC(cmp_pcie_rate, "Override LINK_CONFIG rate field (0=Gen4 1=Gen3 2=Gen2 3=Gen1)");
int cmp_pcie_e1 = 1;
module_param(cmp_pcie_e1, int, 0644);
MODULE_PARM_DESC(cmp_pcie_e1, "Replay the A100 Gen4 PHY-init block (E1) before retraining");

/*
 * CMP 170HX Gen4 bring-up, run from driver post-init.
 *
 * LINK_CONFIG_0[19:18] is REVERSE-encoded: 0=Gen4 1=Gen3 2=Gen2 3=Gen1.
 * LNKCTL2 / PL_LINK_RATE gen fields are FORWARD-encoded: 1=Gen1 .. 4=Gen4.
 */
static void
nv_cmp170hx_gen3_post(nv_state_t *nv)
{
    nv_linux_state_t *nvl = NV_GET_NVL_FROM_NV_STATE(nv);
    struct pci_dev *gpu = nvl->pci_dev;
    struct pci_dev *upstream;
    void __iomem *bar0;
    u16 gpu_ctl2, upstream_ctl2, upstream_ctl, link_status = 0;
    u32 v, dlmgr, rate_code, pl_code, tls;
    int ret, attempt, i, pos;

    if ((gpu == NULL) || (gpu->device != 0x20c2))
        return;

    upstream = pci_upstream_bridge(gpu);
    if (upstream == NULL)
        return;

    rate_code = (cmp_pcie_rate > 0) ? (u32)cmp_pcie_rate
                                    : ((cmp_pcie_gen >= 4) ? 0U : 1U);
    pl_code   = (u32)cmp_pcie_gen;
    tls       = (u32)cmp_pcie_gen;

    /*
     * The highest BAR0 offset touched below is 0x8c2c0, which fits inside the
     * 0x90000 XVE window but with only ~15 KiB to spare. Map past 0x821000 as
     * PR #47 does, so a later addition cannot silently read outside the ioremap
     * where it faults instead of returning a register value.
     */
    bar0 = ioremap(pci_resource_start(gpu, 0), 0x821000U);
    if (bar0 == NULL)
        return;

    NV_DEV_PRINTF(NV_DBG_ERRORS, nv,
                  "CMP Gen%u: bring-up start LC0=0x%08x CYA=0x%08x PL=0x%08x CE4=0x%08x\n",
                  cmp_pcie_gen, readl(bar0 + 0x8c040), readl(bar0 + 0x8c2c0),
                  readl(bar0 + 0x8c1c0), readl(bar0 + 0x88ce4));

    if (cmp_pcie_e1)
    {
        /* ---- Phase A: Gen3 step (a 5 GT/s link cannot retrain straight to 16) ---- */
        v = readl(bar0 + 0x8841c);
        writel((v | (BIT(11) | BIT(13))) & ~(BIT(12) | BIT(14) | 0xc0000000U),
               bar0 + 0x8841c);
        v = readl(bar0 + 0x8c2c0);
        writel(v & ~(BIT(2) | BIT(3)), bar0 + 0x8c2c0);
        v = readl(bar0 + 0x880a8);
        writel((v & ~0xfU) | 3U, bar0 + 0x880a8);
        v = readl(bar0 + 0x8c1c0);
        writel((v & ~0x000f0000U) | (3U << 16), bar0 + 0x8c1c0);
        v = readl(bar0 + 0x88610);
        writel(v | 0x1000U, bar0 + 0x88610);
        v = readl(bar0 + 0x8c040);
        writel((v & ~(0x000c0000U | 0x00100000U)) | (1U << 18) | 0x00400000U,
               bar0 + 0x8c040);
        dlmgr = readl(bar0 + 0x8b8c0);
        writel(dlmgr | 4U, bar0 + 0x8b8c0);
        for (i = 0; i < 200; i++)
        {
            v = readl(bar0 + 0x8c040);
            if ((v & 0x1fU) == 0 || v == 0xffffffffU) break;
            msleep(1);
        }
        if (v != 0xffffffffU && (v & 0x1fU) == 0)
        {
            writel((v & ~0xfU) | 1U, bar0 + 0x8c040);
            for (i = 0; i < 200; i++)
            {
                v = readl(bar0 + 0x8c040);
                if ((v & 0x1fU) == 0 || v == 0xffffffffU) break;
                msleep(1);
            }
        }
        if (v != 0xffffffffU)
            writel(dlmgr, bar0 + 0x8b8c0);
        if (v != 0xffffffffU && (v & 0x1fU) == 0)
            writel(0x8U, bar0 + 0x8872c);

        /* Perform Equalization is required for 8/16 GT/s on both ends */
        pos = pci_find_ext_capability(gpu, PCI_EXT_CAP_ID_SECPCI);
        if (pos)
        {
            u32 lc3 = 0;
            pci_read_config_dword(gpu, pos + 4, &lc3);
            pci_write_config_dword(gpu, pos + 4, lc3 | 0x2U);
        }
        pos = pci_find_ext_capability(upstream, PCI_EXT_CAP_ID_SECPCI);
        if (pos)
        {
            u32 lc3 = 0;
            pci_read_config_dword(upstream, pos + 4, &lc3);
            pci_write_config_dword(upstream, pos + 4, lc3 | 0x2U);
        }

        msleep(50);

        /* ---- Phase B: E1 replay of the suppressed A100 Gen4 PHY-init ---- */
        writel(0x00000014U, bar0 + 0x88ce4);
        v = readl(bar0 + 0x88ce0);
        writel((v & ~0x3fU) | 0x06U, bar0 + 0x88ce0);
        writel(0x060711b2U, bar0 + 0x8c2c0);      /* CYA_0 = A100 value */
        writel(0x00040036U, bar0 + 0x8c1c0);      /* PL_LINK_RATE gen = 4 */
        v = readl(bar0 + 0x8c040);
        writel(v & ~0x000c0000U, bar0 + 0x8c040); /* rate = 0 -> Gen4 */
        writel(0x00001001U, bar0 + 0x88610);
    }
    else
    {
        v = readl(bar0 + 0x8c040);
        writel((v & ~0x000c0000U) | (rate_code << 18), bar0 + 0x8c040);
    }

    NV_DEV_PRINTF(NV_DBG_ERRORS, nv,
                  "CMP Gen%u: XP programmed LC0=0x%08x CYA=0x%08x PL=0x%08x\n",
                  cmp_pcie_gen, readl(bar0 + 0x8c040), readl(bar0 + 0x8c2c0),
                  readl(bar0 + 0x8c1c0));
    (void)pl_code;
    iounmap(bar0);
    msleep(100);

    /* ---- Phase C: config-space retrain (bypasses RM/GSP) ---- */
    ret = pcie_capability_read_word(gpu, PCI_EXP_LNKCTL2, &gpu_ctl2);
    if (ret) goto cap_err;
    ret = pcie_capability_read_word(upstream, PCI_EXP_LNKCTL2, &upstream_ctl2);
    if (ret) goto cap_err;
    gpu_ctl2      = (gpu_ctl2      & ~0x000fU) | tls;
    upstream_ctl2 = (upstream_ctl2 & ~0x000fU) | tls;
    ret = pcie_capability_write_word(gpu, PCI_EXP_LNKCTL2, gpu_ctl2);
    if (ret) goto cap_err;
    ret = pcie_capability_write_word(upstream, PCI_EXP_LNKCTL2, upstream_ctl2);
    if (ret) goto cap_err;
    ret = pcie_capability_read_word(upstream, PCI_EXP_LNKCTL, &upstream_ctl);
    if (ret) goto cap_err;
    ret = pcie_capability_write_word(upstream, PCI_EXP_LNKCTL, upstream_ctl | PCI_EXP_LNKCTL_RL);
    if (ret) goto cap_err;

    for (attempt = 0; attempt < 40; attempt++)
    {
        msleep(50);
        ret = pcie_capability_read_word(gpu, PCI_EXP_LNKSTA, &link_status);
        /*
         * Config reads return all ones once the device falls off the bus.
         * Left alone that decodes as a link trained to Gen15, which would
         * report success for a card that just disappeared. Treat it as a
         * failed read and keep polling (adopted from PR #47).
         */
        if (ret || (link_status == (u16)~0))
            continue;
        if ((link_status & PCI_EXP_LNKSTA_CLS) >= tls)
        {
            NV_DEV_PRINTF(NV_DBG_ERRORS, nv,
                          "CMP Gen%u: PCIe link trained (LNKSTA=0x%04x)\n",
                          cmp_pcie_gen, link_status);
            return;
        }
    }
    NV_DEV_PRINTF(NV_DBG_ERRORS, nv,
                  "CMP Gen%u: retrain did not reach target (LNKSTA=0x%04x ret=%d)\n",
                  cmp_pcie_gen, link_status, ret);
    return;
cap_err:
    NV_DEV_PRINTF(NV_DBG_ERRORS, nv, "CMP Gen%u: capability access failed (%d)\n",
                  cmp_pcie_gen, ret);
}

"""


def main(path):
    s = io.open(path, encoding="utf-8", errors="surrogateescape").read()
    if "nv_cmp170hx_gen3_post" in s:
        print("gen3post: already applied")
        return 0
    anchor = "static void\nnv_cmp170hx_retrain_gen2(nv_state_t *nv)"
    if anchor not in s:
        print("gen3post: anchor not found")
        return 1
    s = s.replace(anchor, FUNC.lstrip("\n") + anchor, 1)
    call = "    nv_cmp170hx_retrain_gen2(nv);"
    if call not in s:
        print("gen3post: call site not found")
        return 1
    s = s.replace(call, call + "\n    nv_cmp170hx_gen3_post(nv);", 1)
    io.open(path, "w", encoding="utf-8", errors="surrogateescape").write(s)
    print("gen3post: inserted full Gen4 bring-up (Gen3 step + E1 + retrain)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
