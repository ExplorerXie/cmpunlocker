# 615.78.08 — archived, does not work on CMP 170HX

Kept for reference only. `build.sh` only loads `driver/patches/<VERSION>/`
for versions listed in `driver/VERSION`, so this directory is never applied.

This patch makes `pcie-gen2.patch` apply to the 615.78.08 source tree
(whose GSP code grew SM-RECONFIG and eccRcp blocks that shifted both anchors).
It is not the reason 78 fails — the 78 booter itself refuses the SEC2 payload:

    Booter failed with non-zero error code: 0x1c
    PLM[0] WPR_CFG reg=0x0004cb8f   (615.71.09 gets 0xfffff0ff)
    PLM[1] FBPA    reg=0xffffff8f   (615.71.09 gets 0xffffffff)
    RmInitAdapter failed! (0x62:0x40:2130)

Revive this only if a future 615.7x release is retested and the booter
behaviour changes. See the top-level README for the comparison.
