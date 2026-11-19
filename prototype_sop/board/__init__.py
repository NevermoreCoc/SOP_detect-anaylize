"""Operations side (运营端): stations, cycle records, reviews, statistics and the live station runtime.

Judgment stays in sop_kernel and recognition in recognition_engine; this
package only turns their output into per-cycle records and aggregates them.
It runs inside the platform service on the PC and on its own on an edge box
(AGX Orin), where only the live runtime and the board are deployed.
"""
